"""The default learning backends.

No router artifact, a sink that drops samples (and a reader that finds none), and no
ranker priors.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, final, override

from techai_webutils.core.interfaces.routing import (
    PriorSource,
    RouterArtifactSource,
    RoutingSampleSink,
    RoutingSampleSource,
)
from techai_webutils.core.types.routing import RankerPriors

if TYPE_CHECKING:
    from datetime import date

    from techai_webutils.core.types.route_classifier import RouterArtifact, RoutingSample


@final
class NoRouterArtifactSource(RouterArtifactSource):
    """A registry that holds nothing, so a distilled classifier always falls back."""

    @override
    async def load(self, version: str) -> RouterArtifact | None:
        """Find nothing.

        Args:
            version: The version asked for.

        Returns:
            ``None``.

        """
        del version
        return None


@final
class NoopRoutingSampleSink(RoutingSampleSink):
    """Drops every training sample (no tenant's labels are kept)."""

    @override
    async def publish(self, sample: RoutingSample) -> None:
        """Drop ``sample``.

        Args:
            sample: The label.

        """
        del sample


@final
class NoRoutingSampleSource(RoutingSampleSource):
    """Holds no samples (the reader of the ``noop`` sink)."""

    @override
    async def read(
        self, *, since: date, until: date, sources: frozenset[str]
    ) -> list[RoutingSample]:
        """Find nothing.

        Args:
            since: The first day asked for.
            until: The last day asked for.
            sources: The sources asked for.

        Returns:
            No samples.

        """
        del since, until, sources
        return []


@final
class NoPriorSource(PriorSource):
    """Holds no priors, so a historical ranker always ranks in its fallback's order."""

    @override
    async def load(self) -> RankerPriors:
        """Return the empty snapshot.

        Returns:
            Priors with no rows, version ``none``.

        """
        return RankerPriors(version="none")
