"""Incremental collection pipeline: discover -> decide (hints) -> fetch -> clean -> hash -> version -> extract.

Cost ordering: free hints (sitemap/REST lastmod, ETag) decide WHAT to fetch; the cleaned-content SHA-256
decides WHETHER anything changed. A failed fetch never touches the last good version.
"""
import json
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from mi import discover as dsc
from mi import scope
from mi.clean import Cleaned, clean_html, diff_blocks, norm_text, sha256
from mi.db import now
from mi.extract import extract_vehicle, record_hash
from mi.safety import host_allowed
from mi.urlnorm import normalize
from mi import dealer_extract
from mi import stock_extract
from mi import vehicle_auto
from mi.vehicle_auto import extract_vehicle_auto

STALE_RUN_HOURS = 0.25   # a run silent for 15 min is dead (closed terminal, crash): the next start may take over at once; requests keep it alive


class RunLocked(Exception):
    pass


def _dt(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) if s else None


class Pipeline:
    def __init__(self, con, cfg, fetcher, tavily=None, data_dir="data", kind="monitor", resume=False):
        self.con, self.cfg, self.f, self.tav = con, cfg, fetcher, tavily
        self.resume = resume     # continue an unfinished run: reuse the stored page list, do not discover the site again
        self._beat_at = 0.0
        self.data_dir, self.kind = Path(data_dir), kind
        self.run_id = None
        self.on_stage = None     # optional callback(stage, pipeline, info) for live progress: "discover" | "pages" | "files"
        self.on_found = None     # optional callback(kind, text) when something new is found, e.g. ("vehicle", "BYD Atto 3")
        self.on_event = None     # optional callback(url, event, reason) for every per-URL outcome (verbose output)
        self.on_progress = None  # optional callback(phase, done, total, url) while pages/files are processed (progress bar + ETA)
        self.errors: list[str] = []
        self._excl = [re.compile(p) for p in cfg["exclude_patterns"]]
        self._rules = [(re.compile(r["pattern"]), r["category"]) for r in cfg["category_rules"]]

    # ---------- helpers ----------
    def ev(self, url, event, reason=None):
        self.con.execute("INSERT INTO url_events(run_id,url,event,reason,ts) VALUES(?,?,?,?,?)",
                         (self.run_id, url, event, reason, now()))
        if self.on_event:
            self.on_event(url, event, reason)

    def _progress(self, phase, done, total, url=""):
        if self.on_progress:
            self.on_progress(phase, done, total, url)

    def _stage(self, name, **info):
        if self.on_stage:
            self.on_stage(name, self, info)

    def _tx(self):
        class Tx:
            def __init__(s, con): s.con = con
            def __enter__(s): s.con.execute("BEGIN IMMEDIATE"); return s
            def __exit__(s, et, ev_, tb):
                s.con.execute("ROLLBACK" if et else "COMMIT"); return False
        return Tx(self.con)

    def category(self, url, kind):
        path = urlsplit(url).path
        for rx, cat in self._rules:
            if rx.search(path):
                return cat
        return self.cfg["category_by_kind"].get(kind or "", "general")

    def _source_id(self):
        c = self.cfg
        self.con.execute(
            "INSERT INTO sources(name,base_url,source_type,enabled,priority,interval_min,config_json) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(name) DO UPDATE SET base_url=excluded.base_url, source_type=excluded.source_type, "
            "priority=excluded.priority, interval_min=excluded.interval_min, config_json=excluded.config_json",
            (c["name"], c["base_url"], c["source_type"], 1, c["priority"], c["interval_min"], json.dumps(c, default=str)))
        return self.con.execute("SELECT id FROM sources WHERE name=?", (c["name"],)).fetchone()["id"]

    def _acquire(self):
        # recover from crashed runs: stale heartbeat => mark failed so the unique 'running' slot frees up
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=STALE_RUN_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.con.execute("UPDATE runs SET status='failed', finished_at=?, stats_json='{\"error\":\"stale lock recovered\"}' "
                         "WHERE source_id=? AND status='running' AND heartbeat<?", (now(), self.sid, cutoff))
        try:
            cur = self.con.execute("INSERT INTO runs(source_id,kind,started_at,heartbeat,status) VALUES(?,?,?,?, 'running')",
                                   (self.sid, self.kind, now(), now()))
        except sqlite3.IntegrityError:
            raise RunLocked(f"another run is active for {self.cfg['name']}")
        self.run_id = cur.lastrowid
        if self.tav:
            self.tav.run_id = self.run_id

    def _heartbeat(self):
        self.con.execute("UPDATE runs SET heartbeat=? WHERE id=?", (now(), self.run_id))

    def beat(self):
        """Throttled heartbeat for long stretches without page work (discovery, big PDFs): at most one write every 30 s."""
        if self.run_id and time.monotonic() - self._beat_at > 30:
            self._beat_at = time.monotonic()
            self._heartbeat()

    # ---------- main ----------
    def run(self) -> dict:
        self.sid = self._source_id()
        self.reextract = self._extractor_outdated()
        self._acquire()
        status, stats = "ok", {}
        try:
            self.con.execute("UPDATE sources SET last_checked_at=? WHERE id=?", (now(), self.sid))
            discovered, totals = self.discover()
            self.register(discovered)
            if self.expected_items:
                self.con.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                 (f"expected_items:{self.sid}", str(self.expected_items)))
            self._stage("discover", discovered=discovered, totals=totals)
            self.process_pages()
            if self.expected_items:
                self.con.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                 (f"expected_items:{self.sid}", str(self.expected_items)))
            self._stage("pages")
            self.process_files(discovered)
            self._stage("files")
            stats = self.stats()
            stats["discovery_totals"] = totals
            stats["errors"] = self.errors[:50]
            if self.errors and not stats.get("discovered"):
                status = "failed"
            if status == "ok":
                self.con.execute("UPDATE sources SET last_success_at=? WHERE id=?", (now(), self.sid))
                # A source that was up to date (or brand new) is simply recorded. One that was outdated is recorded only after a COMPLETE pass
                # (no --limit, nothing deferred by the crawl budget), otherwise some stored pages would still carry the old extraction.
                if "dealer" in (self.cfg.get("extractors") or {}) and (not self.reextract or (not self.cfg.get("limit") and not self.budget_deferred)):
                    self.con.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                     (f"dealer_parser:{self.sid}", str(dealer_extract.PARSERS_VERSION)))
                if "*" in (self.cfg.get("extractors") or {}) and (not self.reextract or (not self.cfg.get("limit") and not self.budget_deferred)):
                    self.con.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                     (f"extractor:{self.sid}", vehicle_auto.EXTRACTOR_VERSION))
        except BaseException as e:  # incl. Ctrl+C: never record an unfinished run as "ok"; the finally below frees the run lock
            status = "interrupted" if isinstance(e, KeyboardInterrupt) else "failed"
            stats = {"error": f"{type(e).__name__}: {e}"}
            raise
        finally:
            self.con.execute("UPDATE runs SET status=?, finished_at=?, stats_json=? WHERE id=?",
                             (status, now(), json.dumps(stats, default=str), self.run_id))
        return stats

    # ---------- discovery ----------
    def discover(self):
        c, base, found, totals = self.cfg, self.cfg["base_url"], [], {}
        self.discovery_ok = False
        self.expected_items = None
        if self.resume:       # the pages found last time are in the database; nothing is requested, no Tavily credit is spent
            return [], {}
        for m in c["discovery"]:
            before = len(found)
            if m == "sitemap":
                found += dsc.sitemap(self.f, base, self.errors)
            elif m == "wp_rest":
                items, totals = dsc.wp_rest(self.f, base, self.errors)
                found += items
            elif m == "rss":
                found += dsc.rss(self.f, base, self.errors)
            elif m == "seeds":
                found += dsc.seeds(c.get("seed_urls") or [])
            elif m == "dealer_pages":
                found += dsc.dealer_pages(self.con, c["stock_from"])
            elif m == "paginate":
                items, self.expected_items = dsc.paginate(self.f, c, self.errors)
                found += items
            elif m == "links":
                found += dsc.links(self.f, base, self.errors, c["allowed_domains"], c.get("link_depth", 2), c.get("link_cap", 30))
            elif m == "tavily_map" and self.tav and self.tav.enabled:
                found += self._tavily_map(base)
            if len(found) > before:
                self.discovery_ok = True
        merged: dict[str, dsc.Disc] = {}
        vias: dict[str, set] = {}
        scope, home = c.get("scope"), (urlsplit(base).hostname or "").lower()
        for d in found:
            if not host_allowed(urlsplit(d.url).hostname or "", c["allowed_domains"]):
                continue
            u = urlsplit(d.url)
            if scope and (u.hostname or "").lower() == home and d.kind != "pdf" and not u.path.lower().endswith(".pdf") and not u.path.startswith(scope):
                continue   # a scoped source never leaves its path (pages of the same host outside it are ignored, PDFs are kept)
            vias.setdefault(d.url, set()).add(d.via)
            cur = merged.get(d.url)
            if cur is None:
                merged[d.url] = d
            else:  # prefer a concrete type + the latest modified hint
                if not cur.kind or cur.kind == "feed":
                    cur.kind = d.kind or cur.kind
                if d.modified and (not cur.modified or d.modified > cur.modified):
                    cur.modified = d.modified
                cur.title = cur.title or d.title
        for u, d in merged.items():
            d.via = ",".join(sorted(vias[u]))
        return list(merged.values()), totals

    def _tavily_map(self, base):
        """Tavily site map, at most once per `tavily_map_days` (default 30) per site: it costs credits. In between, the URLs it found earlier are
        re-offered so they are not counted as missing and removed."""
        c = self.cfg
        if self.tav.recent_map(base, c.get("tavily_map_days", 30)):
            return [dsc.Disc(r[0], "tavily_map") for r in self.con.execute(
                "SELECT url FROM source_pages WHERE source_id=? AND discovered_via LIKE '%tavily_map%'", (self.sid,))]
        scope = c.get("scope")
        urls = self.tav.map(base, limit=c.get("tavily_map_limit", 50), max_depth=c.get("tavily_map_depth", 2),
                            select_paths=[scope.rstrip("/") + "/.*"] if scope else None)
        return [dsc.Disc(normalize(u), "tavily_map") for u in urls]

    def register(self, discovered):
        """Upsert source_pages for html pages; excluded URLs are recorded with a reason, never silently dropped."""
        seen = set()
        for d in discovered:
            if d.kind == "pdf" or d.url.lower().split("?")[0].endswith(".pdf"):
                continue
            seen.add(d.url)
            reason = next((f"pattern {rx.pattern}" for rx in self._excl if rx.search(d.url)), None)
            if not reason and d.kind in self.cfg["exclude_kinds"]:
                reason = f"kind {d.kind} excluded"
            row = self.con.execute("SELECT id,status FROM source_pages WHERE source_id=? AND url=?", (self.sid, d.url)).fetchone()
            cat = self.category(d.url, d.kind)
            if row is None:
                self.con.execute(
                    "INSERT OR IGNORE INTO source_pages(source_id,url,kind,category,discovered_via,hint_modified,status,exclude_reason,first_seen,last_seen) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (self.sid, d.url, d.kind, cat, d.via, d.modified, "excluded" if reason else "active", reason, now(), now()))
                self.ev(d.url, "excluded" if reason else "discovered_new", reason)
            else:
                st = "excluded" if reason else ("active" if row["status"] in ("removed", "excluded") else row["status"])
                self.con.execute("UPDATE source_pages SET kind=?,category=?,discovered_via=?,last_seen=?,miss_count=0,status=?,exclude_reason=? "
                                 "WHERE id=?", (d.kind, cat, d.via, now(), st, reason, row["id"]))
                # hint_modified is deliberately NOT overwritten here; it is compared against the new hint first
        self._hints = {d.url: d.modified for d in discovered}
        if self.discovery_ok:  # only count misses if discovery actually worked
            rows = self.con.execute("SELECT id,url,miss_count FROM source_pages WHERE source_id=? AND status IN ('active','error')", (self.sid,)).fetchall()
            for r in rows:
                if r["url"] not in seen:
                    mc = r["miss_count"] + 1
                    if mc >= self.cfg["miss_threshold"]:
                        self.con.execute("UPDATE source_pages SET miss_count=?, status='removed' WHERE id=?", (mc, r["id"]))
                        self.ev(r["url"], "removed", f"absent from discovery {mc} runs")
                    else:
                        self.con.execute("UPDATE source_pages SET miss_count=? WHERE id=?", (mc, r["id"]))

    # ---------- page processing ----------
    def _extractor_outdated(self) -> bool:
        """True when this source uses automatic vehicle detection and its stored pages were last read by an older extractor version.
        Improving the extractor would otherwise never reach pages whose content has not changed."""
        if "dealer" in (self.cfg.get("extractors") or {}):
            row = self.con.execute("SELECT value FROM meta WHERE key=?", (f"dealer_parser:{self.sid}",)).fetchone()
            has_pages = self.con.execute("SELECT 1 FROM source_pages WHERE source_id=? AND last_hash IS NOT NULL LIMIT 1", (self.sid,)).fetchone()
            return bool(has_pages) and (row is None or row[0] != str(dealer_extract.PARSERS_VERSION))
        if "*" not in (self.cfg.get("extractors") or {}):
            return False
        row = self.con.execute("SELECT value FROM meta WHERE key=?", (f"extractor:{self.sid}",)).fetchone()
        has_pages = self.con.execute("SELECT 1 FROM source_pages WHERE source_id=? AND last_hash IS NOT NULL LIMIT 1", (self.sid,)).fetchone()
        return bool(has_pages) and (row is None or row[0] != vehicle_auto.EXTRACTOR_VERSION)

    def _needs_fetch(self, p):
        if getattr(self, "reextract", False):
            return True, "extractor upgraded: page is re-read once"
        hint = self._hints.get(p["url"])
        if p["last_hash"] is None:
            return True, "new page"
        if p["status"] == "error" or p["consecutive_failures"]:
            return True, "retry after failure"
        if hint and hint != p["hint_modified"]:
            return True, "source modified hint changed"
        last = _dt(p["last_fetched"])
        verify = timedelta(hours=self.cfg["verify_interval_hours"])
        if last is None or datetime.now(timezone.utc) - last >= verify:
            return True, "periodic verify"
        return False, "hint unchanged"

    def process_pages(self):
        pages = self.con.execute("SELECT * FROM source_pages WHERE source_id=? AND status IN ('active','error') ORDER BY id", (self.sid,)).fetchall()
        self.budget_deferred = 0
        mx = self.cfg.get("max_pages")
        if mx and len(pages) > mx:                     # crawl budget: never-fetched pages first, then the shallowest paths
            order = sorted(pages, key=lambda p: (p["last_hash"] is not None, urlsplit(p["url"]).path.count("/"), p["id"]))
            self.budget_deferred = sum(1 for p in order[mx:] if p["last_hash"] is None)   # only pages never fetched are really 'deferred'
            pages = order[:mx]
        if self.cfg.get("limit"):                      # test mode (--limit N): look at only the first N pages
            pages = pages[:self.cfg["limit"]]
        thin = []
        is_stock = "stock" in (self.cfg.get("extractors") or {})
        self.detail_left = int(self.cfg.get("detail_cap", 0)) if is_stock else 0
        for i, p in enumerate(pages):
            self._progress("pages", i, len(pages), p["url"])
            need, why = self._needs_fetch(p)
            if not need:
                self.ev(p["url"], "unchanged", why)
                self.con.execute("UPDATE source_pages SET last_checked=? WHERE id=?", (now(), p["id"]))
                continue
            self._heartbeat()
            r = self.f.get(p["url"], etag=p["etag"], last_modified=p["last_modified"])
            if r.not_modified:
                self.ev(p["url"], "unchanged", "304 not modified")
                self.con.execute("UPDATE source_pages SET last_checked=?, last_fetched=?, hint_modified=?, consecutive_failures=0, status='active' WHERE id=?",
                                 (now(), now(), self._hints.get(p["url"]) or p["hint_modified"], p["id"]))
                continue
            if not r.ok:
                if is_stock and r.status in (404, 410):
                    self._stock_gone(p)
                self._fail(p, r)
                continue
            ct = r.headers.get("content-type", "")
            if "html" not in ct and "text" not in ct and ct:
                self.ev(p["url"], "excluded", f"non-html content-type {ct}")
                continue
            if is_stock:
                self._stock_page(p, r)
                continue
            is_dealer = "dealer" in (self.cfg.get("extractors") or {})
            html = dealer_extract.scrub(r.text) if is_dealer else r.text     # volatile counters out BEFORE hashing and parsing
            cl = clean_html(html, p["url"], self.cfg["main_selectors"], self.cfg["strip_selectors"])
            meta = dict(etag=r.headers.get("etag"), last_modified=r.headers.get("last-modified"))
            if is_dealer:                      # a listing page holds many dealers: extract from the raw HTML on every fetch (idempotent)
                recs = self._dealer_records(p, html)
                if self.cfg.get("count_regex"):        # the directory states its own total ("of 410 dealers"): remembered, and checked against what was extracted
                    n = dealer_extract.total_items(html, self.cfg["count_regex"])
                    if n:
                        self.expected_items = max(self.expected_items or 0, n)
                if recs:      # the page "content" is the dealers' own facts, so ads / rotating widgets / counters on the page can never make a new version
                    text = "\n".join(sorted(f"{x.dealer_key}\t{dealer_extract.record_hash(x)}" for x in recs))
                    cl = Cleaned(cl.title, text, [(None, text, sha256("\x1f" + text))], [], [], True)
                self.store_page(p, cl, "http", meta)
                if recs:
                    self._save_dealers(p, recs)
                continue
            if len(cl.text) < self.cfg["min_chars"] and self.tav and self.tav.enabled and self.cfg["use_tavily_fallback"]:
                thin.append((p, cl, meta))
                continue
            self.store_page(p, cl, "http", meta)
        self._progress("pages", len(pages), len(pages))
        if thin:  # one batched Tavily call for all thin/JS pages
            got = self.tav.extract([p["url"] for p, _, _ in thin])
            for p, cl, meta in thin:
                txt = got.get(p["url"])
                if txt and len(txt) > len(cl.text):
                    lines = [norm_text(x) for x in txt.split("\n") if norm_text(x)]
                    cl = Cleaned(cl.title, "\n".join(lines), [(None, "\n".join(lines), sha256("\x1f" + "\n".join(lines)))],
                                 cl.pdf_links, cl.links, cl.main_found)
                    self.store_page(p, cl, "tavily", meta)
                else:
                    self.store_page(p, cl, "http-thin", meta)

    def _fail(self, p, r):
        gone = r.status in (404, 410)
        self.con.execute("UPDATE source_pages SET consecutive_failures=consecutive_failures+1, last_error=?, last_checked=?, "
                         "status=CASE WHEN ? THEN status ELSE 'error' END, miss_count=miss_count+? WHERE id=?",
                         (r.error, now(), int(gone), int(gone), p["id"]))
        if gone:
            row = self.con.execute("SELECT miss_count FROM source_pages WHERE id=?", (p["id"],)).fetchone()
            if row["miss_count"] >= self.cfg["miss_threshold"]:
                self.con.execute("UPDATE source_pages SET status='removed' WHERE id=?", (p["id"],))
                self.ev(p["url"], "removed", r.error)
                return
        self.ev(p["url"], "failed", f"{r.error} (attempts={r.attempts})")

    # ---------- versioning ----------
    def store_page(self, p, cl: Cleaned, via, meta):
        self._pending_reextract = None
        self._store_page(p, cl, via, meta)
        if self._pending_reextract and getattr(self, "reextract", False):   # unchanged content, but a newer extractor must look at it again
            self.after_document(p, self._pending_reextract, cl, cl.hash)

    def _store_page(self, p, cl: Cleaned, via, meta):
        h = cl.hash
        hint = self._hints.get(p["url"])
        with self._tx():
            cur = self.con.execute("SELECT * FROM documents WHERE page_id=? AND is_current=1", (p["id"],)).fetchone()
            upd = ("UPDATE source_pages SET last_hash=?, hint_modified=?, etag=?, last_modified=?, last_checked=?, last_fetched=?, "
                   "consecutive_failures=0, last_error=NULL, status='active' WHERE id=?")
            args = (h, hint or p["hint_modified"], meta.get("etag"), meta.get("last_modified"), now(), now(), p["id"])
            if cur and cur["content_hash"] == h:
                self.con.execute(upd, args)
                self.ev(p["url"], "unchanged", "content hash identical")
                self._pending_reextract = cur["id"]
                return
            alias_row = self.con.execute("SELECT * FROM document_aliases WHERE page_id=?", (p["id"],)).fetchone()
            if alias_row and alias_row["content_hash"] == h and cur is None:
                self.con.execute(upd, args)
                self.ev(p["url"], "unchanged", "duplicate content (alias) identical")
                return
            dup = self.con.execute(
                "SELECT d.id FROM documents d WHERE d.content_hash=? AND d.is_current=1 AND d.page_id<>? LIMIT 1", (h, p["id"])).fetchone()
            if dup:
                if cur:
                    self._promote_aliases(cur)
                    self.con.execute("UPDATE documents SET is_current=0 WHERE id=?", (cur["id"],))
                    self.con.execute("UPDATE content_blocks SET is_current=0 WHERE document_id=?", (cur["id"],))
                self.con.execute("INSERT INTO document_aliases(page_id,canonical_doc_id,content_hash,first_seen) VALUES(?,?,?,?) "
                                 "ON CONFLICT(page_id) DO UPDATE SET canonical_doc_id=excluded.canonical_doc_id, content_hash=excluded.content_hash",
                                 (p["id"], dup["id"], h, now()))
                self.con.execute(upd, args)
                self.ev(p["url"], "skipped_dup", f"same content as document {dup['id']}")
                return
            prev = cur or self.con.execute("SELECT * FROM documents WHERE page_id=? ORDER BY version DESC LIMIT 1", (p["id"],)).fetchone()
            summary = None
            if prev:
                old = {r["block_hash"]: (r["heading"], r["text"]) for r in self.con.execute(
                    "SELECT block_hash,heading,text FROM content_blocks WHERE document_id=?", (prev["id"],))}
                summary = json.dumps(diff_blocks(old, cl.blocks), ensure_ascii=False)
            if cur:
                self._promote_aliases(cur)
                self.con.execute("UPDATE documents SET is_current=0 WHERE id=?", (cur["id"],))
                self.con.execute("UPDATE content_blocks SET is_current=0 WHERE document_id=?", (cur["id"],))
            self.con.execute("DELETE FROM document_aliases WHERE page_id=?", (p["id"],))
            ver = (prev["version"] + 1) if prev else 1
            doc_id = self._insert_doc(p["id"], ver, h, cl, via, hint, prev["version"] if prev else None, summary)
            self.con.execute(upd, args)
            self.ev(p["url"], "updated" if prev else "new", f"v{ver}")
        self.after_document(p, doc_id, cl, h)

    def _insert_doc(self, page_id, ver, h, cl, via, hint, prev_ver, summary):
        cur = self.con.execute(
            "INSERT INTO documents(page_id,version,content_hash,title,cleaned_text,modified_at_source,retrieved_at,is_current,prev_version,change_summary,fetched_via) "
            "VALUES(?,?,?,?,?,?,?,1,?,?,?)", (page_id, ver, h, cl.title, cl.text, hint, now(), prev_ver, summary, via))
        did = cur.lastrowid
        self.con.executemany("INSERT INTO content_blocks(document_id,ord,heading,text,block_hash,is_current) VALUES(?,?,?,?,?,1)",
                             [(did, i, b[0], b[1], b[2]) for i, b in enumerate(cl.blocks)])
        return did

    def _promote_aliases(self, old_doc):
        """If duplicates relied on this document as canonical, give the first alias page its own copy."""
        al = self.con.execute("SELECT * FROM document_aliases WHERE canonical_doc_id=? ORDER BY page_id", (old_doc["id"],)).fetchall()
        if not al:
            return
        first = al[0]
        blocks = self.con.execute("SELECT heading,text,block_hash FROM content_blocks WHERE document_id=? ORDER BY ord", (old_doc["id"],)).fetchall()
        prev = self.con.execute("SELECT MAX(version) v FROM documents WHERE page_id=?", (first["page_id"],)).fetchone()["v"] or 0
        cl = Cleaned(old_doc["title"], old_doc["cleaned_text"], [(b["heading"], b["text"], b["block_hash"]) for b in blocks])
        new_id = self._insert_doc(first["page_id"], prev + 1, old_doc["content_hash"], cl, "promoted-from-alias",
                                  old_doc["modified_at_source"], prev or None, None)
        self.con.execute("DELETE FROM document_aliases WHERE page_id=?", (first["page_id"],))
        self.con.execute("UPDATE document_aliases SET canonical_doc_id=? WHERE canonical_doc_id=?", (new_id, old_doc["id"]))

    # ---------- structured extraction ----------
    def after_document(self, p, doc_id, cl: Cleaned, h):
        extractors = self.cfg["extractors"]
        if "*" in extractors and extractors.get(p["category"]) != "vehicle":
            # auto mode: no hand-written category rules, so every page is examined and kept only when it really is a vehicle page
            out = extract_vehicle_auto(self.cfg["company"] or self.cfg["name"], self.cfg["brand"], p["url"], cl.title, cl.text, cl.pdf_links, p["kind"],
                                       prices=self.cfg.get("source_type") != "manufacturer")
            if out:
                self._store_vehicle(p, doc_id, *out)
            self._page_pdf_links = getattr(self, "_page_pdf_links", set()) | set(cl.pdf_links)
            return
        ex = extractors.get(p["category"])
        if ex == "vehicle":
            out = extract_vehicle(self.cfg["company"] or self.cfg["name"], self.cfg["brand"], p["url"], cl.title, cl.text, cl.pdf_links)
            if out:
                self._store_vehicle(p, doc_id, *out)
            else:
                self.ev(p["url"], "extract_failed", "vehicle extractor produced no valid record")
        self._page_pdf_links = getattr(self, "_page_pdf_links", set()) | set(cl.pdf_links)

    def _store_vehicle(self, p, doc_id, rec, payload):
        """Versioned, idempotent storage of one validated vehicle record (an older record of the same URL is kept but no longer current)."""
        rh = record_hash(payload)
        with self._tx():
            self.con.execute("UPDATE extracted_records SET is_current=0 WHERE source_url=? AND record_type='vehicle' AND content_hash<>?", (p["url"], rh))
            cur = self.con.execute(
                "INSERT OR IGNORE INTO extracted_records(source_id,document_id,record_type,payload,source_url,price,currency,price_type,price_observed_at,retrieved_at,content_hash,status,is_current) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1)",
                (self.sid, doc_id, "vehicle", payload, p["url"], rec.price, rec.currency, rec.price_type,
                 now() if rec.price else None, now(), rh, "validated"))
            self.con.execute("UPDATE extracted_records SET is_current=1 WHERE source_url=? AND record_type='vehicle' AND content_hash=?", (p["url"], rh))
        if cur.rowcount and self.on_found:
            self.on_found("vehicle", f"{rec.brand or ''} {rec.model or ''}".strip())

    def _dealer_records(self, p, html):
        try:
            recs = dealer_extract.extract_dealers(self.cfg["dealer_parser"], html, p["url"], {"default_category": self.cfg.get("default_category", "other")})
        except Exception as e:                      # one unreadable page must not stop the run
            self.ev(p["url"], "extract_failed", f"dealer parser: {type(e).__name__}: {e}")
            return []
        if not recs:
            self.ev(p["url"], "extract_failed", "dealer parser found no dealers on this page")
        return recs

    def _save_dealers(self, p, recs):
        """Every dealer on a listing page -> `dealers`, keyed by (source, dealer_key). A changed dealer gets a new row and the old one stops being
        current; an unchanged one is only touched (last_seen). Nothing is deleted."""
        new = 0
        with self._tx():
            for rec in recs:
                rh = dealer_extract.record_hash(rec)
                self.con.execute("UPDATE dealers SET is_current=0 WHERE source_id=? AND dealer_key=? AND content_hash<>?", (self.sid, rec.dealer_key, rh))
                cur = self.con.execute("INSERT OR IGNORE INTO dealers(source_id,dealer_key,payload,source_url,status,retrieved_at,content_hash,is_current,last_seen) "
                                       "VALUES(?,?,?,?,?,?,?,1,?)", (self.sid, rec.dealer_key, dealer_extract.payload(rec), p["url"], "listed", now(), rh, now()))
                new += cur.rowcount
                self.con.execute("UPDATE dealers SET is_current=1, last_seen=? WHERE source_id=? AND dealer_key=? AND content_hash=?", (now(), self.sid, rec.dealer_key, rh))
        self.dealers_seen = getattr(self, "dealers_seen", 0) + len(recs)
        if new and self.on_found:
            self.on_found("dealer", f"{new} new/changed dealer(s) on {p['url'][-40:]}")

    # ---------- dealer stock ----------
    def _stock_page(self, p, r):
        """One dealer's shop page (all of its pages) -> its current ads. Delisting needs a COMPLETE read: the page's own total must be reached."""
        parser, url = self.cfg["stock_parser"], p["url"]
        dkey = f"ikman:{stock_extract.shop_slug(url)}"
        html = dealer_extract.scrub(r.text)
        counts = stock_extract.page_counts(html)
        total = counts[2] if counts else None
        recs = {x.ad_id: x for x in stock_extract.extract_stock(parser, html, dkey, url)}
        pg = 2
        while total is not None and len(recs) < total and pg <= 40:       # the shop's own total says there are more pages
            r2 = self.f.get(f"{url}?page={pg}")
            if not r2.ok:
                break
            more = {x.ad_id: x for x in stock_extract.extract_stock(parser, dealer_extract.scrub(r2.text), dkey, url) if x.ad_id not in recs}
            if not more:
                break
            recs.update(more)
            pg += 1
        complete = total is not None and len(recs) == total
        if total is None and not recs:
            self.ev(url, "extract_failed", "stock parser: no ad count and no ads on this shop page")
        elif not complete:
            self.ev(url, "stock_incomplete", f"shop states {total} ads, {len(recs)} read: nothing is delisted from this page")
        text = "\n".join(sorted(f"{a}\t{stock_extract.card_hash(x)}" for a, x in recs.items())) or "(no ads)"
        cl = Cleaned(None, text, [(None, text, sha256("\x1f" + text))], [], [], True)
        self.store_page(p, cl, "http", dict(etag=r.headers.get("etag"), last_modified=r.headers.get("last-modified")))
        self._save_stock(p, dkey, list(recs.values()), complete, total)

    def _stock_reject(self, rec, reason):
        exists = self.con.execute("SELECT 1 FROM qa_rejects WHERE dataset='dealer_stock' AND ref=? AND reason=?", (rec.ad_id, reason)).fetchone()
        if not exists:
            self.con.execute("INSERT INTO qa_rejects(dataset,ref,reason,payload,ts) VALUES('dealer_stock',?,?,?,?)",
                             (rec.ad_id, reason, json.dumps({"source_id": self.sid, "url": rec.ad_url, "amount_lkr": rec.price_lkr,
                                                             "snippet": f"{rec.title} | {rec.price_text or ''}"}), now()))

    def _stock_detail(self, rec):
        """Open the ad page once (new ads only) for brand/model/trim/year/fuel/transmission. A failed fetch is retried on the next run."""
        r = self.f.get(rec.ad_url)
        if not r.ok:
            self.ev(rec.ad_url, "failed", f"stock detail: {r.error}")
            return False
        det = stock_extract.parse_ikman_ad(dealer_extract.scrub(r.text))
        dprice = det.pop("detail_price_lkr", None)
        for k, v in det.items():
            if k == "body_type" and rec.body_type:      # a card field: keep the card's value, or the record would be versioned on every run
                continue
            setattr(rec, k, v)
        rec.detail_fetched = True
        rec.detail_rev = stock_extract.DETAIL_REV
        if dprice and rec.price_lkr and dprice != rec.price_lkr:
            rec.flags.append("price_mismatch_card_vs_ad")
        return True

    def _save_stock(self, p, dkey, recs, complete, total):
        new = changed = delisted = 0
        seen = set()
        for rec in recs:
            bad, flags = stock_extract.qa(rec)
            if bad:
                with self._tx():
                    self._stock_reject(rec, bad)
                continue
            rec.flags = flags
            rh = stock_extract.card_hash(rec)
            seen.add(rec.ad_id)
            cur = self.con.execute("SELECT * FROM dealer_stock WHERE source_id=? AND ad_id=? AND is_current=1", (self.sid, rec.ad_id)).fetchone()
            first, done = now(), 0
            if cur:
                old = stock_extract.StockRecord(**json.loads(cur["payload"]))
                first, done = cur["first_seen"], cur["detail_done"]
                if done and old.detail_rev < stock_extract.DETAIL_REV and (rec.category or "").lower() in stock_extract.DETAIL_CATEGORIES:
                    done = 0    # read by an older parser (no fuel / body): queue one re-read, within the normal per-run detail cap
                if done:        # facts read from the ad page stay; the card only decides price / km / title changes
                    for k in ("brand", "model", "trim", "year", "fuel", "transmission", "posted_text", "detail_fetched", "detail_rev"):
                        setattr(rec, k, getattr(old, k))
                    rec.flags = sorted(set(rec.flags) | {f for f in old.flags if f in ("price_mismatch_card_vs_ad", "brand_title_mismatch")})
            if not done and self.detail_left > 0 and (rec.category or "").lower() in stock_extract.DETAIL_CATEGORIES:
                self._heartbeat()
                self.detail_left -= 1
                title_brand = rec.brand
                if self._stock_detail(rec):
                    done = 1
                    if title_brand and rec.brand and title_brand.lower() != rec.brand.lower():
                        rec.flags.append("brand_title_mismatch")
                    rec.flags = sorted(set(rec.flags) - {"brand_unknown"} if rec.brand else set(rec.flags))
            with self._tx():
                if cur and cur["content_hash"] == rh:
                    self.con.execute("UPDATE dealer_stock SET payload=?, last_seen=?, status='listed', delisted_at=NULL, source_url=?, detail_done=? WHERE id=?",
                                     (stock_extract.payload(rec), now(), p["url"], done, cur["id"]))
                    continue
                if cur:
                    self.con.execute("UPDATE dealer_stock SET is_current=0 WHERE id=?", (cur["id"],))
                    changed += 1
                else:
                    new += 1
                self.con.execute("INSERT OR IGNORE INTO dealer_stock(source_id,dealer_key,ad_id,payload,ad_url,source_url,status,first_seen,last_seen,"
                                 "retrieved_at,content_hash,is_current,detail_done) VALUES(?,?,?,?,?,?,'listed',?,?,?,?,1,?)",
                                 (self.sid, dkey, rec.ad_id, stock_extract.payload(rec), rec.ad_url, p["url"], first, now(), now(), rh, done))
                self.con.execute("UPDATE dealer_stock SET is_current=1, status='listed', delisted_at=NULL, last_seen=? WHERE source_id=? AND ad_id=? AND content_hash=?",
                                 (now(), self.sid, rec.ad_id, rh))
        with self._tx():
            if complete:        # the shop was read to its own stated total: whatever it no longer lists is delisted (history stays)
                for row in self.con.execute("SELECT id,ad_id FROM dealer_stock WHERE source_id=? AND dealer_key=? AND is_current=1 AND status='listed'",
                                            (self.sid, dkey)).fetchall():
                    if row["ad_id"] not in seen:
                        self.con.execute("UPDATE dealer_stock SET status='delisted', delisted_at=? WHERE id=?", (now(), row["id"]))
                        delisted += 1
            self.con.execute("UPDATE dealers SET status='listed' WHERE status='shop_gone' AND is_current=1 AND payload LIKE ?",
                             (f'%"listing_url": "{p["url"]}"%',))
        self.stock_seen = getattr(self, "stock_seen", 0) + len(seen)
        if (new or changed or delisted) and self.on_found:
            self.on_found("stock", f"{p['url'].rsplit('/', 1)[-1]}: {new} new, {changed} changed, {delisted} delisted")

    def _stock_gone(self, p):
        """The shop page is gone (404/410): its ads are delisted and the dealer is marked `shop_gone` (rows and history are kept)."""
        dkey = f"ikman:{stock_extract.shop_slug(p['url'])}"
        with self._tx():
            self.con.execute("UPDATE dealer_stock SET status='delisted', delisted_at=? WHERE source_id=? AND dealer_key=? AND is_current=1 AND status='listed'",
                             (now(), self.sid, dkey))
            self.con.execute("UPDATE dealers SET status='shop_gone' WHERE is_current=1 AND payload LIKE ?", (f'%"listing_url": "{p["url"]}"%',))

    # ---------- files ----------
    def process_files(self, discovered):
        from mi.files import FileProcessor
        cands = {d.url: d.modified for d in discovered if d.kind == "pdf" or d.url.lower().split("?")[0].endswith(".pdf")}
        for r in self.con.execute("SELECT DISTINCT source_url FROM dataset_files WHERE source_id=? AND is_current=1", (self.sid,)):
            cands.setdefault(r[0], None)   # known files are always re-checked (cheaply), not only when a page changes
        for u in getattr(self, "_page_pdf_links", set()):
            u = normalize(u)
            if host_allowed(urlsplit(u).hostname or "", self.cfg["allowed_domains"]):
                cands.setdefault(u, None)
        self.files_deferred = 0
        if self.cfg.get("exclude_patterns"):          # corporate documents (annual reports, investor decks) are never fetched
            for u in [u for u in cands if any(rx.search(u) for rx in self._excl)]:
                del cands[u]
                self.ev(u, "excluded", "corporate document")
        mx = self.cfg.get("max_files")
        if mx and len(cands) > mx:                    # brochures and spec sheets first, files we already have next, the rest on the next runs
            known = {r[0] for r in self.con.execute("SELECT source_url FROM dataset_files WHERE source_id=? AND is_current=1", (self.sid,))}
            order = sorted(cands, key=lambda u: (u not in known, scope.file_priority(u), u))
            self.files_deferred = len([u for u in order[mx:] if u not in known])
            cands = {u: cands[u] for u in order[:mx]}
        if self.cfg.get("limit"):
            cands = dict(sorted(cands.items())[:self.cfg["limit"]])
        FileProcessor(self).run(cands)

    # ---------- reporting ----------
    def stats(self) -> dict:
        rows = self.con.execute("SELECT event,COUNT(*) n FROM url_events WHERE run_id=? GROUP BY event", (self.run_id,)).fetchall()
        s = {r["event"]: r["n"] for r in rows}
        s["discovered"] = self.con.execute("SELECT COUNT(*) n FROM source_pages WHERE source_id=?", (self.sid,)).fetchone()["n"]
        s["http_requests"] = self.f.request_count
        s["budget_deferred"] = getattr(self, "budget_deferred", 0) + getattr(self, "files_deferred", 0)   # pages + files left for the next run
        s["limited"] = bool(self.cfg.get("limit"))                      # a --limit test run never counts as complete
        s["resumed"] = bool(self.resume)
        s["extractor"] = vehicle_auto.EXTRACTOR_VERSION                 # a source is only skipped while this still matches (see resume.decide)
        t = self.con.execute("SELECT COUNT(*) n, COALESCE(SUM(credits),0) c FROM api_calls WHERE run_id=?", (self.run_id,)).fetchone()
        s["tavily_calls"], s["tavily_credits"] = t["n"], t["c"]
        return s
