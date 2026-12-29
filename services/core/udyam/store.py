from __future__ import annotations
import collections, functools, hashlib, json, os, sqlite3, threading, time
from contextlib import contextmanager

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.getenv("UDYAM_DB", os.path.normpath(os.path.join(HERE, "..", "data", "udyam.db")))

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None
_ready = threading.Event()
_local = threading.local()
_pool = None
_partners: dict[str, dict] = {}

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads(
  lead_id TEXT PRIMARY KEY, origin TEXT, created_at REAL, updated_at REAL,
  business TEXT, business_type TEXT, bt_key TEXT, segment TEXT, city TEXT, state TEXT, language TEXT, source TEXT,
  stage TEXT, status TEXT, drop_reason TEXT, employees INT, sites INT, gstin TEXT, gst_status TEXT,
  contact TEXT, phone TEXT, spend REAL, interest TEXT, p_activate REAL, signals TEXT, action TEXT, action_done TEXT,
  bundle TEXT, partner_id TEXT, session_id TEXT);
CREATE INDEX IF NOT EXISTS ix_leads_rank ON leads(status, p_activate DESC);
CREATE TABLE IF NOT EXISTS orders(
  order_id TEXT PRIMARY KEY, lead_id TEXT, created_at REAL, updated_at REAL, status TEXT,
  quote TEXT, lines TEXT, kyc TEXT, partner_id TEXT, business TEXT, city TEXT,
  access_key TEXT, resume_hash TEXT);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, lead_id TEXT, order_id TEXT, kind TEXT, text TEXT, actor TEXT);
CREATE INDEX IF NOT EXISTS ix_events_order ON events(order_id, id);
CREATE INDEX IF NOT EXISTS ix_events_ts ON events(id DESC);
CREATE TABLE IF NOT EXISTS consents(
  consent_id TEXT PRIMARY KEY, order_id TEXT, lead_id TEXT, created_at REAL, artifact TEXT, artifact_sha256 TEXT,
  status TEXT, withdrawn_at REAL);
CREATE INDEX IF NOT EXISTS ix_consents_order ON consents(order_id);
CREATE TABLE IF NOT EXISTS vault_pages(
  order_id TEXT, slot TEXT, data BLOB, stored_at REAL, PRIMARY KEY(order_id, slot));
