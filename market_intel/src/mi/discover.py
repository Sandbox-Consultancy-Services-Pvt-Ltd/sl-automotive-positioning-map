"""Free discovery: sitemaps, RSS, WordPress REST. A failed method never aborts the others."""
import json
import re
from dataclasses import dataclass

from lxml import etree

from mi.urlnorm import normalize

_XML = dict(resolve_entities=False, no_network=True)


@dataclass
class Disc:
    url: str
    via: str
    kind: str | None = None      # sitemap name / wp post type / 'pdf'
    modified: str | None = None  # hint only (UTC, 'YYYY-MM-DDTHH:MM:SS')
    title: str | None = None
    mime: str | None = None


def norm_ts(ts):
    """Normalise timestamps from different sources to 'YYYY-MM-DDTHH:MM:SS' so hints compare equal."""
    if not ts:
        return None
    m = re.match(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})", ts)
    return f"{m.group(1)}T{m.group(2)}" if m else ts[:19]


def seeds(urls):
    """Explicit URLs from the registry (`urls`/`extra_urls`): works for sites with no sitemap/REST/RSS and for one-off PDFs."""
    return [Disc(normalize(u), "seeds", "pdf" if u.lower().split("?")[0].endswith(".pdf") else None) for u in urls]


def sitemap(fetcher, base_url, errors, sitemap_url=None, depth=0):
    out = []
    start = sitemap_url or base_url.rstrip("/") + "/sitemap_index.xml"
    r = fetcher.get(start)
    if not r.ok and depth == 0 and not sitemap_url:
        r = fetcher.get(base_url.rstrip("/") + "/sitemap.xml")
    if not r.ok:
        errors.append(f"sitemap {start}: {r.error}")
        return out
    try:
        root = etree.fromstring(r.content, parser=etree.XMLParser(**_XML))
    except etree.XMLSyntaxError as e:
        errors.append(f"sitemap parse {start}: {e}")
        return out
    ns = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
    kind = re.sub(r"-?sitemap\d*\.xml.*$", "", start.rsplit("/", 1)[-1]) or None
    if root.tag == ns + "sitemapindex" and depth < 3:
        for sm in root.findall(f"{ns}sitemap"):
            loc = (sm.findtext(f"{ns}loc") or "").strip()
            if loc:
                out += sitemap(fetcher, base_url, errors, loc, depth + 1)
    else:
        for u in root.findall(f"{ns}url"):
            loc = (u.findtext(f"{ns}loc") or "").strip()
            if loc:
                out.append(Disc(normalize(loc), "sitemap", kind, norm_ts(u.findtext(f"{ns}lastmod"))))
    return out


def rss(fetcher, base_url, errors, feed_paths=("/feed/",)):
    out = []
    for fp in feed_paths:
        r = fetcher.get(base_url.rstrip("/") + fp)
        if not r.ok:
            errors.append(f"rss {fp}: {r.error}")
            continue
        try:
            root = etree.fromstring(r.content, parser=etree.XMLParser(**_XML))
        except etree.XMLSyntaxError as e:
            errors.append(f"rss parse {fp}: {e}")
            continue
        for it in root.iter("item"):
            link = (it.findtext("link") or "").strip()
            if link:
                out.append(Disc(normalize(link), "rss", "feed", None, it.findtext("title")))
    return out


SKIP_TYPES = ("attachment", "nav_menu_item", "wp_block", "wp_template", "wp_template_part",
              "wp_global_styles", "wp_navigation", "wp_font_family", "wp_font_face",
              "elementor_library", "elementor_snippet", "e-floating-buttons", "rm_content_editor")


def wp_rest(fetcher, base_url, errors, skip_types=SKIP_TYPES, per_page=100):
    """Enumerate every public post type via /wp-json/wp/v2/types (paginated), plus PDF media only.

    Returns (discoveries, {type: X-WP-Total}) so the audit can compare counts with sitemaps.
    """
    out, totals = [], {}
    api = base_url.rstrip("/") + "/wp-json/wp/v2"
    r = fetcher.get(api + "/types")
    if not r.ok:
        errors.append(f"wp_rest types: {r.error}")
        return out, totals
    try:
        types = json.loads(r.text)
    except ValueError:
        errors.append("wp_rest types: bad json")
        return out, totals
    bases = [(t, v["rest_base"]) for t, v in types.items() if t not in skip_types]
    bases.append(("pdf", "media?mime_type=application/pdf"))
    fields = "link,modified_gmt,type,title,slug,source_url,mime_type"
    for t, rb in bases:
        page, total, got = 1, None, 0
        while True:
            sep = "&" if "?" in rb else "?"
            rr = fetcher.get(f"{api}/{rb}{sep}per_page={per_page}&page={page}&_fields={fields}")
            if not rr.ok:
                if not (rr.status == 400 and page > 1):
                    errors.append(f"wp_rest {rb} p{page}: {rr.error}")
                break
            if total is None:
                total = int(rr.headers.get("x-wp-total", 0) or 0)
            try:
                items = json.loads(rr.text)
            except ValueError:
                errors.append(f"wp_rest {rb} p{page}: bad json")
                break
            got += len(items)
            for it in items:
                title = (it.get("title") or {}).get("rendered")
                if t == "pdf":
                    if it.get("source_url"):
                        out.append(Disc(normalize(it["source_url"]), "wp_rest", "pdf",
                                        norm_ts(it.get("modified_gmt")), title, it.get("mime_type")))
                elif it.get("link"):
                    out.append(Disc(normalize(it["link"]), "wp_rest", t, norm_ts(it.get("modified_gmt")), title))
            if len(items) < per_page or page >= int(rr.headers.get("x-wp-totalpages", 1) or 1):
                break
            page += 1
        totals[t] = total
        if total is not None and got != total:
            errors.append(f"wp_rest {t}: API reported {total} items but {got} were returned (hidden/private items?)")
    return out, totals
