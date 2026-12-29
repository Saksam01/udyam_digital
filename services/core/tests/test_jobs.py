import threading
import time
from concurrent.futures import ThreadPoolExecutor
import pytest
from fastapi.testclient import TestClient
import app as api
from udyam import data_loader, jobs, kyc_service, orders, privacy, recommender, store

PROFILE = {"segment": "prof", "business_type": "dental", "employees": 5, "num_sites": 1, "city": "Pune", "gstin_status": "active"}
FILES = {"gst_certificate": b"gst page", "signatory_id": b"id page"}


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "t.db"))
    store.reset_connection()
    store.seed_partners(["Pune"])
    store.mark_ready()


def _order():
    _, items, *_ = recommender.pick(data_loader.catalogue(), data_loader.catalogue_raw(), PROFILE, data_loader.city_tiers(), [], [])
    quote = recommender.quote_items(data_loader.catalogue(), data_loader.catalogue_raw(), PROFILE, items, data_loader.city_tiers())
    o = orders.create_order("LV-JOBS", quote, "Harmony Dental Care", "Pune")
    return o, privacy.create_consent(o["order_id"], "LV-JOBS")["consent_id"]


def _queued():
    o, cid = _order()
    return o["order_id"], jobs.enqueue(o["order_id"], cid, FILES), cid


def _job(job_id):
    return store.one("SELECT * FROM kyc_jobs WHERE job_id=?", (job_id,))


def _files_held():
    return store.one("SELECT COUNT(*) AS n FROM kyc_job_files")["n"]


def _verdict(case="K02"):
    return kyc_service.verify_case(case, "Harmony Dental Care")


def test_a_verdict_is_applied_and_the_documents_are_deleted(monkeypatch):
    oid, jid, _ = _queued()
    seen = {}
    monkeypatch.setattr(kyc_service, "verify_upload", lambda files, declared, place: seen.update(files=files, declared=declared, place=place) or _verdict())
    assert jobs.latest(oid)["status"] == "queued"
    assert jobs.run_one() and not jobs.run_one()
    assert seen == {"files": FILES, "declared": "Harmony Dental Care", "place": {"city": "Pune", "sites": 1}}
    out = jobs.latest(oid)
    assert (out["status"], out["verdict"], out["order"]["status"]) == ("verdict", "PASS", "in_progress")
    assert _job(jid)["status"] == "done" and _files_held() == 0


def test_waiting_documents_are_encrypted():
    _, jid, _ = _queued()
    held = [bytes(r["data"]) for r in store.q("SELECT data FROM kyc_job_files WHERE job_id=?", (jid,))]
    assert len(held) == 2 and not any(b"page" in d for d in held)


def test_unreadable_documents_tell_the_customer_what_to_send(monkeypatch):
    oid, *_ = _queued()
    needs = [{"doc": "bill", "slot": "address_proof", "kind": "missing", "text": "Please upload your address proof."}]
    monkeypatch.setattr(kyc_service, "verify_upload", lambda *a: {"status": "incomplete", "needs": needs})
    jobs.run_one()
    out = jobs.latest(oid)
    assert (out["status"], out["needs"], out["order"]["status"]) == ("incomplete", needs, "awaiting_kyc")


def test_a_second_click_does_not_queue_twice():
    o, cid = _order()
    with ThreadPoolExecutor(8) as ex:
        ids = set(ex.map(lambda _: jobs.enqueue(o["order_id"], cid, FILES), range(8)))
    assert len(ids) == 1 and _files_held() == 2


def test_each_job_goes_to_exactly_one_worker():
    made = {_queued()[1] for _ in range(12)}
    with ThreadPoolExecutor(8) as ex:
        got = [j["job_id"] for j in ex.map(lambda _: jobs.claim(), range(24)) if j]
    assert sorted(got) == sorted(made)


def test_a_crashed_workers_job_is_picked_up_and_its_late_result_ignored():
    oid, jid, _ = _queued()
    dead = jobs.claim()
    assert jobs.claim() is None
    store.x("UPDATE kyc_jobs SET lease_until=? WHERE job_id=?", (time.time() - 1, jid))
    second = jobs.claim()
    assert second["job_id"] == jid and second["attempts"] == 2
    assert not jobs.renew(dead) and jobs.renew(second)
    assert jobs.finish(dead, _verdict("K01")) is False
    assert orders.get(oid)["status"] == "awaiting_kyc"
    assert jobs.finish(second, _verdict()) is True
    assert orders.get(oid)["status"] == "in_progress"
    assert jobs.finish(second, _verdict()) is False
    assert store.one("SELECT COUNT(*) AS n FROM events WHERE order_id=? AND kind='approved'", (oid,))["n"] == 1


def test_errors_are_retried_then_given_up_without_keeping_documents(monkeypatch):
    oid, jid, _ = _queued()

    def boom(*a):
        raise RuntimeError("PAN ABCPS1234K")
    monkeypatch.setattr(kyc_service, "verify_upload", boom)
    for attempt in (1, 2):
        assert jobs.run_one()
        j = _job(jid)
        assert (j["status"], j["attempts"]) == ("queued", attempt) and j["run_after"] > time.time() + 3
        assert not jobs.run_one() and _files_held() == 2
        store.x("UPDATE kyc_jobs SET run_after=0 WHERE job_id=?", (jid,))
    assert jobs.run_one()
    assert _job(jid)["status"] == "failed" and "ABCPS" not in _job(jid)["error"]
    assert _files_held() == 0 and jobs.latest(oid)["status"] == "unavailable"


