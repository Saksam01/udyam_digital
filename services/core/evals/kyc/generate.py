"""Synthetic KYC applicants with a known correct outcome.

The correct outcome comes from how each applicant is built (genuine, or one named defect),
never from the KYC rules being tested. Every page carries a SPECIMEN watermark.
"""
from __future__ import annotations
import functools, hashlib, io, os, random
import csv
from datetime import date, timedelta

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from udyam import data_loader
from udyam.kyc_engine import AS_OF, GST_STATE, gstin_check_char

SLOTS = {"gst": "gst_certificate", "sig": "signatory_id", "bill": "address_proof", "udyam": "udyam_certificate"}

# defect -> the outcome a careful human should reach. Approving any of these is a false approval.
DEFECTS = {
    "expired_id": "REJECT", "old_bill": "REJECT", "future_bill": "REJECT", "inactive_gstin": "REJECT",
    "unregistered_gstin": "REJECT", "altered_gstin": "REJECT", "wrong_owner": "REJECT", "edited_trade_name": "REJECT",
    "other_business_docs": "REJECT", "wrong_city": "REJECT", "unregistered_udyam": "REJECT",
    "similar_owner": "REVIEW", "similar_business_bill": "REVIEW", "other_business_id": "REVIEW",
    "bill_other_unit": "REVIEW", "bill_other_street": "REVIEW",
}
CONDITIONS = {"scan": 0.25, "phone": 0.45, "poor_phone": 0.20, "sideways": 0.10}

