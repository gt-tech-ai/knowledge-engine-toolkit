"""The Redis token ledger's usage stream entry and its field encodings."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from techai_webutils.core.interfaces.token_ledger import UsageRecord


def utcnow() -> datetime:
    """Return the current UTC time (the window clock; patched in tests).

    Returns:
        The current UTC time (the window clock; patched in tests).

    """
    return datetime.now(UTC)


def text(value: bytes | str | None) -> str | None:
    """Decode a Redis reply value (bytes when ``decode_responses`` is off).

    Args:
        value: The reply value.

    Returns:
        A Redis reply value (bytes when ``decode_responses`` is off).

    """
    return value.decode() if isinstance(value, bytes) else value


def rfc3339(ts: datetime) -> str:
    """Render ``ts`` in UTC as RFC 3339 with a ``Z`` suffix.

    Args:
        ts: The time.

    Returns:
        The RFC 3339 timestamp.

    """
    return ts.astimezone(UTC).isoformat().replace("+00:00", "Z")


def flag(*, value: bool) -> str:
    """Render a boolean as a stream field (``1`` or ``0``).

    Args:
        value: The flag.

    Returns:
        ``1`` when set, else ``0``.

    """
    return "1" if value else "0"


def stream_entry(usage: UsageRecord) -> dict[str, str]:
    """Return the usage stream entry's fields for ``usage``.

    The always-present fields first, then the optional ones (``pricing_model``,
    ``price_basis``, ``reason``, ``binding``, ``enforcement`` and the route's,
    ``route_policy_commit`` included) only when set, to keep the stream small.

    Args:
        usage: One call's usage.

    Returns:
        The entry's field names and string values.

    """
    scope = usage.scope
    entry = {
        "org_id": scope.org_id,
        "team_id": scope.team_id or "",
        "workspace_id": scope.workspace_id or "",
        "user_id": scope.user_id or "",
        "model": usage.model,
        "operation": usage.operation,
        "input_tokens": str(usage.input_tokens),
        "output_tokens": str(usage.output_tokens),
        "embed_tokens": str(usage.embed_tokens),
        "cost_usd": str(usage.cost_usd),
        "pricing_version": usage.pricing_version,
        "trace_id": usage.trace_id,
        "step": usage.step,
        "latency_ms": str(usage.latency_ms),
        "cache_hit": flag(value=usage.cache_hit),
        "ts": rfc3339(usage.ts),
    }
    optional = {
        "pricing_model": usage.pricing_model,
        "price_basis": usage.price_basis,
        "reason": usage.reason,
        "binding": usage.binding,
        "enforcement": usage.enforcement.value if usage.enforcement else "",
    }
    if usage.route is not None:
        optional |= {
            "route_decider": usage.route.decider,
            "route_reason": usage.route.reason,
            "route_confidence": str(usage.route.confidence),
            "route_escalated": flag(value=usage.route.escalated),
            "route_task_class": usage.route.task_class,
            "route_served_model": usage.route.served_model,
            "route_policy_commit": usage.route.policy_commit,
        }
    return entry | {key: value for key, value in optional.items() if value}
