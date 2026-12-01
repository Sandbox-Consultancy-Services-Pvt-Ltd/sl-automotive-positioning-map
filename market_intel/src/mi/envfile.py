"""Tolerant .env loader (stdlib only). Handles what editors and shells do to .env files in practice:
UTF-8 BOM, CRLF, `export KEY=value`, quoted values, inline `# comments` after unquoted values, spaces around `=`,
and variables that exist in the shell but are EMPTY (those are filled from .env; a non-empty shell value always wins)."""
import os
import re

_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


def parse_env(text: str) -> dict:
    out = {}
    for raw in text.lstrip("﻿").splitlines():
        if raw.lstrip().startswith("#"):
            continue
        m = _LINE.match(raw)
        if not m:
            continue
        key, val = m.groups()
        if val[:1] in ('"', "'") and val.endswith(val[0]) and len(val) >= 2:
            val = val[1:-1]
        else:
            val = re.split(r"\s+#", val, 1)[0].strip()
        out[key] = val
    return out


def load_env_file(path, environ=None) -> dict:
    """Set variables from `path` into `environ` (default os.environ) unless already set to a non-empty value.
    Returns {"found": bool, "set": [names], "empty": [names with an empty value in the file]}; never returns values."""
    environ = os.environ if environ is None else environ
    try:
        text = open(path, encoding="utf-8-sig").read()
    except FileNotFoundError:
        return {"found": False, "set": [], "empty": []}
    vals = parse_env(text)
    for k, v in vals.items():
        if v and not environ.get(k):
            environ[k] = v
    return {"found": True, "set": sorted(k for k, v in vals.items() if v), "empty": sorted(k for k, v in vals.items() if not v)}
