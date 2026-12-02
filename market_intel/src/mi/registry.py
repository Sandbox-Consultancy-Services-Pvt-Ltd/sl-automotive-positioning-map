"""Edit registry/distributors.yaml as TEXT so hand-written comments/ordering survive (PyYAML would drop them).
Every edit is re-validated through config.load_registry before it is kept; on failure the file is restored."""
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from mi import config as _config
from mi.config import PROFILE_DIR, REGISTRY_PATH, RegistryError, load_registry  # noqa: F401  (REGISTRY_PATH kept for backwards compatibility)
from mi.urlnorm import normalize


def _entry_span(lines, sid):
    """(start, end) line indexes of the `- id: sid` block."""
    start = next((i for i, ln in enumerate(lines) if re.match(rf"^\s*-\s+id:\s*{re.escape(sid)}\s*(#.*)?$", ln)), None)
    if start is None:
        raise RegistryError(f"unknown source '{sid}'")
    indent = len(lines[start]) - len(lines[start].lstrip())
    end = len(lines)
    for j in range(start + 1, len(lines)):
        ln = lines[j]
        if ln.strip() and not ln.lstrip().startswith("#") and (len(ln) - len(ln.lstrip())) <= indent:
            end = j
            break
    while end > start + 1 and not lines[end - 1].strip():   # keep blank separator lines outside the block
        end -= 1
    return start, end


def _transaction(path, mutate, profile_dir=PROFILE_DIR):
    path = Path(path or _config.REGISTRY_PATH)
    original = path.read_text(encoding="utf-8")
    lines = original.splitlines()
    mutate(lines)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    try:
        load_registry(path, profile_dir)
    except Exception:
        path.write_text(original, encoding="utf-8", newline="\n")
        raise


def set_field(sid, key, value, path=None, profile_dir=PROFILE_DIR):
    """Set one scalar field of a source in the registry text, e.g. set_field('sathosamotorsplc_com', 'brand', 'Isuzu'). Re-validated like every edit."""
    def mutate(lines):
        s, e = _entry_span(lines, sid)
        pad = " " * (len(lines[s]) - len(lines[s].lstrip()) + 2)
        text = f"{pad}{key}: {json.dumps(value, ensure_ascii=False)}"
        for i in range(s + 1, e):
            if re.match(rf"^\s*{re.escape(key)}:", lines[i]):
                lines[i] = text
                return
        lines.insert(e, text)
    _transaction(path, mutate, profile_dir)


def set_enabled(sid, enabled: bool, path=None, profile_dir=PROFILE_DIR):
    def mutate(lines):
        s, e = _entry_span(lines, sid)
        pad = " " * (len(lines[s]) - len(lines[s].lstrip()) + 2)
        for i in range(s + 1, e):
            if re.match(r"^\s*enabled:", lines[i]):
                lines[i] = f"{pad}enabled: {str(enabled).lower()}"
                return
        lines.insert(e, f"{pad}enabled: {str(enabled).lower()}")
    _transaction(path, mutate, profile_dir)


# ---------------------------------------------------------------- adding sources / URLs
BLOCKED_HOSTS = ("facebook.com", "instagram.com", "linkedin.com", "youtube.com", "youtu.be", "twitter.com", "x.com", "tiktok.com",
                 "pinterest.com", "wikipedia.org", "whatsapp.com", "google.com", "bing.com",
                 "riyasewana.com", "ikman.lk", "patpat.lk", "carsmart.lk", "motorguide.lk",
                 "tavily.com", "crunchbase.com", "zoominfo.com", "dnb.com", "bloomberg.com", "reuters.com", "glassdoor.com", "indeed.com",
                 "yahoo.com", "forbes.com", "wikimedia.org")   # social / reference / company-database / used-car sites


def id_from_url(url, taken=()):
    host = (urlsplit(url).hostname or "site").lower().removeprefix("www.")
    base = re.sub(r"[^a-z0-9]+", "_", host).strip("_")
    base = base if base[:1].isalpha() else f"s_{base}"
    sid, n = base[:40], 2
    while sid in taken:
        sid, n = f"{base[:36]}_{n}", n + 1
    return sid


def _same(a, b):
    return normalize(a) == normalize(b)


