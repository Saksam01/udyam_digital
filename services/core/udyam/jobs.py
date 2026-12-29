"""The document-reading queue. It lives in the same database as the orders, so accepting documents and
recording a result are ordinary transactions, and a crash can neither lose a job nor apply it twice."""
from __future__ import annotations
import os, secrets, threading, time, traceback, uuid
from udyam import store, orders, privacy, kyc_service

LEASE_SECONDS = 30.0
MAX_ATTEMPTS = 3
BACKOFF = (5.0, 30.0)
FILES_MAX_AGE = 24 * 3600
JOBS_MAX_AGE = 7 * 86400
CAN_VERIFY = ("awaiting_kyc", "kyc_rejected")
GAVE_UP = {"status": "unavailable",
           "message": "We could not read your documents this time. Please try again shortly, or ask your Accel partner to help."}


@store.tx()
def enqueue(order_id: str, consent_id: str, files: dict[str, bytes]) -> str:
    """Saves the documents, encrypted, and returns the job id. A second click returns the job already waiting."""
    o = orders._row(order_id, lock=True)
    if not o:
        raise KeyError(order_id)
    if o["status"] not in CAN_VERIFY:
        raise ValueError(f"documents are not expected while the order is {o['status']}")
    if not privacy.active_consent(consent_id, order_id):
        raise ValueError("documents cannot be checked without the customer's consent")
    active = store.one("SELECT job_id FROM kyc_jobs WHERE order_id=? AND status IN ('queued','running')", (order_id,))
    if active:
        return active["job_id"]
    job_id, now = "KJ-" + uuid.uuid4().hex, time.time()
    store.x("INSERT INTO kyc_jobs(job_id, order_id, consent_id, status, attempts, created_at, run_after) VALUES (?,?,?,?,?,?,?)",
            (job_id, order_id, consent_id, "queued", 0, now, now))
    store.many("INSERT INTO kyc_job_files VALUES (?,?,?)", [(job_id, slot, privacy.encrypt(data)) for slot, data in files.items()])
    return job_id


def claim() -> dict | None:
    """Takes the oldest job that is due, or one whose worker stopped renewing its lease."""
    now = time.time()
    rows = store.q("""UPDATE kyc_jobs SET status='running', attempts=attempts+1, lease_token=?, lease_until=?, started_at=?
                      WHERE job_id=(SELECT job_id FROM kyc_jobs
                                    WHERE (status='queued' AND run_after<=?) OR (status='running' AND lease_until<?)
                                    ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED)
                      RETURNING *""", (secrets.token_hex(16), now + LEASE_SECONDS, now, now, now))
    return rows[0] if rows else None


def renew(job: dict) -> bool:
    return store.x("UPDATE kyc_jobs SET lease_until=? WHERE job_id=? AND lease_token=? AND status='running'",
                   (time.time() + LEASE_SECONDS, job["job_id"], job["lease_token"])) == 1


def _close(job_id: str, status: str, result: dict | None = None, error: str | None = None):
    store.x("UPDATE kyc_jobs SET status=?, result=?, error=?, finished_at=?, lease_token=NULL, lease_until=NULL WHERE job_id=?",
            (status, store.dumps(result) if result else None, error, time.time(), job_id))
    store.x("DELETE FROM kyc_job_files WHERE job_id=?", (job_id,))


def _still_mine(job: dict) -> bool:
    """Locks the order, then the job: the same order everywhere, so two workers cannot deadlock."""
    orders._row(job["order_id"], lock=True)
    r = store.one("SELECT status, lease_token FROM kyc_jobs WHERE job_id=? FOR UPDATE", (job["job_id"],))
    return bool(r and r["status"] == "running" and r["lease_token"] == job["lease_token"])


@store.tx()
def finish(job: dict, res: dict) -> bool:
    """Applies the result and closes the job in one step. False if another worker has taken the job over."""
    if not _still_mine(job):
        return False
    o = orders._row(job["order_id"])
    if o["status"] not in CAN_VERIFY or not privacy.active_consent(job["consent_id"], job["order_id"]):
        _close(job["job_id"], "cancelled")
        return True
    if res["status"] == "verdict":
        orders.apply_kyc(job["order_id"], res["verdict"], res["raw_findings"], kyc_details(res, job["consent_id"], "upload"), pages=res.get("_pages"))
        # the order itself holds the details, so they are not copied here
        _close(job["job_id"], "done", {"status": "verdict"})
    else:
        _close(job["job_id"], "done", {k: res[k] for k in ("status", "needs", "message") if k in res})
    return True


