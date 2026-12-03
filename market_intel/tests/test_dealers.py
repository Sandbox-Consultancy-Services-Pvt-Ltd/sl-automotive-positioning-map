"""Resellers track: dealer parsers, volatile counters, one-row-per-dealer storage, pagination, seed + claims, cross-directory merge."""
import json

import httpx
import pytest

from conftest import cfg
from mi import dealer_extract as de, seed, tracks
from mi.config import RegistryError, build_source_cfg
from mi.datasets.dealers import curate_dealers, merge_dealers
from mi.db import connect
from mi.http import Fetcher
from mi.pipeline import Pipeline

HOST = "https://dir.example.test"


def card(shop_id, name, place, label="Car Sales", tel="0777 904702", views=28013):
    return (f'<a href="/shops/{name.replace(" ", "-")}-X/{shop_id}.htm"><div class="avdt-item row"><div class="item-info">'
            f'<div class="avdt-info"><div class="item-title">{name} </div><div class="item-cat sale"><span>{place}</span></div>'
            f'<div class="item-price black">{label}</div></div><div class="avdt-meta"><div class="meta-content"> Tel: {tel} </div>'
            f'<div class="user-option"><span class="tag">Views: {views}</span></div></div></div></div></a>')


def listing(cards, total=45, lo=1):
    return (f"<html><body><main><h4>Showing {lo} - {lo + len(cards) - 1} of {total} ads</h4>" + "".join(cards) + "</main></body></html>")


# ------------------------------------------------------------------ parsers and normalisation
def test_phone_normalisation():
    assert de.norm_phone("0777 904702") == "+94777904702"
    assert de.norm_phone("+94 112 999 555") == "+94112999555"
    assert de.norm_phone("0114 266 666") == "+94114266666"
    assert de.norm_phone("0773-566390") == "+94773566390"
    assert de.norm_phone("12345") is None and de.norm_phone(None) is None


def test_split_place():
    assert de.split_place("Mount Lavinia, Colombo") == ("Mount Lavinia", "Colombo")
    assert de.split_place("Kandy, Kandy") == ("Kandy", "Kandy")
    assert de.split_place("Anuradapura")[1] == "Anuradhapura"        # directory spelling -> official district


def test_autolanka_parser_and_views_scrubbed():
    html = listing([card(2987, "LUXURIQA AUTOMOBILE", "Mount Lavinia, Colombo"), card(2323, "TAMCO AUTO", "Dehiwala, Colombo", label="Motorbike Sales")])
    scrubbed = de.scrub(html)
    assert "Views" not in scrubbed
    recs = de.extract_dealers("autolanka", scrubbed, f"{HOST}/p1")
    assert [r.dealer_key for r in recs] == ["autolanka:2987", "autolanka:2323"]
    assert recs[0].town == "Mount Lavinia" and recs[0].district == "Colombo" and recs[0].phones == ["+94777904702"]
    assert [r.category for r in recs] == ["car_sales", "motorbike_3w"]
    assert "28013" not in de.payload(recs[0])                        # the volatile counter can never reach a record


def test_brandnew_label_is_not_claimed_authorised():
    recs = de.extract_dealers("autolanka", listing([card(1, "D.R Importers", "Pannipitiya, Colombo", label="Brandnew Dealers")]), "u")
    assert recs[0].category == "car_brandnew_listed"


def test_motorguide_jsonld_whole_category_on_one_page():
    items = [{"@type": "ListItem", "position": i, "item": {"@type": "LocalBusiness", "name": f"Dealer {i}", "url": f"https://ikman.lk/en/shops/dealer-{i}",
                                                           "telephone": "0719929201", "address": {"@type": "PostalAddress", "addressLocality": "Panadura"}}}
             for i in range(1, 4)]
    html = ('<html><script type="application/ld+json">' + json.dumps({"@type": "ItemList", "numberOfItems": 3, "itemListElement": items}) +
            '</script><script type="application/ld+json">{"@type":"BreadcrumbList"}</script></html>')
    recs = de.extract_dealers("motorguide", html, "u", {"default_category": "motorbike_3w"})
    assert [r.dealer_key for r in recs] == [f"motorguide:dealer-{i}" for i in (1, 2, 3)]
    assert recs[0].town == "Panadura" and recs[0].category == "motorbike_3w" and recs[0].phones == ["+94719929201"]


