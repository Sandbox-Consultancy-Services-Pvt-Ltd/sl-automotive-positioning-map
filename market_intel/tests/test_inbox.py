import pytest

from mi import inbox
from mi.config import load_registry

BASE = "sources:\n  - id: toyota_lk\n    name: Toyota Lanka\n    urls: [https://www.toyota.lk/]\n"

MESSY = """# my notes
https://www.tata.lk/
tata.lk
HTTP://TATA.LK/
https://www.tata.lk/cars/tiago?utm_source=x
https://tata.lk/docs/brochure.pdf
https://tata.lk/docs/brochure.pdf#page=2
contact: info@tata.lk
Ceylon Motors
ceylon  motors
Unknown Co
ftp://old.lk/file
http://192.168.1.4/admin
localhost:8000
-----
https://www.toyota.lk/models/
Toyota Lanka
"""


class FakeTavily:
    enabled = True

    def __init__(self):
        self.queries = []

    def search(self, q, max_results=5, exclude_domains=None, topic="general"):
        self.queries.append(q)
        if "Ceylon" in q:
            return [{"url": "https://www.facebook.com/ceylon", "title": "fb", "score": 0.9},
                    {"url": "https://www.ceylonmotors.lk/about", "title": "Ceylon Motors", "score": 0.5}]
        return [{"url": "https://random-blog.com/x", "title": "blog", "score": 0.9}]


@pytest.fixture
def reg(tmp_path):
    p = tmp_path / "sources.yaml"
    p.write_text(BASE, encoding="utf-8")
    return p, tmp_path


def test_parse_dedupes_and_ignores_junk():
    entries, st = inbox.parse(MESSY)
    urls = [v for k, v, _ in entries if k == "url"]
    names = [v for k, v, _ in entries if k == "name"]
    assert urls == ["https://www.tata.lk/", "https://www.tata.lk/cars/tiago?utm_source=x", "https://tata.lk/docs/brochure.pdf", "https://www.toyota.lk/models/"]
    assert names == ["Ceylon Motors", "Unknown Co", "Toyota Lanka"]            # 'ceylon  motors' is the same name; e-mail ignored
    assert st["duplicates"] == 4                                             # tata.lk, TATA.LK, #page=2 variant, 'ceylon  motors'
    reasons = {t: why for _, t, why in st["ignored"]}
    assert "unsupported link type ftp://" in reasons["ftp://old.lk/file"]
    assert {"http://192.168.1.4/admin", "localhost:8000", "-----"} <= set(reasons)


def test_sync_registers_only_what_is_needed_and_searches_each_name_once(reg):
    p, prof = reg
    t = FakeTavily()
    rep = inbox.sync(MESSY, p, prof, tavily=t)
    ids = [c["id"] for c in load_registry(p, prof)]
    assert ids == ["toyota_lk", "tata_lk", "ceylonmotors_lk"]                    # one source per site, none for junk
    tata = load_registry(p, prof)[1]
    assert tata["extra_urls"] == ["https://www.tata.lk/cars/tiago", "https://tata.lk/docs/brochure.pdf"]   # tracking param dropped, kept once
    assert len(t.queries) == 2                                                   # Ceylon + Unknown, never Toyota Lanka (already known)
    assert [n for n, _ in rep["unresolved"]] == ["Unknown Co"]
    assert rep["names_resolved"] == [("Ceylon Motors", "https://www.ceylonmotors.lk/")]
    assert "toyota_lk" in rep["known"] and "Toyota Lanka" in rep["known"]
    assert rep["new_urls"] == 3                                                  # 2 Tata pages + Toyota /models/ (a known site gets it as an extra)
    txt = inbox.format_report(rep)
    assert "needs a URL: 'Unknown Co'" in txt and "+ new source  tata_lk" in txt and "duplicate(s) ignored" in txt


def test_rerun_is_idempotent_and_spends_no_more_searches(reg):
    p, prof = reg
    t = FakeTavily()
    inbox.sync(MESSY, p, prof, tavily=t)
    before = p.read_text(encoding="utf-8")
    t2 = FakeTavily()
    rep = inbox.sync(MESSY, p, prof, tavily=t2)
    assert p.read_text(encoding="utf-8") == before
    assert rep["new_sources"] == [] and rep["new_urls"] == 0
    assert t2.queries == ["Unknown Co official website Sri Lanka"]              # only the still-unresolved name is retried


def test_names_without_tavily_key_are_listed_not_guessed(reg):
    p, prof = reg
    rep = inbox.sync("Ceylon Motors\nhttps://abc.lk/\n", p, prof, tavily=None)
    assert [c["id"] for c in load_registry(p, prof)] == ["toyota_lk", "abc_lk"]
    assert rep["unresolved"][0][0] == "Ceylon Motors" and "TAVILY_API_KEY" in rep["unresolved"][0][1]


def test_two_sites_with_same_default_name_do_not_corrupt_registry(reg):
    p, prof = reg
    inbox.sync("https://abc.lk/\nhttps://abc.com/\n", p, prof)
    assert [c["name"] for c in load_registry(p, prof)] == ["Toyota Lanka", "Abc", "abc.com"]


