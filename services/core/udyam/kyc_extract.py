from __future__ import annotations
import os, re, shutil, subprocess, tempfile, difflib
from concurrent.futures import ThreadPoolExecutor
from datetime import date

try:
    import cv2
    import numpy as np
    _CV2 = True
except Exception:
    _CV2 = False

from udyam.gstin_repair import repair as repair_gstin

BLUR_MIN = 100
NORMAL_WIDTH = 1240

FIELDS = {
    "gst": [("gstin", "gstin"), ("legal_name", "legal name"), ("trade_name", "trade name"), ("constitution", "constitution"),
            ("address", "address of principal"), ("date_of_liability", "date of liability"), ("type", "type of registration")],
    "udyam": [("udyam_number", "udyam reg number"), ("enterprise_name", "enterprise name"), ("major_activity", "major activity"),
              ("city", "city"), ("state", "state"), ("date_of_registration", "date of registration")],
    "bill": [("consumer_no", "consumer no"), ("billed_to", "billed to"), ("address", "supply address"), ("bill_date", "bill date"),
             ("units", "units consumed"), ("amount", "amount due inr")],
    "sig": [("name", "name"), ("designation", "designation"), ("business", "for business"), ("id_no", "id no"), ("valid_till", "valid till")],
}
WRAP = {"gst": {"address"}, "bill": {"address"}}
STRIP_FRAGMENTS = ("place of business",)
NOISE = re.compile(r"specimen|synthetic|valid document|hackathon|fictional|test data", re.I)
TITLES = {"gst": ("gst registration", "gst certificate", "goods and services tax"),
          "udyam": ("udyam registration", "udyam certificate", "msme"),
          "sig": ("signatory", "authorised signatory", "authorized signatory"),
          "bill": ("electricity bill", "utility bill", "water bill", "bill", "consumer no")}
DOC_SLOT = {"gst": "gst_certificate", "udyam": "udyam_certificate", "sig": "signatory_id", "bill": "address_proof"}
DOC_NAME = {"gst": "GST certificate", "udyam": "Udyam certificate", "sig": "signatory ID", "bill": "address proof"}
REQUIRED = ("gst", "sig", "bill")


def _tess() -> str | None:
    cmd = os.getenv("TESSERACT_CMD")
    if cmd and os.path.exists(cmd):
        return cmd
    found = shutil.which("tesseract")
    if found:
        return found
    for base in (os.getenv("ProgramFiles"), os.getenv("ProgramFiles(x86)"), os.getenv("LOCALAPPDATA")):
        if base:
            for sub in ("Tesseract-OCR", os.path.join("Programs", "Tesseract-OCR")):
                path = os.path.join(base, sub, "tesseract.exe")
                if os.path.exists(path):
                    return path
    return None


def available() -> bool:
    return bool(_CV2 and _tess())


def _decode(data: bytes):
    if not _CV2:
        return None
    if data[:4] == b"%PDF":
        try:
            import fitz
            doc = fitz.open(stream=data, filetype="pdf")
            pix = doc[0].get_pixmap(dpi=200)
            arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
            return cv2.cvtColor(arr, cv2.COLOR_RGB2BGR if pix.n == 3 else cv2.COLOR_RGBA2BGR)
        except Exception:
            return None
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    return img


def _crop_page(bgr):
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    _, mask = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((25, 25), np.uint8))
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        return bgr
    c = max(cnts, key=cv2.contourArea)
    area = cv2.contourArea(c) / (gray.shape[0] * gray.shape[1])
    if area < 0.15 or area > 0.98:
        return bgr
    hull = cv2.convexHull(c)
    quad = cv2.approxPolyDP(hull, 0.02 * cv2.arcLength(hull, True), True)
    x, y, w, h = cv2.boundingRect(c)
    if len(quad) == 4 and cv2.contourArea(quad) > 0.8 * cv2.contourArea(c) and cv2.contourArea(quad) < 0.97 * w * h:
        pts = quad.reshape(4, 2).astype(np.float32)
        sm, df = pts.sum(axis=1), np.diff(pts, axis=1).ravel()
        tl, br, tr, bl = pts[np.argmin(sm)], pts[np.argmax(sm)], pts[np.argmin(df)], pts[np.argmax(df)]
        w = int(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl)))
        h = int(max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr)))
        if w > 200 and h > 200:
            M = cv2.getPerspectiveTransform(np.float32([tl, tr, br, bl]), np.float32([[0, 0], [w, 0], [w, h], [0, h]]))
            return cv2.warpPerspective(bgr, M, (w, h), borderValue=(255, 255, 255))
    if area > 0.9:
        return bgr
    page = np.zeros_like(gray)
    cv2.drawContours(page, [hull], -1, 255, -1)
    out = bgr.copy()
    out[page == 0] = 255
    return out[y:y + h, x:x + w]


