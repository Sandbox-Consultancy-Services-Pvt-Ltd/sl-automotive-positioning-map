"""Polite HTTP fetcher: allowlist + SSRF check on every hop, robots.txt, rate limit, retry with backoff."""
import random
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urljoin
from urllib.robotparser import RobotFileParser

import httpx

from mi.safety import check_url, UnsafeURL, RateLimiter


@dataclass
class FetchResult:
    url: str
    status: int = 0
    content: bytes = b""
    headers: dict = field(default_factory=dict)
    final_url: str = ""
    error: str | None = None
    not_modified: bool = False
    attempts: int = 1

    @property
    def ok(self):
        return self.error is None and 200 <= self.status < 300

    @property
    def text(self):
        return self.content.decode("utf-8", errors="replace")


def _is_missing_file_error(r) -> bool:
    """Object-storage CDNs (S3, DigitalOcean Spaces, ...) answer 403 AccessDenied / NoSuchKey for ANY key that does not exist,
    including robots.txt. That is "no robots.txt" (RFC 9309: unavailable => no restrictions), not a ban."""
    body = (r.text or "")[:400]
    return "xml" in (r.headers.get("content-type") or "").lower() and ("<Code>AccessDenied</Code>" in body or "<Code>NoSuchKey</Code>" in body)


class Fetcher:
    def __init__(self, allowed_domains, user_agent="MarketIntelBot/0.1", min_delay=1.5, timeout=20.0,
                 retries=3, backoff=1.0, allow_private=False, respect_robots=True, transport=None,
                 max_bytes=60_000_000):
        self.allowed, self.ua = list(allowed_domains), user_agent
        self.timeout, self.retries, self.backoff = timeout, retries, backoff
        self.allow_private, self.respect_robots, self.max_bytes = allow_private, respect_robots, max_bytes
        self.limiter = RateLimiter(min_delay)
        self.client = httpx.Client(timeout=timeout, follow_redirects=False, transport=transport,
                                   headers={"User-Agent": user_agent, "Accept": "*/*"})
        self._robots: dict = {}
        self.request_count = 0
        self.on_request = None          # optional callback(url) before every HTTP request (live progress)

    def close(self):
        self.client.close()

    def _robots_ok(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        p = urlsplit(url)
        key = f"{p.scheme}://{p.netloc}"
        if key not in self._robots:
            rp = RobotFileParser()
            try:
                check_url(key + "/robots.txt", self.allowed, self.allow_private)
                self.limiter.wait(p.netloc)
                r = self.client.get(key + "/robots.txt")
                self.request_count += 1
                if r.status_code == 200:
                    rp.parse(r.text.splitlines())
                    self._robots[key] = rp
                    try:
                        cd = rp.crawl_delay(self.ua) or rp.crawl_delay("*")
                    except Exception:
                        cd = None
                    if cd:
                        self.limiter.set_host_delay(p.netloc, min(float(cd), 30.0))   # honour Crawl-delay (capped so one odd value cannot stall a run)
                elif r.status_code in (401, 403) and not _is_missing_file_error(r):
                    rp.disallow_all = True               # ambiguous denial (firewall, login wall): stay conservative
                    self._robots[key] = rp
                else:
                    self._robots[key] = None  # no robots.txt => allowed
            except Exception:
                self._robots[key] = None
        rp = self._robots[key]
        return True if rp is None else rp.can_fetch(self.ua, url)

    def get(self, url: str, etag: str | None = None, last_modified: str | None = None,
            method: str = "GET") -> FetchResult:
        res = FetchResult(url=url, final_url=url)
        try:
            check_url(url, self.allowed, self.allow_private)
            if not self._robots_ok(url):
                res.error = "blocked by robots.txt"
                return res
        except UnsafeURL as e:
            res.error = f"unsafe url: {e}"
            return res
        hdr = {}
        if etag:
            hdr["If-None-Match"] = etag
        if last_modified:
            hdr["If-Modified-Since"] = last_modified
        for attempt in range(1, self.retries + 1):
            res.attempts = attempt
            try:
                cur = url
                for _ in range(5):  # manual redirects so every hop is re-validated
                    check_url(cur, self.allowed, self.allow_private)
                    self.limiter.wait(urlsplit(cur).netloc)
                    self.request_count += 1
                    if self.on_request:
                        self.on_request(cur)
                    r = self.client.request(method, cur, headers=hdr)
                    if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                        cur = urljoin(cur, r.headers["location"])
                        continue
                    break
                else:
                    res.error = "too many redirects"
                    return res
                res.status, res.final_url = r.status_code, cur
                res.headers = {k.lower(): v for k, v in r.headers.items()}
                if r.status_code == 304:
                    res.not_modified, res.error = True, None
                    return res
                if len(r.content) > self.max_bytes:
                    res.error = "response too large"
                    return res
                res.content = r.content
                if r.status_code >= 500 or r.status_code == 429:
                    res.error = f"http {r.status_code}"
                    raise httpx.HTTPError(res.error)
                if r.status_code >= 400:
                    res.error = f"http {r.status_code}"  # 4xx is not retried
                    return res
                res.error = None
                return res
            except UnsafeURL as e:
                res.error = f"unsafe url: {e}"
                return res
            except (httpx.HTTPError, OSError) as e:
                res.error = res.error or f"{type(e).__name__}: {e}"
                if attempt < self.retries:
                    time.sleep(self.backoff * (2 ** (attempt - 1)) + random.uniform(0, self.backoff / 4))
        return res
