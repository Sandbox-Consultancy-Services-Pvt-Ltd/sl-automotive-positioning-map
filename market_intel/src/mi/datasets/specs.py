"""Vehicle specs/features from brochure PDFs. Deterministic, evidence-carrying (page + snippet); nothing is inferred.

A brochure can describe several grades, so values are stored per (file, page) with the sentence they came from and
no grade assignment. Scanned PDFs without a text layer are skipped and reported, not guessed."""
import json
import re
from pathlib import Path

from mi.db import now
from mi.urlnorm import normalize

ENGINE_CTX = re.compile(r"engine|petrol|diesel|hybrid|turbo|cylinder|vvt|powertrain|dual|ohc", re.I)

NUM_PATTERNS = [
    # key, regex, unit, scale-to-number fn, needs engine context
    ("engine_displacement_cc", r"(?<![\d.])(\d[\d,]{2,5})\s?cc\b", "cc", lambda g: float(g.replace(",", "")), False),
    ("engine_displacement_l", r"(?<![\d.])([1-6]\.\d)\s?(?:L|litre|liter)\b", "L", float, True),
    ("power_kw", r"(?<![\d.])(\d{2,3}(?:\.\d)?)\s?kW\b", "kW", float, False),
    ("power_hp", r"(?<![\d.])(\d{2,3})\s?(?:hp|bhp|ps|horse\s?power)\b", "hp", float, False),
    ("torque_nm", r"(?<![\d.])(\d{2,4})\s?(?:N\.?m|N·m|newton\s?meters?)\b", "Nm", float, False),
    ("airbags", r"(?<![\d.])(\d{1,2})\s*(?:SRS\s+)?air\s?bags?", "count", float, False),
    ("transmission_speeds", r"(?<![\d.])(\d{1,2})[\s-]*speed", "speeds", float, False),
    ("seating_capacity", r"(?<![\d.])(\d{1,2})[\s-]*(?:seater|seats\b|passenger)", "seats", float, False),
    ("fuel_tank_l", r"(?<![\d.])(\d{2,3})\s?L(?:itres?)?\s+(?:fuel\s+)?tank", "L", float, False),
    ("battery_kwh", r"(?<![\d.])(\d{1,3}(?:\.\d+)?)\s?kWh", "kWh", float, False),
    # "570 km WLTP range" and "Driving range (WLTP)* 570 km"; never "kWh / 100km" (consumption) or "g/km"
    ("range_km", r"(?<![\d./])(?<!/ )(\d{3,4})\s?km\b(?=[^.]{0,40}(?:range|wltp|nedc|charge))", "km", float, False),
    ("range_km", r"\b(?:range|wltp|nedc)\b[^.\d]{0,25}?(?<![\d./])(\d{3,4})\s?km\b", "km", float, False),
    ("display_inch", r"(?<![\d.])(\d{1,2}(?:\.\d)?)[\s-]*(?:inch|\"|”)\s*(?:[\w-]+\s+){0,3}?(?:display|touch|screen|audio|multimedia|digital|cockpit|mid\b|multi-?information)", "inch", float, False),
    ("wheel_inch", r"(?<![\d.])(\d{2})[\s-]*(?:inch|\")\s*(?:alloy|wheels?)", "inch", float, False),
]

