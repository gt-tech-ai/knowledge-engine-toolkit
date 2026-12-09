"""Chunker stage-collaborator contract: split parsed text into retrieval-sized chunks.

The embedding-granularity chunk seam a ``KnowledgeBase`` indexer applies per index unit
(NOT a standalone stage — an index-stage collaborator). Config-selected backends in
``techai_webutils.clients.chunking`` satisfy it. A structure-aware backend (the
``sentence`` kind) also satisfies ``StructuredChunker``: each chunk keeps its source span,
section path, element type and the entities inside it. ``with_page_ranges`` stamps the
source pages onto the chunks a chunker left unranged. Imported by full submodule path
(not re-exported from ``core.interfaces``).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from techai_webutils.core.domain import page_range_of

if TYPE_CHECKING:
    from collections.abc import Sequence

    from techai_webutils.core.domain import PageSpan, Turn
    from techai_webutils.core.interfaces.annotator import Entity


@runtime_checkable
class Chunker(Protocol):
    """Split document text into retrieval-sized chunks for embedding.

    One backend per Kind.
    """

    def chunk(self, text: str) -> list[str]:
        """Return the non-empty, size-bounded chunks of ``text``.

        Deterministic, so indexing is reproducible.

        Args:
            text: The document text to split.

        Returns:
            The chunks, in order; never an empty chunk.

        """
        ...


@dataclass(frozen=True, slots=True)
class StructuredChunk:
    """One chunk with where it came from.

    ``[start, end)`` is the chunk's range of the source text. Consecutive chunks may
    overlap (the configured overlap); with the overlaps removed, the ranges tile the text.
    ``text`` is what is embedded: the source range, except that a table piece after the
    first repeats the table's header rows first.
    """

    text: str
    """The text to embed and index."""
    start: int
    """Offset of the chunk's first source character."""
    end: int
    """Offset one past the chunk's last source character."""
    section_path: tuple[str, ...] = ()
    """The headings the chunk sits under, outermost first."""
    element_type: str = "paragraph"
    """``paragraph``, ``table``, ``code`` or ``heading`` (a section with no body)."""
    caption: str = ""
    """A table chunk's caption; empty otherwise."""
    entities: tuple[Entity, ...] = ()
    """The input entities wholly inside ``[start, end)``, in text order."""
    turns: tuple[Turn, ...] = ()
    """The input transcript turns the chunk overlaps, in order (their ids and
    speakers)."""
    page_start: int | None = None
    """The first source page the chunk touches (1-based); ``None`` for a chunker that
    does not track pages, or a document that has none."""
    page_end: int | None = None
    """The last source page the chunk touches; ``None`` when ``page_start`` is."""


def with_page_ranges(
    chunks: Sequence[StructuredChunk], spans: Sequence[PageSpan]
) -> list[StructuredChunk]:
    """Return ``chunks`` with the pages of each unranged chunk filled in.

    A chunk that already carries ``page_start`` keeps it (its chunker tracked pages
    itself), and a chunk ``page_range_of`` cannot place stays unranged. The input chunks
    are not changed: a stamped chunk is a new object.

    Args:
        chunks: The chunks of one document, with offsets into its markdown.
        spans: That document's page spans (``core.domain.page_spans``).

    Returns:
        The chunks, in order, each ranged where its pages are known.

    """
    stamped: list[StructuredChunk] = []
    for chunk in chunks:
        pages = (
            None
            if chunk.page_start is not None
            else page_range_of(spans, chunk.start, chunk.end)
        )
        stamped.append(
            chunk
            if pages is None
            else replace(chunk, page_start=pages[0], page_end=pages[1])
        )
    return stamped


@runtime_checkable
class StructuredChunker(Chunker, Protocol):
    """A chunker that also reports each chunk's span, section and type."""

    def chunk_spans(
        self,
        text: str,
        *,
        entities: Sequence[Entity] = (),
        turns: Sequence[Turn] = (),
        language: str | None = None,
    ) -> list[StructuredChunk]:
        """Return ``text``'s chunks with their spans, sections and types.

        ``entities`` (offsets into ``text``) are attached to the chunks that contain them;
        ``turns`` (offsets into ``text``) to every chunk they overlap. ``language`` picks
        the sentence rules (None uses the chunker's default).

        Args:
            text: The document text to split.
            entities: Entities found in ``text``; a chunk boundary never splits one.
            turns: Speaker turns in ``text``; a chunk keeps to one turn where it can.
            language: The text's language code, or ``None`` to let the chunker decide.

        Returns:
            The chunks, in order, each with its span, section path and type.

        """
        ...
