"""Clean the Markdown that Tavily's extract returns, so it can be stored and hashed like any other page text.

A live extract of a JavaScript site (leapmotor.lk) came back full of base64 `data:image/svg+xml` placeholder images, a Facebook tracking pixel
and `[text](url)` link syntax. Stored as-is that bloats the text, changes the content hash on every run and pollutes vehicle detection."""
import re

_IMG = re.compile(r"!\[[^\]]*\]\((?:[^()\s]|\([^)]*\))*\)")                          # images, incl. huge data: URIs and tracking pixels
_LINK = re.compile(r"\[([^\]]*)\]\((?:[^()\s]|\([^)]*\))*(?:\s+\"[^\"]*\")?\)")       # [text](url) -> text
_ESCAPED = re.compile(r"\\([\\`*_{}\[\]()#+\-.!>~|])")                                # \* \# ... -> * #
_ZERO_WIDTH = re.compile("[​‌‍﻿]")
_MARKER = re.compile(r"^\s{0,3}(?:#{1,6}\s*|[*\-]\s+)")                               # '## ' headings and '* ' bullets
_RULE = re.compile(r"[|:\-\s]+")                                                       # table separator rows


def clean_markdown(md: str) -> str:
    md = _IMG.sub("", md or "")
    md = _LINK.sub(r"\1", md)
    md = _ESCAPED.sub(r"\1", md)
    md = _ZERO_WIDTH.sub("", md)
    out = []
    for line in md.splitlines():
        line = re.sub(r"\s+", " ", _MARKER.sub("", line)).strip()
        if line and not _RULE.fullmatch(line) and (not out or out[-1] != line):
            out.append(line)
    return "\n".join(out)
