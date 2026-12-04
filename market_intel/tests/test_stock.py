"""Dealer stock (what a reseller sells): parsers, pipeline versioning, delisting, caps, QA. No network: a mock ikman."""
import json
from pathlib import Path

import httpx
import pytest

from conftest import cfg
from mi import stock_extract as se
from mi.config import RegistryError, build_source_cfg
from mi.db import connect
from mi.http import Fetcher
from mi.pipeline import Pipeline

FIX = Path(__file__).parent / "fixtures"
HOST = "https://ikman.lk"


@pytest.fixture
def con():
    return connect(":memory:")


# ------------------------------------------------------------------ parsers (real, trimmed ikman pages)
def test_shop_page_real_fixture():
    html = (FIX / "ikman_shop.html").read_text(encoding="utf-8")
    assert se.page_counts(html) == (1, 20, 20)
    recs = se.parse_ikman_shop(html, "ikman:abeyweera-company", "https://ikman.lk/en/shops/abeyweera-company")
    assert len(recs) == 20 and len({r.ad_id for r in recs}) == 20            # the 2 pinned ads appear twice on the page: one row per ad
    r = next(x for x in recs if x.ad_id == "nissan-clipper-2024-for-sale-gampaha-38")
    assert (r.brand, r.year, r.condition, r.mileage_km, r.engine_cc, r.price_lkr, r.town, r.category) == \
           ("Nissan", 2024, "used", 14785, 660, 7690000, "Gampaha", "Vans")
    assert r.ad_url == "https://ikman.lk/en/ad/nissan-clipper-2024-for-sale-gampaha-38"
    assert next(x for x in recs if "wagon-r-fx" in x.ad_id).body_type == "Hatchback"


def test_ad_page_real_fixture():
    d = se.parse_ikman_ad((FIX / "ikman_ad.html").read_text(encoding="utf-8"))
    assert (d["brand"], d["model"], d["trim"], d["year"], d["mileage_km"], d["engine_cc"], d["condition"]) == \
           ("Suzuki", "Every", "Join/2025/Push /AT", 2025, 9500, 660, "used")
    assert d["detail_price_lkr"] == 8090000 and d["posted_text"].startswith("02 Dec")


def test_price_and_detail_line_parsing():
    assert se.parse_price("Rs 7,190,000") == (7190000, "Rs 7,190,000")
    assert se.parse_price("Negotiable") == (None, "Negotiable")
    assert se.parse_price("") == (None, None)
    assert se.parse_details("0 km | Brand New | 660 cc") == {"mileage_km": 0, "condition": "new", "engine_cc": 660}
    assert se.parse_details("8,310 km | Hatchback | Reconditioned") == {"mileage_km": 8310, "body_type": "Hatchback", "condition": "reconditioned"}


def test_brand_from_title_is_a_closed_list():
    assert se.brand_from_title("Toyota Aqua 2016") == "Toyota"
    assert se.brand_from_title("Mercedes Benz C200") == "Mercedes-Benz"
    assert se.brand_from_title("Totally Unknown Thing 2020") is None          # never guessed


def test_qa_rules():
    base = dict(ad_id="a", dealer_key="d", title="Toyota Aqua 2016", ad_url="u", source_url="s")
    ok = se.StockRecord(**base, brand="Toyota", price_lkr=5_000_000, condition="used", mileage_km=1000, year=2016)
    assert se.qa(ok) == (None, [])
    assert se.qa(se.StockRecord(**base, price_lkr=50))[0].startswith("implausible price")
    _, f = se.qa(se.StockRecord(**base, brand="Toyota", condition="new", mileage_km=9000))
    assert "new_with_mileage" in f
    _, f = se.qa(se.StockRecord(**base, brand="Toyota", condition="used", mileage_km=0))
    assert "used_with_zero_km" in f
    _, f = se.qa(se.StockRecord(**base, engine_cc=99999, year=1700))
    assert {"engine_cc_out_of_range", "year_out_of_range", "brand_unknown"} <= set(f)


