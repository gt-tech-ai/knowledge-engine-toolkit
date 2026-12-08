"""The default learning backends: no router artifact, and a sink that drops samples."""

from __future__ import annotations

from typing import TYPE_CHECKING, final, override

from techai_webutils.core.interfaces.routing import (
    RouterArtifactSource,
    RoutingSampleSink,
)

if TYPE_CHECKING:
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
