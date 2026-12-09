"""Tests for the parse-quality signals and their regression rule (``parse_quality``).

The signals need no hand-written answer: they count what a faithful parse never
produces (``(cid:N)`` placeholders, unreadable characters, run-together words, invented
table rows) and what it must produce (page ranges, the page text's length). The rule
decides whether a new score is worse than a pinned baseline.
"""

from dataclasses import replace

import pytest

from techai_webutils.core.domain import (
    DocumentFormat,
    ParsedDocument,
    ParseQuality,
    regressions,
    score_parse,
)

_CLEAN = (
    "Call me Ishmael. Some years ago, never mind how long precisely.\n\n"
    "https://example.org/a-very-long-path-segment"
)
"""Readable text with spaces, a URL, and no table."""

_BROKEN = (
    "(cid:12)Callmeishmaelsomeyearsago never(cid:3) mind \ufffd\ue053\n\n"
    "| x | y |\n| --- | --- |\n| 1 | 2 |"
)
"""Text with two placeholders, one run-together sentence among five words, two
unreadable characters (U+FFFD and a Private Use Area code point) and three pipe rows."""

_PLACEHOLDERS = 2
"""The ``(cid:`` placeholders in ``_BROKEN``."""

_PIPE_ROWS = 3
"""The pipe rows in ``_BROKEN``."""


def _doc(markdown: str) -> ParsedDocument:
    """Wrap ``markdown`` as a parsed PDF.

    Args:
        markdown: The document's Markdown.

    Returns:
        The parsed document.

    """
    return ParsedDocument(markdown_content=markdown, document_format=DocumentFormat.PDF)


def test_clean_text_scores_zero_on_every_fault() -> None:
    """Test that a faithful parse shows none of the faults the signals count.

    **Why this test is important:**
      - A signal that fires on clean text would make every baseline noisy, and a 5%
        tolerance on noise lets real regressions through.

    **What it tests:**
      - Clean prose with a long URL has no placeholders, unreadable characters,
        merged words or table rows; with no chunks or baseline the page coverage and
        length ratio are not measured.
    """
    score = score_parse(_doc(_CLEAN), has_tables=False)
    assert score.cid_placeholders == 0
    assert score.unreadable_share == pytest.approx(0.0)
    assert score.merged_word_rate == pytest.approx(0.0)
    assert score.table_rows == 0
    assert score.page_coverage is None
    assert score.length_ratio is None


def test_broken_text_counts_each_fault() -> None:
    """Test that each fault the dissertation showed is counted.

    **Why this test is important:**
      - These are the faults a typeset PDF parse produced while every test passed; the
        corpus gate exists to see them.

    **What it tests:**
      - Two ``(cid:`` placeholders; two unreadable characters (U+FFFD, a Private Use
        Area code point) of the text's visible characters; one 15+-letter token of the
        five word tokens (placeholders removed first); three pipe rows in a document
        marked as having no tables, and none counted when it has tables; page
        coverage over the chunks' pages; the length against a baseline.
    """
    doc = _doc(_BROKEN)
    score = score_parse(
        doc, has_tables=False, chunk_pages=[1, None, 2, 3], baseline_chars=200
    )
    assert score.cid_placeholders == _PLACEHOLDERS
    visible = sum(1 for c in _BROKEN if not c.isspace())
    assert score.unreadable_share == pytest.approx(2 / visible)
    assert score.merged_word_rate == pytest.approx(1 / 5)
    assert score.table_rows == _PIPE_ROWS
    assert score.page_coverage == pytest.approx(0.75)
    assert score.length_ratio == pytest.approx(len(_BROKEN.strip()) / 200)
    assert score_parse(doc, has_tables=True).table_rows == 0


_BASE = ParseQuality(
    cid_placeholders=0,
    unreadable_share=0.02,
    merged_word_rate=0.10,
    table_rows=0,
    page_coverage=0.9,
    length_ratio=1.0,
)
"""A baseline with two zero signals and four non-zero ones."""


@pytest.mark.parametrize(
    ("change", "worse"),
    [
        ({}, []),
        ({"cid_placeholders": 1}, ["cid_placeholders"]),
        ({"table_rows": 1}, ["table_rows"]),
        ({"unreadable_share": 0.021}, []),
        ({"unreadable_share": 0.0211}, ["unreadable_share"]),
        ({"merged_word_rate": 0.106}, ["merged_word_rate"]),
        ({"merged_word_rate": 0.01}, []),
        ({"page_coverage": 0.89}, ["page_coverage"]),
        ({"page_coverage": None}, ["page_coverage"]),
        ({"page_coverage": 1.0}, []),
        ({"length_ratio": 0.951}, []),
        ({"length_ratio": 0.94}, ["length_ratio"]),
    ],
)
def test_regressions_apply_the_adr_rule(
    change: dict[str, float | None], worse: list[str]
) -> None:
    """Test the regression rule of ADR-0171 decision 6, signal by signal.

    **Why this test is important:**
      - The rule is the gate: too loose and a parser change that hurts real files
        merges; too strict and harmless variation blocks every change.

    **What it tests:**
      - A signal whose baseline is zero fails on any rise; another fails above 5% over
        its baseline and passes at or under it or on any improvement; page coverage
        fails on any drop (or on going unmeasured); the length ratio fails on a drop of
        more than 5%.

    Args:
        change: The signals that differ from the baseline.
        worse: The signals the rule must report.

    """
    assert regressions(replace(_BASE, **change), _BASE) == worse
