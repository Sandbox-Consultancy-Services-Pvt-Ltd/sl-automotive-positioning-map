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
