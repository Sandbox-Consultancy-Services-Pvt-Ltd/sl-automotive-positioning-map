"""SSRF guard, domain allowlist, per-host rate limiting."""
import ipaddress
import socket
import threading
import time
from urllib.parse import urlsplit


class UnsafeURL(Exception):
    pass


def host_allowed(host: str, allowed: list[str]) -> bool:
    host = host.lower()
    return any(host == d or host.endswith("." + d) for d in allowed)


def check_url(url: str, allowed_domains: list[str], allow_private: bool = False) -> None:
    p = urlsplit(url)
    if p.scheme not in ("http", "https"):
        raise UnsafeURL(f"scheme not allowed: {p.scheme}")
    host = p.hostname
    if not host:
        raise UnsafeURL("no host")
    if not host_allowed(host, allowed_domains):
        raise UnsafeURL(f"domain not approved: {host}")
    if allow_private:  # tests / local fixtures only
        return
    try:
        infos = socket.getaddrinfo(host, p.port or (443 if p.scheme == "https" else 80),
                                   proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise UnsafeURL(f"dns failure: {e}")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                or ip.is_reserved or ip.is_unspecified):
            raise UnsafeURL(f"{host} resolves to non-public address {ip}")


class RateLimiter:
    """Minimum delay between requests to the same host (thread-safe)."""

    def __init__(self, min_delay: float):
        self.min_delay, self._last, self._lock = min_delay, {}, threading.Lock()
        self._host_delay: dict = {}

    def set_host_delay(self, host: str, seconds: float) -> None:
        """A site's own robots.txt Crawl-delay: never go faster than it asks (a larger configured delay still wins)."""
        with self._lock:
            self._host_delay[host] = max(float(seconds), self._host_delay.get(host, 0.0))

    def wait(self, host: str) -> None:
        with self._lock:
            now = time.monotonic()
            nxt = self._last.get(host, 0) + max(self.min_delay, self._host_delay.get(host, 0.0))
            sleep = max(0.0, nxt - now)
            self._last[host] = now + sleep
        if sleep:
            time.sleep(sleep)
