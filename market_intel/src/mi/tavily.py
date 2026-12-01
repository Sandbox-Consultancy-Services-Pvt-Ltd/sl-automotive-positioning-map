"""Tavily client: optional fallback for discovery (map) and extraction (extract). Every call is logged to api_calls
with the credits Tavily reports (include_usage=true). Docs: https://docs.tavily.com/documentation/api-credits
(extract: 1 credit / 5 URLs basic, 2 / 5 advanced; map: 1 / 10 pages; failed URLs not billed)."""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from mi import config
from mi.db import now
from mi.envfile import parse_env
from mi.mdclean import clean_markdown

API = "https://api.tavily.com"


class Tavily:
    def __init__(self, con, run_id=None, api_key=None, transport=None, base=API, monthly_cap=None):
        self.con, self.run_id, self.base = con, run_id, base
        # free plan = 1,000 credits/month; stop at 900 by default (override: TAVILY_MONTHLY_CAP). Counted from THIS database's api_calls,
        # so teammates sharing one key should split the budget.
        self.monthly_cap = monthly_cap if monthly_cap is not None else float(os.environ.get("TAVILY_MONTHLY_CAP") or 900)
        self.skipped = 0
        self.key = api_key if api_key is not None else os.environ.get("TAVILY_API_KEY", "")
        self.client = httpx.Client(timeout=60, transport=transport)

    @property
    def enabled(self) -> bool:
        return bool(self.key)

    def _log(self, endpoint, n_urls, credits, ok, detail):
        self.con.execute("INSERT INTO api_calls(run_id,provider,endpoint,n_urls,credits,ok,detail,ts) VALUES(?,?,?,?,?,?,?,?)",
                         (self.run_id, "tavily", endpoint, n_urls, credits, int(ok), detail[:500], now()))

    def _shadow_hint(self) -> str:
        """If the key in use is NOT the one written in .env, a TAVILY_API_KEY environment variable is overriding the file (a non-empty
        variable always wins), so editing .env would change nothing. Say so, without printing any key."""
        try:
            in_file = parse_env((Path(config.ROOT) / ".env").read_text(encoding="utf-8-sig")).get("TAVILY_API_KEY", "")
        except OSError:
            return ""
        if in_file and self.key and in_file != self.key:
            return (" NOTE: the key being used comes from a TAVILY_API_KEY environment variable on this computer, NOT from .env (the two differ), "
                    "so editing .env changes nothing. Remove that variable (PowerShell: [Environment]::SetEnvironmentVariable('TAVILY_API_KEY', $null, 'User'), "
                    "then open a NEW terminal) or put the right key in it.")
        return ""

    def verify(self):
        """Check the key with GET /usage (costs no credits). -> (True|False|None, message); never includes the key.
        False = Tavily rejected it (401/403): callers should stop using Tavily. None = could not tell (network/other)."""
        if not self.enabled:
            return False, "no API key"
        try:
            r = self.client.get(f"{self.base}/usage", headers={"Authorization": f"Bearer {self.key}"})
        except httpx.HTTPError as e:
            return None, f"could not reach Tavily to check the key ({type(e).__name__})"
        if r.status_code in (401, 403):
            return False, (f"Tavily REJECTED the API key (HTTP {r.status_code}: missing or invalid key). Create a new key at "
                           "https://app.tavily.com and put it in market_intel/.env as TAVILY_API_KEY=..." + self._shadow_hint())
        if r.status_code != 200:
            return None, f"Tavily answered HTTP {r.status_code} when checking the key"
        try:
            d = r.json()
            acc, key = d.get("account") or {}, d.get("key") or {}
            used, limit = acc.get("plan_usage", key.get("usage")), acc.get("plan_limit", key.get("limit"))
        except ValueError:
            used = limit = None
        if isinstance(used, (int, float)) and isinstance(limit, (int, float)):
            self.remote_used = float(used)           # shared by everyone using this key, so it also protects against teammates' usage
            return True, f"Tavily key accepted: {used:g} of {limit:g} credits used this period"
        return True, "Tavily key accepted"

    def month_spent(self) -> float:
        first = datetime.now(timezone.utc).strftime("%Y-%m-01T00:00:00Z")
        local = float(self.con.execute("SELECT COALESCE(SUM(credits),0) FROM api_calls WHERE provider='tavily' AND ts>=?", (first,)).fetchone()[0] or 0)
        return max(local, getattr(self, "remote_used", 0.0))

    def _post(self, endpoint, body, n_urls):
        if not self.enabled:
            raise RuntimeError("TAVILY_API_KEY not set")
        if self.month_spent() >= self.monthly_cap:      # never burn the whole free plan
            self.skipped += 1
            self._log(endpoint, n_urls, 0, False, "skipped: monthly credit cap reached")
            return None
        body = {**body, "include_usage": True}
        try:
            r = self.client.post(f"{self.base}/{endpoint}", json=body,
                                 headers={"Authorization": f"Bearer {self.key}"})
            data = r.json() if r.content else {}
            credits = (data.get("usage") or {}).get("credits")
            self._log(endpoint, n_urls, credits, r.status_code == 200, f"http {r.status_code}")
            if r.status_code != 200:
                return None
            return data
        except (httpx.HTTPError, ValueError) as e:
            self._log(endpoint, n_urls, None, False, f"{type(e).__name__}: {e}")
            return None

    def extract(self, urls: list[str], depth: str = "basic") -> dict:
        """Batch extract (Tavily accepts multiple URLs per call). Returns {url: raw_content} for successes."""
        out = {}
        for i in range(0, len(urls), 20):
            chunk = urls[i:i + 20]
            data = self._post("extract", {"urls": chunk, "extract_depth": depth, "format": "markdown"}, len(chunk))
            for item in (data or {}).get("results", []):
                out[item["url"]] = clean_markdown(item.get("raw_content") or "")
        return out

    def map(self, url: str, limit: int = 50, select_paths=None, max_depth=None) -> list[str]:
        """Map a site. `select_paths` (regexes such as '/en/.*') keeps it inside a section; `max_depth` 2 finds far more than the default 1
        (live: global.toyota/en/ gave IR, newsroom and sustainability pages; about 1 credit per 5 URLs at depth 2)."""
        body = {"url": url, "limit": limit}
        if select_paths:
            body["select_paths"] = list(select_paths)
        if max_depth:
            body["max_depth"] = int(max_depth)
        data = self._post("map", body, 1)
        self.con.execute("UPDATE api_calls SET detail=detail||? WHERE id=(SELECT MAX(id) FROM api_calls)", (f" {url}",))   # so recent_map can find it
        return list((data or {}).get("results", []))

    def recent_map(self, url: str, days: float = 30) -> bool:
        """True when this site was mapped successfully within `days`: a map costs credits and a site's structure rarely changes."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return bool(self.con.execute("SELECT 1 FROM api_calls WHERE provider='tavily' AND endpoint='map' AND ok=1 AND detail LIKE ? AND ts>=? LIMIT 1",
                                     (f"% {url}", cutoff)).fetchone())

    def search(self, query: str, max_results: int = 5, exclude_domains=None, topic: str = "general") -> list[dict]:
        """Basic search (1 credit). Returns result dicts: url, title, content, score, published_date (if any)."""
        body = {"query": query, "search_depth": "basic", "max_results": max_results, "topic": topic}
        if exclude_domains:
            body["exclude_domains"] = list(exclude_domains)
        data = self._post("search", body, 1)
        return list((data or {}).get("results", []))
