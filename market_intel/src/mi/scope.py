"""What a MANUFACTURER crawl should and should not spend time on.

A global maker's site is mostly corporate (investor relations, newsroom, sustainability, careers). Those pages and the hundreds of annual-report PDFs
they link say nothing about vehicles, so they are excluded; brochures, specification sheets and catalogues are fetched first, and the number of
files per run is capped. Distributor sites are unaffected (their registry entries do not use these)."""
import re

CORPORATE_PATH = (r"(?i)/(?:ir|investors?|investor-relations|newsroom|press|press-?releases?|news|media|sustainability|csr|esg|recruit|careers?|"
                  r"annual-reports?|financial|financials|corporate|company|about|about-us|governance|shareholders?|stock|csr|environment)(?:/|$)")
CORPORATE_FILE = (r"(?i)(?:annual|integrated|business[-_ ]?report|forecast|financ|securities|shareholder|sustainab|presentation|earnings|results|"
                  r"esg|csr|governance|report|policy|ir[-_])[^/]*\.pdf(?:$|\?)")
VEHICLE_FILE = re.compile(r"brochure|spec|catalog|leaflet|lineup|line-up|manual|price", re.I)
MAKER_EXCLUDES = [CORPORATE_PATH, CORPORATE_FILE]
DEFAULT_MAX_FILES = 80          # files fetched per run for a manufacturer; the rest waits for the next run


def file_priority(url: str) -> int:
    """0 = looks like a brochure/spec sheet (fetched first), 1 = anything else."""
    return 0 if VEHICLE_FILE.search(url) else 1