# ---------------- name + URL on one line, pages-only sites, Sri Lanka check for looked-up names
def test_name_before_url_becomes_the_source_name_and_clashing_labels_fall_back(reg):
    p, prof = reg
    inbox.sync("John Keells CG Auto  https://www.jkcg.example.lk/   # BYD\nDIMO https://dimo.example.lk/\nDIMO https://dimo2.example.lk/\nhttps://plain.lk/\n", p, prof)
    names = [c["name"] for c in load_registry(p, prof)]
    assert names == ["Toyota Lanka", "John Keells CG Auto", "DIMO", "Dimo2", "Plain"]       # 2nd 'DIMO' clashed -> name from its domain


def test_generic_first_subdomain_is_not_used_as_the_default_name(reg):
    p, prof = reg
    inbox.sync("https://cars.tatamotors.lk/\n", p, prof)
    assert [c["name"] for c in load_registry(p, prof)][-1] == "Tatamotors"


PORSCHE = """Eurocars  https://www.porsche.com/pap/_sri-lanka_/
https://www.porsche.com/pap/_sri-lanka_/models/macan/configure
https://www.porsche.com/pap/_sri-lanka_/models/cayenne/configure
"""


def test_site_listed_only_by_deep_links_is_collected_as_those_pages_only(reg):
    """A global site (porsche.com) must never be crawled whole because the list only names Sri Lanka pages."""
    p, prof = reg
    rep = inbox.sync(PORSCHE, p, prof)
    c = [x for x in load_registry(p, prof) if x["id"] == "porsche_com"][0]
    assert c["name"] == "Eurocars" and c["scope"] == "/pap/_sri-lanka_/"
    assert c["discovery"] == ["seeds"]                                           # no sitemap / WordPress / RSS crawl at all
    assert c["base_url"] == "https://www.porsche.com/pap/_sri-lanka_/" and len(c["extra_urls"]) == 2
    assert sorted(c["seed_urls"]) == sorted(c["extra_urls"] + c["urls"])
    assert "[only the listed pages]" in inbox.format_report(rep)
    again = inbox.sync(PORSCHE, p, prof)                                           # idempotent
    assert again["new_sources"] == [] and again["new_urls"] == 0 and "porsche_com" in again["known"]


def test_common_dir_of_pages():
    assert inbox._common_dir(["https://a.lk/x/y/a", "https://a.lk/x/y/b/c"]) == "/x/y/"
    assert inbox._common_dir(["https://a.lk/m/a", "https://a.lk/n/b"]) == "/"
    assert inbox._common_dir(["https://a.lk/only"]) == "/"


def test_bad_scope_is_rejected(tmp_path):
    from mi.config import RegistryError, build_source_cfg
    import pytest
    with pytest.raises(RegistryError, match="scope must be a path"):
        build_source_cfg({"id": "a_lk", "urls": ["https://a.lk/x"], "scope": "x/"})


class UsTavily(FakeTavily):
    """What a real search for the unidentified 'O'Reilly' would plausibly return."""
    def search(self, q, max_results=5, exclude_domains=None, topic="general"):
        self.queries.append(q)
        return [{"url": "https://www.oreillyauto.com/", "title": "O'Reilly Auto Parts", "score": 0.95, "content": "US auto parts retailer"}]


def test_name_lookup_never_accepts_a_non_sri_lankan_site(reg):
    p, prof = reg
    rep = inbox.sync("O'Reilly\n", p, prof, tavily=UsTavily())
    assert [c["id"] for c in load_registry(p, prof)] == ["toyota_lk"]                # nothing was added
    assert rep["unresolved"][0][0] == "O'Reilly" and "Sri Lankan" in rep["unresolved"][0][1] and "oreillyauto.com" in rep["unresolved"][0][1]


def test_name_lookup_accepts_when_page_text_says_sri_lanka_even_on_a_dot_com(reg):
    p, prof = reg

    class T(FakeTavily):
        def search(self, q, **kw):
            return [{"url": "https://www.brownsev.com/", "title": "Browns EV", "score": 0.5, "content": "Browns EV, electric vehicles in Sri Lanka"}]
    rep = inbox.sync("Browns EV\n", p, prof, tavily=T())
    assert [c["id"] for c in load_registry(p, prof)] == ["toyota_lk", "brownsev_com"] and rep["names_resolved"]


def test_pasted_column_headers_are_not_mistaken_for_company_names():
    entries, st = inbox.parse("Spec_Sheet_URL\nURL_List\nhttps://www.toyota.lk/vehicle-model/prius/\nCeylon Motors\nCitroën Sri Lanka\n")
    assert [(k, v) for k, v, _ in entries] == [("url", "https://www.toyota.lk/vehicle-model/prius/"), ("name", "Ceylon Motors"), ("name", "Citroën Sri Lanka")]
    assert [t for _, t, _ in st["ignored"]] == ["Spec_Sheet_URL", "URL_List"]
