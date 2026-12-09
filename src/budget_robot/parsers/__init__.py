"""Parsers turn a file's bytes into Statements. Each format has one module."""

from __future__ import annotations

from pathlib import PurePath

OFX_EXTENSIONS = {".ofx", ".qfx", ".qbo"}
TABULAR_EXTENSIONS = {".csv", ".xlsx", ".xls"}
LATER_EXTENSIONS = {".pdf"}  # PDF support arrives in Phase 3


class ParseError(Exception):
    """The file can't be read as its format. The message is shown in the Imports tab and on the file in Failed/."""


def kind_of(name: str, mime_type: str = "") -> str:
    """Return "ofx", "tabular", "later" or "unknown" for a file name (and Drive MIME type)."""
    if mime_type == "application/vnd.google-apps.spreadsheet":
        return "tabular"
    ext = PurePath(name).suffix.lower()
    if ext in OFX_EXTENSIONS:
        return "ofx"
    if ext in TABULAR_EXTENSIONS:
        return "tabular"
    if ext in LATER_EXTENSIONS:
        return "later"
    return "unknown"