# ------------------------------------------------------------------ mock ikman
def li(aid, title, price="Rs 7,000,000", det="1,000 km | Used | 660 cc", where="Gampaha, Vans"):
    return (f'<li><a class="card-link--a gtm-ad-item" href="/en/ad/{aid}" data-testid="ad-card-link" title="{title}"><div><h2 class="title--a">{title}</h2>'
            f'<div class="details--a">{det}</div><div class="description--a">{where}</div><span>{price}</span></div></a></li>')


def ad_html(brand="Suzuki", model="Every", price="Rs 7,000,000"):
    def lab(k, v):
        return f'<div class="row"><div class="word-break--x label--y">{k}:</div><div class="val">{v}</div></div>'
    return (f"<html><body><h1>ad</h1><div>1479 views</div><div>{price}</div>{lab('Brand', brand)}{lab('Model', model)}{lab('Trim / Edition', 'Join')}"
            f"{lab('Year', '2025')}{lab('Fuel type', 'Petrol')}{lab('Transmission', 'Automatic')}<div>Posted on 02 Dec 8:31 pm , Gampaha</div></body></html>")


class Ikman:
    """Shop `shop-a` has 25 ads over two pages (20 + 5); `shop-b` has 2; `shop-gone` is a 404."""

    def __init__(self, n=25):
        self.ads = {f"suzuki-every-{i}": dict(title=f"Suzuki Every 2025 #{i}", price="Rs 7,000,000") for i in range(1, n + 1)}
        self.shop_b = {"toyota-aqua-1": dict(title="Toyota Aqua 2016", price="Negotiable")}
        self.hits, self.fail_page2, self.views = [], False, 1

    def shop(self, ads, page):
        ids = list(ads)[(page - 1) * 20: page * 20]
        lo = (page - 1) * 20 + 1
        self.views += 1
        return (f"<html><body><div>All ads from Shop ({lo}-{lo + len(ids) - 1} of {len(ads)})</div><span>{self.views} views</span><ul>"
                + "".join(li(a, ads[a]["title"], ads[a]["price"]) for a in ids) + "</ul></body></html>")

    def handler(self, req: httpx.Request) -> httpx.Response:
        path, params = req.url.path, dict(req.url.params)
        if path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /*?*sort=*\n")
        self.hits.append(str(req.url))
        h = {"content-type": "text/html"}
        if path == "/en/shops/shop-a":
            page = int(params.get("page", 1))
            if page == 2 and self.fail_page2:
                return httpx.Response(500)
            return httpx.Response(200, text=self.shop(self.ads, page), headers=h)
        if path == "/en/shops/shop-b":
            return httpx.Response(200, text=self.shop(self.shop_b, 1), headers=h)
        if path.startswith("/en/ad/"):
            aid = path.rsplit("/", 1)[-1]
            src = self.ads.get(aid) or self.shop_b.get(aid)
            return httpx.Response(200, text=ad_html(price=src["price"] if src else "Rs 1"), headers=h)
        return httpx.Response(404)

    def fetcher(self):
        return Fetcher(["ikman.lk"], "TestBot", min_delay=0, retries=1, backoff=0, allow_private=True, transport=httpx.MockTransport(self.handler))


def seed_dealers(con, *slugs):
    con.execute("INSERT OR IGNORE INTO sources(name,base_url,source_type,enabled) VALUES('Dir','https://motorguide.lk/','marketplace',1)")
    sid = con.execute("SELECT id FROM sources WHERE name='Dir'").fetchone()[0]
    for s in slugs:
        con.execute("INSERT INTO dealers(source_id,dealer_key,payload,source_url,status,content_hash,is_current) VALUES(?,?,?,?, 'listed',?,1)",
                    (sid, f"motorguide:{s}", json.dumps({"name": s, "listing_url": f"https://ikman.lk/en/shops/{s}"}), "x", s))


def stock_cfg(**kw):
    kw.setdefault("detail_cap", 1500)
    return cfg(name="Stock", base_url=HOST + "/en/shops", allowed_domains=["ikman.lk"], discovery=["dealer_pages"], extractors={"stock": "stock"},
               stock_parser="ikman_shop", stock_from="ikman.lk", exclude_patterns=[], seed_urls=[], **kw)


def run(con, d, **kw):
    p = Pipeline(con, stock_cfg(**kw), d.fetcher(), None, data_dir=".")
    p.run()
    return p


def force_refetch(con):
    con.execute("UPDATE source_pages SET last_fetched='2000-01-01T00:00:00Z'")


def current(con, key=None):
    q = "SELECT * FROM dealer_stock WHERE is_current=1" + (" AND dealer_key=?" if key else "")
    return con.execute(q, (key,) if key else ()).fetchall()


# ------------------------------------------------------------------ pipeline
def test_every_ad_read_across_pages_and_details_filled(con):
    seed_dealers(con, "shop-a", "shop-b")
    d = Ikman()
    run(con, d)
    assert len(current(con, "ikman:shop-a")) == 25 and len(current(con, "ikman:shop-b")) == 1       # 25 ads = 2 pages, all stored
    p = json.loads(current(con, "ikman:shop-a")[0]["payload"])
    assert (p["brand"], p["model"], p["fuel"], p["transmission"], p["detail_fetched"]) == ("Suzuki", "Every", "Petrol", "Automatic", True)
    b = json.loads(current(con, "ikman:shop-b")[0]["payload"])
    assert b["price_lkr"] is None and b["price_text"] == "Negotiable"                                 # never a made-up price
    assert not any("robots" in str(x) for x in d.hits)


def test_rerun_creates_no_versions_and_no_detail_requests(con):
    seed_dealers(con, "shop-a", "shop-b")
    d = Ikman()
    run(con, d)
    rows, docs = con.execute("SELECT COUNT(*) FROM dealer_stock").fetchone()[0], con.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    d.hits.clear()
    force_refetch(con)
    run(con, d)
    assert d.views > 3                                                                                # the page counter changed ...
    assert con.execute("SELECT COUNT(*) FROM dealer_stock").fetchone()[0] == rows                    # ... and nothing else did
    assert con.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == docs
    assert not [u for u in d.hits if "/en/ad/" in u]                                                  # ad pages are opened once, for new ads only


def test_price_change_is_a_new_version_and_keeps_details(con):
    seed_dealers(con, "shop-a")
    d = Ikman()
    run(con, d)
    d.ads["suzuki-every-3"]["price"] = "Rs 6,500,000"
    force_refetch(con)
    run(con, d)
    rows = con.execute("SELECT * FROM dealer_stock WHERE ad_id='suzuki-every-3' ORDER BY id").fetchall()
    assert len(rows) == 2 and [r["is_current"] for r in rows] == [0, 1]
    new = json.loads(rows[1]["payload"])
    assert new["price_lkr"] == 6500000 and new["brand"] == "Suzuki" and new["detail_fetched"] is True
    assert rows[1]["first_seen"] == rows[0]["first_seen"]


def test_missing_ad_is_delisted_only_after_a_complete_read(con):
    seed_dealers(con, "shop-a")
    d = Ikman()
    run(con, d)
    gone = d.ads.pop("suzuki-every-24")
    force_refetch(con)
    d.fail_page2 = True                                   # page 2 unreadable: the shop's total is not reached
    run(con, d)
    assert con.execute("SELECT status FROM dealer_stock WHERE ad_id='suzuki-every-24' AND is_current=1").fetchone()[0] == "listed"
    d.fail_page2 = False
    force_refetch(con)
    run(con, d)
    r = con.execute("SELECT status, delisted_at FROM dealer_stock WHERE ad_id='suzuki-every-24' AND is_current=1").fetchone()
    assert r["status"] == "delisted" and r["delisted_at"] and gone
    assert con.execute("SELECT COUNT(*) FROM dealer_stock WHERE dealer_key='ikman:shop-a' AND status='listed' AND is_current=1").fetchone()[0] == 24


def test_relisted_ad_is_listed_again(con):
    seed_dealers(con, "shop-a")
    d = Ikman()
    run(con, d)
    saved = d.ads.pop("suzuki-every-25")
    force_refetch(con)
    run(con, d)
    d.ads["suzuki-every-25"] = saved
    force_refetch(con)
    run(con, d)
    assert con.execute("SELECT status FROM dealer_stock WHERE ad_id='suzuki-every-25' AND is_current=1").fetchone()[0] == "listed"


def test_detail_cap_per_run_and_resumes_next_run(con):
    seed_dealers(con, "shop-a")
    d = Ikman()
    run(con, d, detail_cap=10)
    assert con.execute("SELECT COUNT(*) FROM dealer_stock WHERE detail_done=1").fetchone()[0] == 10
    assert len(current(con)) == 25                                                                    # the cards are all there regardless
    force_refetch(con)
    run(con, d, detail_cap=10)
    assert con.execute("SELECT COUNT(*) FROM dealer_stock WHERE detail_done=1").fetchone()[0] == 20


def test_gone_shop_delists_and_marks_dealer(con):
    seed_dealers(con, "shop-a", "shop-gone")
    d = Ikman()
    run(con, d)
    con.execute("INSERT INTO dealer_stock(source_id,dealer_key,ad_id,payload,ad_url,source_url,content_hash) "
                "SELECT source_id,'ikman:shop-gone','old-ad',payload,ad_url,source_url,'h' FROM dealer_stock LIMIT 1")
    force_refetch(con)
    run(con, d)
    assert con.execute("SELECT status FROM dealer_stock WHERE ad_id='old-ad'").fetchone()[0] == "delisted"
    assert con.execute("SELECT status FROM dealers WHERE dealer_key='motorguide:shop-gone'").fetchone()[0] == "shop_gone"
    assert con.execute("SELECT status FROM dealers WHERE dealer_key='motorguide:shop-a'").fetchone()[0] == "listed"


def test_implausible_price_is_rejected_with_reason(con):
    seed_dealers(con, "shop-a")
    d = Ikman(n=3)
    d.ads["suzuki-every-2"]["price"] = "Rs 12,345"
    run(con, d)
    assert len(current(con)) == 2
    r = con.execute("SELECT reason FROM qa_rejects WHERE dataset='dealer_stock'").fetchall()
    assert len(r) == 1 and "implausible price" in r[0][0]


def test_dealer_pages_discovery_only_takes_the_stock_host(con):
    seed_dealers(con, "shop-a")
    con.execute("INSERT INTO dealers(source_id,dealer_key,payload,source_url,content_hash,is_current) VALUES(1,'x:1',?, 'x','h2',1)",
                (json.dumps({"listing_url": "https://www.auto-lanka.com/shops/x/1.htm"}),))
    from mi.discover import dealer_pages
    assert [d.url for d in dealer_pages(con, "ikman.lk")] == ["https://ikman.lk/en/shops/shop-a"]


# ------------------------------------------------------------------ registry
def test_stock_source_needs_parser_and_host():
    e = {"id": "s1", "name": "S", "urls": ["https://ikman.lk/en/shops"], "extract": ["stock"]}
    with pytest.raises(RegistryError, match="stock_parser"):
        build_source_cfg(e)
    c = build_source_cfg({**e, "stock_parser": "ikman_shop", "stock_from": "ikman.lk"})
    assert c["extractors"] == {"stock": "stock"} and c["discovery"] == ["dealer_pages"] and c["seed_urls"] == [] and c["detail_cap"] == 1500


# ------------------------------------------------------------------ published tables + dealer profile
def test_publish_stock_shard_and_profile(con, tmp_path):
    from mi.datasets import publish
    from mi.datasets.stock import attach_stock, curate_stock
    seed_dealers(con, "shop-a", "shop-b")
    run(con, Ikman())
    rows = curate_stock(con, {con.execute("SELECT id FROM sources WHERE name='Stock'").fetchone()[0]: "ikman_dealer_stock"})
    assert len(rows) == 26 and all(r["source_id"] == "ikman_dealer_stock" for r in rows)
    assert {r["detail_fetched"] for r in rows} == {"true"} and {r["status"] for r in rows} == {"listed"}
    merged = [{"dealer_group_key": "shop-a", "name": "Shop A", "town": "Gampaha", "district": "Gampaha", "listing_urls": "https://ikman.lk/en/shops/shop-a"},
              {"dealer_group_key": "shop-b", "name": "Shop B", "town": "", "district": "", "listing_urls": "https://ikman.lk/en/shops/shop-b"},
              {"dealer_group_key": "auto-lanka-x", "name": "X", "town": "", "district": "", "listing_urls": "https://www.auto-lanka.com/shops/x/1.htm"}]
    merged, prof = attach_stock(merged, rows)
    a = next(p for p in prof if p["dealer_group_key"] == "shop-a")
    assert (a["n_ads_listed"], a["brands"], a["condition_mix"], a["price_min_lkr"], a["price_max_lkr"], a["detail_coverage_pct"]) == \
           (25, "Suzuki:25", "used:100%", 7000000, 7000000, 100)
    b = next(p for p in prof if p["dealer_group_key"] == "shop-b")
    assert b["n_priced"] == 0 and b["price_median_lkr"] == ""                    # "Negotiable" is never turned into a price
    assert len(prof) == 2 and merged[2]["n_ads"] == ""                            # no stock source for Auto-Lanka: no profile, nothing invented
    assert merged[0]["n_ads"] == 25 and merged[0]["top_brands"] == "Suzuki:25"


def test_delisted_ads_are_not_in_the_profile_mix(con):
    from mi.datasets.stock import attach_stock, curate_stock
    seed_dealers(con, "shop-a")
    d = Ikman()
    run(con, d)
    d.ads.pop("suzuki-every-1")
    force_refetch(con)
    run(con, d)
    rows = curate_stock(con)
    _, prof = attach_stock([{"dealer_group_key": "a", "name": "A", "town": "", "district": "", "listing_urls": "https://ikman.lk/en/shops/shop-a"}], rows)
    assert (prof[0]["n_ads_listed"], prof[0]["n_ads_delisted"]) == (24, 1)


def test_ad_page_fuel_and_body_labels():
    """ikman labels these 'Fuel:' and 'Body:' (not 'Fuel type' / 'Body type'); they were never captured before."""
    row = lambda k, v: f'<div class="full-width--x"><div class="label--3oVZK">{k}: </div><div class="value--1lKHt">{v}</div></div>'
    d = se.parse_ikman_ad("<html><body>" + row("Brand", "Daihatsu") + row("Fuel", "Petrol") + row("Body", "Saloon") + row("Transmission", "Automatic") + "</body></html>")
    assert (d["brand"], d["fuel"], d["body_type"], d["transmission"]) == ("Daihatsu", "Petrol", "Saloon", "Automatic")


def test_ads_read_by_an_older_parser_are_reread_once(con):
    """After a parser improvement (DETAIL_REV bump) ads whose page was read by the old parser are queued for ONE re-read, then left alone."""
    seed_dealers(con, "shop-a", "shop-b")
    d = Ikman()
    run(con, d)
    old = current(con, "ikman:shop-b")[0]
    p = json.loads(old["payload"])
    p["detail_rev"], p["fuel"] = 0, None                                   # as stored before the fix
    con.execute("UPDATE dealer_stock SET payload=? WHERE id=?", (json.dumps(p), old["id"]))
    d.hits.clear()
    force_refetch(con)
    run(con, d)
    assert len([u for u in d.hits if "/en/ad/" in u]) == 1                 # only the old-parser ad is opened again
    q = json.loads(current(con, "ikman:shop-b")[0]["payload"])
    assert q["detail_rev"] == se.DETAIL_REV
    d.hits.clear()
    force_refetch(con)
    run(con, d)
    assert not [u for u in d.hits if "/en/ad/" in u]                       # and never again
