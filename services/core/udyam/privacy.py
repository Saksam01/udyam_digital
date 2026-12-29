from __future__ import annotations
import hashlib, json, os, re, shutil, time
from datetime import datetime, timezone
from udyam import store

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.normpath(os.path.join(HERE, "..", "data"))
VAULT_DIR = os.getenv("KYC_VAULT_DIR", os.path.join(DATA_DIR, "kyc_vault"))
VAULT_MAX_DAYS = int(os.getenv("KYC_VAULT_MAX_DAYS", "30"))
RECORD_RETENTION_DAYS = int(os.getenv("KYC_RECORD_RETENTION_DAYS", "180"))

PURPOSE = "DoT telecom KYC verification and service provisioning"
DATA_CATEGORIES = ["GST certificate", "Udyam certificate", "Signatory ID (name, ID number, validity)", "Address proof (utility bill)"]
NOT_USED_FOR = ["marketing", "sharing with marketing partners", "credit scoring", "any purpose other than the one stated"]


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def create_consent(order_id: str, lead_id: str | None, lang: str = "en") -> dict:
    """An immutable consent artifact."""
    now = time.time()
    cid = "DPDP-" + hashlib.sha256(f"{order_id}|{now}|{os.urandom(8).hex()}".encode()).hexdigest()[:10].upper()
    artifact = {
        "consent_id": cid,
        "order_id": order_id,
        "timestamp_utc": _iso(now),
        "data_principal": "Business owner / authorised signatory",
        "data_fiduciary": "Accel Telecom Ltd (Accel Business)",
        "purpose": PURPOSE,
        "legal_basis": "Consent under section 6, Digital Personal Data Protection Act 2023",
        "data_categories": DATA_CATEGORIES,
        "not_used_for": NOT_USED_FOR,
        "processing": ["OCR on Accel servers in India", "Mock GSTN and Udyam registry lookup", "Rule checks; a person checks only unclear cases"],
        "aadhaar_masking": "First 8 digits removed from text and page images before a reviewer sees them or anything is kept",
        "raw_document_retention": f"Held encrypted only while they are being read, then deleted. Unclear cases: kept encrypted until a reviewer decides, at most {VAULT_MAX_DAYS} days",
        "data_retention_days": RECORD_RETENTION_DAYS,
        "language_shown": lang,
        "withdrawal_endpoint": "/api/v1/consent/withdraw",
        "grievance_contact": "privacy@accel.example (Grievance Officer)",
    }
    blob = json.dumps(artifact, sort_keys=True, ensure_ascii=False)
    sha = hashlib.sha256(blob.encode()).hexdigest()
    store.x("INSERT INTO consents VALUES (?,?,?,?,?,?,?,?)", (cid, order_id, lead_id, now, blob, sha, "active", None))
    store.log("consent", f"Consent recorded for {PURPOSE} ({cid})", lead_id, order_id, "customer")
    return {**artifact, "artifact_sha256": sha, "status": "active"}


def get_consent(consent_id: str) -> dict | None:
    r = store.one("SELECT * FROM consents WHERE consent_id=?", (consent_id,))
    if not r:
        return None
    art = json.loads(r["artifact"])
    ok = hashlib.sha256(r["artifact"].encode()).hexdigest() == r["artifact_sha256"]
    return {**art, "artifact_sha256": r["artifact_sha256"], "integrity_ok": ok, "status": r["status"],
            "withdrawn_at_utc": _iso(r["withdrawn_at"]) if r["withdrawn_at"] else None}


def consent_for_order(order_id: str) -> dict | None:
    r = store.one("SELECT consent_id FROM consents WHERE order_id=? ORDER BY created_at DESC LIMIT 1", (order_id,))
    return get_consent(r["consent_id"]) if r else None


def active_consent(consent_id: str, order_id: str) -> bool:
    r = store.one("SELECT status, order_id FROM consents WHERE consent_id=?", (consent_id,))
    return bool(r and r["status"] == "active" and r["order_id"] == order_id)


@store.tx()
def withdraw(consent_id: str) -> dict:
    from udyam import jobs, orders
    r = store.one("SELECT * FROM consents WHERE consent_id=?", (consent_id,))
    if not r:
        raise KeyError(consent_id)
    orders._row(r["order_id"], lock=True)
    if r["status"] == "withdrawn":
        return get_consent(consent_id)
    now = time.time()
    store.x("UPDATE consents SET status='withdrawn', withdrawn_at=? WHERE consent_id=?", (now, consent_id))
    jobs.cancel(r["order_id"])
    deleted = purge(r["order_id"], "consent withdrawn")
    orders.erase_kyc(r["order_id"])
    store.log("consent_withdrawn", f"Consent {consent_id} withdrawn. {deleted} stored page(s) deleted and KYC details erased", r["lead_id"], r["order_id"], "customer")
    return get_consent(consent_id)