CREATE TABLE IF NOT EXISTS kyc_jobs(
  job_id TEXT PRIMARY KEY, order_id TEXT, consent_id TEXT, status TEXT, attempts INT, created_at REAL, run_after REAL,
  started_at REAL, finished_at REAL, lease_token TEXT, lease_until REAL, result TEXT, error TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS ux_kyc_jobs_active ON kyc_jobs(order_id) WHERE status IN ('queued','running');
CREATE INDEX IF NOT EXISTS ix_kyc_jobs_next ON kyc_jobs(status, created_at);
CREATE TABLE IF NOT EXISTS kyc_job_files(
  job_id TEXT, slot TEXT, data BLOB, PRIMARY KEY(job_id, slot));
CREATE TABLE IF NOT EXISTS admin_sessions(
  token_hash TEXT PRIMARY KEY, role TEXT, created_at REAL, expires_at REAL);
CREATE TABLE IF NOT EXISTS partners(
  partner_id TEXT PRIMARY KEY, name TEXT, kind TEXT, city TEXT, phone TEXT);
"""

FIRST = ["Ravi", "Anil", "Suresh", "Mahesh", "Imran", "Vikram", "Karthik", "Rohit", "Sanjay", "Deepak", "Arjun", "Naveen",
         "Priya", "Sunita", "Kavita", "Meena", "Anjali", "Farah", "Lakshmi", "Pooja"]
LAST = ["Kumar", "Sharma", "Patil", "Reddy", "Nair", "Singh", "Khan", "Iyer", "Gupta", "Das", "Mehta", "Rao", "Joshi", "Pillai"]


def database_url() -> str:
    return os.getenv("DATABASE_URL", "").strip()


def is_postgres() -> bool:
    """PostgreSQL when DATABASE_URL is set, otherwise a local SQLite file for development."""
    return bool(database_url())


def db() -> sqlite3.Connection:
    global _conn
    with _lock:
        if _conn is None:
            os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
            _conn = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
            _conn.row_factory = sqlite3.Row
            _conn.execute("PRAGMA journal_mode=WAL")
            _conn.execute("PRAGMA synchronous=NORMAL")
            _conn.executescript(SCHEMA)
            cols = {r[1] for r in _conn.execute("PRAGMA table_info(orders)")}
            for c in ("access_key", "resume_hash"):
                if c not in cols:
                    _conn.execute(f"ALTER TABLE orders ADD COLUMN {c} TEXT")
        return _conn


def _pg_schema() -> str:
    # REAL is only 4 bytes in PostgreSQL, which would round timestamps to minutes
    s = SCHEMA.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY")
    return s.replace(" REAL", " DOUBLE PRECISION").replace(" BLOB", " BYTEA")


def pool():
    global _pool
    if _pool is None:
        with _lock:
            if _pool is None:
                from psycopg.rows import dict_row
                from psycopg_pool import ConnectionPool
                p = ConnectionPool(database_url(), min_size=1, max_size=int(os.getenv("DB_POOL_SIZE", "10")), open=True, timeout=30,
                                   check=ConnectionPool.check_connection,
                                   kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": None})
                try:
                    with p.connection() as c, c.transaction():
                        c.execute("SELECT pg_advisory_xact_lock(712026)")  # one instance creates the tables
                        c.execute(_pg_schema())
                except BaseException:
                    p.close()
                    raise
                _pool = p
    return _pool


def reset_connection():
    """Used by tests to point at a fresh database."""
    global _conn, _pool
    with _lock:
        if _conn is not None:
            _conn.close()
        if _pool is not None:
            _pool.close()
        _conn = _pool = None
        _partners.clear()
        _ready.clear()


@contextmanager
def session():
    """Runs a block of queries on one connection instead of borrowing one each time."""
    if not is_postgres() or getattr(_local, "conn", None) is not None:
        yield
        return
    with pool().connection() as c:
        _local.conn = c
        try:
            yield
        finally:
            _local.conn = None


@contextmanager
def tx():
    """Everything inside is saved together or not at all. A nested tx joins the outer one."""
    if getattr(_local, "in_tx", False):
        yield
        return
    with session():
        _local.in_tx, _local.after = True, []
        try:
            if is_postgres():
                with _local.conn.transaction():
                    yield
            else:
                with _lock:
                    c = db()
                    c.execute("BEGIN IMMEDIATE")
                    try:
                        yield
                    except BaseException:
                        c.execute("ROLLBACK")
                        raise
                    c.execute("COMMIT")
            after = _local.after
        finally:
            _local.in_tx, _local.after = False, []
    for args in after:
        _push(*args)


@functools.lru_cache(maxsize=512)
def _pg(sql: str) -> str:
    return sql.replace("%", "%%").replace("?", "%s")


@functools.lru_cache(maxsize=512)
def _lite(sql: str) -> str:
    # SQLite has one writer at a time, so row locks are neither needed nor understood
    return sql.replace(" FOR UPDATE SKIP LOCKED", "").replace(" FOR UPDATE", "")


def _args(args) -> tuple:
    return tuple(a.replace("\x00", "") if isinstance(a, str) else a for a in args)


def q(sql: str, args: tuple = ()) -> list[dict]:
    if is_postgres():
        with session():
            return _local.conn.execute(_pg(sql), _args(args)).fetchall()
    with _lock:
        return [dict(r) for r in db().execute(_lite(sql), args).fetchall()]


def one(sql: str, args: tuple = ()) -> dict | None:
    rows = q(sql, args)
    return rows[0] if rows else None


def x(sql: str, args: tuple = ()) -> int:
    """Runs a write and returns how many rows it touched."""
    if is_postgres():
        with session():
            return _local.conn.execute(_pg(sql), _args(args)).rowcount
    with _lock:
        return db().execute(_lite(sql), args).rowcount


def many(sql: str, rows: list[tuple]):
    with tx():
        if is_postgres():
            with _local.conn.cursor() as c:
                c.executemany(_pg(sql), [_args(r) for r in rows])
        else:
            db().executemany(sql, rows)


def json_number(col: str, key: str) -> str:
    """SQL for a number held inside a JSON text column."""
    return f"CAST(CAST({col} AS JSON)->>'{key}' AS DOUBLE PRECISION)" if is_postgres() else f"json_extract({col},'$.{key}')"


def dumps(v) -> str:
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def loads(s, default=None):
    if s in (None, ""):
        return default
    try:
        return json.loads(s)
    except Exception:
        return default


def log(kind: str, text: str, lead_id: str | None = None, order_id: str | None = None, actor: str = "system"):
    x("INSERT INTO events(ts, lead_id, order_id, kind, text, actor) VALUES (?,?,?,?,?,?)",
      (time.time(), lead_id, order_id, kind, text, actor))
    publish(kind, lead_id, order_id)


_seq = 0
_recent: "collections.deque[dict]" = collections.deque(maxlen=1000)
_cond = threading.Condition()


CHANNEL = "udyam_events"


def _push(kind: str, lead_id: str | None, order_id: str | None):
    global _seq
    with _cond:
        _seq += 1
        _recent.append({"seq": _seq, "kind": kind, "lead_id": lead_id, "order_id": order_id, "ts": time.time()})
        _cond.notify_all()


def publish(kind: str, lead_id: str | None = None, order_id: str | None = None):
    """Tells every open screen about a change, once it has really been saved."""
    if is_postgres():
        # PostgreSQL holds this back until commit, then delivers it to every instance and worker
        q("SELECT pg_notify(?, ?)", (CHANNEL, dumps([kind, lead_id, order_id])))
    elif getattr(_local, "in_tx", False):
        _local.after.append((kind, lead_id, order_id))
    else:
        _push(kind, lead_id, order_id)


def listen_forever():
    import psycopg
    while True:
        try:
            with psycopg.connect(database_url(), autocommit=True) as c:
                c.execute(f"LISTEN {CHANNEL}")
                for n in c.notifies():
                    _push(*json.loads(n.payload))
        except Exception as e:
            print("listener:", type(e).__name__)
            time.sleep(2)


def seq() -> int:
    return _seq


def changes_since(after: int) -> list[dict]:
    with _cond:
        return [e for e in _recent if e["seq"] > after]


def wait_for_change(after: int, timeout: float) -> int:
    with _cond:
        if _seq <= after:
            _cond.wait(timeout)
        return _seq


def _h(s: str) -> int:
    return int(hashlib.sha256(s.encode()).hexdigest(), 16)


CITY_ALIAS = {"bangalore": "Bengaluru", "bengaluru": "Bengaluru", "mysore": "Mysuru", "bombay": "Mumbai", "calcutta": "Kolkata",
              "madras": "Chennai", "poona": "Pune", "baroda": "Vadodara", "cochin": "Kochi", "vizag": "Visakhapatnam",
              "new delhi": "Delhi", "nasik": "Nashik", "gurgaon": "Gurugram"}
TEAM = {"Field engineer": 3, "Channel partner": 2}


def canon_city(city: str | None) -> str:
    c = " ".join((city or "").split()).strip(" .,")
    return CITY_ALIAS.get(c.lower(), c.title())


def _add_city(city: str):
    for kind, n in TEAM.items():
        for i in range(n):
            h = _h(f"{city}|{kind}|{i}")
            name = f"{FIRST[h % len(FIRST)]} {LAST[(h // 7) % len(LAST)]}"
            phone = "+91 9" + str(h % 10**9).zfill(9)
            pid = "PT-" + hashlib.sha1(f"{city}|{kind}|{i}".encode()).hexdigest()[:6].upper()
            x("INSERT INTO partners VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING", (pid, name, kind, city, phone))


def seed_partners(cities: list[str]):
    with tx():
        for city in sorted({canon_city(c) for c in cities if c}):
            have = one("SELECT COUNT(*) AS n FROM partners WHERE city=?", (city,))["n"]
            if have < sum(TEAM.values()):
                _add_city(city)


def partner_for(city: str | None, kind: str = "Field engineer") -> dict | None:
    city = canon_city(city)
    if not city:
        return None
    with tx():
        if not one("SELECT 1 AS n FROM partners WHERE city=? AND kind=?", (city, kind)):
            _add_city(city)
        col = "partner_id"
        return one(f"""SELECT p.*, (SELECT COUNT(*) FROM orders o WHERE o.{col}=p.partner_id AND o.status NOT IN ('live','cancelled'))
                         + (SELECT COUNT(*) FROM leads l WHERE l.{col}=p.partner_id AND l.status IN ('open','review')) AS load
                       FROM partners p WHERE p.city=? AND p.kind=? ORDER BY load, p.partner_id LIMIT 1""", (city, kind))


def fix_partner_cities():
    for r in q("""SELECT l.lead_id, l.city, p.city AS pc, p.kind FROM leads l JOIN partners p ON p.partner_id=l.partner_id
                  WHERE l.origin='live'"""):
        if canon_city(r["city"]) and canon_city(r["city"]) != r["pc"]:
            np = partner_for(r["city"], r["kind"])
            if np:
                x("UPDATE leads SET partner_id=? WHERE lead_id=?", (np["partner_id"], r["lead_id"]))
    for r in q("SELECT o.order_id, o.city, p.city AS pc FROM orders o JOIN partners p ON p.partner_id=o.partner_id"):
        if canon_city(r["city"]) and canon_city(r["city"]) != r["pc"]:
            np = partner_for(r["city"], "Field engineer")
            if np:
                x("UPDATE orders SET partner_id=? WHERE order_id=?", (np["partner_id"], r["order_id"]))


def partner(pid: str | None) -> dict | None:
    if not pid:
        return None
    if pid not in _partners:  # these rows never change
        r = one("SELECT * FROM partners WHERE partner_id=?", (pid,))
        if r is None:
            return None
        _partners[pid] = r
    return _partners[pid]


def ready() -> bool:
    return _ready.is_set()


def mark_ready():
    _ready.set()


def wait_ready(timeout: float = 60.0) -> bool:
    return _ready.wait(timeout)
