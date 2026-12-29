"""Measure the KYC pipeline on synthetic applicants.

    python -m evals.kyc.run --split dev  --n 150     # practice set, use while changing the reader
    python -m evals.kyc.run --split test --n 400     # final set, run once when the changes are done

Every applicant goes through kyc_service.verify_upload, the function real uploads use.
"""
from __future__ import annotations
import os
os.environ.setdefault("ID_VALIDATION_MODE", "mock")
os.environ.setdefault("AS_OF_DATE", "2026-07-15")
os.environ["KYC_VISION_FALLBACK"] = "0"

import argparse, hashlib, json, math, re, subprocess, sys, time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed

import cv2

from evals.kyc import generate
from udyam import data_loader, kyc_engine, kyc_extract as KX, kyc_service

SCORED = {
    "gst": ["gstin", "legal_name", "trade_name", "constitution", "address", "date_of_liability"],
    "udyam": ["udyam_number", "enterprise_name", "city", "state", "date_of_registration"],
    "sig": ["name", "business", "valid_till"],
    "bill": ["billed_to", "address", "bill_date"],
}
EXACT = {"gstin", "udyam_number", "date_of_liability", "date_of_registration", "valid_till", "bill_date"}


def same(field: str, got: str | None, want: str) -> bool:
    """Identifiers and dates must match exactly. Names and addresses may differ in case, spaces and punctuation only."""
    if field in EXACT:
        return (got or "") == want
    clean = lambda s: re.sub(r"[^a-z0-9]", "", (s or "").lower())
    return clean(got) == clean(want)


def rules_only(app: dict) -> str:
    """The verdict if every field had been read perfectly. Separates reading mistakes from gaps in the rules."""
    docs = {t: {"fields": f, "quality": 1000.0} for t, f in app["docs"].items()}
    a = kyc_service._assemble(docs, set())
    a["declared"], a["place"] = app["declared"], app["place"]
    g = a["gst"]
    return kyc_engine.assess(a, data_loader.registry(), data_loader.lead_for(g["gstin"], g["trade_name"], g["address"]))["verdict"]


def one(args) -> dict:
    cv2.setNumThreads(1)
    split, i, genuine, unreadable = args
    app = generate.applicant(split, i, genuine, unreadable)
    files = generate.files(app)
    seen, real = {}, KX.process_many

    def spy(*a, **k):
        out = real(*a, **k)
        if not seen:  # the service corrects this first reading in place, so it ends up holding the final values
            seen.update(out)
        return out
    KX.process_many = spy
    t0 = time.perf_counter()
    try:
        res = kyc_service.verify_upload(files, app["declared"], app["place"])
    finally:
        KX.process_many = real
    took = time.perf_counter() - t0
    fields = []
    for t, want in app["docs"].items():
        got = (seen["docs"].get(t) or {}).get("fields")
        blurred = t == "gst" and app["blurred_gst"]
        for f in SCORED[t]:
            fields.append({"doc": t, "field": f, "ok": bool(got) and same(f, got.get(f), want[f]), "read": bool(got), "blurred": blurred,
                           "got": (got or {}).get(f), "want": want[f]})
        if t == "gst":
            fields.append({"doc": t, "field": "gstin (before repair)", "ok": bool(got) and got.get("gstin_read") == want["gstin"],
                           "read": bool(got), "blurred": blurred, "got": (got or {}).get("gstin_read"), "want": want["gstin"]})
    return {"id": app["id"], "defect": app["defect"], "expected": app["expected"], "condition": app["condition"], "blurred": app["blurred_gst"],
            "verdict": res["verdict"] if res["status"] == "verdict" else "RETAKE", "rules_only": rules_only(app), "seconds": round(took, 2),
            "documents": len(app["docs"]), "codes": sorted({f["code"] for f in res.get("raw_findings", []) if f["severity"] != "INFO"}),
            "needs": [n["text"] for n in res.get("needs", [])], "fields": fields}


def wilson(k: int, n: int) -> tuple[float, float]:
    if not n:
        return 0.0, 1.0
    z, p = 1.96, k / n
    mid, half = p + z * z / (2 * n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return max(0.0, (mid - half) / (1 + z * z / n)), min(1.0, (mid + half) / (1 + z * z / n))


def rate(k: int, n: int) -> str:
    if not n:
        return "n/a"
    lo, hi = wilson(k, n)
    return f"{100 * k / n:.1f}% ({k}/{n}, 95% CI {100 * lo:.1f}-{100 * hi:.1f}%)"


def table(head: list[str], rows: list[list]) -> list[str]:
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)] + ["| " + " | ".join(map(str, r)) + " |" for r in rows] + [""]


