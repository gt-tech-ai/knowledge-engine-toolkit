"""Scope nodes and budget windows of the Redis token ledger.

A call's ``UsageScope`` belongs to up to four **nodes** (the org, its team, its workspace
and its user); every node keeps its own daily counters and its own limits, and a period is
a sum of those days. The enforcement ceiling is read on those nodes and on every further
team of the caller. This module is the pure part of that layout: which nodes a scope has
and which days a period covers.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING, Literal

from techai_webutils.core.interfaces.token_ledger import Period

if TYPE_CHECKING:
    from techai_webutils.core.interfaces.token_ledger import UsageScope

Level = Literal["org", "team", "workspace", "user"]
"""The scope levels a limit can sit on, widest first."""

ORG_NODE_ID = "-"
"""The id segment of the org node (the org itself is already in every key)."""

ROLLING_DAYS = 30
"""Days summed by a rolling-30-day period."""

MIN_RESET_DAY = 1
"""The earliest day of the month a monthly period can reset on."""

MAX_RESET_DAY = 28
"""The latest reset day, so every month has it."""

_DECEMBER = 12
"""The month after which a monthly reset rolls into the next year."""

COUNTER_TTL_DAYS = 32
"""Days a daily counter outlives its day (the longest window, a month from a 28th, plus
slack)."""


@dataclass(frozen=True, slots=True)
class ScopeNode:
    """One node of a call's scope: a level and the id at that level."""

    level: Level
    """The scope level."""
    id: str
    """The team, workspace or user id; ``-`` for the org."""

    def key(self) -> str:
        """Return the node's key segment, ``<level>:<id>``.

        Returns:
            The key segment.

        """
        return f"{self.level}:{self.id}"


def scope_nodes(scope: UsageScope) -> list[ScopeNode]:
    """Return the nodes ``scope`` belongs to, widest first (org, team, workspace, user).

    Args:
        scope: Who the call is charged to.

    Returns:
        The org node, then one node per level the scope names.

    """
    nodes = [ScopeNode("org", ORG_NODE_ID)]
    if scope.team_id:
        nodes.append(ScopeNode("team", scope.team_id))
    if scope.workspace_id:
        nodes.append(ScopeNode("workspace", scope.workspace_id))
    if scope.user_id:
        nodes.append(ScopeNode("user", scope.user_id))
    return nodes


def ceiling_nodes(scope: UsageScope) -> list[ScopeNode]:
    """Return the nodes whose enforcement ceiling floors ``scope``'s decisions.

    They are ``scope_nodes`` plus a team node for every team in ``scope.team_ids``,
    each node once: a call is bound by the ceiling of every team its caller belongs to,
    though it charges only one. A team node sits under ``scope.org_id``, so a team of
    another organization is never read; ``team_ids`` itself is trusted, and must list
    every one of the caller's own memberships (see ``UsageScope.team_ids``).

    Args:
        scope: Who the call is charged to, with every team of the caller.

    Returns:
        The charged nodes, then each further team, in ``team_ids`` order.

    """
    nodes = scope_nodes(scope)
    for team in scope.team_ids:
        node = ScopeNode("team", team)
        if team and node not in nodes:
            nodes.append(node)
    return nodes


def clamp_reset_day(day: int) -> int:
    """Return ``day`` limited to the days every month has (1 to 28).

    Args:
        day: The configured reset day.

    Returns:
        ``day``, or the nearest bound.

    """
    return min(max(day, MIN_RESET_DAY), MAX_RESET_DAY)


def next_reset(period: Period, reset_day: int, now: datetime) -> datetime | None:
    """Return when ``period``'s spend next frees up, or ``None`` for a rolling window.

    Daily resets at the next UTC midnight. Monthly resets at 00:00 UTC on the next
    ``reset_day`` (clamped to 1-28): later this month when today is before it, else next
    month. A rolling window frees spend one day at a time, so it has no single reset.

    Args:
        period: The budget period.
        reset_day: The day of the month a monthly period starts on.
        now: The current time.

    Returns:
        The reset instant (UTC), or ``None`` for ``rolling_30d``.

    """
    today = now.astimezone(UTC).date()
    if period is Period.DAILY:
        return datetime.combine(today + timedelta(days=1), time(), tzinfo=UTC)
    if period is Period.ROLLING_30D:
        return None
    reset = clamp_reset_day(reset_day)
    year, month = today.year, today.month
    if today.day >= reset:
        year, month = (year + 1, 1) if month == _DECEMBER else (year, month + 1)
    return datetime(year, month, reset, tzinfo=UTC)


def window_days(period: Period, reset_day: int, now: datetime) -> list[date]:
    """Return the UTC days ``period`` covers at ``now``, oldest first, ending today.

    Daily is today; rolling is today and the 29 days before it; monthly runs from the
    latest ``reset_day`` (clamped to 1-28) on or before today through today.

    Args:
        period: The budget period.
        reset_day: The day of the month a monthly period starts on.
        now: The current time.

    Returns:
        The days, oldest first.

    """
    today = now.astimezone(UTC).date()
    if period is Period.DAILY:
        return [today]
    if period is Period.ROLLING_30D:
        return [today - timedelta(days=ROLLING_DAYS - 1 - i) for i in range(ROLLING_DAYS)]
    reset = clamp_reset_day(reset_day)
    if today.day >= reset:
        start = today.replace(day=reset)
    else:
        start = (today.replace(day=1) - timedelta(days=1)).replace(day=reset)
    return [start + timedelta(days=i) for i in range((today - start).days + 1)]