def test_gac_parser():
    html = ("<html><body><h3>main Dealers &amp; showrooms</h3>"
            "<h2>GAC Bambalapitiya </h2><p>No.342, Galle Road , Colombo 04</p><p>+94 112 999 555</p><a>View On map</a>"
            "<h2>GAC Kandy</h2><p>No, 140, Katugasthota Road, kandy</p><p>+94 71 6 528 528</p><a>View On map</a></body></html>")
    recs = de.extract_dealers("gac", html, "u")
    assert [r.name for r in recs] == ["GAC Bambalapitiya", "GAC Kandy"]
    assert recs[0].district == "Colombo" and recs[0].phones == ["+94112999555"] and recs[1].brands_stated == ["GAC"]


def test_unknown_parser_is_an_error():
    with pytest.raises(ValueError):
        de.extract_dealers("nope", "", "u")


# ------------------------------------------------------------------ registry validation
def test_dealer_source_needs_a_parser_and_never_runs_vehicle_detection():
    with pytest.raises(RegistryError, match="dealer_parser"):
        build_source_cfg({"id": "d1", "name": "D", "urls": [HOST + "/"], "extract": ["dealer"]})
    c = build_source_cfg({"id": "d1", "name": "D", "urls": [HOST + "/"], "extract": ["dealer"], "dealer_parser": "autolanka",
                          "paginate": {"template": HOST + "/?page={n}", "per_page": 20}})
    assert c["extractors"] == {"dealer": "dealer"} and c["discovery"] == ["paginate", "seeds"]     # no '*' => no vehicle auto-detection


def test_resellers_track_is_registered_and_separate():
    t = tracks.get("resellers")
    assert t.out == "datasets/resellers" and t.db != tracks.get("distributors").db


