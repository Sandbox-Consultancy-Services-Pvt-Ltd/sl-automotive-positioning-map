import json
import sys
from pathlib import Path

import pymupdf
import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mi.config import DEFAULTS  # noqa: E402
from mi.db import connect  # noqa: E402
from mi.http import Fetcher  # noqa: E402

HOST = "https://shop.example.test"


def make_pdf(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    data = doc.tobytes()
    doc.close()
    return data


def page_html(title, body, menu="Home | Models | Contact"):
    return (f"<html><head><title>{title} - Shop</title></head><body>"
            f"<header><nav>{menu}</nav></header><main><h1>{title}</h1><p>{body}</p>"
            f"<p>Padding text so the page is clearly longer than the minimum character threshold for real content, "
            f"including engine details and other descriptive information about {title}.</p></main>"
            f"<footer>Copyright footer</footer></body></html>")


class FakeSite:
    """In-memory website served through httpx.MockTransport. Mutate .pages / .lastmod between runs."""

    def __init__(self):
        self.pages = {}      # path -> html
        self.lastmod = {}    # path -> iso
        self.pdfs = {}       # path -> bytes
        self.fail = {}       # path -> 'timeout' | status int
        self.hits = []       # every non-meta GET path
        self.heads = []      # HEAD requests (cheap file checks)
        self.rest_total = None

    def sitemap_xml(self):
        urls = "".join(f"<url><loc>{HOST}{p}</loc><lastmod>{self.lastmod.get(p, '2026-01-01T00:00:00+00:00')}</lastmod></url>"
                       for p in self.pages)
        return f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>'

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        q = request.url.query.decode()
        if path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /wp-admin/\n")
        if path == "/sitemap_index.xml":
            return httpx.Response(200, content=(
                '<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                f"<sitemap><loc>{HOST}/page-sitemap.xml</loc></sitemap></sitemapindex>").encode())
        if path == "/page-sitemap.xml":
            return httpx.Response(200, content=self.sitemap_xml().encode())
        if path in ("/wp-json/wp/v2/types", "/feed/"):
            return httpx.Response(404)
        if request.method == "HEAD":
            self.heads.append(path)
        else:
            self.hits.append(path)
        mode = self.fail.get(path)
        if mode == "timeout":
            raise httpx.ConnectTimeout("simulated timeout")
        if isinstance(mode, int):
            return httpx.Response(mode)
        if path in self.pdfs:
            return httpx.Response(200, content=self.pdfs[path], headers={"content-type": "application/pdf",
                                                                         "content-length": str(len(self.pdfs[path]))})
        if path in self.pages:
            return httpx.Response(200, text=self.pages[path], headers={"content-type": "text/html; charset=utf-8"})
        return httpx.Response(404)

    def fetcher(self):
        return Fetcher(["shop.example.test"], "TestBot", min_delay=0, retries=3, backoff=0, allow_private=True,
                       transport=httpx.MockTransport(self.handler))


def cfg(**kw):
    c = {**DEFAULTS, "name": "Fake Shop", "base_url": HOST + "/", "allowed_domains": ["shop.example.test"],
         "discovery": ["sitemap"], "company": "Fake Shop", "brand": "Fake", "min_delay": 0,
         "category_by_kind": {"page": "general"},
         "category_rules": [{"pattern": "^/models/", "category": "vehicle"}],
         "extractors": {"vehicle": "vehicle"}, "exclude_patterns": [r"/login"]}
    c.update(kw)
    return c


@pytest.fixture
def site():
    s = FakeSite()
    s.pages = {
        "/": page_html("Home", "Welcome to the shop"),
        "/models/zeta/": page_html("ZETA", "A compact hybrid SUV with a 1,198cc engine and 140nm @ 4000rpm Max torque, 36L Fuel Tank. "
                                    '<a href="/files/zeta.pdf">Brochure</a>'),
        "/about/": page_html("About", "We sell cars"),
        "/login/": page_html("Login", "secret"),
    }
    s.pdfs = {"/files/zeta.pdf": make_pdf("ZETA brochure version one")}
    return s


@pytest.fixture
def con(tmp_path):
    return connect(tmp_path / "t.sqlite")


@pytest.fixture(autouse=True)
def _hermetic_env(monkeypatch):
    """No test may see a real API key or read the developer's .env: cli.main() calls load_env(), which would otherwise
    enable Tavily and send fake-site URLs to the real API (spending credits)."""
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    import mi.cli
    monkeypatch.setattr(mi.cli, "load_env", lambda: None)


@pytest.fixture(autouse=True, scope="session")
def _real_registries_are_never_modified():
    """Safety net: no test may change the developers' real registries (sources.yaml, manufacturers.yaml) or inbox lists."""
    import hashlib
    root = Path(__file__).resolve().parents[1]
    files = [root / n for n in ("sources.yaml", "manufacturers.yaml", "inbox.txt", "inbox_manufacturers.txt")]
    snap = lambda: {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in files if f.exists()}
    before = snap()
    yield
    assert snap() == before, "a test modified a real registry/inbox file: " + ", ".join(k for k in before if snap().get(k) != before[k])
