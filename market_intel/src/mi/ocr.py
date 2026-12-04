"""Optional OCR for scanned brochures (PDFs whose pages are pictures, so PyMuPDF finds no text).

Opt-out, not opt-in: if `rapidocr-onnxruntime` is installed, a page with (almost) no text layer is rendered and read; if it is not installed
nothing changes (the file stays `no_text_layer`). Results are cached per file under `<data>/ocr_cache/<name>.json` so each PDF is read once.
Text-layer pages are never OCR'd. Set MI_OCR=0 to switch off; MI_OCR_MAX_PAGES (default 40) caps pages per file; MI_OCR_DPI (default 150)."""
import json
import os
from pathlib import Path

MIN_CHARS = 20           # a page with fewer characters than this is treated as a picture
_engine = None


def enabled() -> bool:
    if os.environ.get("MI_OCR", "1") == "0":
        return False
    try:
        import rapidocr_onnxruntime  # noqa: F401
        return True
    except ImportError:
        return False


def _ocr_png(png: bytes) -> str:
    global _engine
    if _engine is None:
        from rapidocr_onnxruntime import RapidOCR
        _engine = RapidOCR()
    res, _ = _engine(png)
    return "\n".join(r[1] for r in (res or []))


def page_texts(path: str, cache_dir: str | None = None) -> tuple[list[str], int]:
    """([text per page], number of pages that came from OCR). Falls back to the plain text layer when OCR is off."""
    from mi.pdf import open_library
    fitz = open_library()
    cache = None
    if cache_dir and enabled():
        cache = Path(cache_dir) / (Path(path).stem + ".json")
        if cache.exists():
            try:
                d = json.loads(cache.read_text(encoding="utf-8"))
                return d["pages"], d["ocr_pages"]
            except (ValueError, KeyError):
                pass
    max_pages, dpi = int(os.environ.get("MI_OCR_MAX_PAGES", "40")), int(os.environ.get("MI_OCR_DPI", "150"))
    pages, n_ocr, use = [], 0, enabled()
    with fitz.open(path) as doc:
        for pg in doc:
            txt = pg.get_text()
            if use and len(txt.strip()) < MIN_CHARS and n_ocr < max_pages:
                try:
                    txt = _ocr_png(pg.get_pixmap(dpi=dpi).tobytes("png"))
                    n_ocr += 1
                except Exception:
                    pass
            pages.append(txt)
    if cache is not None and use:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"pages": pages, "ocr_pages": n_ocr}), encoding="utf-8")
    return pages, n_ocr
