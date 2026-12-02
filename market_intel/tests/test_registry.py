from pathlib import Path

import pytest

from mi import registry
from mi.config import RegistryError, get_source, load_registry, load_source

REG = """# my comment
sources:
  - id: acme_lk          # inline note
    name: Acme Motors
    urls: [https://www.acme.lk/]
    extra_urls: [https://cdn.acme.lk/brochure.pdf]
    extract: [vehicle]
    profile: acme

  - id: beta_lk
    name: Beta
    kind: news
    urls: [https://beta.lk/news]
"""


@pytest.fixture
def reg(tmp_path):
    prof = tmp_path / "profiles"
    prof.mkdir()
    (prof / "acme.yaml").write_text("min_delay: 3\nexclude_patterns: ['/login']\nextractors: {vehicle: vehicle}\n", encoding="utf-8")
    p = tmp_path / "sources.yaml"
    p.write_text(REG, encoding="utf-8")
    return p, prof


def test_merge_order_and_derived_fields(reg):
    p, prof = reg
    a, b = load_registry(p, prof)
    assert a["min_delay"] == 3 and a["exclude_patterns"] == ["/login"]            # profile overrides DEFAULTS
    assert a["base_url"] == "https://www.acme.lk/" and a["allowed_domains"] == ["acme.lk", "cdn.acme.lk"]
    assert a["extractors"] == {"vehicle": "vehicle"} and a["enabled"] is True
    assert b["min_delay"] == 1.5 and b["source_type"] == "news" and b["allowed_domains"] == ["beta.lk"]   # no profile -> auto mode


def test_get_source_by_id_and_unknown(reg):
    p, prof = reg
    assert get_source("beta_lk", p, prof)["name"] == "Beta"
    with pytest.raises(RegistryError, match="unknown source 'nope'.*acme_lk, beta_lk"):
        get_source("nope", p, prof)


@pytest.mark.parametrize("entry,msg", [
    ("- id: Bad-Id\n    urls: [https://a.lk/]", "lowercase"),
    ("- id: a_lk\n    urls: []", "at least one URL"),
    ("- id: a_lk\n    urls: [ftp://a.lk/]", "http"),
    ("- id: a_lk\n    urls: [http://127.0.0.1/]", "private"),
    ("- id: a_lk\n    urls: [http://localhost:8000/]", "private"),
    ("- id: a_lk\n    urls: [http://192.168.1.5/x]", "private"),
    ("- id: a_lk\n    urls: [https://a.lk/]\n    kind: blog", "kind"),
    ("- id: a_lk\n    urls: [https://a.lk/]\n    extract: [prices]", "unknown extractor"),
    ("- id: a_lk\n    urls: [https://a.lk/]\n    profile: missing", "not found"),
])
def test_validation_errors_are_specific(tmp_path, entry, msg):
    p = tmp_path / "s.yaml"
    p.write_text("sources:\n  " + entry + "\n", encoding="utf-8")
    with pytest.raises(RegistryError, match=msg):
        load_registry(p, tmp_path)


def test_duplicate_id_rejected(tmp_path):
    p = tmp_path / "s.yaml"
    p.write_text("sources:\n  - id: a_lk\n    urls: [https://a.lk/]\n  - id: a_lk\n    urls: [https://b.lk/]\n", encoding="utf-8")
    with pytest.raises(RegistryError, match="duplicate"):
        load_registry(p, tmp_path)


def test_enable_disable_edits_text_and_keeps_comments(reg):
    p, prof = reg
    registry.set_enabled("beta_lk", False, p, prof)
    txt = p.read_text(encoding="utf-8")
    assert "# my comment" in txt and "# inline note" in txt
    by = {c["id"]: c for c in load_registry(p, prof)}
    assert by["beta_lk"]["enabled"] is False and by["acme_lk"]["enabled"] is True
    registry.set_enabled("beta_lk", True, p, prof)
    assert txt.count("enabled:") == 1 and p.read_text(encoding="utf-8").count("enabled:") == 1   # edited in place, not duplicated
    assert {c["id"]: c["enabled"] for c in load_registry(p, prof)}["beta_lk"] is True
    with pytest.raises(RegistryError, match="unknown source"):
        registry.set_enabled("ghost", False, p, prof)


def test_shipped_toyota_entry_matches_legacy_yaml():
    """Migrating to the registry must not change anything the pipeline reads."""
    legacy = Path(__file__).resolve().parents[1] / "registry" / "profiles" / "toyota_lk.yaml"      # absolute: must not depend on the working directory
    old, new = load_source(legacy), get_source("toyota_lk")
    assert {k: v for k, v in new.items() if k in old and k != "discovery"} == {k: v for k, v in old.items() if k != "discovery"}
    # the only allowed difference: listing extra pages for Toyota in the registry adds the 'seeds' step on top of the legacy methods
    assert new["discovery"][:len(old["discovery"])] == old["discovery"]
    assert new["discovery"][len(old["discovery"]):] == (["seeds"] if new["extra_urls"] else [])


def test_duplicate_names_rejected_because_database_keys_sources_by_name(tmp_path):
    p = tmp_path / "s.yaml"
    p.write_text("""sources:
  - id: abc_lk
    name: Abc
    urls: [https://abc.lk/]
  - id: abc_com
    name: Abc
    urls: [https://abc.com/]
""", encoding="utf-8")
    with pytest.raises(RegistryError, match="same name 'Abc'"):
        load_registry(p, tmp_path)
