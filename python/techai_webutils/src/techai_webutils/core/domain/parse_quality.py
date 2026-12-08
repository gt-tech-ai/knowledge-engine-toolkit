"""Parse-quality signals that need no hand-written answer, and their regression rule.

A parse is scored on what a faithful parse never produces and on what it must produce:

- ``cid_placeholders``: ``(cid:N)`` placeholders, written for a glyph with no Unicode map;
- ``unreadable_share``: U+FFFD and Private Use Area characters among the visible ones;
- ``merged_word_rate``: tokens of 15 or more letters among the word tokens, a
  vocabulary-free proxy for words run together (no word list, so no licence to record);
- ``table_rows``: pipe rows in a document known to have no tables (invented tables);
- ``page_coverage``: the share of chunks carrying a page range;
- ``length_ratio``: the text's length against a baseline's (text lost or duplicated).

``score_parse`` is a pure function of a parse, and ``regressions`` applies the rule a
pinned corpus is gated on: a signal whose baseline is zero must stay zero, any other
may get worse by at most the tolerance (5%), page coverage may not drop, and the
length ratio may not fall by more than the tolerance.
"""

from __future__ import annotations

import re
import string
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from techai_webutils.core.domain.parser import ParsedDocument

_CID = re.compile(r"\(cid:\d+\)")
"""A ``(cid:N)`` placeholder, as pdfminer writes an unmapped glyph."""

_PIPE_ROW = re.compile(r"^\s*\|.*\|\s*$", re.MULTILINE)
"""A Markdown table row: a line that starts and ends with a pipe."""

_REPLACEMENT = "\ufffd"
"""U+FFFD, the character a decoder writes for bytes it cannot read."""

_WORD_EDGES = string.punctuation + "\u00ab\u00bb\u2018\u2019\u201c\u201d"
"""Characters stripped from a token's ends before it is judged a word (ASCII
punctuation, guillemets, curly quotes)."""

MERGED_WORD_LETTERS = 15
"""The letters a token needs to count as run-together words (few English words are
this long; a sentence whose spaces were dropped always is)."""

DEFAULT_TOLERANCE = 0.05
"""How much worse than its baseline a non-zero signal may get (5%)."""


@dataclass(frozen=True, slots=True)
class ParseQuality:
    """One parse's quality signals."""

    cid_placeholders: int
    """How many ``(cid:N)`` placeholders the Markdown holds."""
    unreadable_share: float
    """U+FFFD and Private Use Area characters over the visible characters; 0 for empty
    text."""
    merged_word_rate: float
    """Tokens of ``MERGED_WORD_LETTERS`` or more letters over the word tokens (all-letter
    tokens once surrounding punctuation is stripped); 0 with no word tokens."""
    table_rows: int
    """Pipe rows in a document known to have no tables; 0 for one that has tables."""
    page_coverage: float | None
    """The share of chunks with a page range; ``None`` when no chunks were scored."""
    length_ratio: float | None
    """The stripped Markdown's length over the baseline's; ``None`` without a
    baseline."""


def _unreadable(char: str) -> bool:
    """Return whether ``char`` reads as nothing: U+FFFD or a Private Use Area code point.

    Args:
        char: One character.

    Returns:
        Whether it is unreadable.

    """
    return char == _REPLACEMENT or unicodedata.category(char) == "Co"


def _merged_word_rate(text: str) -> float:
    """Return the share of word tokens long enough to be words run together.

    Args:
        text: The text, ``(cid:N)`` placeholders already removed.

    Returns:
        The share; 0 with no word tokens.

    """
    words = [
        word
        for word in (token.strip(_WORD_EDGES) for token in text.split())
        if word.isalpha()
    ]
    if not words:
        return 0.0
    return sum(1 for word in words if len(word) >= MERGED_WORD_LETTERS) / len(words)


def score_parse(
    doc: ParsedDocument,
    *,
    has_tables: bool,
    chunk_pages: Sequence[int | None] | None = None,
    baseline_chars: int | None = None,
) -> ParseQuality:
    """Score one parse's Markdown on the signals that need no answer key.

    Args:
        doc: The parsed document.
        has_tables: Whether the source document has real tables; pipe rows count as
            invented only when it has none.
        chunk_pages: Each chunk's first page (``page_start``), ``None`` for an unranged
            chunk; ``None`` or empty leaves page coverage unmeasured.
        baseline_chars: The baseline parse's stripped Markdown length; ``None`` or 0
            leaves the length ratio unmeasured.

    Returns:
        The signals.

    """
    text = doc.markdown_content
    visible = [char for char in text if not char.isspace()]
    unreadable = sum(1 for char in visible if _unreadable(char))
    pages = list(chunk_pages or [])
    return ParseQuality(
        cid_placeholders=len(_CID.findall(text)),
        unreadable_share=unreadable / len(visible) if visible else 0.0,
        merged_word_rate=_merged_word_rate(_CID.sub(" ", text)),
        table_rows=0 if has_tables else len(_PIPE_ROW.findall(text)),
        page_coverage=(
            sum(1 for page in pages if page is not None) / len(pages) if pages else None
        ),
        length_ratio=len(text.strip()) / baseline_chars if baseline_chars else None,
    )


def regressions(
    score: ParseQuality, baseline: ParseQuality, tolerance: float = DEFAULT_TOLERANCE
) -> list[str]:
    """Return the signals on which ``score`` is worse than ``baseline``.

    A fault count whose baseline is zero is worse on any rise; another is worse above
    ``baseline * (1 + tolerance)``. Page coverage is worse on any drop, or when it was
    measured and no longer is. The length ratio is worse below
    ``baseline * (1 - tolerance)``, or when it was measured and no longer is. An
    improvement is never a regression.

    Args:
        score: The new score.
        baseline: The pinned score.
        tolerance: The share a non-zero signal may worsen by.

    Returns:
        The names of the worse signals, fault counts first, in field order.

    """
    worse: list[str] = []
    faults = (
        ("cid_placeholders", score.cid_placeholders, baseline.cid_placeholders),
        ("unreadable_share", score.unreadable_share, baseline.unreadable_share),
        ("merged_word_rate", score.merged_word_rate, baseline.merged_word_rate),
        ("table_rows", score.table_rows, baseline.table_rows),
    )
    for name, new, old in faults:
        if new > 0 if old == 0 else new > old * (1 + tolerance):
            worse.append(name)
    if baseline.page_coverage is not None and (
        score.page_coverage is None or score.page_coverage < baseline.page_coverage
    ):
        worse.append("page_coverage")
    if baseline.length_ratio is not None and (
        score.length_ratio is None
        or score.length_ratio < baseline.length_ratio * (1 - tolerance)
    ):
        worse.append("length_ratio")
    return worse