@store.tx()
def retry_later(job: dict, error: str):
    if not _still_mine(job):
        return
    if job["attempts"] >= MAX_ATTEMPTS:
        _close(job["job_id"], "failed", GAVE_UP, error)
        return
    store.x("UPDATE kyc_jobs SET status='queued', run_after=?, error=?, lease_token=NULL, lease_until=NULL WHERE job_id=?",
            (time.time() + BACKOFF[min(job["attempts"], len(BACKOFF)) - 1], error, job["job_id"]))


def kyc_details(res: dict, consent: str | None, source: str) -> dict:
    return {"customer": res["findings"], "checklist": res["checklist"], "summary": res["summary"], "consent": consent,
            "trace": res.get("trace", []), "thresholds": res.get("thresholds"), "declared": res.get("declared"),
            "documents": res.get("documents", {}), "masking": res.get("masking"), "source": source}


def run_one() -> bool:
    """Works through one job. False when there is nothing to do."""
    job = claim()
    if not job:
        return False
    if job["attempts"] > MAX_ATTEMPTS:
        # it kept taking its worker down before an error could be recorded
        retry_later(job, "worker stopped repeatedly")
        return True
    stop = threading.Event()

    def heartbeat():
        while not stop.wait(LEASE_SECONDS / 3):
            try:
                if not renew(job):
                    return
            except Exception as e:
                print("kyc heartbeat:", type(e).__name__)

    threading.Thread(target=heartbeat, daemon=True).start()
    try:
        files = {r["slot"]: privacy.decrypt(r["data"]) for r in store.q("SELECT slot, data FROM kyc_job_files WHERE job_id=?", (job["job_id"],))}
        o = orders._row(job["order_id"])
        if files and o:  # both are gone if consent was withdrawn just now
            finish(job, kyc_service.verify_upload(files, orders.declared_name(o), orders.service_place(o)))
    except Exception as e:
        # the type and line only: messages can contain what was read from a document
        at = traceback.extract_tb(e.__traceback__)[-1]
        error = f"{type(e).__name__} at {os.path.basename(at.filename)}:{at.lineno}"
        print("kyc job", job["job_id"], error)
        retry_later(job, error)
    finally:
        stop.set()
    return True


def cancel(order_id: str):
    for r in store.q("SELECT job_id FROM kyc_jobs WHERE order_id=? AND status IN ('queued','running') FOR UPDATE", (order_id,)):
        _close(r["job_id"], "cancelled")


def latest(order_id: str) -> dict:
    """What the customer's screen should show for the last upload."""
    j = store.one("SELECT * FROM kyc_jobs WHERE order_id=? ORDER BY created_at DESC LIMIT 1", (order_id,))
    if not j or j["status"] == "cancelled":
        return {"status": "none"}
    if j["status"] in ("queued", "running"):
        return {"status": "queued" if j["status"] == "queued" else "reading", "job_id": j["job_id"]}
    out = {**store.loads(j["result"], GAVE_UP), "job_id": j["job_id"], "order": orders.get(order_id)}
    if out["status"] == "verdict":
        kyc = out["order"]["kyc"] or {}
        out.update({k: kyc.get(k) for k in ("verdict", "findings", "checklist", "summary")})
    return out


@store.tx()
def sweep():
    now = time.time()
    for r in store.q("SELECT job_id FROM kyc_jobs WHERE status IN ('queued','running') AND created_at<? FOR UPDATE SKIP LOCKED", (now - FILES_MAX_AGE,)):
        _close(r["job_id"], "failed", GAVE_UP, "too old")
    store.x("DELETE FROM kyc_jobs WHERE finished_at<?", (now - JOBS_MAX_AGE,))


def work(stop: threading.Event):
    while not stop.is_set():
        try:
            busy = run_one()
        except Exception as e:
            print("kyc worker:", type(e).__name__)
            busy = False
        if not busy:
            stop.wait(1.0)
