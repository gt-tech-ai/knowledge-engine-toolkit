"""Retrieval pipeline interfaces."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from itertools import starmap
from typing import TYPE_CHECKING, Protocol

from techai_webutils.core.interfaces.lifecycle import ManagedResource

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Mapping, Sequence


@dataclass(slots=True)
class RetrievalResult:
    """A single retrieval result with citation information."""

    document_id: str
    """Identifier of the source document this passage was retrieved from."""
    document_name: str
    """Human-readable source document name, for citation display."""
    chunk_content: str
    """The retrieved passage text passed to the answer generator as context."""
    score: float
    """Relevance score of this passage against the query (higher is more relevant)."""
    page_number: int | None
    """Source page the passage appears on (``None`` for non-paginated content)."""
    metadata: dict[str, str]
    """Metadata carried with the chunk (the backend's and the consumer's own keys)."""


@dataclass(slots=True)
class Citation:
    """A citation referencing a source document."""

    document_id: str
    """Identifier of the cited source document."""
    document_name: str
    """Human-readable name of the cited document, for display."""
    chunk: str
    """The specific passage text the citation points to."""
    page_number: int | None
    """Source page the cited passage appears on (``None`` when not paginated/unknown)."""
    confidence: float
    """The extractor's confidence that this citation supports the answer (higher is
    stronger): the retrieval score when citations are positional, the scorer's support
    when verified."""
    attributes: dict[str, str] = field(default_factory=dict)
    """Consumer-chosen passage metadata carried with the citation (see
    ``PassageCitationExtractor``)."""
    chunk_id: str = ""
    """The cited chunk's id in the search backend (the passage's ``chunk_id`` metadata;
    ``""`` when the backend reports none), so a citation names its chunk on any
    backend."""
    span: tuple[int, int] | None = None
    """Character range ``[start, end)`` of the supporting text within ``chunk``; ``None``
    cites the whole chunk."""
    marker: int | None = None
    """The answer's ``[n]`` marker this citation resolves (``None`` when citations are
    positional: the n-th citation is marker ``n``)."""
    supported: bool | None = None
    """Whether a verifying extractor found the passage supports the answer (``None``: not
    verified)."""


@dataclass(frozen=True, slots=True)
class FilterEq:
    """A metadata field equals a value."""

    key: str
    """The metadata field."""
    value: str
    """The value it must equal."""


@dataclass(frozen=True, slots=True)
class FilterIn:
    """A metadata field equals one of several values."""

    key: str
    """The metadata field."""
    values: tuple[str, ...]
    """The values it may equal (at least one)."""


@dataclass(frozen=True, slots=True)
class FilterAnd:
    """Every clause holds."""

    clauses: tuple[FilterExpr, ...]
    """The clauses (at least one)."""


type FilterExpr = FilterEq | FilterIn | FilterAnd
"""A backend-neutral metadata filter: ``eq``, ``in`` and ``and``.

Each backend translates it to its own query language (Bedrock ``RetrievalFilter``, an
OpenSearch ``bool`` filter), so a consumer states a scope once and keeps it across a
backend change. """


def equals_all(fields: Mapping[str, str]) -> FilterExpr:
    """Return the filter requiring every ``fields`` key to equal its value.

    Args:
        fields: Metadata field names and the value each must equal.

    Returns:
        The filter requiring every ``fields`` key to equal its value.

    """
    return FilterAnd(tuple(starmap(FilterEq, fields.items())))


def passage_page(metadata: Mapping[str, str]) -> int | None:
    """Return a passage's page: ``page_number``, else its chunk's ``page_start``.

    A sink stores a chunk's page range as ``page_start``/``page_end``; a page-range
    unit's sidecar stores them as numbers, which Bedrock may hand back as ``"7.0"``, so a
    whole-number float is accepted. Every retrieval engine reads the page through this,
    so one stored chunk cites the same page from any backend.

    Args:
        metadata: The passage's metadata, every value a string.

    Returns:
        The page, or ``None`` when neither key holds a whole number.

    """
    raw = metadata.get("page_number") or metadata.get("page_start")
    if raw is None:
        return None
    whole, _, fraction = raw.partition(".")
    if not whole.isdigit() or fraction.strip("0"):
        return None
    return int(whole)


@dataclass
class QueryIntent:
    """Classified intent of a user query."""

    intent_type: str  # "factual", "analytical", "comparative", "procedural"
    """The classified intent category: ``factual``, ``analytical``, ``comparative``, or
    ``procedural``."""
    confidence: float
    """The classifier's confidence in the assigned ``intent_type`` (higher is more
    certain)."""
    entities: list[str]
    """Named entities the classifier extracted from the query."""
    keywords: list[str]
    """Salient keywords extracted from the query, used to steer retrieval."""


@dataclass(slots=True)
class HistoryTurn:
    """A prior conversation turn, role-tagged for query rewriting + answer generation.

    ``role`` is ``"user"`` or ``"assistant"``; system turns are never carried as history
    (the prompt strategies inject them separately).
    """

    role: str
    """The turn's speaker: ``"user"`` or ``"assistant"`` (system turns are never carried
    as history)."""
    content: str
    """The turn's message text."""