FEATURES = {
    "adaptive_cruise_control": r"adaptive cruise",
    "lane_departure_alert": r"lane (?:departure|tracing|keep)",
    "pre_collision_system": r"pre[- ]?collision|PCS\b",
    "blind_spot_monitor": r"blind[- ]spot",
    "rear_cross_traffic_alert": r"rear cross traffic",
    "hill_assist_control": r"hill[- ]assist|\bHAC\b|hill start assist",
    "vehicle_stability_control": r"vehicle stability control|\bVSC\b",
    "traction_control": r"traction control|\bTRC\b",
    "toyota_safety_sense": r"toyota safety sense|\bTSS\b",
    "surround_view_camera": r"360|panoramic view monitor|surround view|bird.?s eye",
    "parking_sensors": r"parking (?:assist|sensor)|clearance sonar",
    "wireless_charger": r"wireless charg",
    "panoramic_roof": r"panoramic (?:moon|sun)roof|panoramic glass",
    "sunroof": r"\b(?:moon|sun)roof",
    "apple_carplay": r"apple carplay|carplay",
    "android_auto": r"android auto",
    "leather_seats": r"leather",
    "ventilated_seats": r"ventilat\w+ (?:seat|system)|seat ventilation",
    "led_headlamps": r"led (?:head ?lamps?|headlights?)",
    "push_start": r"push[- ]?(?:button )?start|smart entry",
    "power_tailgate": r"power (?:back door|tail ?gate)",
    "electric_parking_brake": r"electric parking brake|\bEPB\b",
    "four_wheel_drive": r"\b4wd\b|4x4|four[- ]wheel drive",
    "hybrid_system": r"hybrid (?:electric|system|synergy)|\bhev\b",
    "plug_in_hybrid": r"plug[- ]in hybrid|\bphev\b",
    "battery_electric": r"battery electric|\bbev\b",
}


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def _snippet(text, m, width=90):
    a, b = max(0, m.start() - width), min(len(text), m.end() + width)
    return " ".join(text[a:b].split())


def extract_page(text: str):
    """Yield (spec_key, value_text, value_num, unit, snippet) from one page of brochure text."""
    flat = re.sub(r"\s+", " ", text)
    for key, rx, unit, conv, needs_ctx in NUM_PATTERNS:
        for m in re.finditer(rx, flat, re.I):
            if needs_ctx and not ENGINE_CTX.search(flat[max(0, m.start() - 60): m.end() + 60]):
                continue
            raw = m.group(1)
            try:
                num = conv(raw)
            except ValueError:
                continue
            if key == "power_kw" and re.search(r"charg|\bOBC\b|on[- ]board", flat[max(0, m.start() - 70): m.end() + 30], re.I):
                key = "charging_kw"            # an on-board / DC charger rating is not the motor's power
            if key == "airbags" and not (1 <= num <= 14):
                continue
            if key == "seating_capacity" and not (2 <= num <= 30):
                continue
            yield key, raw, num, unit, _snippet(flat, m)
    for key, rx in FEATURES.items():
        m = re.search(rx, flat, re.I)
        if m:
            yield f"feature:{key}", "yes", None, None, _snippet(flat, m)


def model_keys_for_files(con, source_id) -> dict:
    """Map normalized brochure URL -> model_key using the vehicle pages that link them (evidence, not guesswork)."""
    out = {}
    for r in con.execute("SELECT payload FROM extracted_records WHERE source_id=? AND record_type='vehicle' AND is_current=1", (source_id,)):
        p = json.loads(r["payload"])
        mk = slug(f"{p.get('brand') or ''} {p.get('model') or ''}")
        for u in p.get("brochure_urls") or []:
            out.setdefault(normalize(u), mk)
    return out


def filename_model_guess(url: str, model_keys: set, aliases: dict | None = None) -> str | None:
    """Fallback: an explicit alias (config) or a model-name token appears in the file name; lower confidence."""
    name = slug(url.rsplit("/", 1)[-1].rsplit(".", 1)[0])
    for token, mk in (aliases or {}).items():
        if slug(token) in name:
            return mk
    best = None
    for mk in model_keys:
        tok = mk.split("-", 1)[-1] if "-" in mk else mk
        if tok and len(tok) > 3 and tok in name and (best is None or len(tok) > len(best[1])):
            best = (mk, tok)
    return best[0] if best else None


