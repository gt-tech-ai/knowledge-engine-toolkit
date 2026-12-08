"""Document format detection by magic bytes, declared format, and extension.

Precedence (magic-first, deliberately stronger than the plan's declared-first note): the
*bytes* are ground truth, so conclusive magic wins over a possibly-wrong extension or an
untrusted declared type ("handle mismatched extensions" + defence against mislabeled
uploads). ZIP (OOXML) is disambiguated by its archive parts. OLE2 is the one inconclusive
magic: it holds every legacy Office format, and only legacy Excel is supported, so an OLE2
file is XLS only when its declared type or extension names a spreadsheet, and UNKNOWN
(unsupported) otherwise. Magic-less text formats fall back to the declared format, then
the filename extension.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

from techai_webutils.core.domain import DocumentFormat

# Extension / declared-token aliases -> canonical format.
_TOKEN_MAP = {
    "pdf": DocumentFormat.PDF,
    "application/pdf": DocumentFormat.PDF,
    "docx": DocumentFormat.DOCX,
    "pptx": DocumentFormat.PPTX,
    "xlsx": DocumentFormat.XLSX,
    "xls": DocumentFormat.XLS,
    "application/vnd.ms-excel": DocumentFormat.XLS,
    "md": DocumentFormat.MD,
    "markdown": DocumentFormat.MD,
    "text/markdown": DocumentFormat.MD,
    "txt": DocumentFormat.TXT,
    "text": DocumentFormat.TXT,
    "text/plain": DocumentFormat.TXT,
    "html": DocumentFormat.HTML,
    "htm": DocumentFormat.HTML,
    "text/html": DocumentFormat.HTML,
    "csv": DocumentFormat.CSV,
    "text/csv": DocumentFormat.CSV,
}
"""Maps an extension or declared-type token (lowercased) to its canonical
``DocumentFormat``."""

# OOXML part-prefix -> format (all share the ZIP magic ``PK\x03\x04``).
_OOXML_PARTS = (
    ("word/", DocumentFormat.DOCX),
    ("ppt/", DocumentFormat.PPTX),
    ("xl/", DocumentFormat.XLSX),
)
"""ZIP archive part-prefix → OOXML format, disambiguating the three formats sharing the
ZIP magic."""

_PDF_MAGIC = b"%PDF-"
"""Leading magic bytes of a PDF file."""
_PDF_HEADER_WINDOW = 1024
"""Bytes a PDF reader searches for the header: the PDF spec lets junk precede it."""
_ZIP_MAGIC = b"PK\x03\x04"
"""Leading magic bytes of a ZIP archive (the OOXML container)."""
_OLE2_MAGIC = b"\xd0\xcf\x11\xe0"
"""Leading magic bytes of an OLE2 compound file (legacy Office .xls, .doc and .ppt)."""

_SPREADSHEETS = frozenset({DocumentFormat.XLS, DocumentFormat.XLSX})
"""The formats whose name on an OLE2 file makes it a legacy workbook (an ``.xlsx`` name
on OLE2 bytes is a legacy workbook saved under the new extension)."""


def _normalize_token(token: str) -> DocumentFormat:
    """Map a declared type or extension token to a canonical format (UNKNOWN if unmapped).

    Args:
        token: A MIME type or extension.

    Returns:
        The detected format, or ``UNKNOWN``.

    """
    return _TOKEN_MAP.get(token.strip().lower().lstrip("."), DocumentFormat.UNKNOWN)


def _ooxml_kind(content: bytes) -> DocumentFormat:
    """Disambiguate a ZIP container into DOCX/PPTX/XLSX by inspecting its parts.

    Args:
        content: The ZIP container's bytes.

    Returns:
        The detected format, or ``UNKNOWN``.

    """
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            names = archive.namelist()
    except (zipfile.BadZipFile, OSError):
        return DocumentFormat.UNKNOWN
    for prefix, fmt in _OOXML_PARTS:
        if any(name.startswith(prefix) for name in names):
            return fmt
    return DocumentFormat.UNKNOWN


def has_pdf_header(head: bytes) -> bool:
    """Report whether ``head`` holds a PDF header where a PDF reader would find it.

    A document resolved to PDF from its declared type or extension alone may not be a
    PDF at all; the parser checks this before converting it.

    Args:
        head: The document's leading bytes (at least its first KiB when available).

    Returns:
        True when ``%PDF-`` occurs in the first 1024 bytes.

    """
    return _PDF_MAGIC in head[:_PDF_HEADER_WINDOW]


def _detect_by_magic(content: bytes) -> DocumentFormat:
    """Detect a format from leading magic bytes.

    UNKNOWN when there is no conclusive signature.

    Args:
        content: The document's bytes.

    Returns:
        The detected format, or ``UNKNOWN``.

    """
    if content.startswith(_PDF_MAGIC):
        return DocumentFormat.PDF
    if content.startswith(_ZIP_MAGIC):
        return _ooxml_kind(content)
    return DocumentFormat.UNKNOWN


def _ole2_kind(declared: str, filename: str) -> DocumentFormat:
    """Resolve an OLE2 compound file from its declared type and name.

    The container holds legacy Word and PowerPoint as well as Excel, and only Excel is
    supported, so the name decides instead of the compound-file streams.

    Args:
        declared: The declared MIME type or extension.
        filename: The document's file name.

    Returns:
        XLS when either names a spreadsheet, otherwise UNKNOWN.

    """
    named = {_normalize_token(declared), _detect_by_extension(filename)}
    if named & _SPREADSHEETS:
        return DocumentFormat.XLS
    return DocumentFormat.UNKNOWN


def _detect_by_extension(filename: str) -> DocumentFormat:
    """Detect a format from the filename extension (UNKNOWN when absent/unmapped).

    Args:
        filename: The document's file name.

    Returns:
        The detected format, or ``UNKNOWN``.

    """
    _, dot, ext = filename.rpartition(".")
    if not dot:
        return DocumentFormat.UNKNOWN
    return _normalize_token(ext)


def detect_format(declared: str, filename: str, content: bytes) -> DocumentFormat:
    """Resolve a document's format from its bytes, declared type, and filename.

    Order: conclusive magic bytes win; OLE2 bytes are XLS only when the declared type or
    the name says spreadsheet (UNKNOWN otherwise); otherwise the declared (event) format;
    otherwise the filename extension; UNKNOWN if nothing resolves.

    Args:
        declared: The declared MIME type or extension.
        filename: The document's file name.
        content: The document's bytes.

    Returns:
        A document's format from its bytes, declared type, and filename.

    """
    if content.startswith(_OLE2_MAGIC):
        return _ole2_kind(declared, filename)
    magic = _detect_by_magic(content)
    if magic is not DocumentFormat.UNKNOWN:
        return magic
    if declared:
        declared_fmt = _normalize_token(declared)
        if declared_fmt is not DocumentFormat.UNKNOWN:
            return declared_fmt
    return _detect_by_extension(filename)


_HEAD_BYTES = 8
"""How many leading bytes ``read_head`` returns: enough for every magic number here."""


def read_head(path: str) -> bytes:
    """Return the first bytes of the file at ``path`` for ``detect_format``.

    An unreadable file returns ``b""``, which leaves detection to the name; whoever opens
    the file next reports the failure.

    Args:
        path: The local file path.

    Returns:
        The file's leading ``_HEAD_BYTES``, or ``b""`` when it cannot be read.

    """
    try:
        with Path(path).open("rb") as handle:
            return handle.read(_HEAD_BYTES)
    except OSError:
        return b""
