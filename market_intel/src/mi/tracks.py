"""Tracks: independent copies of the whole pipeline that never share a list, a database or an output folder.

    distributors   local dealers / importers / brand sites in Sri Lanka   (the original pipeline)
    manufacturers  the global makers behind the brands
    resellers      dealer / showroom directories in Sri Lanka (who sells, where, which brands)

Each track has its own registry (registry/distributors.yaml / registry/manufacturers.yaml), inbox, SQLite database (+ downloaded PDFs next to it) and
tracked output folder, so their data can never mix. Every command takes `--track <name>` (default: distributors)."""
from dataclasses import dataclass
from pathlib import Path

from mi import config


@dataclass(frozen=True)
class Track:
    name: str
    label: str
    registry: str        # relative to market_intel/
    inbox: str
    db: str
    out: str
    kind: str            # default `kind` of sources added by `add` / the inbox
    local: bool          # True: Sri Lankan sites (names are looked up with a Sri Lanka check); False: global sites
    crawl_scoped: bool   # a deep link in the inbox means "crawl below this path" (True) or "just these pages" (False)


TRACKS = {
    "distributors": Track("distributors", "Distributors / dealers (Sri Lanka)", "registry/distributors.yaml", "registry/inbox_distributors.txt", "data/mi.sqlite",
                          "datasets/distributors", "official_company", True, False),
    "resellers": Track("resellers", "Resellers / dealer directories (Sri Lanka)", "registry/resellers.yaml", "registry/inbox_resellers.txt",
                       "data/resellers/mi.sqlite", "datasets/resellers", "marketplace", True, False),
    "manufacturers": Track("manufacturers", "Manufacturers (global)", "registry/manufacturers.yaml", "registry/inbox_manufacturers.txt",
                           "data/manufacturers/mi.sqlite", "datasets/manufacturers", "manufacturer", False, True),
}
DEFAULT = "distributors"


def get(name: str | None) -> Track:
    name = name or DEFAULT
    if name not in TRACKS:
        raise config.RegistryError(f"unknown track '{name}'. Available: {', '.join(TRACKS)}")
    return TRACKS[name]


def resolve(name: str | None, root: Path | None = None) -> dict:
    """Absolute paths for a track (used by the CLI to fill --db/--out/--inbox when they are not given)."""
    t, root = get(name), Path(root or config.ROOT)
    return {"track": t, "registry": root / t.registry, "inbox": root / t.inbox, "db": root / t.db, "out": root / t.out}


def activate(name: str | None, root: Path | None = None) -> dict:
    """Point the registry loader at this track's registry and return its paths."""
    r = resolve(name, root)
    known = {resolve(n, root)["registry"] for n in TRACKS}
    if Path(config.REGISTRY_PATH) in known:      # a registry that was redirected on purpose (tests, tools) is never overridden
        config.REGISTRY_PATH = r["registry"]
    return r