def report(rows: list[dict], meta: dict) -> str:
    clear = [r for r in rows if not r["blurred"]]
    good, bad, dark = [r for r in clear if not r["defect"]], [r for r in clear if r["defect"]], [r for r in rows if r["blurred"]]
    fields = [dict(f, condition=r["condition"]) for r in clear for f in r["fields"]]
    main = [f for f in fields if "before repair" not in f["field"]]
    v = lambda rs, x: sum(r["verdict"] == x for r in rs)
    out = [f"# KYC accuracy: {meta['split']} set", "",
           f"{len(rows)} synthetic applicants, {sum(r['documents'] for r in rows)} documents. {meta['stamp']}", "",
           "Synthetic pages in the project's own specimen layouts. These numbers do not describe real government certificates.", "", "## Decisions", ""]
    out += table(["Measure", "Result"], [
        ["Defective applicants wrongly approved (false approval)", rate(v(bad, "PASS"), len(bad))],
        ["Genuine applicants wrongly rejected (false rejection)", rate(v(good, "REJECT"), len(good))],
        ["Genuine applicants approved automatically", rate(v(good, "PASS"), len(good))],
        ["Genuine applicants sent to a person", rate(v(good, "REVIEW"), len(good))],
        ["Genuine applicants asked to retake a photo", rate(v(good, "RETAKE"), len(good))],
        ["Deliberately unreadable GST photo, wrongly approved", rate(v(dark, "PASS"), len(dark))]])
    out += ["## Fields read correctly", ""]
    out += table(["Group", "Correct"], [["All fields", rate(sum(f["ok"] for f in main), len(main))]] +
                 [[c, rate(sum(f["ok"] for f in main if f["condition"] == c), sum(f["condition"] == c for f in main))] for c in generate.CONDITIONS])
    by = defaultdict(list)
    for f in fields:
        by[(f["doc"], f["field"])].append(f["ok"])
    out += table(["Document", "Field", "Correct"], [[d, f, rate(sum(x), len(x))] for (d, f), x in by.items()])
    out += ["## Genuine applicants by photo type", ""]
    out += table(["Photo", "Approved", "To a person", "Retake", "Rejected"],
                 [[c] + [v([r for r in good if r["condition"] == c], x) for x in ("PASS", "REVIEW", "RETAKE", "REJECT")] for c in generate.CONDITIONS])
    out += ["## Defects", "", "\"Rules alone\" is the verdict when every field is read perfectly.", ""]
    rows_d = []
    for d, exp in generate.DEFECTS.items():
        rs = [r for r in bad if r["defect"] == d]
        if rs:
            rows_d.append([d, exp, len(rs)] + [v(rs, x) for x in ("REJECT", "REVIEW", "RETAKE", "PASS")] + [sum(r["rules_only"] == "PASS" for r in rs)])
    out += table(["Defect", "Should be", "Cases", "Rejected", "To a person", "Retake", "Wrongly approved", "Approved by rules alone"], rows_d)
    return "\n".join(out)


def failures(rows: list[dict]) -> str:
    out = []
    for r in rows:
        wrong = [f for f in r["fields"] if not f["ok"] and not f["blurred"]]
        if (r["defect"] and r["verdict"] == "PASS") or (not r["defect"] and r["verdict"] != "PASS") or wrong:
            out.append(f"{r['id']} {r['condition']} {r['defect'] or 'genuine'}{' BLURRED' if r['blurred'] else ''}: {r['verdict']} (rules {r['rules_only']}) {r['codes'] or r['needs']}")
            out += [f"    {f['doc']}.{f['field']}: read {f['got']!r}, printed {f['want']!r}" for f in wrong[:8]]
    return "\n".join(out)


def fingerprint(settings: list) -> str:
    h = hashlib.sha256(json.dumps(settings).encode())
    for m in (generate, data_loader, kyc_engine, KX, kyc_service, sys.modules[one.__module__]):
        with open(m.__file__, "rb") as f:
            h.update(f.read())
    return h.hexdigest()[:16]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--split", choices=("dev", "test"), default="dev")
    p.add_argument("--n", type=int, default=150)
    p.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    p.add_argument("--genuine", type=float, default=0.5)
    p.add_argument("--unreadable", type=float, default=0.05)
    p.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "results"))
    a = p.parse_args()
    if not KX.available():
        sys.exit("Tesseract is not installed")
    os.environ.update(OCR_WORKERS="1", OMP_THREAD_LIMIT="1")
    t0 = time.time()
    os.makedirs(a.out, exist_ok=True)
    stem = os.path.join(a.out, a.split)
    partial = f"{stem}.partial.jsonl"
    # an interrupted run carries on where it stopped, unless the code or the settings have changed since
    key = fingerprint([a.genuine, a.unreadable])
    done = {}
    if os.path.exists(partial):
        with open(partial, encoding="utf-8") as f:
            saved = [json.loads(x) for x in f if x.endswith("\n")]
        done = {x["i"]: x["row"] for x in saved if x["key"] == key and x["i"] < a.n}
    with open(partial, "w", encoding="utf-8") as f, ProcessPoolExecutor(a.workers) as ex:
        for i, row in done.items():
            f.write(json.dumps({"key": key, "i": i, "row": row}) + "\n")
        jobs = {ex.submit(one, (a.split, i, a.genuine, a.unreadable)): i for i in range(a.n) if i not in done}
        for job in as_completed(jobs):
            done[jobs[job]] = job.result()
            f.write(json.dumps({"key": key, "i": jobs[job], "row": job.result()}) + "\n")
            f.flush()
            if len(done) % 20 == 0:
                print(f"{len(done)}/{a.n} after {time.time() - t0:.0f} s", file=sys.stderr, flush=True)
    rows = [done[i] for i in range(a.n)]
    ver = subprocess.run([KX._tess(), "--version"], capture_output=True, text=True).stdout.splitlines()[0]
    meta = {"split": a.split, "stamp": f"Read with {ver}."}
    text = report(rows, meta)
    for ext, body in ((".md", text), (".failures.txt", failures(rows)), (".json", json.dumps(rows))):
        with open(stem + ext, "w", encoding="utf-8", newline="\n") as f:
            f.write(body + "\n")
    os.remove(partial)
    print(text)
    print(f"finished in {time.time() - t0:.0f} s")


if __name__ == "__main__":
    main()
