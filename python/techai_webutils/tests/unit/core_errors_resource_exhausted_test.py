"""Unit tests for the RESOURCE_EXHAUSTED quota code and ``QuotaExceededError``.

A spent quota or budget must reach callers as HTTP 429 / gRPC RESOURCE_EXHAUSTED and must
never be retried by the resiliency stack, because a retry inside the window only burns
another quota check.
"""

from unittest.mock import AsyncMock

import pytest

from techai_webutils.core.errors import AppError, ErrorCode, QuotaExceededError
from techai_webutils.foundation.decorate import exec_op, new_retry
from techai_webutils.foundation.resilience.retrier import (
    ExponentialRetrier,
    ExponentialRetrierConfig,
)

_EXPECTED_HTTP_STATUS = 429
_EXPECTED_GRPC_STATUS = 8


def test_resource_exhausted_maps_429_and_grpc_8() -> None:
    """Test that RESOURCE_EXHAUSTED maps to HTTP 429 and gRPC 8.

    **Why this test is important:**
      - Callers decide to back off from the wire status; a quota rejection surfacing as
        500 reads as a server bug and pages on-call instead of slowing the client down.

    **What it tests:**
      - ``ErrorCode.RESOURCE_EXHAUSTED`` has the wire value ``"RESOURCE_EXHAUSTED"``
      - ``http_status`` is 429 and ``grpc_status`` is 8
    """
    err = AppError(ErrorCode.RESOURCE_EXHAUSTED, "org budget spent")

    assert ErrorCode.RESOURCE_EXHAUSTED.value == "RESOURCE_EXHAUSTED"
    assert err.http_status == _EXPECTED_HTTP_STATUS
    assert err.grpc_status == _EXPECTED_GRPC_STATUS


def test_quota_exceeded_error_is_neither_transient_nor_permanent() -> None:
    """Test that ``QuotaExceededError`` carries the quota code and its details.

    It is unclassified.

    **Why this test is important:**
      - Transient would make retry loops hammer the quota; permanent would dead-letter
        work that succeeds once the window resets.

    **What it tests:**
      - code is RESOURCE_EXHAUSTED, details are exactly ``{"org_id", "reason"}``
      - ``is_transient`` and ``is_permanent`` are both False
    """
    err = QuotaExceededError(
        "monthly token budget spent", org_id="org-1", reason="budget_exhausted"
    )

    assert err.code is ErrorCode.RESOURCE_EXHAUSTED
    assert err.message == "monthly token budget spent"
    assert err.details == {"org_id": "org-1", "reason": "budget_exhausted"}
    assert err.is_transient is False
    assert err.is_permanent is False


@pytest.mark.asyncio
async def test_retry_layer_does_not_retry_quota_exceeded() -> None:
    """Test that the retry layer makes exactly one attempt on a quota rejection.

    **Why this test is important:**
      - The retry layer is the one place transient classification turns into extra calls;
        a retried quota error multiplies load on the very budget check that rejected it.

    **What it tests:**
      - the ``QuotaExceededError`` propagates unchanged and the operation runs once
    """
    raised = QuotaExceededError("spent", org_id="org-1", reason="budget_exhausted")
    op = AsyncMock(side_effect=raised)
    retry = new_retry(ExponentialRetrier(ExponentialRetrierConfig(initial_interval=0.0)))

    with pytest.raises(QuotaExceededError) as caught:
        await exec_op(retry, "Call", op)

    assert caught.value is raised
    assert op.await_count == 1


def test_quota_exceeded_error_carries_binding_and_reset_only_when_given() -> None:
    """Test that a refusal can name the budget that refused and when it frees up.

    **Why this test is important:**
      - A caller shown "budget exhausted" needs to know which budget and when to retry;
        a request-rate refusal has neither, and must keep its two-key details.

    **What it tests:**
      - ``binding`` and ``resets_at`` land in ``details`` when given
      - they are absent when empty, so the request-rate refusal's details are unchanged
    """
    named = QuotaExceededError(
        "spent",
        org_id="org-1",
        reason="budget_exhausted",
        binding="team:t1:monthly",
        resets_at="2027-01-01T00:00:00Z",
    )
    plain = QuotaExceededError("slow down", org_id="org-1", reason="quota_exceeded")

    assert named.details == {
        "org_id": "org-1",
        "reason": "budget_exhausted",
        "binding": "team:t1:monthly",
        "resets_at": "2027-01-01T00:00:00Z",
    }
    assert plain.details == {"org_id": "org-1", "reason": "quota_exceeded"}