class RetrievalEngine(ManagedResource, ABC):
    """Abstract retrieval engine for searching documents."""

    @abstractmethod
    async def retrieve(
        self,
        query: str,
        *,
        top_k: int = 10,
        filters: dict[str, str] | None = None,
        where: FilterExpr | None = None,
        index_id: str | None = None,
    ) -> list[RetrievalResult]:
        """Retrieve relevant document chunks for a query.

        ``filters`` is the caller's request scope (e.g. a tenant or the caller's access
        level); a backend may push some of it down, and ``FilteringRetrievalEngine``
        policies re-validate against it. ``where`` narrows further inside that scope (for
        example a tag or repository) and every backend pushes it down; ``in`` on a
        list-valued field matches any element on the vector stores. ``index_id`` selects
        the index to query per call (e.g. a knowledge base per tenant); ``None`` uses the
        engine's construction-time index. An engine constructed with no default index and
        called with ``None`` must fail loudly, not silently fall back.

        Args:
            query: The search query.
            top_k: The most chunks to return.
            filters: Metadata every returned chunk must match; ``None`` matches all.
            where: A further filter ANDed with ``filters``; ``None`` adds none.
            index_id: The index to search; ``None`` searches the engine's default.

        Returns:
            The best-matching chunks, best first.

        """


class PassagePolicy(Protocol):
    """A rule every retrieved passage must pass to reach the caller.

    ``FilteringRetrievalEngine`` applies it.

    Consumers implement it for their own scope rules; ``clients/retrieval/filtering``
    ships ``MinScore``, ``MetadataEquals`` and ``OrdinalCeiling``.
    """

    def admits(self, passage: RetrievalResult, request: Mapping[str, str]) -> bool:
        """Return True iff ``passage`` may be returned for ``request``.

        The call's filters decide.

        Args:
            passage: A retrieved passage.
            request: The request's attributes (for example the caller's clearance).

        Returns:
            ``True`` when ``passage`` may be returned for ``request``.

        """
        ...


class CitationExtractor(ABC):
    """Abstract citation extractor for identifying source references.

    Chunk-level, with document metadata.
    """

    @abstractmethod
    async def extract(
        self, answer: str, sources: list[RetrievalResult]
    ) -> list[Citation]:
        """Extract citations from a generated answer against source documents.

        Args:
            answer: The generated answer.
            sources: The passages the answer was generated from.

        Returns:
            The citations linking the answer's claims to ``sources``.

        """


class QueryRewriter(ABC):
    """Abstract query rewriter for improving retrieval quality.

    E.g. expansion or LLM rewriting.
    """

    @abstractmethod
    async def rewrite(
        self, query: str, history: Sequence[HistoryTurn] | None = None
    ) -> list[str]:
        """Rewrite a query into one or more optimized variants.

        Prior conversation turns inform it.

        Args:
            query: The user's query.
            history: Earlier conversation turns, oldest first; ``None`` when there are
                none.

        Returns:
            One or more rewritten queries, best first.

        """


class IntentClassifier(ABC):
    """Abstract intent classifier for understanding query purpose."""

    @abstractmethod
    async def classify(self, query: str) -> QueryIntent:
        """Classify the intent of a user query.

        Args:
            query: The user's query.

        Returns:
            The query's intent type and its keywords.

        """


class AnswerGenerator(ABC):
    """Abstract answer generator: the RAG generate step.

    Retrieved passages and the query become a cited answer.

    Generation is single-pass with inline citation markers, streaming or unary.
    """

    @abstractmethod
    def stream(
        self,
        query: str,
        passages: list[RetrievalResult],
        history: Sequence[HistoryTurn] | None = None,
    ) -> AsyncIterator[str]:
        """Stream the generated answer token by token.

        An async generator: iterate, don't await.

        ``history`` is supplied to the prompt as non-citable context; passages remain the
        only citable source.

        Args:
            query: The user's query.
            passages: The retrieved passages to ground the answer in.
            history: Earlier conversation turns, oldest first; ``None`` when there are
                none.

        Returns:
            An iterator over the answer's text deltas.

        """

    @abstractmethod
    async def complete(
        self,
        query: str,
        passages: list[RetrievalResult],
        history: Sequence[HistoryTurn] | None = None,
    ) -> str:
        """Generate the full (non-streaming) answer.

        It is built from the query, the retrieved passages and the history.

        ``history`` is non-citable context; passages remain the only citable source.

        Args:
            query: The user's query.
            passages: The retrieved passages to ground the answer in.
            history: Earlier conversation turns, oldest first; ``None`` when there are
                none.

        Returns:
            The whole answer.

        """
