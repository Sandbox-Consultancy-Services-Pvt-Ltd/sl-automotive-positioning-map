"""SQLite storage (WAL). All collected data lives here; schema is idempotent."""
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS sources(
  id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, base_url TEXT NOT NULL,
  source_type TEXT, enabled INTEGER DEFAULT 1, priority TEXT, interval_min INTEGER DEFAULT 180,
  config_json TEXT, last_checked_at TEXT, last_success_at TEXT);
CREATE TABLE IF NOT EXISTS source_pages(
  id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id),
  url TEXT NOT NULL, kind TEXT, category TEXT, discovered_via TEXT,
  hint_modified TEXT, etag TEXT, last_modified TEXT, last_hash TEXT,
  status TEXT DEFAULT 'active', exclude_reason TEXT,
  first_seen TEXT, last_seen TEXT, last_checked TEXT, last_fetched TEXT,
  consecutive_failures INTEGER DEFAULT 0, miss_count INTEGER DEFAULT 0, last_error TEXT,
  UNIQUE(source_id,url));
CREATE TABLE IF NOT EXISTS documents(
  id INTEGER PRIMARY KEY, page_id INTEGER NOT NULL REFERENCES source_pages(id),
  version INTEGER NOT NULL, content_hash TEXT NOT NULL, title TEXT, cleaned_text TEXT,
  raw_path TEXT, published_at TEXT, modified_at_source TEXT, retrieved_at TEXT NOT NULL,
  is_current INTEGER DEFAULT 1, prev_version INTEGER, change_summary TEXT, fetched_via TEXT,
  UNIQUE(page_id,version));
CREATE INDEX IF NOT EXISTS ix_doc_hash ON documents(content_hash);
CREATE TABLE IF NOT EXISTS document_aliases(
  page_id INTEGER PRIMARY KEY REFERENCES source_pages(id), canonical_doc_id INTEGER NOT NULL REFERENCES documents(id),
  content_hash TEXT NOT NULL, first_seen TEXT);
CREATE TABLE IF NOT EXISTS content_blocks(
  id INTEGER PRIMARY KEY, document_id INTEGER NOT NULL REFERENCES documents(id),
  ord INTEGER, heading TEXT, text TEXT, block_hash TEXT, is_current INTEGER DEFAULT 1,
  UNIQUE(document_id,ord));
CREATE TABLE IF NOT EXISTS dataset_files(
  id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL, source_url TEXT NOT NULL, file_name TEXT,
  format TEXT, doc_type TEXT, title TEXT, published_at TEXT, reporting_period TEXT,
  size INTEGER, sha256 TEXT NOT NULL, version INTEGER NOT NULL, is_current INTEGER DEFAULT 1,
  hint_modified TEXT, etag TEXT, last_checked TEXT, downloaded_at TEXT, extraction_status TEXT, text TEXT, local_path TEXT,
  UNIQUE(source_url,sha256));
CREATE TABLE IF NOT EXISTS extracted_records(
  id INTEGER PRIMARY KEY, source_id INTEGER, document_id INTEGER, file_id INTEGER,
  record_type TEXT NOT NULL, payload TEXT NOT NULL, source_url TEXT NOT NULL,
  price REAL, currency TEXT, price_type TEXT, price_observed_at TEXT,
  retrieved_at TEXT, content_hash TEXT, status TEXT, is_current INTEGER DEFAULT 1,
  UNIQUE(source_url,record_type,content_hash));
CREATE TABLE IF NOT EXISTS runs(
  id INTEGER PRIMARY KEY, source_id INTEGER, kind TEXT, started_at TEXT, finished_at TEXT,
  status TEXT, heartbeat TEXT, stats_json TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS ux_run_active ON runs(source_id) WHERE status='running';
CREATE TABLE IF NOT EXISTS url_events(
  id INTEGER PRIMARY KEY, run_id INTEGER, url TEXT, event TEXT, reason TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS vehicle_specs(
  id INTEGER PRIMARY KEY, source_id INTEGER, model_key TEXT, file_id INTEGER, source_url TEXT NOT NULL,
  page INTEGER, spec_key TEXT NOT NULL, value_text TEXT NOT NULL, value_num REAL, unit TEXT,
  snippet TEXT, confidence TEXT, extracted_at TEXT, is_current INTEGER DEFAULT 1,
  UNIQUE(file_id,spec_key,value_text,page));
CREATE TABLE IF NOT EXISTS branches(
  id INTEGER PRIMARY KEY, source_id INTEGER, name TEXT NOT NULL, branch_type TEXT, district TEXT,
  address TEXT, phone TEXT, source_url TEXT NOT NULL, retrieved_at TEXT, content_hash TEXT, is_current INTEGER DEFAULT 1,
  UNIQUE(source_id,name,address));
CREATE TABLE IF NOT EXISTS dealers(
  id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL, dealer_key TEXT NOT NULL, payload TEXT NOT NULL, source_url TEXT NOT NULL,
  status TEXT DEFAULT 'listed', retrieved_at TEXT, content_hash TEXT NOT NULL, is_current INTEGER DEFAULT 1, last_seen TEXT,
  UNIQUE(source_id,dealer_key,content_hash));
CREATE INDEX IF NOT EXISTS ix_dealers_key ON dealers(source_id,dealer_key,is_current);
CREATE TABLE IF NOT EXISTS dealer_stock(
  id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL, dealer_key TEXT NOT NULL, ad_id TEXT NOT NULL, payload TEXT NOT NULL, ad_url TEXT NOT NULL,
  source_url TEXT NOT NULL, status TEXT DEFAULT 'listed', first_seen TEXT, last_seen TEXT, delisted_at TEXT, retrieved_at TEXT,
  content_hash TEXT NOT NULL, is_current INTEGER DEFAULT 1, detail_done INTEGER DEFAULT 0,
  UNIQUE(source_id,ad_id,content_hash));
CREATE INDEX IF NOT EXISTS ix_stock_dealer ON dealer_stock(source_id,dealer_key,is_current);
CREATE TABLE IF NOT EXISTS brand_claims(
  id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL, brand TEXT NOT NULL, claimed_distributor TEXT, status TEXT, note TEXT,
  claimed_source_ids TEXT, evidence_source_ids TEXT, checked_at TEXT, UNIQUE(source_id,brand,claimed_distributor));
CREATE TABLE IF NOT EXISTS registrations(
  id INTEGER PRIMARY KEY, source_id INTEGER, period TEXT NOT NULL, brand_or_class TEXT NOT NULL, fuel TEXT,
  units INTEGER, source_type TEXT, source_url TEXT NOT NULL, reported_total INTEGER, notes TEXT, retrieved_at TEXT,
  UNIQUE(period,brand_or_class,fuel,source_url));
CREATE TABLE IF NOT EXISTS price_evidence(
  id INTEGER PRIMARY KEY, source_id INTEGER, model_key TEXT, url TEXT NOT NULL, snippet TEXT, amount_lkr REAL,
  price_type TEXT, published_at TEXT, retrieved_at TEXT, query TEXT, reviewed INTEGER DEFAULT 0,
  UNIQUE(model_key,url,amount_lkr));
CREATE TABLE IF NOT EXISTS qa_rejects(
  id INTEGER PRIMARY KEY, dataset TEXT, ref TEXT, reason TEXT, payload TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS api_calls(
  id INTEGER PRIMARY KEY, run_id INTEGER, provider TEXT, endpoint TEXT, n_urls INTEGER,
  credits REAL, ok INTEGER, detail TEXT, ts TEXT);
"""


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=30, isolation_level=None)  # autocommit; explicit BEGIN
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.executescript(SCHEMA)
    return con