def _resize(bgr):
    h, w = bgr.shape[:2]
    if w == NORMAL_WIDTH:
        return bgr
    scale = NORMAL_WIDTH / w
    return cv2.resize(bgr, (NORMAL_WIDTH, int(h * scale)), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)


def quality(gray) -> float:
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def _clean(bgr, second: bool = False):
    """Even out the lighting, then keep each pixel's brightest channel: coloured stamps and watermarks fade, dark ink stays whole.

    second=True prepares the page differently, so that a second reading does not simply repeat the first one's mistakes.
    """
    h, w = bgr.shape[:2]
    small = cv2.resize(bgr, (max(1, w // 8), max(1, h // 8)), interpolation=cv2.INTER_AREA)
    paper = cv2.GaussianBlur(cv2.dilate(small, np.ones((5, 5), np.uint8)), (0, 0), 4)
    flat = cv2.divide(bgr, cv2.resize(paper, (w, h), interpolation=cv2.INTER_LINEAR), scale=255)
    low, high = (50, 225) if second else (50, 200)
    if second:
        flat = cv2.GaussianBlur(flat, (0, 0), 0.8)
    return np.clip((flat.max(axis=2).astype(np.float32) - low) * (255 / (high - low)), 0, 255).astype(np.uint8)


def _skew(gray) -> float:
    lines = cv2.HoughLinesP(cv2.Canny(gray, 50, 150), 1, np.pi / 720, 150, minLineLength=300, maxLineGap=10)
    angs = [np.degrees(np.arctan2(y2 - y1, x2 - x1)) for x1, y1, x2, y2 in (lines.reshape(-1, 4) if lines is not None else [])]
    near = [a for a in angs if abs(a) < 15]
    return float(np.median(near)) if near else 0.0


def _best_angle(gray) -> float:
    h, w = gray.shape
    scale = 600.0 / w
    small = cv2.resize(gray, (600, max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
    ink = (small < 170).astype(np.float32)
    if ink.sum() < 50:
        return 0.0

    def score(a):
        M = cv2.getRotationMatrix2D((ink.shape[1] / 2, ink.shape[0] / 2), a, 1.0)
        r = cv2.warpAffine(ink, M, (ink.shape[1], ink.shape[0]))
        prof = r.sum(axis=1)
        return float(((prof[1:] - prof[:-1]) ** 2).sum())

    coarse = max(np.arange(-15, 15.01, 1.0), key=score)
    fine = max(np.arange(coarse - 1, coarse + 1.01, 0.25), key=score)
    return float(fine)


def _rotate(gray, deg: float):
    if abs(deg) < 0.05:
        return gray
    if deg in (90, 180, 270):
        return np.ascontiguousarray(np.rot90(gray, k={90: 1, 180: 2, 270: 3}[int(deg)]))
    h, w = gray.shape
    M = cv2.getRotationMatrix2D((w / 2, h / 2), deg, 1.0)
    return cv2.warpAffine(gray, M, (w, h), borderValue=255)


def _tesseract(gray, psm: int = 6) -> str:
    return _tesseract_lines(gray, psm)[0]


def _tesseract_lines(gray, psm: int = 6) -> tuple[str, list[dict]]:
    fd, path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        cv2.imwrite(path, gray)
        out = subprocess.run([_tess() or "tesseract", path, "-", "-l", "eng", "--psm", str(psm), "tsv"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60).stdout
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    groups: dict[tuple, dict] = {}
    order: list[tuple] = []
    for row in out.splitlines()[1:]:
        c = row.split("\t")
        if len(c) < 12 or c[0] != "5":
            continue
        word = c[11].strip()
        if not word:
            continue
        key = (c[2], c[3], c[4])
        x, y, w, h = int(c[6]), int(c[7]), int(c[8]), int(c[9])
        g = groups.get(key)
        if g is None:
            g = groups[key] = {"words": [], "boxes": [], "conf": []}
            order.append(key)
        g["words"].append(word)
        g["conf"].append(float(c[10]))
        g["boxes"].append([x, y, w, h])
    lines = []
    for key in order:
        g = groups[key]
        xs = [b[0] for b in g["boxes"]]; ys = [b[1] for b in g["boxes"]]
        x2 = [b[0] + b[2] for b in g["boxes"]]; y2 = [b[1] + b[3] for b in g["boxes"]]
        lines.append({"text": " ".join(g["words"]), "box": [min(xs), min(ys), max(x2) - min(xs), max(y2) - min(ys)],
                      "words": list(zip(g["words"], g["boxes"])), "conf": min(g["conf"])})
    return "\n".join(l["text"] for l in lines), lines


AADHAAR = re.compile(r"(?<!\d)(\d{4})[\s-]?(\d{4})[\s-]?(\d{4})(?!\d)")
PAN = re.compile(r"\b([A-Z]{2})([A-Z]{3}\d{4})([A-Z])\b")


def mask_ids(text: str | None) -> str | None:
    if not text:
        return text
    text = AADHAAR.sub(lambda m: f"XXXX XXXX {m.group(3)}", text)
    return PAN.sub(lambda m: f"{m.group(1)}XXXXXXX{m.group(3)}", text)


def redact_image(gray, lines: list[dict]):
    out = gray.copy()
    hits = 0
    for ln in lines:
        words = ln.get("words", [])
        digits = [(i, w, b) for i, (w, b) in enumerate(words) if re.fullmatch(r"\d{4}|\d{8}|\d{12}", re.sub(r"\D", "", w) or "x")]
        joined = "".join(re.sub(r"\D", "", w) for _, w, _ in digits)
        if not AADHAAR.search(" ".join(w for _, w, _ in digits)) and len(joined) < 12:
            continue
        need = 8
        for _, w, (x, y, bw, bh) in digits:
            d = len(re.sub(r"\D", "", w))
            if need <= 0:
                break
            frac = min(1.0, need / max(d, 1))
            cv2.rectangle(out, (x - 2, y - 2), (x + int(bw * frac) + 2, y + bh + 2), 0, -1)
            need -= d
            hits += 1
    return out, hits


def _words(s: str) -> list[str]:
    return re.sub(r"[^a-z0-9 ]", " ", s.lower()).split()


def _label_hit(line: str, spec: list) -> tuple[str, str] | None:
    hit = _label_hit_once(line, spec)
    words = line.split()
    if hit is None and len(words) > 1 and len(words[0]) <= 2 and words[1][:1].isalpha():
        hit = _label_hit_once(" ".join(words[1:]), spec)
    return hit


def _label_hit_once(line: str, spec: list) -> tuple[str, str] | None:
    raw_words = line.split()
    best = None
    for field, label in spec:
        n = len(label.split())
        if len(raw_words) < n:
            continue
        head = " ".join(_words(" ".join(raw_words[:n])))
        r = difflib.SequenceMatcher(None, head, label).ratio()
        if r >= 0.82 and (best is None or r > best[0]):
            best = (r, field, " ".join(raw_words[n:]))
    return (best[1], best[2]) if best else None


_VOCAB: set | None = None


def _vocab() -> set:
    global _VOCAB
    if _VOCAB is None:
        words = set()
        try:
            from udyam import data_loader
            for r in data_loader.registry().gst.values():
                words.update(w.lower() for w in re.findall(r"[A-Za-z]+", r.get("principal_place_of_business", "")))
            words.update(w.lower() for c in data_loader.city_tiers() for w in c.split())
        except Exception:
            pass
        _VOCAB = words
    return _VOCAB


def _join(prev: str, nxt: str) -> str:
    if not prev:
        return nxt
    last = re.sub(r"[^A-Za-z0-9]", "", prev.split()[-1])
    first_tok = nxt.split()[0] if nxt.split() else ""
    first = re.match(r"[A-Za-z]+", first_tok)
    first = first.group(0) if first else ""
    glued = False
    if re.search(r"\d$", prev) and re.match(r"\d", nxt) and len(prev.split()[-1]) < 6:
        glued = True
    elif first and last.isalpha():
        joined = (last + first).lower()
        if joined in _vocab() and last.lower() not in _vocab():
            glued = True
        elif joined in _vocab() and first.lower() not in _vocab():
            glued = True
        elif nxt[:1].islower() and last.lower() not in _vocab() and len(prev) >= 40:
            glued = True
    out = prev + nxt if glued else prev + " " + nxt
    return re.sub(r"\s*-\s*(?=\d{6}\b)", " - ", out).strip()


def label_score(text: str) -> int:
    n = 0
    for spec in FIELDS.values():
        for line in text.splitlines():
            if _label_hit(line.strip(), spec):
                n += 1
    return n


def classify(text: str) -> str | None:
    head = " ".join(text.lower().split("\n")[:6])
    for t, keys in TITLES.items():
        if t == "bill":
            continue
        if any(k in head for k in keys):
            return t
    if any(k in head for k in TITLES["bill"]):
        return "bill"
    scores = {t: sum(1 for ln in text.splitlines() if _label_hit(ln.strip(), spec)) for t, spec in FIELDS.items()}
    best = max(scores, key=scores.get)
    return best if scores[best] >= 3 else None


def read_image(data: bytes, second: bool = False) -> dict:
    """OCR one upload."""
    bgr = _decode(data)
    if bgr is None:
        print("kyc upload: cannot decode file, first bytes", data[:12].hex(), "size", len(data))
        return {"ok": False, "reason": "unreadable_file"}
    cropped = _crop_page(bgr)
    best = _read(_resize(cropped), second)
    if best["label_score"] < 3 and cropped.shape != bgr.shape:
        whole = _read(_resize(bgr), second)
        if whole["label_score"] > best["label_score"]:
            best = whole
            cropped = bgr
    if best["angle"] in (90, 180, 270):
        upright = _read(_resize(np.ascontiguousarray(np.rot90(cropped, k={90: 1, 180: 2, 270: 3}[int(best["angle"])]))), second)
        if upright["label_score"] >= best["label_score"]:
            best = upright
    return best


def _read(bgr, second: bool = False) -> dict:
    q = quality(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY))
    clean = _clean(bgr, second)
    est = _best_angle(clean)
    angles = [0.0] if abs(est) < 0.3 else [est, 0.0]
    angles += [a for a in (90, 270, 180) if a not in angles]
    best = {"text": "", "score": -1, "angle": 0.0, "lines": [], "img": clean}
    for ang in angles:
        img = _rotate(clean, ang)
        txt, lines = _tesseract_lines(img)
        sc = label_score(txt)
        if sc > best["score"]:
            best = {"text": txt, "score": sc, "angle": ang, "lines": lines, "img": img}
        if sc >= 3:
            break
    if best["score"] < 4:
        big = cv2.resize(_rotate(clean, best["angle"]), None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        txt, lines = _tesseract_lines(big)
        sc = label_score(txt)
        if sc > best["score"]:
            best = {"text": txt, "score": sc, "angle": best["angle"], "lines": lines, "img": big}
    return {"ok": True, "text": best["text"], "angle": best["angle"], "quality": q, "label_score": best["score"],
            "lines": best["lines"], "image": best["img"]}


def _date(s: str | None) -> str | None:
    if not s:
        return None
    t = s.upper().replace("O", "0").replace("I", "1").replace("L", "1")
    m = re.search(r"(\d{4})\D?(\d{2})\D?(\d{2})", t)
    if not m:
        m2 = re.search(r"(\d{2})[/.-](\d{2})[/.-](\d{4})", t)
        if m2:
            y, mo, d = m2.group(3), m2.group(2), m2.group(1)
        else:
            return None
    else:
        y, mo, d = m.groups()
    if not 2000 <= int(y) <= 2099:
        return None
    try:
        return date(int(y), int(mo), int(d)).isoformat()
    except ValueError:
        return None


# printers slash or dot the zero, which OCR often reports as one of these
AS_DIGIT = str.maketrans("OQD@IL", "000011")


def _udyam_no(s: str | None) -> str:
    if not s:
        return ""
    m = re.search(r"UDYAM[\s-]*([A-Z]{2})[\s-]*([0-9OQDIL@]{2})[\s-]*([0-9OQDIL@]{7})(?![0-9A-Z])", s.upper())
    return f"UDYAM-{m.group(1)}-{m.group(2).translate(AS_DIGIT)}-{m.group(3).translate(AS_DIGIT)}" if m else ""


def _repair_gstin_any(cand: str, registry_keys):
    from udyam.kyc_rules import validate_gstin
    raw = re.sub(r"[^0-9A-Z]", "", cand.upper().replace("@", "0"))
    fixed, edits = repair_gstin(raw, registry_keys)
    if edits is not None:
        return fixed, edits
    tries = []
    if len(raw) == 16:
        tries = [raw[:i] + raw[i + 1:] for i in range(16)]
    elif len(raw) == 14:
        tries = [raw[:i] + c + raw[i:] for i in range(15) for c in "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"]
    hits = {t for t in tries if validate_gstin(t)["checksum_ok"] and (registry_keys is None or t in registry_keys)}
    if not hits and len(raw) == 16 and registry_keys is not None:
        for t in tries:
            f2, e2 = repair_gstin(t, registry_keys)
            if e2 is not None and f2 in registry_keys:
                hits.add(f2)
    if len(hits) == 1:
        return hits.pop(), 2
    return fixed, None


def parse(doctype: str, text: str, registry_keys=None, lines: list[dict] | None = None) -> dict:
    spec = FIELDS[doctype]
    values: dict[str, str] = {}
    where: dict[str, list[int]] = {}
    current = None
    extra = 0
    for idx, line in enumerate(ln.strip() for ln in text.splitlines()):
        if not line:
            continue
        hit = _label_hit(line, spec)
        if hit:
            current, rest = hit
            for frag in STRIP_FRAGMENTS:
                rest = re.sub(frag, "", rest, flags=re.I).strip() if doctype in WRAP and current in WRAP[doctype] else rest
            values[current] = rest.strip()
            where[current] = [idx]
            extra = 0
            continue
        if current is None or NOISE.search(line):
            continue
        for frag in STRIP_FRAGMENTS:
            line = re.sub(r"^\W*" + frag, "", line, flags=re.I).strip()
        wrap = doctype in WRAP and current in WRAP[doctype]
        if (wrap and extra < 2) or not values.get(current):
            values[current] = _join(values.get(current, ""), line)
            where.setdefault(current, []).append(idx)
            extra += 1
    out = {k: re.sub(r"(?<=[A-Za-z])[!|}](?=[A-Za-z]|\W|$)", "l", v.strip(" |_")) for k, v in values.items()}
    if lines:
        boxes = {}
        for k, idxs in where.items():
            bs = [lines[i]["box"] for i in idxs if i < len(lines)]
            if bs:
                x1 = min(b[0] for b in bs); y1 = min(b[1] for b in bs)
                boxes[k] = [x1, y1, max(b[0] + b[2] for b in bs) - x1, max(b[1] + b[3] for b in bs) - y1]
        out["_boxes"] = boxes
        out["_conf"] = {k: min(lines[i]["conf"] for i in idxs if i < len(lines)) for k, idxs in where.items() if any(i < len(lines) for i in idxs)}
    if doctype == "gst":
        raw = (out.get("gstin", "") or "").replace("@", "0")
        m = re.search(r"[0-9A-Z]{2}[0-9A-Z ]{12,16}", raw.upper())
        cand = m.group(0) if m else raw
        if not re.fullmatch(r"[0-9A-Z]{15}", re.sub(r"\s", "", cand.upper())):
            m = re.search(r"\b\d{2}[A-Z0-9]{13}\b", text.upper().replace("@", "0"))
            cand = m.group(0) if m else cand
        fixed, edits = _repair_gstin_any(cand, registry_keys) if cand else ("", None)
        out["gstin_read"] = re.sub(r"\s", "", cand.upper()) if cand else ""
        out["gstin"] = fixed
        out["gstin_repaired"] = bool(edits)
        out["date_of_liability"] = _date(out.get("date_of_liability")) or ""
    elif doctype == "udyam":
        out["udyam_number"] = _udyam_no(out.get("udyam_number") or "") or _udyam_no(text)
        out["date_of_registration"] = _date(out.get("date_of_registration")) or ""
    elif doctype == "bill":
        out["bill_date"] = _date(out.get("bill_date")) or ""
        out["consumer_no"] = re.sub(r"\D", "", out.get("consumer_no", ""))
    elif doctype == "sig":
        _sig_by_position(out, text)
        out["valid_till"] = _date(out.get("valid_till")) or ""
    return out


def _sig_by_position(out: dict, text: str) -> None:
    # labels can be too faint on phone photos, fall back to the card's fixed field order
    labels = {w for _, l in FIELDS["sig"] for w in [l]}
    vals = []
    for ln in (x.strip() for x in text.splitlines()):
        low = " ".join(_words(ln))
        if len(low.split()) > 1 and len(low.split()[0]) <= 2 and " ".join(low.split()[1:]) in labels | {"id no", "valid till"}:
            continue
        if not ln or NOISE.search(ln) or any(k in low for k in TITLES["sig"]) or low in labels or low in ("id no", "valid till"):
            continue
        vals.append(ln)
    id_i = next((i for i, v in enumerate(vals) if re.search(r"[A-Z]{2,}-?ID-?\d+|\d{6,}", v)), None)
    date_i = next((i for i, v in enumerate(vals) if _date(v)), None)
    if not out.get("id_no") and id_i is not None:
        out["id_no"] = vals[id_i]
    if not _date(out.get("valid_till")) and date_i is not None:
        out["valid_till"] = vals[date_i]
    before = vals[:id_i] if id_i is not None else vals[:date_i] if date_i is not None else vals
    if not out.get("name") and before:
        out["name"] = before[0]
    if not out.get("business") and len(before) >= 2:
        out["business"] = before[-1]
    if not out.get("designation") and len(before) >= 3:
        out["designation"] = before[1]


def required_fields(doctype: str) -> list[str]:
    return {"gst": ["gstin", "legal_name", "trade_name", "address"], "udyam": ["enterprise_name"],
            "sig": ["name", "business", "valid_till"], "bill": ["billed_to", "address", "bill_date"]}[doctype]


def _tess_plain(gray, psm: int, whitelist: str) -> str:
    fd, path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        cv2.imwrite(path, gray)
        return subprocess.run([_tess() or "tesseract", path, "-", "-l", "eng", "--psm", str(psm),
                               "-c", f"tessedit_char_whitelist={whitelist}"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30).stdout
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def _reread_gstin(img, box, registry_keys, current: str) -> str | None:
    from udyam.kyc_rules import validate_gstin
    if validate_gstin(current or "")["checksum_ok"]:
        return None
    x, y, w, h = box
    H, W = img.shape[:2]
    crop = img[max(0, y - 12): min(H, y + h + 12), max(0, x - 12): min(W, x + w + 12)]
    if crop.size == 0:
        return None
    big = cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    _, bw = cv2.threshold(big, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    for im in (big, bw):
        for psm in (7, 6):
            txt = _tess_plain(im, psm, "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ").upper()
            for cand in re.findall(r"[0-9A-Z]{13,17}", txt.replace(" ", "")):
                fixed, edits = _repair_gstin_any(cand, registry_keys)
                if edits is not None and validate_gstin(fixed)["checksum_ok"] and (registry_keys is None or fixed in registry_keys):
                    return fixed
    return None


def process_one(data: bytes, registry_keys=None, second: bool = False) -> dict:
    """OCR plus parsing for a single upload."""
    r = read_image(data, second)
    if not r.get("ok"):
        return {"ok": False, "reason": r.get("reason", "unreadable_file")}
    doctype = classify(r["text"])
    if not doctype:
        return {"ok": False, "reason": "unrecognised", "quality": r["quality"]}
    fields = parse(doctype, r["text"], registry_keys, r["lines"])
    boxes, conf = fields.pop("_boxes", {}), fields.pop("_conf", {})
    if doctype == "gst" and boxes.get("gstin"):
        better = _reread_gstin(r["image"], boxes["gstin"], registry_keys, fields.get("gstin", ""))
        if better:
            fields["gstin"], fields["gstin_repaired"] = better, True
    masked = 0
    for k in list(fields):
        if k in ("gstin", "gstin_read", "udyam_number") or not isinstance(fields[k], str):
            continue
        m = mask_ids(fields[k])
        if m != fields[k]:
            fields[k] = m
            masked += 1
    img, hits = redact_image(r["image"], r["lines"])
    ok, png = cv2.imencode(".png", img)
    return {"ok": True, "doctype": doctype, "fields": fields, "quality": r["quality"], "boxes": boxes, "conf": conf,
            "page": png.tobytes() if ok else None, "page_size": [int(img.shape[1]), int(img.shape[0])],
            "masked": {"fields": masked, "image_regions": hits}}


def process_many(files: dict[str, bytes], registry_keys=None, second: bool = False) -> dict:
    """files: slot name -> bytes."""
    docs, problems = {}, []
    with ThreadPoolExecutor(max_workers=max(1, int(os.getenv("OCR_WORKERS", "4")))) as ex:
        futs = {slot: ex.submit(process_one, data, registry_keys, second) for slot, data in files.items() if data}
        results = {slot: f.result() for slot, f in futs.items()}
    for slot, res in results.items():
        if not res.get("ok"):
            problems.append({"slot": slot, "reason": res.get("reason"), "quality": res.get("quality")})
            continue
        dt = res["doctype"]
        if dt in docs and docs[dt]["quality"] >= res["quality"]:
            continue
        docs[dt] = {**res, "slot": slot}
    return {"docs": docs, "problems": problems}
