"""inbox.txt -> sources.yaml.  The ONE place you dump what you found: URLs, company names, duplicates, junk, notes.

Rules (so you never have to tidy the list):
  * blank lines and `# comments` are ignored; emails and e-mail-like text are ignored
  * a line with a web address -> that site; bare domains (abc.lk) work; the site root becomes the source
  * a deeper link (a page or PDF) is kept as an extra URL of its site; every other path part is dropped
  * the same site / page / name written twice, with or without www / http / trailing slash / tracking params, counts once
  * a line with no address is a company NAME: looked up with Tavily; accepted only if the domain contains a word of the
    name, otherwise reported as "needs a URL" (never guessed). Needs TAVILY_API_KEY.
  * sites/names already registered are not added again
Re-running is safe (idempotent): known entries are reported as known and nothing is searched twice."""
import re
from urllib.parse import urlsplit

from mi import registry
from mi import config as _config
from mi.config import PROFILE_DIR, RegistryError, _check_url, load_registry
from mi.urlnorm import normalize

_URL = re.compile(r"(?:https?://)?(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}(?::\d+)?(?:/[^\s,;<>\"']*)?", re.I)


def host_key(url_or_host: str) -> str:
    h = urlsplit(url_or_host if "//" in url_or_host else "//" + url_or_host).hostname or ""
    return h.lower().removeprefix("www.")


def parse(text: str):
    """-> (entries, stats). entries: [('url', url, line_no) | ('name', text, line_no)] in file order, duplicates already removed."""
    entries, seen, stats = [], set(), {"lines": 0, "duplicates": 0, "ignored": [], "labels": {}}
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip().strip(",;")
        if not line:
            continue
        stats["lines"] += 1
        line = re.sub(r"\S+@\S+", " ", line).strip()                      # drop e-mail addresses
        bad = [x for x in re.findall(r"([a-z][a-z0-9+.-]*)://", line, re.I) if x.lower() not in ("http", "https")]
        if bad:
            stats["ignored"].append((n, raw.strip()[:40], f"unsupported link type {bad[0]}://"))
            continue
        found = list(_URL.finditer(line))
        urls = [m.group(0).rstrip(".,;)") for m in found]
        if urls:
            label = line[:found[0].start()].strip(" -:|–—")      # "John Keells CG Auto  https://..." -> display name
            if len(urls) == 1 and re.fullmatch(r"[\w&.' ()-]{2,60}", label) and not label.lower().startswith(("http", "www")):
                stats["labels"].setdefault(host_key(urls[0]), re.sub(r"\s+", " ", label))
            for u in urls:
                u = u if u.lower().startswith(("http://", "https://")) else "https://" + u
                nu = urlsplit(normalize(u))      # same page regardless of scheme, www, case, trailing slash, #fragment, tracking params
                key = ("url", host_key(u), nu.path.rstrip("/"), nu.query)
                if key in seen:
                    stats["duplicates"] += 1
                else:
                    seen.add(key)
                    entries.append(("url", u, n))
        elif re.fullmatch(r"(?:[^\W_]|[&.' ()-]){3,60}", line) and re.search(r"[a-z]{3}", line, re.I):   # a plausible company name (no underscores: "Spec_Sheet_URL" is a column header)
            key = ("name", re.sub(r"\s+", " ", line).lower())
            if key in seen:
                stats["duplicates"] += 1
            else:
                seen.add(key)
                entries.append(("name", re.sub(r"\s+", " ", line), n))
        else:
            stats["ignored"].append((n, raw.strip()[:40], "not a website or a company name"))
    return entries, stats


def _common_dir(urls) -> str:
    """Longest shared directory of the URLs' paths, e.g. /pap/_sri-lanka_/ (used to describe the scope of a pages-only source)."""
    dirs = []
    for u in urls:
        path = urlsplit(u).path
        dirs.append([x for x in (path if path.endswith("/") else path.rsplit("/", 1)[0] + "/").split("/") if x])
    common = []
    for parts in zip(*dirs):
        if len(set(parts)) != 1:
            break
        common.append(parts[0])
    return "/" + "/".join(common) + ("/" if common else "")


<<<<<<< HEAD
def sync(text: str, path=None, profile_dir=PROFILE_DIR, tavily=None, kind="official_company", no_tavily_reason=None,
         local=True, crawl_scoped=False) -> dict:
