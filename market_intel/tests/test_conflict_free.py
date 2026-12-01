"""Two people collecting data must never hit a Git conflict. These tests prove it with REAL git (two branches, a real merge) using the
repository's own .gitattributes / .gitignore, plus the pieces it relies on (shard layout, migration, registry duplicates)."""
import csv
import shutil
import subprocess
from pathlib import Path

import pytest

from mi import registry
from mi.config import RegistryError, load_registry
from mi.datasets.publish import (COLUMNS, SHARD_TABLES, UNASSIGNED, _write_csv, build, check, combine, migrate_legacy, write_source_shard)
from test_merge import make_db

REPO_ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def git(cwd, *args, check_ok=True):
    r = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.autocrlf=false", *args], cwd=cwd, capture_output=True, text=True)
    if check_ok and r.returncode:
        raise AssertionError(f"git {' '.join(args)} failed:\n{r.stdout}{r.stderr}")
    return r


def rows(path):
    return list(csv.DictReader(open(path, newline="", encoding="utf-8")))


# ---------------------------------------------------------------- the real thing
def make_repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "market_intel").mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    for f in (".gitattributes", ".gitignore"):                                   # the project's own rules, not a copy written for the test
        shutil.copy(REPO_ROOT / f, repo / f)
    mi = repo / "market_intel"
    (mi / "inbox.txt").write_text("# my list\nhttps://a.lk/\n", encoding="utf-8", newline="\n")
    (mi / "sources.yaml").write_text("# registry\nsources:\n  - id: a_lk\n    name: A\n    urls: [https://a.lk/]\n", encoding="utf-8", newline="\n")
    out = mi / "datasets" / "distributors"
    build(make_db(tmp_path / "base.sqlite", {"a_lk": dict(ok=True, models=["a1", "a2"])}), out, owned={"a_lk"})
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    return repo, mi, out


def collect_as(person, sid, url, models, tmp_path, mi, out):
    """What `python -m mi go` does on one person's machine: register a site, add inbox lines, collect + publish their own source."""
    registry.add_source(url, path=mi / "sources.yaml", profile_dir=tmp_path)
    with open(mi / "inbox.txt", "a", encoding="utf-8", newline="\n") as fh:
        fh.write(f"{url}\n")
    con = make_db(tmp_path / f"{person}.sqlite", {sid: dict(ok=True, models=models)})
    build(con, out, owned={sid}, sources_meta=load_registry(mi / "sources.yaml", tmp_path))


def test_two_people_collecting_different_sources_merge_with_no_conflict(tmp_path):
    repo, mi, out = make_repo(tmp_path)
    git(repo, "checkout", "-q", "-b", "alice")
    collect_as("alice", "b_lk", "https://b.lk/", ["b1", "b2", "b3"], tmp_path, mi, out)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "alice collects b_lk")
    git(repo, "checkout", "-q", "main")
    git(repo, "checkout", "-q", "-b", "bob")
    collect_as("bob", "c_lk", "https://c.lk/", ["c1"], tmp_path, mi, out)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "bob collects c_lk")
    git(repo, "checkout", "-q", "alice")

    merged = git(repo, "merge", "bob", "--no-edit", check_ok=False)
    assert merged.returncode == 0, f"merge conflicted!\n{merged.stdout}{merged.stderr}"          # <- the point of the whole design
    assert "CONFLICT" not in merged.stdout

    reg = load_registry(mi / "sources.yaml", tmp_path)                                           # both registrations survived and the file is valid
    assert [c["id"] for c in reg] == ["a_lk", "b_lk", "c_lk"]
    inbox = (mi / "inbox.txt").read_text(encoding="utf-8")
    assert "https://b.lk/" in inbox and "https://c.lk/" in inbox and "<<<<<<<" not in inbox
    assert sorted(p.name for p in (out / "sources").iterdir()) == ["a_lk", "b_lk", "c_lk"]
    assert check(out) == []                                                                       # every shard still matches its SOURCE.json
    rows_by_source = {r["source_id"] for r in combine(out, reg) and rows(out / "combined" / "vehicles.csv")}
    assert rows_by_source == {"a_lk", "b_lk", "c_lk"} and len(rows(out / "combined" / "vehicles.csv")) == 2 + 3 + 1
    assert git(repo, "status", "--porcelain").stdout.strip() == ""                                # the generated combined/ view is ignored: nothing to commit


