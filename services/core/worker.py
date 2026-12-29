"""Reads documents in a process of its own: python worker.py
Set KYC_WORKERS=0 on the API to leave all of the reading to processes like this one."""
import os, signal, sys, threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass
os.environ.setdefault("ID_VALIDATION_MODE", "mock")
os.environ.setdefault("AS_OF_DATE", "2026-07-15")

from udyam import jobs, store

if __name__ == "__main__":
    if not store.is_postgres():
        sys.exit("A separate worker needs PostgreSQL: set DATABASE_URL")
    store.pool()
    stop = threading.Event()
    for s in (signal.SIGINT, signal.SIGTERM):
        signal.signal(s, lambda *_: stop.set())
    threads = [threading.Thread(target=jobs.work, args=(stop,)) for _ in range(int(os.getenv("KYC_WORKERS") or 1))]
    for t in threads:
        t.start()
    print("worker ready", flush=True)
    while not stop.wait(0.5):
        pass
    for t in threads:
        t.join()  # finish the job in hand