def test_a_job_that_keeps_killing_its_worker_is_stopped(monkeypatch):
    _, jid, _ = _queued()
    monkeypatch.setattr(kyc_service, "verify_upload", lambda *a: pytest.fail("should not be read again"))
    for _ in range(jobs.MAX_ATTEMPTS):
        assert jobs.claim()
        store.x("UPDATE kyc_jobs SET lease_until=0 WHERE job_id=?", (jid,))
    assert jobs.run_one() and _job(jid)["status"] == "failed"


def test_withdrawing_consent_mid_read_discards_the_result(monkeypatch):
    oid, jid, cid = _queued()

    def withdraw_then_answer(*a):
        privacy.withdraw(cid)
        return _verdict()
    monkeypatch.setattr(kyc_service, "verify_upload", withdraw_then_answer)
    jobs.run_one()
    assert orders.get(oid)["status"] == "awaiting_kyc"
    assert _job(jid)["status"] == "cancelled" and _files_held() == 0


def test_a_failure_while_applying_leaves_nothing_half_done(monkeypatch):
    oid, *_ = _queued()
    job = jobs.claim()
    monkeypatch.setattr(orders, "_start_fulfilment", lambda *a: (_ for _ in ()).throw(RuntimeError("crash")))
    with pytest.raises(RuntimeError):
        jobs.finish(job, _verdict())
    o = orders.get(oid)
    assert o["status"] == "awaiting_kyc" and o["kyc"] is None and _files_held() == 2


def test_two_people_updating_one_order_do_not_undo_each_other():
    o, _ = _order()
    o = orders.apply_kyc(o["order_id"], "PASS", [], {})
    field = [l["product_id"] for l in o["lines"] if l["kind"] == "field"]
    store.x("UPDATE orders SET lines=? WHERE order_id=?", (store.dumps(
        [{"product_id": f"X{i}", "label": f"X{i}", "spec": "", "qty": 1, "kind": "field", "install_days": 1, "state": "scheduled"} for i in range(12)]), o["order_id"]))
    assert field
    with ThreadPoolExecutor(12) as ex:
        list(ex.map(lambda i: orders.advance_line(o["order_id"], f"X{i}"), range(12)))
    assert {l["state"] for l in orders.get(o["order_id"])["lines"]} == {"in_progress"}


def test_screens_hear_about_changes_only_after_they_are_saved():
    if store.is_postgres():
        threading.Thread(target=store.listen_forever, daemon=True).start()
        time.sleep(0.5)
    before = store.seq()
    with pytest.raises(RuntimeError):
        with store.tx():
            store.log("undone", "x", "LV-ROLLBACK")
            raise RuntimeError
    with store.tx():
        store.log("kept", "x", "LV-COMMIT")
        assert not [e for e in store.changes_since(before) if e["lead_id"] == "LV-COMMIT"]
    store.wait_for_change(before, 5)
    assert [e["kind"] for e in store.changes_since(before) if e["lead_id"] in ("LV-ROLLBACK", "LV-COMMIT")] == ["kept"]


def test_old_documents_and_finished_jobs_are_swept():
    oid, jid, _ = _queued()
    store.x("UPDATE kyc_jobs SET created_at=? WHERE job_id=?", (time.time() - jobs.FILES_MAX_AGE - 1, jid))
    privacy.sweep()
    assert _files_held() == 0 and jobs.latest(oid)["status"] == "unavailable"
    store.x("UPDATE kyc_jobs SET finished_at=1 WHERE job_id=?", (jid,))
    privacy.sweep()
    assert _job(jid) is None


def test_timestamps_keep_their_precision():
    o, _ = _order()
    assert abs(o["created_at"] - time.time()) < 5
    assert store.one("SELECT created_at FROM orders WHERE order_id=?", (o["order_id"],))["created_at"] % 1 != 0


def test_upload_over_http_returns_at_once_and_is_private(monkeypatch):
    client = TestClient(api.app)
    o, cid = _order()
    url, h = f"/api/v1/orders/{o['order_id']}/kyc", {"X-Order-Key": o["access_key"]}
    up = {"gst_certificate": ("g.png", b"x", "image/png")}
    r = client.post(url, data={"consent_id": cid}, files=up, headers=h)
    assert (r.status_code, r.json()["status"]) == (202, "queued")
    assert client.get(url + "/result").status_code == 403
    monkeypatch.setattr(kyc_service, "verify_upload", lambda *a: _verdict())
    jobs.run_one()
    assert client.get(url + "/result", headers=h).json()["verdict"] == "PASS"
    assert client.post(url, data={"consent_id": cid}, files=up, headers=h).status_code == 409
    monkeypatch.setattr(api, "MAX_FILE", 3)
    assert client.post(url, data={"consent_id": cid}, files={"gst_certificate": ("g.png", b"xxxx", "image/png")}, headers=h).status_code == 413
