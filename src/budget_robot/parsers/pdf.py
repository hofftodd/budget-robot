"""PDF text, page by page. Pages with no text layer (scans) go through OCR first, when ocrmypdf is installed.

What the text means (a statement, a bill, a pay stub) is worked out by `documents.py` with the LLM.
"""

from __future__ import annotations

import io
import logging
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from budget_robot.parsers import ParseError

log = logging.getLogger(__name__)

# A page with fewer characters than this is treated as a scan.
MIN_PAGE_CHARS = 20
OCR_TIMEOUT_SECONDS = 600

Ocr = Callable[[bytes], bytes | None]


def ocr_pdf(data: bytes) -> bytes | None:
    """Add a text layer to scanned pages with ocrmypdf (pages that have text are left alone). None if unavailable."""
    exe = shutil.which("ocrmypdf")
    if exe is None:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        src, dst = Path(tmp) / "in.pdf", Path(tmp) / "out.pdf"
        src.write_bytes(data)
        try:
            subprocess.run(
                [exe, "--skip-text", "--quiet", str(src), str(dst)],
                check=True,
                capture_output=True,
                timeout=OCR_TIMEOUT_SECONDS,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
            log.warning("OCR failed: %s", type(e).__name__)
            return None
        return dst.read_bytes()


def _tidy(text: str) -> str:
    """Trim the padding that layout extraction adds, keeping enough space to show the columns."""
    lines = [re.sub(r" {4,}", "   ", line.rstrip()) for line in text.splitlines()]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def _read_pages(data: bytes) -> list[str]:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise ParseError("This PDF is password-protected. Save a copy without the password and drop that in New/.")
        pages = []
        for page in reader.pages:
            try:
                text = page.extract_text(extraction_mode="layout")
            except Exception:  # one odd page shouldn't lose the rest; plain mode is more forgiving
                text = page.extract_text()
            pages.append(_tidy(text or ""))
        return pages
    except ParseError:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError) as e:
        raise ParseError(f"Can't read this PDF: {type(e).__name__}") from e


def extract_pages(data: bytes, ocr: Ocr | None = ocr_pdf) -> list[str]:
    """The text of each page. Raises ParseError if the file isn't a readable PDF or has no text at all."""
    if not data.lstrip().startswith(b"%PDF"):
        raise ParseError("Not a PDF file.")
    pages = _read_pages(data)
    if ocr is not None and any(len(p) < MIN_PAGE_CHARS for p in pages):
        scanned = ocr(data)
        if scanned is not None:
            pages = _read_pages(scanned)
    if not any(len(p) >= MIN_PAGE_CHARS for p in pages):
        raise ParseError("No text in this PDF (a scan, and OCR found nothing).")
    return pages
