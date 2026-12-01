"""URL normalisation: one canonical form per resource; tracking params dropped, meaningful ones kept."""
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

TRACKING_PREFIXES = ("utm_",)
TRACKING_KEYS = {"fbclid", "gclid", "msclkid", "mc_cid", "mc_eid", "_ga", "_gl", "igshid", "ref_src", "padid"}   # padid: global.toyota "from" tracking


def normalize(url: str, base: str | None = None) -> str:
    from urllib.parse import urljoin
    if base:
        url = urljoin(base, url)
    p = urlsplit(url.strip())
    scheme = p.scheme.lower()
    host = (p.hostname or "").lower()
    port = p.port
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        host = f"{host}:{port}"
    path = p.path or "/"
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
         if k.lower() not in TRACKING_KEYS and not k.lower().startswith(TRACKING_PREFIXES)]
    q.sort()
    return urlunsplit((scheme, host, path, urlencode(q), ""))