def test_both_people_registering_the_same_new_site_is_not_a_problem(tmp_path):
    repo, mi, out = make_repo(tmp_path)
    for person in ("alice", "bob"):
        git(repo, "checkout", "-q", "main")
        git(repo, "checkout", "-q", "-b", person)
        registry.add_source("https://d.lk/", path=mi / "sources.yaml", profile_dir=tmp_path)
        with open(mi / "inbox.txt", "a", encoding="utf-8", newline="\n") as fh:
            fh.write(f"https://d.lk/\nhttps://d.lk/{person}-page\n")                              # same site, different extra page each
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", f"{person} adds d.lk")
    git(repo, "checkout", "-q", "alice")
    merged = git(repo, "merge", "bob", "--no-edit", check_ok=False)
    assert merged.returncode == 0, merged.stdout + merged.stderr
    reg = load_registry(mi / "sources.yaml", tmp_path)                                           # a duplicated entry is merged, never an error
    assert [c["id"] for c in reg].count("d_lk") == 1


def test_the_old_single_file_layout_really_did_conflict(tmp_path):
    """Control experiment: proves the harness can detect conflicts, and why the shards exist. Two people touching one shared file collide."""
    repo = tmp_path / "old"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "MANIFEST.json").write_text('{\n  "generated_at": "t0",\n  "rows": 1\n}\n', encoding="utf-8", newline="\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    for person in ("alice", "bob"):
        git(repo, "checkout", "-q", "main")
        git(repo, "checkout", "-q", "-b", person)
        (repo / "MANIFEST.json").write_text(f'{{\n  "generated_at": "{person}",\n  "rows": 1\n}}\n', encoding="utf-8", newline="\n")
        git(repo, "commit", "-q", "-am", person)
    git(repo, "checkout", "-q", "alice")
    assert git(repo, "merge", "bob", "--no-edit", check_ok=False).returncode != 0


def test_project_git_rules_ignore_the_generated_view_but_never_a_shard():
    r = lambda *paths: subprocess.run(["git", "check-ignore", "-q", *paths], cwd=REPO_ROOT, capture_output=True).returncode
    assert r("market_intel/datasets/distributors/combined/vehicles.csv") == 0 and r("market_intel/datasets/manufacturers/combined/MANIFEST.json") == 0
    assert r("market_intel/datasets/CATALOG.md") == 0
    assert r("market_intel/datasets/distributors/sources/kia_lk/vehicles.csv") == 1 and r("market_intel/datasets/distributors/sources/kia_lk/SOURCE.json") == 1
    attrs = (REPO_ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "market_intel/datasets/**/*.csv text eol=lf" in attrs and "market_intel/inbox.txt merge=union" in attrs and "market_intel/sources.yaml merge=union" in attrs


# ---------------------------------------------------------------- pieces the guarantee relies on
def legacy_files(out, tables_by_name):
    out.mkdir(parents=True, exist_ok=True)
    for name, rows_ in tables_by_name.items():
        _write_csv(out / f"{name}.csv", name, rows_)
    (out / "MANIFEST.json").write_text("{}", encoding="utf-8")


def test_migration_splits_the_old_single_file_layout_without_losing_a_row(tmp_path):
    out = tmp_path / "datasets"
    veh = lambda sid, m: {"source_id": sid, "model_key": f"{sid}-{m}", "brand": sid, "model": m, "source_url": f"https://{sid}.lk/{m}/"}
    spec = lambda sid, m: {"source_id": sid, "model_key": f"{sid}-{m}", "spec_key": "airbags", "value_text": "7", "source_url": f"https://{sid}.lk/b.pdf", "page": "1", "confidence": "high", "n_sources": "1"}
    legacy_files(out, {"vehicles": [veh("a", "m1"), veh("a", "m2"), veh("b", "m3")], "vehicle_specs": [spec("a", "m1"), spec("b", "m3")],
                       "price_evidence": [], "qa_rejects": [], "pages_index": [], "files_manifest": []})
    before = {n: rows(out / f"{n}.csv") for n in ("vehicles", "vehicle_specs")}
    assert migrate_legacy(out) == ["a", "b"]
    assert not (out / "vehicles.csv").exists() and not (out / "MANIFEST.json").exists()                  # old files are gone
    assert [r["model"] for r in rows(out / "sources" / "a" / "vehicles.csv")] == ["m1", "m2"]
    combine(out)
    key = lambda r: tuple(sorted(r.items()))
    for n, old_rows in before.items():
        assert sorted(map(key, rows(out / "combined" / f"{n}.csv"))) == sorted(map(key, old_rows))     # not one row lost or altered
    assert migrate_legacy(out) == []                                                                     # idempotent: nothing left to migrate


def test_rows_without_a_source_are_kept_in_an_unassigned_folder_not_dropped(tmp_path):
    out = tmp_path / "datasets"
    legacy_files(out, {"vehicles": [{"source_id": "", "model_key": "x-y", "brand": "x", "model": "y", "source_url": "u"}]})
    assert migrate_legacy(out) == [UNASSIGNED] and len(rows(out / "sources" / UNASSIGNED / "vehicles.csv")) == 1


def test_combine_needs_only_the_committed_shards_no_database_at_all(tmp_path):
    out = tmp_path / "datasets"
    spec = lambda sid, v: {"source_id": sid, "model_key": "shared-model", "spec_key": "airbags", "value_text": v, "value_num": v, "source_url": f"https://{sid}.lk/b.pdf",
                           "page": "1", "confidence": "high", "n_sources": "1"}
    write_source_shard(out, "a", {"vehicle_specs": [spec("a", "6")]}, {"name": "A"})
    write_source_shard(out, "b", {"vehicle_specs": [spec("b", "7")]}, {"name": "B"})
    meta = [{"id": s, "name": s.upper(), "base_url": f"https://{s}.lk/", "enabled": True} for s in ("a", "b")]
    rep = {}
    counts = combine(out, meta, report=rep)                                                              # no sqlite file exists anywhere in this test
    assert counts["vehicle_specs.csv"] == 2 and counts["sources.csv"] == 2
    res = rows(out / "combined" / "vehicle_specs_resolved.csv")
    assert len(res) == 1 and res[0]["status"] == "conflict" and "6" in res[0]["alternatives"] and "7" in res[0]["alternatives"]   # two sources disagree: flagged
    assert rep["spec_status"] == {"conflict": 1}


def test_check_reports_files_left_by_an_old_version_of_the_tool(tmp_path):
    out = tmp_path / "datasets"
    write_source_shard(out, "a", {}, {"name": "A"})
    assert check(out) == []
    (out / "vehicles.csv").write_text("source_id\n", encoding="utf-8")                                   # an old version recreated the single-file layout
    problems = check(out)
    assert len(problems) == 1 and "left at the track root by an old version" in problems[0]
    assert check(tmp_path / "empty") == ["nothing published yet (no sources/ folder)"]


# ---------------------------------------------------------------- registry duplicates (what a union merge can leave behind)
def test_the_same_site_listed_twice_is_merged_but_a_real_clash_is_an_error(tmp_path):
    p = tmp_path / "sources.yaml"
    entry = "  - id: d_lk\n    name: D\n    urls: [https://d.lk/]\n"
    p.write_text("sources:\n" + entry + entry + "    extra_urls: [https://d.lk/x]\n  - id: d_lk\n    name: D\n    urls: [https://d.lk/]\n    extra_urls: [https://d.lk/y]\n", encoding="utf-8")
    reg = load_registry(p, tmp_path)
    assert len(reg) == 1 and reg[0]["extra_urls"] == ["https://d.lk/x", "https://d.lk/y"]               # one entry; both people's extra pages kept
    p.write_text("sources:\n  - id: d_lk\n    name: D\n    urls: [https://d.lk/]\n  - id: d_lk\n    name: D\n    urls: [https://other.lk/]\n", encoding="utf-8")
    with pytest.raises(RegistryError, match="duplicate source id 'd_lk' with different websites"):
        load_registry(p, tmp_path)