def add_source(url, name=None, kind="official_company", brand=None, sid=None, scope=None, crawl=False, path=None, profile_dir=PROFILE_DIR):
    """Append a new website to registry/distributors.yaml. Returns the new id. Refuses a site whose root is already registered."""
    path = Path(path or _config.REGISTRY_PATH)
    existing = load_registry(path, profile_dir)
    for c in existing:
        if any(_same(url, u) for u in c["urls"] + c["extra_urls"]):
            raise RegistryError(f"{url} is already in source '{c['id']}'")
    sid = sid or id_from_url(url, {c["id"] for c in existing})
    host = (urlsplit(url).hostname or sid).removeprefix("www.")
    if not name:   # default display name; fall back to the full host if another source already uses it (names must be unique)
        parts = host.split(".")
        first = parts[1] if parts[0] in ("cars", "shop", "store", "app", "web", "new", "buy", "portal") and len(parts) > 2 else parts[0]
        name = first.replace("-", " ").title()          # cars.tatamotors.lk -> "Tatamotors", not "Cars"
        if name in {c["name"] for c in existing}:
            name = host
    lines = ["", f"  - id: {sid}", f"    name: {json.dumps(name, ensure_ascii=False)}"]
    if brand:
        lines.append(f"    brand: {json.dumps(brand, ensure_ascii=False)}")
    lines += [f"    kind: {kind}", "    urls:", f"      - {json.dumps(url)}"]
    if scope:   # pages-only source: just the listed URLs, no site-wide discovery
        lines.append(f"    scope: {json.dumps(scope)}")
        if crawl:   # crawl below the path (bounded by max_pages) instead of collecting only the listed pages
            lines.append("    crawl: true")
    lines.append("    enabled: true")

    def mutate(ls):
        for i, ln in enumerate(ls):
            if re.match(r"^sources:\s*\[\s*\]\s*(#.*)?$", ln):      # an empty inline list cannot be followed by items
                ls[i] = "sources:"
        while ls and not ls[-1].strip():
            ls.pop()
        ls.extend(lines)
    _transaction(path, mutate, profile_dir)
    return sid


def add_extra_url(sid, url, path=None, profile_dir=PROFILE_DIR):
    """Add one page/PDF to a source's extra_urls. Returns False if it is already registered (no change)."""
    path = Path(path or _config.REGISTRY_PATH)
    cfg = next((c for c in load_registry(path, profile_dir) if c["id"] == sid), None)
    if cfg is None:
        raise RegistryError(f"unknown source '{sid}'")
    if any(_same(url, u) for u in cfg["urls"] + cfg["extra_urls"]):
        return False

    def mutate(ls):
        s, e = _entry_span(ls, sid)
        pad = " " * (len(ls[s]) - len(ls[s].lstrip()) + 2)
        item = f"{pad}  - {json.dumps(url)}"
        for i in range(s + 1, e):
            m = re.match(r"^(\s*)extra_urls:\s*(.*)$", ls[i])
            if not m:
                continue
            if m.group(2).startswith("["):                       # inline list -> rewrite as a block
                cur = yaml.safe_load(m.group(2)) or []
                ls[i:i + 1] = [f"{pad}extra_urls:"] + [f"{pad}  - {json.dumps(u)}" for u in cur + [url]]
            else:                                                 # block list -> append after its last item
                j = i + 1
                while j < e and re.match(r"^\s*-\s", ls[j]):
                    j += 1
                ls.insert(j, item)
            return
        ls[e:e] = [f"{pad}extra_urls:", item]
    _transaction(path, mutate, profile_dir)
    return True


def candidates_from_search(results, name, limit=5):
    """Rank Tavily search results into distinct candidate websites (site root + why), dropping social/used-car/reference hosts."""
    toks = [t for t in re.split(r"\W+", name.lower()) if len(t) > 2 and t not in ("lanka", "motors", "motor", "private", "limited", "ltd", "pvt", "sri", "corporation", "corp", "company", "group", "holdings",
                                                                                      "automobile", "automobiles", "automotive", "automakers", "industries", "inc", "global", "the")]
    best = {}
    for r in results:
        p = urlsplit(r.get("url") or "")
        host = (p.hostname or "").lower().removeprefix("www.")
        if not host or any(host == b or host.endswith("." + b) for b in BLOCKED_HOSTS):
            continue
        match = any(t in host for t in toks)
        sl = host.endswith(".lk") or "sri lanka" in f"{r.get('title') or ''} {r.get('content') or ''}".lower()
        score = float(r.get("score") or 0) + (0.3 if host.endswith(".lk") else 0) + (0.3 if match else 0)
        if host not in best or score > best[host][0]:
            best[host] = (score, f"{p.scheme}://{p.netloc}/", (r.get("title") or "").strip()[:80], match, sl)
    ranked = sorted(best.items(), key=lambda kv: -kv[1][0])[:limit]
    # name_match: the domain itself contains a word of the company name -> safe to accept without asking
    return [{"host": h, "url": u, "title": t, "score": round(sc, 2), "name_match": m, "sl_match": sl} for h, (sc, u, t, m, sl) in ranked]
