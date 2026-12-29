import time
import pytest
from fastapi.testclient import TestClient
import app as api
from udyam import auth, data_loader, orders, recommender, store

SALES, VERIFIER = "sales-pass-for-tests", "verifier-pass-for-tests"
SID, OTHER = "web-" + "a" * 32, "web-" + "b" * 32
PROFILE = {"segment": "micro", "business_type": "salon", "employees": 4, "num_sites": 1, "city": "Pune", "gstin_status": "active"}


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setenv("ADMIN_PASSWORD", SALES)
    monkeypatch.setenv("VERIFIER_PASSWORD", VERIFIER)
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "1")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    store.reset_connection()
    store.seed_partners(["Pune"])
    store.mark_ready()
    for limit in (api.LOGIN_BY_IP, api.RESUME_BY_REF, api.RESUME_BY_IP):
        limit.reset()


@pytest.fixture
def client():
    return TestClient(api.app)  # not used as a context manager, so the seeding threads stay off


def _login(client, pw=SALES, ip="198.51.100.1"):
    return client.post("/api/v1/admin/login", json={"password": pw}, headers={"X-Forwarded-For": ip})


def _bearer(client, pw=SALES):
    return {"Authorization": "Bearer " + _login(client, pw).json()["token"]}


def _items():
    _, items, *_ = recommender.pick(data_loader.catalogue(), data_loader.catalogue_raw(), PROFILE, data_loader.city_tiers(), [], [])
    return [{"product_id": p, "qty": q} for p, q in items.items()]


def _lead(client, sid=SID, business=None):
    return client.post("/api/v1/advisor/messages", json={"session_id": sid, "profile": PROFILE, "business": business}).json()["lead_id"]


def _order(client, sid=SID, **extra):
    return client.post("/api/v1/orders", json={"session_id": sid, "profile": PROFILE, "items": _items(), **extra})


def _row(lead_id):
    return store.one("SELECT * FROM leads WHERE lead_id=?", (lead_id,))


# back-office login

@pytest.mark.parametrize("pw", ["accel-admin", "accel-verify", "", "short"])
def test_published_missing_or_short_passwords_never_open_a_desk(client, monkeypatch, pw):
    monkeypatch.setenv("ADMIN_PASSWORD", pw)
    monkeypatch.setenv("VERIFIER_PASSWORD", pw)
    assert _login(client, pw).status_code == 401
    assert auth.disabled_roles() == ["sales", "verifier"]


def test_each_password_opens_only_its_own_desk(client):
    sales, verifier = _bearer(client), _bearer(client, VERIFIER)
    assert client.get("/api/v1/admin/orders", headers=sales).status_code == 200
    assert client.get("/api/v1/verify/queue", headers=sales).status_code == 403
    assert client.get("/api/v1/verify/queue", headers=verifier).status_code == 200


def test_tokens_are_random_and_only_their_hash_is_stored(client):
    a, b = _login(client).json()["token"], _login(client).json()["token"]
    assert a != b
    assert a not in str(store.q("SELECT * FROM admin_sessions"))


def test_expired_and_signed_out_sessions_stop_working(client):
    h = _bearer(client)
    assert client.post("/api/v1/admin/logout", headers=h).status_code == 200
    assert client.get("/api/v1/admin/orders", headers=h).status_code == 401
    h = _bearer(client)
    store.x("UPDATE admin_sessions SET expires_at=?", (time.time() - 1,))
    assert client.get("/api/v1/admin/orders", headers=h).status_code == 401


def test_login_guesses_are_limited_even_with_a_forged_address(client):
    codes = [_login(client, "wrong-password", f"10.0.0.{i}, 203.0.113.9").status_code for i in range(11)]
    assert codes == [401] * 10 + [429]
    assert _login(client, SALES, "10.9.9.9, 203.0.113.9").status_code == 429
    assert _login(client, SALES, "203.0.113.10").status_code == 200


def test_credentials_in_the_url_are_not_accepted(client):
    token = _login(client, VERIFIER).json()["token"]
    o = _order(client).json()
    assert client.get(f"/api/v1/admin/stream?t={token}").status_code == 401
    assert client.get(f"/api/v1/verify/orders/{o['order_id']}/pages/signatory_id?t={token}").status_code == 401
    assert client.get(f"/api/v1/orders/{o['order_id']}/stream?k={o['access_key']}").status_code == 403


# lead ownership

def test_an_order_cannot_take_over_someone_elses_lead(client):
    victim = _lead(client)
    before = _row(victim)
    r = _order(client, OTHER, lead_id=victim, business="Attacker Ltd", contact="9876543210")
    assert r.status_code == 200
    assert _row(victim) == before
    assert store.one("SELECT lead_id FROM orders WHERE order_id=?", (r.json()["order_id"],))["lead_id"] != victim


def test_historical_leads_cannot_be_claimed(client):
    store.x("INSERT INTO leads(lead_id, origin, business) VALUES ('L00001','seed','Balaji Dental Care LLP')")
    _order(client, lead_id="L00001", business="Attacker Ltd")
    assert _row("L00001")["business"] == "Balaji Dental Care LLP"


def test_your_own_lead_still_carries_into_the_order(client):
    mine = _lead(client)
    r = _order(client, lead_id=mine, business="Test Salon", contact="9876543210")
    assert store.one("SELECT lead_id FROM orders WHERE order_id=?", (r.json()["order_id"],))["lead_id"] == mine
    assert (_row(mine)["business"], _row(mine)["phone"]) == ("Test Salon", "9876543210")


def test_a_colliding_short_lead_id_does_not_overwrite_the_first(client):
    mine = _lead(client)
    store.x("UPDATE leads SET session_id='someone-else-entirely' WHERE lead_id=?", (mine,))
    before = _row(mine)
    second = _lead(client)
    assert second != mine and _row(mine) == before
    assert _lead(client) == second


def test_short_or_missing_session_ids_are_refused(client):
    assert _order(client, "demo").status_code == 422
    assert client.post("/api/v1/advisor/understand", json={"text": "salon"}).status_code == 422


# resume code

def _resume(client, ref, code, ip="198.51.100.1"):
    return client.post("/api/v1/orders/resume", json={"ref": ref, "code": code}, headers={"X-Forwarded-For": ip}).status_code


def test_resume_limit_holds_across_addresses_and_spellings(client):
    o = _order(client, contact="9876543210").json()
    wrong = "000000" if o["resume_code"] != "000000" else "111111"
    refs = ["9876543210", "+91 98765 43210", "98765-43210", "919876543210", "(98765) 43210"]
    assert [_resume(client, r, wrong, f"203.0.113.{i}") for i, r in enumerate(refs)] == [404] * 5
    assert _resume(client, "9876543210", o["resume_code"], "203.0.113.99") == 429
    oid = o["order_id"]
    assert [_resume(client, oid, wrong, f"192.0.2.{i}") for i in range(6)] == [404] * 5 + [429]


def test_one_address_cannot_sweep_many_applications(client):
    codes = [_resume(client, f"ACC-{i:08X}", "123456", f"10.0.0.{i}, 203.0.113.9") for i in range(31)]
    assert codes == [404] * 30 + [429]


def test_correct_codes_do_not_use_up_attempts(client):
    o = _order(client).json()
    assert {_resume(client, o["order_id"], o["resume_code"]) for _ in range(12)} == {200}


def test_forwarded_header_is_ignored_when_there_is_no_proxy(client, monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "0")
    codes = [_login(client, "wrong-password", f"203.0.113.{i}").status_code for i in range(11)]
    assert codes[-1] == 429
