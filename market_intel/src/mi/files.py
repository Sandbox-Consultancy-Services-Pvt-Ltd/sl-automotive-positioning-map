"""Downloadable files (PDFs): checksum-based change detection, classification, text extraction."""
import re
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath
from urllib.parse import urlsplit, unquote

from mi.clean import sha256
from mi.db import now

DOC_TYPES = [
    ("brochure", r"brochure|catalog|leaflet|e-brochure"),
    ("warranty", r"warranty"),
    ("report", r"annual|report|financial|integrated|sustainab|factbook|fact-book|esg|results|presentation|earnings|investor"),
    ("technical", r"spec|technical|manual|datasheet|data-sheet"),
    ("form", r"form|application|t&c|terms|consent|enquiry"),
]


def classify(name: str, title: str | None) -> str:
    blob = f"{name} {title or ''}".lower()
    for t, rx in DOC_TYPES:
        if re.search(rx, blob):
            return t
    return "other"


def pdf_text(content: bytes) -> tuple[str, str]:
    """Return (text, status). Never raises."""
    try:
        from mi.pdf import open_library
        fitz = open_library()  # PyMuPDF, without terminal noise
        with fitz.open(stream=content, filetype="pdf") as doc:
            text = "\n".join(page.get_text() for page in doc)
        return (text, "ok") if text.strip() else ("", "no_text_layer")
    except Exception as e:  # corrupt/encrypted
        return "", f"failed: {type(e).__name__}"


class FileProcessor:
    def __init__(self, pl):
        self.pl, self.con, self.f, self.cfg = pl, pl.con, pl.f, pl.cfg

    def run(self, cands: dict):
        verify = timedelta(hours=self.cfg["verify_interval_hours"])
        items = sorted(cands.items())
        for i, (url, hint) in enumerate(items):
            self.pl._progress("files", i, len(items), url)
            row = self.con.execute("SELECT * FROM dataset_files WHERE source_id=? AND source_url=? AND is_current=1",
                                   (self.pl.sid, url)).fetchone()
            if row is not None:
                last = datetime.strptime(row["last_checked"] or row["downloaded_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                fresh = datetime.now(timezone.utc) - last < verify
                if hint and hint == row["hint_modified"] and fresh:
                    self.pl.ev(url, "unchanged", "file hint unchanged")
                    continue
                if not hint and fresh:  # no hint: cheap HEAD compare (size/etag) before downloading
                    h = self.f.get(url, method="HEAD")
                    if h.ok and int(h.headers.get("content-length", -1)) == row["size"] and \
                            (not row["etag"] or h.headers.get("etag") == row["etag"]):
                        self.con.execute("UPDATE dataset_files SET last_checked=? WHERE id=?", (now(), row["id"]))
                        self.pl.ev(url, "unchanged", "file HEAD size/etag unchanged")
                        continue
            self.pl._heartbeat()
            r = self.f.get(url)
            if not r.ok:
                self.pl.ev(url, "failed", f"file: {r.error}")
                continue
            self._store(url, hint, r, row)
        self.pl._progress("files", len(items), len(items))

    def _store(self, url, hint, r, row):
        sha = sha256(r.content)
        if row is not None and row["sha256"] == sha:
            self.con.execute("UPDATE dataset_files SET last_checked=?, hint_modified=?, etag=? WHERE id=?",
                             (now(), hint or row["hint_modified"], r.headers.get("etag"), row["id"]))
            self.pl.ev(url, "unchanged", "file checksum identical")
            return
        name = unquote(PurePosixPath(urlsplit(url).path).name)
        twin = self.con.execute("SELECT id FROM dataset_files WHERE sha256=? AND source_url<>? LIMIT 1", (sha, url)).fetchone()
        title = None
        local = None
        if twin:
            text, status = "", f"duplicate_of:{twin['id']}"
        else:
            text, status = pdf_text(r.content)
            base = self.pl.data_dir / "files"
            base.mkdir(parents=True, exist_ok=True)
            local = str(base / f"{sha}.pdf")
            with open(local, "wb") as fh:
                fh.write(r.content)
        ver = (self.con.execute("SELECT COALESCE(MAX(version),0) v FROM dataset_files WHERE source_url=?", (url,)).fetchone()["v"]) + 1
        with self.pl._tx():
            if row is not None:
                self.con.execute("UPDATE dataset_files SET is_current=0 WHERE source_url=?", (url,))
            self.con.execute(
                "INSERT OR IGNORE INTO dataset_files(source_id,source_url,file_name,format,doc_type,title,size,sha256,version,is_current,"
                "hint_modified,etag,last_checked,downloaded_at,extraction_status,text,local_path) VALUES(?,?,?,?,?,?,?,?,?,1,?,?,?,?,?,?,?)",
                (self.pl.sid, url, name, "pdf", classify(name, title), title, len(r.content), sha, ver, hint,
                 r.headers.get("etag"), now(), now(), status, text, local))
        self.pl.ev(url, "skipped_dup" if twin else ("updated_file" if row is not None else "new_file"),
                   f"v{ver} {status}")
