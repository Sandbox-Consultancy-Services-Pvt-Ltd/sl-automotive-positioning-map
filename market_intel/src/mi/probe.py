"""`mi probe`: look before you crawl. Fetches ONLY robots.txt (via Fetcher), sitemaps/feeds, the WP REST type list and the
home page; never the site's pages. Tells you what a baseline would collect and what is likely to go wrong."""
from urllib.parse import urlsplit

from mi import discover as dsc
from mi.clean import clean_html


def probe(cfg, fetcher) -> dict:
    base, errors, by_method = cfg["base_url"], [], {}
    sm = dsc.sitemap(fetcher, base, errors)
    by_method["sitemap"] = sm
    by_method["rss"] = dsc.rss(fetcher, base, errors)
    wp = fetcher.get(base.rstrip("/") + "/wp-json/wp/v2/types")
    by_method["wp_rest"] = []          # counted only as available/not; listing it would page through every post type
    by_method["seeds"] = dsc.seeds(cfg.get("seed_urls") or [])
    urls = {d.url for ds in by_method.values() for d in ds}
    pdfs = {d.url for ds in by_method.values() for d in ds if d.kind == "pdf" or d.url.lower().split("?")[0].endswith(".pdf")}
    hosts = sorted({urlsplit(u).hostname or "" for u in urls})
    home = fetcher.get(base)
    home_chars = None
    if home.ok:
        home_chars = len(clean_html(home.text, base).text)
    warnings = []
    if not urls and not wp.ok:
        warnings.append("no sitemap, feed or WordPress API found and no seed URLs: only the start URL would be collected. Add pages with `mi add-url`.")
    if home.ok and home_chars is not None and home_chars < cfg["min_chars"]:
        warnings.append(f"home page has only {home_chars} chars of text: the site is probably JavaScript-rendered (Tavily fallback needed, TAVILY_API_KEY).")
    if not home.ok:
        warnings.append(f"home page not fetchable: {home.error or home.status}")
    off = [h for h in hosts if h and not any(h == d or h.endswith("." + d) for d in cfg["allowed_domains"])]
    if off:
        warnings.append(f"{len(off)} discovered host(s) outside the allowlist will be skipped: {', '.join(off[:3])}")
    return {"source": cfg["id"], "base_url": base, "robots_ok": not any("robots" in str(e) for e in errors),
            "sitemap_urls": len(by_method["sitemap"]), "rss_urls": len(by_method["rss"]), "wp_rest": wp.ok,
            "seed_urls": len(by_method["seeds"]), "unique_urls": len(urls), "pdfs": len(pdfs), "hosts": hosts,
            "home_chars": home_chars, "sample": sorted(urls)[:5], "warnings": warnings, "errors": errors[:5]}


def format_probe(r: dict) -> str:
    yn = lambda b: "yes" if b else "no"
    out = [f"PROBE {r['source']}  {r['base_url']}  (read-only: robots, sitemaps, feeds, home page)",
           f"  sitemap URLs {r['sitemap_urls']} | RSS items {r['rss_urls']} | WordPress API {yn(r['wp_rest'])} | seed URLs {r['seed_urls']}",
           f"  => about {r['unique_urls']} unique URL(s) (+ whatever the WordPress API adds), {r['pdfs']} PDF(s), hosts: {', '.join(r['hosts']) or '-'}"]
    out += [f"  e.g. {u}" for u in r["sample"]]
    out += [f"  WARNING: {w}" for w in r["warnings"]] or ["  no problems detected"]
    out += [f"  note: {e}" for e in r["errors"]]
    return "\n".join(out)
