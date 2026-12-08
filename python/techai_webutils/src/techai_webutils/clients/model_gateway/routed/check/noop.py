"""The ``noop`` route checker: accepts every draft (what ``check: none`` runs)."""

from __future__ import annotations

from typing import TYPE_CHECKING, final, override

from techai_webutils.core.interfaces.routing import RouteChecker
from techai_webutils.core.types.routing import CheckVerdict

if TYPE_CHECKING:
    from techai_webutils.core.types.routing import Plan, RouteRequirements


@final
class NoopRouteChecker(RouteChecker):
    """Accepts every draft with full confidence."""

    @override
    async def check(
        self, plan: Plan, requirements: RouteRequirements, draft: str
    ) -> CheckVerdict:
        """Accept ``draft``.

        Args:
            plan: The plan the draft was served under.
            requirements: What the call needed.
            draft: The draft.

        Returns:
            An accepting verdict.

        """
        del plan, requirements, draft
        return CheckVerdict(ok=True, confidence=1.0)
