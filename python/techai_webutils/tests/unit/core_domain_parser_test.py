"""Tests for the page-span lookups.

``core.domain`` ``page_index`` and ``page_range_of`` turn a text offset, or a chunk's
offsets, into the source pages it sits on; ``core.interfaces.chunker.with_page_ranges``
stamps those pages onto chunks that a chunker left unranged.
"""

from hypothesis import given, settings
from hypothesis import strategies as st

from techai_webutils.core.domain import PageSpan, page_index, page_range_of
from techai_webutils.core.interfaces.chunker import StructuredChunk, with_page_ranges

_SPANS = (PageSpan(1, 0, 10), PageSpan(2, 12, 22), PageSpan(3, 24, 34))
"""Three pages, ten characters each, separated by two-character gaps."""


def test_page_range_of_maps_a_chunk_to_the_pages_it_touches() -> None:
    """Test that a chunk maps to the first and last page its characters sit on.

    **Why this test is important:**
      - A citation names the page a passage came from; a chunk built by any chunker
        must carry the pages its text spans, or the citation points nowhere.

    **What it tests:**
      - A chunk wholly inside page 2 maps to (2, 2); one spanning pages 1-3 maps to
        (1, 3); the end offset is exclusive, so a chunk ending at page 2's start stays
        on page 1.
    """
    assert page_range_of(_SPANS, 14, 20) == (2, 2)
    assert page_range_of(_SPANS, 2, 30) == (1, 3)
    assert page_range_of(_SPANS, 0, 12) == (1, 1)


def test_page_range_of_maps_gaps_to_the_page_before() -> None:
    """Test that an offset outside every span maps to the page before it.

    **Why this test is important:**
      - Text between two located pages (a page whose text was not found, joining
        whitespace) still belongs to the document; the ``page_range`` chunker has always
        given it the previous page, and the shared lookup must keep that rule.

    **What it tests:**
      - A chunk starting in the gap after page 1 starts on page 1; a chunk before the
        first span maps to the first page.
    """
    spans = (PageSpan(2, 5, 10), PageSpan(3, 20, 30))
    assert page_range_of(spans, 12, 25) == (2, 3)
    assert page_range_of(spans, 0, 3) == (2, 2)
    assert page_index(spans, 0) == 0
    assert page_index(spans, 25) == 1


def test_page_range_of_is_none_without_spans_or_offsets() -> None:
    """Test that a chunk with no locatable pages gets no range.

    **Why this test is important:**
      - A non-PDF has no page spans, and a fixed-size chunk the text does not contain
        verbatim carries ``(-1, -1)``; inventing page 1 for either would cite a page
        the passage is not on.

    **What it tests:**
      - No spans, or a negative start or end, returns ``None``.
    """
    assert page_range_of((), 0, 10) is None
    assert page_range_of(_SPANS, -1, -1) is None
    assert page_range_of(_SPANS, 3, -1) is None


def test_with_page_ranges_fills_only_unranged_chunks() -> None:
    """Test that stamping fills the chunks with no pages and leaves the others.

    **Why this test is important:**
      - A chunker that tracks pages itself (``page_range``) knows better than an
        offset lookup; stamping must only fill the gaps other chunkers leave, and must
        not mutate chunks other code still holds.

    **What it tests:**
      - An unranged chunk gets its pages; a ranged chunk keeps its own; an unlocatable
        chunk stays unranged; the input chunks are unchanged and new objects come back.
    """
    unranged = StructuredChunk("b", 14, 20)
    ranged = StructuredChunk("a", 0, 30, page_start=7, page_end=7)
    unlocated = StructuredChunk("c", -1, -1)
    stamped = with_page_ranges([unranged, ranged, unlocated], _SPANS)
    assert [(c.page_start, c.page_end) for c in stamped] == [
        (2, 2),
        (7, 7),
        (None, None),
    ]
    assert unranged.page_start is None
    assert stamped[0] is not unranged


@st.composite
def _layouts(draw: st.DrawFn) -> tuple[tuple[PageSpan, ...], int, int]:
    """Draw ascending page spans with gaps, plus a chunk's offsets.

    Args:
        draw: Hypothesis's draw function.

    Returns:
        The spans and a chunk's ``(start, end)`` with ``start < end``.

    """
    lengths = draw(st.lists(st.integers(1, 20), min_size=1, max_size=12))
    gaps = draw(st.lists(st.integers(0, 5), min_size=len(lengths), max_size=len(lengths)))
    spans: list[PageSpan] = []
    cursor = 0
    for number, (length, gap) in enumerate(zip(lengths, gaps, strict=True), start=1):
        cursor += gap
        spans.append(PageSpan(number, cursor, cursor + length))
        cursor += length
    start = draw(st.integers(0, cursor))
    end = draw(st.integers(start + 1, cursor + 5))
    return tuple(spans), start, end


@settings(max_examples=200, deadline=None)
@given(_layouts())
def test_page_range_of_is_ordered_and_within_the_spans(
    layout: tuple[tuple[PageSpan, ...], int, int],
) -> None:
    """Test that every range is ordered and names pages the document has.

    **Why this test is important:**
      - A range whose start is after its end, or names a page the spans do not hold,
        would render as a nonsense citation for any layout the examples miss.

    **What it tests:**
      - Over random span layouts with gaps and any chunk inside or past the text, the
        range exists, ``page_start <= page_end``, and both are page numbers in the spans.

    Args:
        layout: The spans and the chunk's offsets.

    """
    spans, start, end = layout
    pages = page_range_of(spans, start, end)
    assert pages is not None
    numbers = {span.page_number for span in spans}
    assert pages[0] <= pages[1]
    assert pages[0] in numbers
    assert pages[1] in numbers