def filename_model_matches(url: str, models: dict) -> list:
    """models: {model_key: (brand, model)}. The models whose identifying words (brand and trim words such as 'Dynamic' removed) all appear
    in the brochure's file name; only the most specific ones are returned. 'Atto-1-4Page-BYD-Brochure.pdf' -> BYD 'ATTO 1 (Dynamic)'."""
    from mi.vehicle_auto import core_tokens, file_tokens
    name = file_tokens(url)
    best, out = 0, []
    for mk, (brand, model) in models.items():
        core = core_tokens(model, brand)
        if core and core <= name:
            n = sum(len(t) for t in core)
            if n > best:
                best, out = n, [mk]
            elif n == best:
                out.append(mk)
    return sorted(out)


def build_specs(con, source_id: int, log=print, aliases: dict | None = None) -> dict:
    from mi.pdf import open_library
    fitz = open_library()
    linked = model_keys_for_files(con, source_id)
    models = {}
    for r in con.execute("SELECT payload FROM extracted_records WHERE source_id=? AND record_type='vehicle' AND is_current=1", (source_id,)):
        pl = json.loads(r["payload"])
        models[slug(f"{pl.get('brand') or ''} {pl.get('model') or ''}")] = (pl.get("brand"), pl.get("model"))
    all_models = set(linked.values()) | set(models)
    stats = {"files": 0, "skipped_no_text": 0, "skipped_other": 0, "specs": 0, "unmapped": 0}
    files = con.execute("SELECT * FROM dataset_files WHERE source_id=? AND is_current=1 AND doc_type IN ('brochure','other','technical') "
                        "AND extraction_status IN ('ok','ok_ocr','no_text_layer') AND local_path IS NOT NULL", (source_id,)).fetchall()
    from mi import ocr
    ocr_dir = str(Path(files[0]["local_path"]).parent.parent / "ocr_cache") if files else None
    for f in files:
        # 1) the vehicle page links this very PDF (high)  2) alias / model name in the file name, Toyota rules (medium)
        # 3) the model's identifying words are all in the file name (medium; low when one leaflet matches several models)
        mk, conf = linked.get(normalize(f["source_url"])), "high"
        mks = [mk] if mk else []
        if not mks:
            g = filename_model_guess(f["source_url"], all_models, aliases)
            mks, conf = ([g] if g else []), "medium"
        if not mks:
            mks, conf = filename_model_matches(f["source_url"], models), "medium"
            if len(mks) > 1:   # one leaflet for several models cannot be stored under one model_key without guessing
                log(f"  ambiguous file (matches {', '.join(mks)}): {f['file_name']}")
                mks = []
        if not mks:
            stats["unmapped"] += 1
            log(f"  unmapped file (no unique model): {f['file_name']}")
            continue
        mk = mks[0]
        stats["files"] += 1
        try:
            texts, n_ocr = ocr.page_texts(f["local_path"], ocr_dir)
            pages = [(i + 1, t) for i, t in enumerate(texts)]
            if f["extraction_status"] == "no_text_layer":
                if not any(t.strip() for t in texts):
                    continue                                   # still nothing readable (OCR off or blank images): stays no_text_layer
                con.execute("UPDATE dataset_files SET extraction_status='ok_ocr' WHERE id=?", (f["id"],))
                log(f"  OCR: {f['file_name']} ({n_ocr} page(s) read)")
        except Exception as e:
            stats["skipped_other"] += 1
            log(f"  cannot read {f['file_name']}: {e}")
            continue
        rows = []
        for pno, txt in pages:
            for key, vt, vn, unit, snip in extract_page(txt):
                rows.append((source_id, mk, f["id"], f["source_url"], pno, key, vt, vn, unit, snip, conf, now()))
        con.execute("BEGIN IMMEDIATE")
        try:
            con.executemany("INSERT OR IGNORE INTO vehicle_specs(source_id,model_key,file_id,source_url,page,spec_key,value_text,value_num,unit,snippet,confidence,extracted_at) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        stats["specs"] += len(rows)
    stats["skipped_no_text"] = con.execute("SELECT COUNT(*) FROM dataset_files WHERE source_id=? AND is_current=1 AND extraction_status='no_text_layer'", (source_id,)).fetchone()[0]
    return stats