=======
def sync(text: str, path=None, profile_dir=PROFILE_DIR, tavily=None, kind="official_company", no_tavily_reason=None) -> dict:
>>>>>>> dd2f7674cd5ad3cbfdeb4c2a63e7b34ecacda158
    """Apply an inbox to sources.yaml. Returns a report dict (see format_report)."""
    path = path or _config.REGISTRY_PATH
    entries, st = parse(text)
    rep = {"lines": st["lines"], "unique": len(entries), "duplicates": st["duplicates"], "ignored": list(st["ignored"]),
           "new_sources": [], "new_urls": 0, "known": [], "unresolved": [], "names_resolved": []}

    def cfgs():
        return load_registry(path, profile_dir)

    def known_hosts():
        return {host_key(u): c["id"] for c in cfgs() for u in c["urls"] + c["extra_urls"]}

    # 1) group web addresses by site
    sites = {}
    for kind_, val, n in entries:
        if kind_ != "url":
            continue
        try:
            _check_url(val, f"line {n}")
        except RegistryError as e:
            rep["ignored"].append((n, val[:40], str(e).split(": ", 1)[-1][:60]))
            continue
        p = urlsplit(val)
        s = sites.setdefault(host_key(val), {"root": f"{p.scheme}://{p.netloc}/", "pages": [], "has_root": False})
        if p.path in ("", "/"):
            s["has_root"] = True
        else:
            s["pages"].append(normalize(val))

    def new_source(url, host, scope=None):
        name = st["labels"].get(host)
        try:
            return registry.add_source(url, name=name, kind=kind, scope=scope, crawl=bool(scope and crawl_scoped), path=path, profile_dir=profile_dir)
        except RegistryError as e:
            if name and "same name" in str(e):          # two sites with the same label: fall back to a name from the domain
                return registry.add_source(url, kind=kind, scope=scope, crawl=bool(scope and crawl_scoped), path=path, profile_dir=profile_dir)
            raise

    for host, s in sites.items():
        sid = known_hosts().get(host)
        pages = s["pages"]
        try:
            if sid:
                rep["known"].append(sid)
            elif s["has_root"]:
                sid = new_source(s["root"], host)                      # whole site: sitemap/feeds/API + the listed pages
                rep["new_sources"].append((sid, s["root"]))
            else:
                # only deep links were listed: collect JUST those pages (never the whole, possibly global, site)
                sid = new_source(pages[0], host, scope=_common_dir(pages))
                rep["new_sources"].append((sid, pages[0] + ("   [crawl below this path]" if crawl_scoped else "   [only the listed pages]")))
                pages = pages[1:]
            for u in pages:
                if registry.add_extra_url(sid, u, path, profile_dir):
                    rep["new_urls"] += 1
        except RegistryError as e:
            rep["ignored"].append((0, host, f"not added: {str(e)[:70]}"))
    # 2) names
    have_names = {c["name"].lower() for c in cfgs()} | {c["id"] for c in cfgs()}
    for kind_, val, n in entries:
        if kind_ != "name":
            continue
        if val.lower() in have_names:
            rep["known"].append(val)
            continue
        if tavily is None or not tavily.enabled:
            rep["unresolved"].append((val, no_tavily_reason or "no TAVILY_API_KEY: add its website URL instead"))
            continue
        res = tavily.search(f"{val} official website" + (" Sri Lanka" if local else " global"), max_results=10, exclude_domains=list(registry.BLOCKED_HOSTS))
        cands = registry.candidates_from_search(res, val)
        top = next((c for c in cands if c["name_match"] and (c["sl_match"] or not local)), None)      # domain has a word of the name (AND is Sri Lankan, for the local track)
        if top is None:
            rep["unresolved"].append((val, ("no Sri Lankan website" if local else "no website") + " whose domain matches the name: add its URL" + (f" (closest: {cands[0]['host']})" if cands else "")))
        elif top["host"] in known_hosts():
            rep["known"].append(f"{val} (= {known_hosts()[top['host']]})")
        else:
            sid = registry.add_source(top["url"], name=val, kind=kind, path=path, profile_dir=profile_dir)
            rep["new_sources"].append((sid, top["url"]))
            rep["names_resolved"].append((val, top["url"]))
    return rep


def format_report(rep: dict, inbox_name="inbox.txt") -> str:
    out = [f"INBOX {inbox_name}: {rep['lines']} line(s) -> {rep['unique']} unique entr{'y' if rep['unique'] == 1 else 'ies'}"
           + (f"  ({rep['duplicates']} duplicate(s) ignored)" if rep["duplicates"] else "")]
    for sid, url in rep["new_sources"]:
        out.append(f"  + new source  {sid:<24} {url}")
    for name, url in rep["names_resolved"]:
        out.append(f"      (name '{name}' -> {url})")
    if rep["new_urls"]:
        out.append(f"  + {rep['new_urls']} extra page/PDF URL(s) added")
    if rep["known"]:
        out.append(f"  = already known: {', '.join(dict.fromkeys(rep['known']))}")
    for n, text, why in rep["ignored"]:
        out.append(f"  - ignored line {n} '{text}': {why}")
    for name, why in rep["unresolved"]:
        out.append(f"  ? needs a URL: '{name}' ({why})")
    return "\n".join(out)