def _fernet():
    from cryptography.fernet import Fernet
    key = os.getenv("KYC_VAULT_KEY")
    if not key and store.is_postgres():
        # a key kept on this machine would be lost with it, and the stored pages with the key
        raise RuntimeError("set KYC_VAULT_KEY when using PostgreSQL")
    if not key:
        path = os.path.join(DATA_DIR, ".vault_key")
        if not os.path.exists(path):
            os.makedirs(DATA_DIR, exist_ok=True)
            with open(path, "wb") as f:
                f.write(Fernet.generate_key())
        key = open(path, "rb").read().decode().strip()
    return Fernet(key.encode() if isinstance(key, str) else key)


def _safe(s: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", s or ""):
        raise ValueError("bad id")
    return s


def encrypt(data: bytes) -> bytes:
    return _fernet().encrypt(data)


def decrypt(data: bytes) -> bytes:
    return _fernet().decrypt(bytes(data))


# only REVIEW cases get stored, and only the cleaned + masked page
@store.tx()
def put_pages(order_id: str, pages: dict[str, dict]) -> int:
    """pages: slot -> {"png": bytes, "size": [w, h], "boxes": {...}}."""
    _safe(order_id)
    store.x("DELETE FROM vault_pages WHERE order_id=?", (order_id,))
    now = time.time()
    meta = {"stored_at": now, "slots": {}}
    rows = []
    for slot, pg in pages.items():
        if not pg.get("png"):
            continue
        rows.append((order_id, _safe(slot), encrypt(pg["png"]), now))
        meta["slots"][slot] = {"size": pg.get("size"), "boxes": pg.get("boxes", {}), "doctype": pg.get("doctype")}
    store.many("INSERT INTO vault_pages VALUES (?,?,?,?)", [*rows, (order_id, "meta", encrypt(json.dumps(meta).encode()), now)])
    return len(rows)


def _held(order_id: str, slot: str) -> bytes | None:
    r = store.one("SELECT data FROM vault_pages WHERE order_id=? AND slot=?", (_safe(order_id), _safe(slot)))
    return decrypt(r["data"]) if r else None


def get_page(order_id: str, slot: str) -> bytes | None:
    return None if slot == "meta" else _held(order_id, slot)


def vault_meta(order_id: str) -> dict | None:
    raw = _held(order_id, "meta")
    if raw is None:
        return None
    meta = json.loads(raw)
    meta["purge_after"] = meta["stored_at"] + VAULT_MAX_DAYS * 86400
    return meta


@store.tx()
def purge(order_id: str, reason: str) -> int:
    n = store.x("DELETE FROM vault_pages WHERE order_id=? AND slot<>'meta'", (_safe(order_id),))
    store.x("DELETE FROM vault_pages WHERE order_id=?", (order_id,))
    if n:
        store.log("vault_purged", f"{n} stored document page(s) deleted ({reason})", None, order_id, "system")
    return n


def sweep() -> int:
    """Deletes anything past its retention limit."""
    from udyam import jobs
    jobs.sweep()
    limit = time.time() - VAULT_MAX_DAYS * 86400
    n = sum(purge(r["order_id"], "retention limit reached")
            for r in store.q("SELECT DISTINCT order_id FROM vault_pages WHERE stored_at<?", (limit,)))
    # pages written to disk by versions before the vault moved into the database
    if os.path.isdir(VAULT_DIR):
        for d in os.listdir(VAULT_DIR):
            path = os.path.join(VAULT_DIR, d)
            if re.fullmatch(r"ACC-[0-9A-F]{8}", d) and os.path.getmtime(path) < limit:
                shutil.rmtree(path, ignore_errors=True)
    return n


def storage_report() -> dict:
    """Where data lives, for the console and the privacy note."""
    held = store.one("SELECT COUNT(DISTINCT order_id) AS n FROM vault_pages")["n"]
    pg = store.is_postgres()
    return {
        "database": "PostgreSQL" if pg else os.path.abspath(store.DB_PATH),
        "engine": "PostgreSQL, survives restarts" if pg else "SQLite (WAL), a local file for development",
        "vault_dir": "vault_pages table", "vault_encryption": "Fernet (AES-128-CBC + HMAC-SHA256), key from KYC_VAULT_KEY" + ("" if pg else " or data/.vault_key"),
        "orders_with_documents_held": held, "vault_max_days": VAULT_MAX_DAYS, "record_retention_days": RECORD_RETENTION_DAYS,
        "consents": store.one("SELECT COUNT(*) AS n FROM consents")["n"],
        "consents_withdrawn": store.one("SELECT COUNT(*) AS n FROM consents WHERE status='withdrawn'")["n"],
    }
