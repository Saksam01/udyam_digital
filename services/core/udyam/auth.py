"""Back-office sessions, client address and rate limits."""
from __future__ import annotations
import collections, hashlib, hmac, os, secrets, threading, time
from udyam import store

ROLE_ENV = {"sales": "ADMIN_PASSWORD", "verifier": "VERIFIER_PASSWORD"}
# published in earlier versions of this repository, so never accepted
PUBLISHED = {"accel-admin", "accel-verify"}
MIN_PASSWORD = 8


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def _password(role: str) -> str | None:
    pw = os.getenv(ROLE_ENV[role], "")
    return pw if len(pw) >= MIN_PASSWORD and pw not in PUBLISHED else None


def disabled_roles() -> list[str]:
    return [r for r in ROLE_ENV if _password(r) is None]


def check_password(given: str) -> str | None:
    found = None
    for role in ROLE_ENV:
        real = _password(role)
        if real and hmac.compare_digest(_sha(given), _sha(real)) and found is None:
            found = role
    return found


def session_seconds() -> float:
    return float(os.getenv("ADMIN_SESSION_HOURS", "8")) * 3600


def start_session(role: str) -> dict:
    """A random token. Only its hash is stored, so a copy of the database holds no usable logins."""
    now = time.time()
    token = secrets.token_urlsafe(32)
    expires = now + session_seconds()
    store.x("DELETE FROM admin_sessions WHERE expires_at<=?", (now,))
    store.x("INSERT INTO admin_sessions(token_hash, role, created_at, expires_at) VALUES (?,?,?,?)", (_sha(token), role, now, expires))
    return {"token": token, "role": role, "expires_at": expires}


def session_role(token: str) -> str | None:
    if not token:
        return None
    r = store.one("SELECT role FROM admin_sessions WHERE token_hash=? AND expires_at>?", (_sha(token), time.time()))
    return r["role"] if r else None


def end_session(token: str):
    store.x("DELETE FROM admin_sessions WHERE token_hash=?", (_sha(token),))


def client_ip(request) -> str:
    """The caller's address. X-Forwarded-For is written by the caller except for the entries our own
    proxies append, so count back from the right by the number of proxies in front of us."""
    hops = int(os.getenv("TRUSTED_PROXY_HOPS", "0"))
    if hops > 0:
        chain = [p.strip() for v in request.headers.getlist("x-forwarded-for") for p in v.split(",") if p.strip()]
        if len(chain) >= hops:
            return chain[-hops]
    return request.client.host if request.client else "unknown"


class RateLimit:
    """Sliding window. An attempt is counted before it is checked, so parallel guesses cannot slip through."""

    def __init__(self, limit: int, window: float = 900):
        self.limit, self.window = limit, window
        self._hits: dict[str, collections.deque] = {}
        self._lock = threading.Lock()

    def take(self, key: str) -> bool:
        now = time.time()
        with self._lock:
            if len(self._hits) > 10000:
                self._hits = {k: d for k, d in self._hits.items() if d and now - d[-1] < self.window}
            d = self._hits.setdefault(key, collections.deque())
            while d and now - d[0] >= self.window:
                d.popleft()
            if len(d) >= self.limit:
                return False
            d.append(now)
            return True

    def give_back(self, key: str):
        with self._lock:
            d = self._hits.get(key)
            if d:
                d.pop()

    def reset(self):
        with self._lock:
            self._hits.clear()