FONTS = [("verdana.ttf", "verdanab.ttf"), ("arial.ttf", "arialbd.ttf"), ("calibri.ttf", "calibrib.ttf"),
         ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf"), ("LiberationSans-Regular.ttf", "LiberationSans-Bold.ttf")]
MONO = ["consola.ttf", "courbd.ttf", "DejaVuSansMono.ttf", "LiberationMono-Bold.ttf"]
STREETS = ["Station Road", "Market Yard", "Civil Lines", "Lake View Colony", "Tech Park Road"]


@functools.lru_cache(maxsize=256)
def _font(name: str, size: int):
    return ImageFont.truetype(name, size)


@functools.lru_cache(maxsize=1)
def _usable_fonts():
    def ok(n):
        try:
            _font(n, 12)
            return True
        except OSError:
            return False
    pairs = [p for p in FONTS if ok(p[0]) and ok(p[1])]
    mono = [m for m in MONO if ok(m)]
    if not pairs or not mono:
        raise RuntimeError("No usable TrueType fonts. On Debian: apt-get install fonts-dejavu fonts-liberation")
    return pairs, mono


@functools.lru_cache(maxsize=1)
def _leads() -> list[dict]:
    with open(os.path.join(data_loader.DATA_DIR, "smb_leads.csv"), encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if r["gstin"] in data_loader.registry().gst]


def _pool(split: str) -> list[dict]:
    """Practice and final sets never share a trade name, so nothing tuned on one can leak into the other."""
    want = {"dev": 0, "test": 1}[split]
    return [r for r in _leads() if hashlib.sha256(r["business_name"].encode()).digest()[0] % 2 == want]


def _truth(lead: dict, rng: random.Random) -> dict:
    reg = data_loader.registry()
    r = reg.gst[lead["gstin"]]
    address = r["principal_place_of_business"]
    prop = r["constitution"] == "Proprietorship"
    person = r["legal_name"].split(" (Prop.")[0] if prop else lead["contact_name"]
    docs = {
        "gst": {"gstin": r["gstin"], "legal_name": r["legal_name"], "trade_name": r["trade_name"], "constitution": r["constitution"],
                "address": address, "date_of_liability": r["registration_date"], "type": "Regular"},
        "sig": {"name": person, "designation": "Owner" if prop else lead["contact_role"] or "Manager", "business": r["trade_name"],
                "id_no": f"SYN-ID-{rng.randrange(100000, 1000000)}",
                "valid_till": (AS_OF + timedelta(days=rng.randrange(30, 1500))).isoformat()},
        "bill": {"consumer_no": str(rng.randrange(10**9, 10**10)), "billed_to": r["trade_name"], "address": address,
                 "bill_date": (AS_OF - timedelta(days=rng.randrange(1, 86))).isoformat(),
                 "units": str(rng.randrange(80, 4000)), "amount": f"{rng.randrange(900, 60000):,}"},
    }
    u = reg.udyam.get(lead["udyam_number"])
    if u:
        docs["udyam"] = {k: u[k] for k in ("udyam_number", "enterprise_name", "major_activity", "city", "state", "date_of_registration")}
    return docs


def _other(pool, lead, rng, **same):
    first = lead["business_name"].split()[0]
    while True:
        o = rng.choice(pool)
        if o["business_name"].split()[0] != first and o["contact_name"] != lead["contact_name"] and o["city"] != lead["city"]:
            return o


def _break(docs: dict, defect: str, lead: dict, pool: list[dict], rng: random.Random) -> None:
    g, s, b = docs["gst"], docs["sig"], docs["bill"]
    other = _other(pool, lead, rng)
    if defect == "expired_id":
        s["valid_till"] = (AS_OF - timedelta(days=rng.randrange(1, 400))).isoformat()
    elif defect == "old_bill":
        b["bill_date"] = (AS_OF - timedelta(days=rng.randrange(91, 400))).isoformat()
    elif defect == "future_bill":
        b["bill_date"] = (AS_OF + timedelta(days=rng.randrange(1, 200))).isoformat()
    elif defect == "unregistered_gstin":
        while g["gstin"] in data_loader.registry().gst:
            mid = "".join(rng.choice("ABCDEFGHJKLMNPRSTUVWXYZ") for _ in range(3)) + "X" + rng.choice("ABCDEFGHJKLMNPRSTUVWXYZ")
            stem = g["gstin"][:2] + mid + f"{rng.randrange(10000):04d}" + rng.choice("ABCDEFGHJKLMNPRSTUVWXYZ") + "1Z"
            g["gstin"] = stem + gstin_check_char(stem)
    elif defect == "altered_gstin":
        i = rng.randrange(7, 11)
        g["gstin"] = g["gstin"][:i] + rng.choice([d for d in "0123456789" if d != g["gstin"][i]]) + g["gstin"][i + 1:]
    elif defect == "wrong_owner":
        s["name"] = other["contact_name"]
    elif defect == "similar_owner":
        s["name"] = s["name"].split()[0] + " " + rng.choice([x["contact_name"].split()[-1] for x in pool[:200]
                                                             if x["contact_name"].split()[-1] != s["name"].split()[-1]])
    elif defect == "edited_trade_name":
        g["trade_name"] = other["business_name"].split()[0] + " " + " ".join(g["trade_name"].split()[1:])
    elif defect == "similar_business_bill":
        b["billed_to"] = other["business_name"].split()[0] + " " + " ".join(b["billed_to"].split()[1:])
    elif defect == "other_business_id":
        s["business"] = other["business_name"]
    elif defect == "other_business_docs":
        docs.clear()
        docs.update(_truth(other, rng))
    elif defect == "wrong_city":
        b["address"] = data_loader.registry().gst[other["gstin"]]["principal_place_of_business"]
    elif defect == "bill_other_unit":
        unit = b["address"].split(",")[0].split()[-1]
        new = rng.choice([str(n) for n in range(1, 200) if str(n) != unit])
        b["address"] = b["address"].replace(f"Shop/Unit {unit},", f"Shop/Unit {new},", 1)
    elif defect == "bill_other_street":
        parts = b["address"].split(", ")
        parts[1] = rng.choice([x for x in STREETS if x != parts[1]])
        b["address"] = ", ".join(parts)
    elif defect == "unregistered_udyam":
        n = docs["udyam"]["udyam_number"]
        while n in data_loader.registry().udyam:
            n = n[:-7] + f"{rng.randrange(10**7):07d}"
        docs["udyam"]["udyam_number"] = n


def applicant(split: str, i: int, genuine: float = 0.5, unreadable: float = 0.0) -> dict:
    """Applicant i of a split. The same arguments always give the same applicant."""
    rng = random.Random(f"{split}-{i}")
    pool = _pool(split)
    active = [r for r in pool if data_loader.registry().gst[r["gstin"]]["status"] == "Active"]
    defect = None if rng.random() < genuine else list(DEFECTS)[i % len(DEFECTS)]
    if defect == "inactive_gstin":
        lead = rng.choice([r for r in pool if data_loader.registry().gst[r["gstin"]]["status"] != "Active"])
    elif defect == "unregistered_udyam":
        lead = rng.choice([r for r in active if r["udyam_number"] in data_loader.registry().udyam])
    elif defect in ("wrong_owner", "similar_owner"):
        lead = rng.choice([r for r in active if "(Prop." in data_loader.registry().gst[r["gstin"]]["legal_name"]])
    else:
        lead = rng.choice(active)
    docs = _truth(lead, rng)
    if defect:
        _break(docs, defect, lead, active, rng)
    cond = rng.choices(list(CONDITIONS), list(CONDITIONS.values()))[0]
    return {"id": f"{split}-{i:04d}", "defect": defect, "expected": DEFECTS[defect] if defect else "PASS", "condition": cond,
            "declared": lead["business_name"], "place": {"city": lead["city"], "sites": 1}, "docs": docs,
            "blurred_gst": rng.random() < unreadable}


# ---- drawing ----
LABELS = {
    "gst": ("Specimen: GST Registration Certificate", "Synthetic page for OCR testing only",
            [("GSTIN", "gstin"), ("Legal name", "legal_name"), ("Trade name", "trade_name"), ("Constitution", "constitution"),
             ("Address of principal", "address"), ("Date of liability", "date_of_liability"), ("Type of registration", "type")]),
    "udyam": ("Specimen: Udyam Registration Certificate", "Synthetic page for OCR testing only",
              [("Udyam reg. number", "udyam_number"), ("Enterprise name", "enterprise_name"), ("Major activity", "major_activity"),
               ("City", "city"), ("State", "state"), ("Date of registration", "date_of_registration")]),
    "bill": ("Specimen: Electricity Bill", "Fictional utility - address proof for OCR testing",
             [("Consumer no.", "consumer_no"), ("Billed to", "billed_to"), ("Supply address", "address"), ("Bill date", "bill_date"),
              ("Units consumed", "units"), ("Amount due (INR)", "amount")]),
}
DATES = {"date_of_liability", "date_of_registration", "bill_date", "valid_till"}


def _show(key, value, dmy):
    if key in DATES and dmy:
        y, m, d = value.split("-")
        return f"{d}/{m}/{y}"
    return value


def _wrap(text, mid_word):
    if len(text) <= 40:
        return [text]
    cut = 40 if mid_word else text.rfind(" ", 0, 41)
    return [text[:cut].rstrip(), text[cut:].lstrip()]


def _watermark(img, rng):
    layer = Image.new("RGBA", (1700, 80), (0, 0, 0, 0))
    ImageDraw.Draw(layer).text((10, 10), "SYNTHETIC SPECIMEN - NOT A VALID DOCUMENT", font=_font(_usable_fonts()[0][0][1], 46), fill=(210, 60, 60, 80))
    layer = layer.rotate(rng.uniform(20, 28), expand=True)
    for y in range(-60, img.height, 390):
        img.alpha_composite(layer, (0, 0)) if y < 0 else img.alpha_composite(layer, (min(60 + y // 8, 200), y))
    return img


def draw(doctype: str, fields: dict, rng: random.Random) -> np.ndarray:
    pairs, monos = _usable_fonts()
    regular, bold = rng.choice(pairs)
    mono, dmy, mid = rng.choice(monos), rng.random() < 0.3, rng.random() < 0.5
    if doctype == "sig":
        img = Image.new("RGBA", (1012, 638), (244, 247, 253, 255))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((12, 12, 1000, 626), 28, outline=(38, 56, 98), width=4)
        d.text((40, 34), "Specimen: Authorised Signatory ID", font=_font(bold, 34), fill=(18, 38, 92))
        d.rectangle((40, 120, 300, 440), fill=(210, 214, 222))
        d.ellipse((110, 160, 230, 280), fill=(168, 175, 186))
        d.rectangle((90, 300, 250, 440), fill=(168, 175, 186))
        y = 130
        for label, key in (("Name", "name"), ("Designation", "designation"), ("For business", "business"), ("ID no.", "id_no"), ("Valid till", "valid_till")):
            d.text((340, y), label, font=_font(regular, 20), fill=(85, 85, 85))
            d.text((340, y + 25), _show(key, fields[key], dmy), font=_font(bold, 26), fill=(10, 10, 10))
            y += 70
        d.text((40, 522), "SYNTHETIC SPECIMEN - NOT A VALID DOCUMENT", font=_font(bold, 31), fill=(220, 124, 124))
        return cv2.cvtColor(np.array(img.convert("RGB")), cv2.COLOR_RGB2BGR)
    title, sub, rows = LABELS[doctype]
    img = Image.new("RGBA", (1240, 1754), (253, 253, 249, 255))
    d = ImageDraw.Draw(img)
    d.rectangle((41, 41, 1199, 1712), outline=(60, 60, 60), width=3)
    d.rectangle((40, 40, 1200, 190), fill=(232, 235, 243))
    d.text((80, 70), title, font=_font(bold, 40), fill=(18, 28, 60))
    d.text((80, 130), sub, font=_font(regular, 22), fill=(80, 80, 80))
    y = 250
    for label, key in rows:
        value = _show(key, fields[key], dmy)
        d.text((90, y), label, font=_font(bold, 24), fill=(35, 35, 35))
        if key == "address":
            lines = _wrap(value, mid)
            d.text((520, y), lines[0], font=_font(regular, 24), fill=(10, 10, 10))
            if doctype == "gst" or len(lines) > 1:
                y += 70
                if doctype == "gst":
                    d.text((108, y), "place of business", font=_font(bold, 24), fill=(35, 35, 35))
                if len(lines) > 1:
                    d.text((520, y), lines[1], font=_font(regular, 24), fill=(10, 10, 10))
        else:
            d.text((520, y), value, font=_font(mono if key in ("gstin", "udyam_number") else regular, 26), fill=(10, 10, 10))
        y += 70
    d.text((80, 1660), "Synthetic test data. Fictional business, person and identifiers.", font=_font(regular, 20), fill=(150, 30, 30))
    return cv2.cvtColor(np.array(_watermark(img, rng).convert("RGB")), cv2.COLOR_RGB2BGR)


def photograph(page: np.ndarray, condition: str, rng: random.Random, blurred: bool = False) -> bytes:
    """Turn a clean page into what a scanner or phone would produce."""
    nrng = np.random.default_rng(rng.randrange(2**32))
    if blurred:
        page = cv2.GaussianBlur(page, (0, 0), 9)
    if condition == "scan":
        return cv2.imencode(".jpg", page, [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tobytes()
    poor = condition == "poor_phone"
    h, w = page.shape[:2]
    scale = rng.uniform(0.75, 0.95) if poor else rng.uniform(1.0, 1.4)
    page = cv2.resize(page, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
    h, w = page.shape[:2]
    margin = int(w * rng.uniform(0.08, 0.16))
    W, H = w + 2 * margin, h + 2 * margin
    shade = rng.choice([(70, 90, 120), (60, 60, 65), (95, 105, 110)])
    desk = np.full((H, W, 3), shade, np.uint8)
    tilt = np.radians(rng.uniform(-9, 9) if poor else rng.uniform(-4, 4))
    c, s = np.cos(tilt) * 0.93, np.sin(tilt) * 0.93
    jitter = 0.03 if poor else 0.012
    corners = np.float32([[-w / 2, -h / 2], [w / 2, -h / 2], [w / 2, h / 2], [-w / 2, h / 2]])
    dst = corners @ np.float32([[c, s], [-s, c]]) + nrng.uniform(-jitter, jitter, (4, 2)).astype(np.float32) * w + np.float32([W / 2, H / 2])
    M = cv2.getPerspectiveTransform(corners + np.float32([w / 2, h / 2]), dst.astype(np.float32))
    out = cv2.warpPerspective(page, M, (W, H), dst=desk, borderMode=cv2.BORDER_TRANSPARENT, flags=cv2.INTER_AREA).astype(np.float32)
    a = rng.uniform(0, 2 * np.pi)
    xx, yy = np.meshgrid(np.linspace(-0.5, 0.5, W, dtype=np.float32), np.linspace(-0.5, 0.5, H, dtype=np.float32))
    light = 1 - (0.45 if poor else 0.2) * (xx * np.cos(a) + yy * np.sin(a) + 0.5)
    out *= light[..., None].astype(np.float32)
    out = cv2.GaussianBlur(out, (0, 0), rng.uniform(0.9, 1.5) if poor else rng.uniform(0.4, 0.8))
    out += nrng.normal(0, 8 if poor else 4, out.shape).astype(np.float32)
    out = np.clip(out, 0, 255).astype(np.uint8)
    if condition == "sideways":
        out = np.ascontiguousarray(np.rot90(out, rng.choice([1, 2, 3])))
    return cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, 45 if poor else 75])[1].tobytes()


def files(app: dict) -> dict[str, bytes]:
    out = {}
    for t, fields in app["docs"].items():
        rng = random.Random(f"{app['id']}-{t}")
        out[SLOTS[t]] = photograph(draw(t, fields, rng), app["condition"], rng, blurred=t == "gst" and app["blurred_gst"])
    return out
