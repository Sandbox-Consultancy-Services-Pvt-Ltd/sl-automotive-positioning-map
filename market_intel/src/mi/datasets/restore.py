"""Restore the git-ignored PDFs listed in datasets/files_manifest.csv, verifying every file against its sha256.

Uses the normal Fetcher (domain allowlist, SSRF block, robots.txt, polite delay). A file whose bytes no longer match the
manifest hash is NOT stored under the trusted name: the site changed it, so run `baseline`/`monitor` to version it properly."""
import csv
import hashlib
from pathlib import Path


def fetch_files(fetcher, manifest_csv, files_dir, log=print, source_id=None) -> dict:
    stats = {"present": 0, "downloaded": 0, "duplicate_skipped": 0, "hash_mismatch": 0, "failed": 0}
    files_dir = Path(files_dir)
    files_dir.mkdir(parents=True, exist_ok=True)
    with open(manifest_csv, newline="", encoding="utf-8") as fh:
        rows = [r for r in csv.DictReader(fh) if source_id is None or r.get("source_id") == source_id]
    for r in rows:
        if r["duplicate_of"]:
            stats["duplicate_skipped"] += 1
            continue
        want = r["sha256"]
        dest = files_dir / f"{want}.pdf"
        if dest.exists() and hashlib.sha256(dest.read_bytes()).hexdigest() == want:
            stats["present"] += 1
            continue
        res = fetcher.get(r["source_url"])
        if not res.ok:
            stats["failed"] += 1
            log(f"failed   {r['source_url']}: {res.error or res.status}")
        elif hashlib.sha256(res.content).hexdigest() != want:
            stats["hash_mismatch"] += 1
            log(f"changed  {r['source_url']} (site file differs from manifest; not stored)")
        else:
            dest.write_bytes(res.content)
            stats["downloaded"] += 1
    return stats