# ------------------------------------------------------------------ pipeline: pagination, one row per dealer, no churn
class Directory:
    """45 dealers over 3 pages of 20/20/5, served through a mock transport; `views` changes on every request like the real site."""

    def __init__(self):
        self.hits, self.views, self.names, self.crawl_delay = [], 1000, {i: f"Shop {i}" for i in range(1, 46)}, None

    def handler(self, req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nCrawl-delay: 4\n")
        self.hits.append(str(req.url))
        n = int(dict(req.url.params).get("page", 1))
        if n > 3:
            return httpx.Response(404)
        lo = (n - 1) * 20 + 1
        ids = range(lo, min(lo + 20, 46))
        self.views += 1
        return httpx.Response(200, text=listing([card(i, self.names[i], "Nugegoda, Colombo", views=self.views) for i in ids], 45, lo),
                              headers={"content-type": "text/html"})

    def fetcher(self):
        return Fetcher(["dir.example.test"], "TestBot", min_delay=0, retries=1, backoff=0, allow_private=True, transport=httpx.MockTransport(self.handler))


def dealer_cfg(**kw):
    return cfg(name="Dir", base_url=HOST + "/", allowed_domains=["dir.example.test"], discovery=["paginate", "seeds"], extractors={"dealer": "dealer"},
               dealer_parser="autolanka", default_category="car_sales", seed_urls=[HOST + "/shops?page=1"], exclude_patterns=[],
               paginate={"template": HOST + "/shops?page={n}", "count_regex": r"of ([\d,]+) ads", "per_page": 20, "max_pages": 50}, **kw)


def run(con, d, **kw):
    p = Pipeline(con, dealer_cfg(**kw), d.fetcher(), None, data_dir=".")
    p.run()
    return p


def test_pagination_from_site_total_and_every_dealer_stored(con):
    d = Directory()
    p = run(con, d)
    fetched = {u.split("page=")[1] for u in d.hits}
    assert fetched == {"1", "2", "3"}                                  # 45 ads / 20 per page = 3 pages, nothing requested past the last
    assert con.execute("SELECT COUNT(*) FROM dealers WHERE is_current=1").fetchone()[0] == 45       # ~20 per page: each insert must NOT retire the others
    assert p.expected_items == 45 and p.dealers_seen == 45


def test_rerun_with_changing_views_creates_no_new_versions(con):
    d = Directory()
    run(con, d)
    versions = con.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    rows = con.execute("SELECT COUNT(*) FROM dealers").fetchone()[0]
    con.execute("UPDATE source_pages SET last_fetched='2000-01-01T00:00:00Z'")        # force a re-fetch (periodic verify)
    run(con, d)
    assert d.views > 1000
    assert con.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == versions
    assert con.execute("SELECT COUNT(*) FROM dealers").fetchone()[0] == rows


def test_changed_dealer_gets_new_row_and_old_one_stops_being_current(con):
    d = Directory()
    run(con, d)
    d.names[7] = "Shop 7 Renamed"
    con.execute("UPDATE source_pages SET last_fetched='2000-01-01T00:00:00Z'")
    run(con, d)
    cur = con.execute("SELECT payload FROM dealers WHERE dealer_key='autolanka:7' AND is_current=1").fetchall()
    assert len(cur) == 1 and json.loads(cur[0][0])["name"] == "Shop 7 Renamed"
    assert con.execute("SELECT COUNT(*) FROM dealers WHERE dealer_key='autolanka:7'").fetchone()[0] == 2     # history kept
    assert con.execute("SELECT COUNT(*) FROM dealers WHERE is_current=1").fetchone()[0] == 45


def test_robots_crawl_delay_is_honoured():
    d = Directory()
    d.crawl_delay = 4
    f = d.fetcher()
    f.limiter.wait = lambda host: None      # the test checks what was learned from robots.txt, it must not really sleep
    f.get(HOST + "/shops?page=1")
    assert f.limiter._host_delay.get("dir.example.test") == 4.0
    f.close()


def test_no_vehicle_records_from_listing_pages(con):
    d = Directory()
    run(con, d)
    assert con.execute("SELECT COUNT(*) FROM extracted_records").fetchone()[0] == 0


# ------------------------------------------------------------------ merge across directories
def row(src, key, name, town, phones="", cat="car_sales", status="listed"):
    return {"source_id": src, "dealer_key": key, "name": name, "branch": "", "town": town, "district": "Colombo", "address": "", "phones": phones,
            "brands_stated": "", "category": cat, "website": "", "listing_url": f"https://{src}/{key}", "source_url": "", "status": status, "observed_at": ""}


def test_merge_same_dealer_across_sources_but_branches_stay_apart():
    rows = [row("autolanka", "a1", "Euro Motors (Pvt) Ltd", "Nugegoda", "+94773951679"),
            row("manual", "s1", "Euro Motors", "Nugegoda", "+94773951679", status="seed_manual"),
            row("motorguide", "m1", "Deen TVS", "Panadura"), row("motorguide", "m2", "Deen TVS", "Moratuwa")]
    merged = merge_dealers(rows)
    by = {(m["name"], m["town"]): m for m in merged}
    assert len(merged) == 3                                           # Euro Motors merged; the two Deen TVS branches are different towns
    assert by[("Euro Motors (Pvt) Ltd", "Nugegoda")]["n_sources"] == 2
    assert by[("Euro Motors (Pvt) Ltd", "Nugegoda")]["statuses"] == "listed;seed_manual"


def test_merge_without_town_needs_a_shared_phone():
    rows = [row("a", "1", "Sunrise Cabs", "", "+94777810341"), row("b", "2", "Sunrise Cabs", "", "+94777810341"), row("c", "3", "Sunrise Cabs", "", "+94700000000")]
    assert len(merge_dealers(rows)) == 2


# ------------------------------------------------------------------ seed sheet + brand claims
def test_seed_dealers_and_claims():
    sheet = [{"Reseller name": "Minu Warsha Motors", "Town": "Kottawa", "District": "Colombo", "Brands (as stated)": "Bajaj, TVS, Hero Honda",
              "Category": "Motorbikes / three-wheelers", "Phone": None, "Status": "Directory listing, unverified", "Source link": "https://motorguide.lk/x",
              "Date checked": "2026-12-03"},
             {"Reseller name": "Deen TVS", "Town": "Panadura", "District": "Kalutara", "Brands (as stated)": "TVS (from name)",
              "Category": "Motorbikes / three-wheelers", "Phone": None, "Status": "Directory listing, unverified", "Source link": "u", "Date checked": "x"},
             {"Reseller name": "Deen TVS", "Town": "Panadura", "District": "Kalutara", "Brands (as stated)": None, "Category": "Cars", "Phone": "",
              "Status": "Distributor's own site", "Source link": "u", "Date checked": "x"}]
    out = seed.seed_dealers(sheet, ["Bajaj", "TVS", "Hero", "Honda"])
    assert len(out) == 3                                              # the same name+town twice is kept twice, never dropped
    assert out[0][0].brands_stated == ["Bajaj", "TVS", "Hero", "Honda"] or set(out[0][0].brands_stated) >= {"Bajaj", "TVS"}
    assert out[0][1] == "seed_manual" and out[2][1] == "seed_official"
    assert len({r.dealer_key for r, _, _ in out}) == 3


def test_claims_are_cross_checked_not_trusted():
    by_brand = {"hyundai": {"hyundaisrilanka_lk"}, "bmw": {"prestige_lk"}, "tvs": {"abans_x"}}
    names = {"hyundaisrilanka_lk": {"abans", "hyundaisrilanka"}, "prestige_lk": {"prestige"}, "abans_x": {"abans"}, "tvslanka": {"tvs"}}
    claims = [{"Brand": "Hyundai", "Distributor (see distributor tab for status)": "Abans Auto"},
              {"Brand": "BMW", "Distributor (see distributor tab for status)": "Mels Automobiles / Prestige (check)"},
              {"Brand": "TVS", "Distributor (see distributor tab for status)": "TVS Lanka"},
              {"Brand": "Audi", "Distributor (see distributor tab for status)": "Drive One"}]
    st = {c["brand"]: c["status"] for c in seed.verify_claims(claims, by_brand, names)}
    assert st == {"Hyundai": "agreed", "BMW": "conflict", "TVS": "unlinked", "Audi": "unverified"}   # BMW: the sheet itself flags it; TVS: found on another site
    # a brand site whose name does not match the distributor is NOT a conflict: it is 'unlinked' until its own text names the distributor
    by2, names2 = {"mercedes": {"mercedes_benz_lk"}}, {"mercedes_benz_lk": {"mercedes", "benz"}}
    c2 = [{"Brand": "Mercedes", "Distributor (see distributor tab for status)": "DIMO"}]
    assert seed.verify_claims(c2, by2, names2)[0]["status"] == "unlinked"
    assert seed.verify_claims(c2, by2, names2, site_text=lambda s: "Mercedes-Benz Sri Lanka | A DIMO company")[0]["status"] == "agreed"
    assert seed.verify_claims(c2, by2, names2, site_text=lambda s: "Dimona holidays")[0]["status"] == "unlinked"     # whole words only


def test_seed_end_to_end_and_publish_shard(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Resellers"
    ws.append(["Reseller name", "Town", "District", "Brands (as stated)", "Category", "Phone", "Status", "Source link", "Date checked"])
    ws.append(["GAC Kandy", "Kandy", "Kandy", "GAC", "Cars", "+94 71 6 528 528", "Distributor's own site", "https://gacsrilanka.com/dealership-details/", "2026-12-03"])
    b = wb.create_sheet("Brands")
    b.append(["Brand", "Distributor (see distributor tab for status)"])
    b.append(["GAC", "Automobile Technologies"])
    x = tmp_path / "s.xlsx"
    wb.save(x)
    con = connect(tmp_path / "t.sqlite")
    info = seed.run_seed(con, str(x), tmp_path / "no_distributors_here", [])
    assert info["dealers_in_sheet"] == 1 and info["claims"] == {"unverified": 1}
    rows = curate_dealers(con, {con.execute("SELECT id FROM sources").fetchone()[0]: seed.SEED_SOURCE_ID})
    assert rows[0]["phones"] == "+94716528528" and rows[0]["status"] == "seed_official"
    assert seed.run_seed(con, str(x), tmp_path / "no_distributors_here", [])["dealers_new_or_changed"] == 0        # idempotent


# ------------------------------------------------------------------ review fixes
def test_phones_two_numbers_extensions_and_foreign():
    assert de.phones_in("Tel: 0112716611 0777123456") == ["+94112716611", "+94777123456"]       # two numbers in one run must both survive
    assert de.phones_in("Tel: 0777 002 662 0777 354 486") == ["+94777002662", "+94777354486"]
    assert de.phones_in("Tel: 0113 082 990-5,") == ["+94113082990"]                              # extension dropped, number kept
    assert de.phones_in("Tel: 0112 565 265 - 79") == ["+94112565265"]
    assert de.phones_in("Tel: 776 556 550") == ["+94776556550"]                                  # directory dropped the leading 0
    assert de.phones_in("Tel: +8618560022672") == []                                             # foreign number: skipped, never mangled into +94


def test_zero_padded_town_merges():
    rows = [row("a", "1", "Bavarian Motors", "Colombo 05", "+94777770777"), row("b", "2", "Bavarian Motors (Pvt) Ltd", "Colombo 5", "+94777770777")]
    assert len(merge_dealers(rows)) == 1


def test_page_version_depends_only_on_the_dealers_not_on_page_noise(con):
    d = Directory()
    orig = d.handler

    def noisy(req):                                    # a rotating ad id outside the dealer cards, like MotorGuide's ad slots
        r = orig(req)
        if req.url.path != "/robots.txt":
            d.views += 1
            return httpx.Response(200, text=r.text.replace("</main>", f"<div id='ad-{d.views}'>ad slot {d.views}</div></main>"), headers=r.headers)
        return r
    d.handler = noisy
    run(con, d)
    versions = con.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    con.execute("UPDATE source_pages SET last_fetched='2000-01-01T00:00:00Z'")
    run(con, d)
    assert con.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == versions
