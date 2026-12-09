"""Unit tests for the Redis token ledger's scope nodes and period windows."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from itertools import pairwise

from hypothesis import given
from hypothesis import strategies as st

from techai_webutils.clients.token_ledger.redis.scopes import (
    MAX_RESET_DAY,
    ROLLING_DAYS,
    ScopeNode,
    clamp_reset_day,
    scope_nodes,
    window_days,
)
from techai_webutils.core.interfaces.token_ledger import Period, UsageScope

_MAX_MONTHLY_DAYS = 31

_NOW = st.builds(
    lambda day: datetime(day.year, day.month, day.day, 12, tzinfo=UTC),
    st.dates(min_value=date(2024, 1, 1), max_value=date(2030, 12, 31)),
)
_RESET_DAY = st.integers(min_value=-5, max_value=40)


def test_scope_nodes_lists_the_org_then_each_level_the_scope_names() -> None:
    """Test that a scope's nodes are the org, then its team, workspace and user.

    **Why this test is important:**
      - Every counter increment and limit read is keyed by these nodes; a missing or
        misordered node is a budget that never binds or a call counted twice.

    **What it tests:**
      - an org-only scope has one node, ``org:-``
      - a full scope has four, widest first, with their ids
    """
    assert scope_nodes(UsageScope(org_id="o")) == [ScopeNode("org", "-")]
    assert [
        n.key()
        for n in scope_nodes(
            UsageScope(org_id="o", team_id="t", workspace_id="w", user_id="u")
        )
    ] == ["org:-", "team:t", "workspace:w", "user:u"]


@given(now=_NOW, reset_day=_RESET_DAY)
def test_window_days_shapes_hold_for_every_date_and_reset_day(
    now: datetime, reset_day: int
) -> None:
    """Test the invariants of every period's window.

    **Why this test is important:**
      - The windows decide which spend counts against a budget; an off-by-one at a month
        boundary or a reset day past a short month silently changes who is blocked.

    **What it tests:**
      - daily is exactly today; rolling is 30 consecutive days ending today
      - monthly is consecutive days ending today, at most 31, starting on the latest
        reset day (clamped to 1-28) on or before today

    Args:
        now: The current time, any UTC instant.
        reset_day: The configured reset day, in and out of the 1-28 range.

    """
    today = now.date()

    assert window_days(Period.DAILY, reset_day, now) == [today]
    rolling = window_days(Period.ROLLING_30D, reset_day, now)
    assert len(rolling) == ROLLING_DAYS
    assert rolling[-1] == today
    monthly = window_days(Period.MONTHLY, reset_day, now)
    assert monthly[-1] == today
    assert len(monthly) <= _MAX_MONTHLY_DAYS
    assert monthly[0].day == clamp_reset_day(reset_day)
    assert all(b - a == timedelta(days=1) for a, b in pairwise(monthly))
    assert clamp_reset_day(reset_day) <= MAX_RESET_DAY


def test_monthly_window_before_the_reset_day_starts_last_month() -> None:
    """Test the month boundary: the 5th with reset day 10 counts from last month's 10th.

    **Why this test is important:**
      - The first days of a month still belong to the previous billing period when the
        reset day is later in the month.

    **What it tests:**
      - 2026-12-05 with reset day 10 starts on 2026-11-10 (26 days)
      - 2026-01-03 with reset day 28 starts on 2025-12-28
    """
    december = window_days(Period.MONTHLY, 10, datetime(2026, 12, 5, 8, tzinfo=UTC))
    january = window_days(Period.MONTHLY, 28, datetime(2026, 1, 3, 8, tzinfo=UTC))

    assert (december[0], len(december)) == (date(2026, 11, 10), 26)
    assert january[0] == date(2025, 12, 28)
