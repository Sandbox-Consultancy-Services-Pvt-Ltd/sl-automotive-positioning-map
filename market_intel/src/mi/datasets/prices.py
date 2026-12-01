"""Price evidence for models without an official price. Evidence is stored and labelled third_party_estimate; it is
never promoted to an official price automatically and the observation date is always kept."""
import re

from mi.db import now

AMOUNT = re.compile(r"(?:Rs\.?|LKR|රු\.?)\s?([\d][\d,]*(?:\.\d+)?)\s*(Mn|million|mn|M|lakhs?|lkh)?\b", re.I)
USED_HINTS = re.compile(r"\b(used|reconditioned|recon|pre-owned|second.?hand)\b", re.I)
EXCLUDE = ["riyasewana.com", "ikman.lk", "patpat.lk", "carsmart.lk"]   # used-market sites: wrong universe for brand-new


def parse_amounts(text: str):
    """Return amounts in LKR found in text, normalising Mn/million/lakh units. Ignores values < Rs 500,000 (spares, fees)."""
    out = []
    for m in AMOUNT.finditer(text):
        v = float(m.group(1).replace(",", ""))
        unit = (m.group(2) or "").lower()
        if unit in ("mn", "million", "m"):
            v *= 1_000_000
        elif unit.startswith("lakh") or unit == "lkh":
            v *= 100_000
        if v >= 500_000:
            out.append(float(round(v)))   # "8.19 Mn" is 8190000, not 8189999.999999999
    return out


def search_prices(con, tav, source_id: int, models: list[tuple[str, str]], brand_host: str, max_age_days: int = 30,
                  official_patterns=(), log=print):
    """models: [(model_key, 'Toyota Raize')]. One basic search per model; cached by query for max_age_days."""
    stats = {"searches": 0, "cached": 0, "evidence": 0, "no_amount": 0}
    for model_key, name in models:
        q = f"{name} brand new price Sri Lanka"
        recent = con.execute("SELECT 1 FROM price_evidence WHERE model_key=? AND query=? AND retrieved_at > datetime('now', ?) LIMIT 1",
                             (model_key, q, f"-{max_age_days} days")).fetchone()
        done = con.execute("SELECT 1 FROM api_calls WHERE endpoint='search' AND detail LIKE ? AND ts > datetime('now', ?) LIMIT 1",
                           (f"%{model_key}%", f"-{max_age_days} days")).fetchone()
        if recent or done:
            stats["cached"] += 1
            continue
        res = tav.search(q, exclude_domains=EXCLUDE + [brand_host])
        stats["searches"] += 1
        con.execute("UPDATE api_calls SET detail=detail||? WHERE id=(SELECT MAX(id) FROM api_calls)", (f" {model_key}",))
        found = False
        for r in res:
            text = f"{r.get('title') or ''} {r.get('content') or ''}"
            if USED_HINTS.search(text) and not re.search(r"brand[- ]new", text, re.I):
                continue
            for amt in sorted(set(parse_amounts(text))):
                ptype = "official_promo" if any(p.lower() in r["url"].lower() for p in official_patterns) else "third_party_estimate"
                con.execute("INSERT OR IGNORE INTO price_evidence(source_id,model_key,url,snippet,amount_lkr,price_type,published_at,retrieved_at,query) "
                            "VALUES(?,?,?,?,?,?,?,?,?)",
                            (source_id, model_key, r["url"], " ".join(text.split())[:400], amt, ptype,
                             r.get("published_date"), now(), q))
                stats["evidence"] += 1
                found = True
        if not found:
            stats["no_amount"] += 1
            con.execute("INSERT OR IGNORE INTO price_evidence(source_id,model_key,url,snippet,amount_lkr,price_type,retrieved_at,query) VALUES(?,?,?,?,?,?,?,?)",
                        (source_id, model_key, "none", "no price found in search results", None, "not_published", now(), q))
    return stats
