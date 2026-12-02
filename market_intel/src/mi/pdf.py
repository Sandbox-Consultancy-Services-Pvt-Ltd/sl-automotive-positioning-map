"""PyMuPDF, quietly: its C library prints errors ("cmsOpenProfileFromMem failed", ...) straight to the terminal, which garbles the live
dashboard, and the `fitz` name is deprecated. A broken PDF is still reported by the pipeline (extraction_status); only the noise is removed."""
import warnings


def open_library():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            import pymupdf as lib
        except ImportError:
            import fitz as lib
    try:
        lib.TOOLS.mupdf_display_errors(False)
        lib.TOOLS.mupdf_display_warnings(False)
    except Exception:
        pass
    return lib
