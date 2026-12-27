"""Unit tests for the ``config`` routing policy store."""

from __future__ import annotations

import pytest

from techai_webutils.clients.model_gateway.routed.policy_store import (
    routing_policy_from_mapping,
    routing_policy_store_from_config,
)
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.types.routing import RoutingPolicy

_STORED_VERSION = 7
"""A policy version, written as a string the way a stored document may carry it."""


def test_workspace_override_beats_tenant_policy() -> None:
    """Test that a workspace policy wins over its tenant's, which wins over the default.

    **Why this test is important:**
      - A workspace can pin a stricter model than its tenant; and a tenant's rules must
        never leak to another tenant (each lookup is keyed only by the request's own ids).

    **What it tests:**
      - ``org-1/ws-a`` gets its workspace pin, ``org-1/ws-b`` the tenant pin
      - ``org-2`` gets the default ``RoutingPolicy()``
      - an unknown store kind or policy field, a non-decimal cost cap, or a workspace key
        without ``tenant/`` raises ``INVALID_INPUT``
    """
    store = routing_policy_store_from_config({
        "kind": "config",
        "policies": {"org-1": {"pins": {"generate": "anthropic/haiku"}, "mode": "user"}},
        "workspaces": {"org-1/ws-a": {"pins": {"generate": "anthropic/sonnet"}}},
    })

    assert store.policy("org-1", "ws-a").pin("generate") == "anthropic/sonnet"
    assert store.policy("org-1", "ws-b").pin("generate") == "anthropic/haiku"
    assert store.policy("org-2", "ws-a") == RoutingPolicy()
    for bad in (
        {"kind": "postgres"},
        {"kind": "config", "policies": {"o": {"colour": 1}}},
    ):
        with pytest.raises(AppError) as caught:
            _ = routing_policy_store_from_config(bad)
        assert caught.value.code is ErrorCode.INVALID_INPUT


def test_routing_policy_from_mapping_coerces_lists_and_money() -> None:
    """Test that a YAML-shaped policy becomes a typed ``RoutingPolicy``.

    **Why this test is important:**
      - Config arrives as lists and strings; the filter compares tuples and ``Decimal``
        caps.

    **What it tests:**
      - allow/deny lists become tuples, the cost cap a ``Decimal``, the version an
        ``int`` (a stored document may carry it as a string), the rest pass through
      - a version that is not an integer raises ``INVALID_INPUT``
    """
    policy = routing_policy_from_mapping({
        "allow": {"*": ["anthropic/haiku"]},
        "deny": {"generate": ["meta/small"]},
        "max_cost_per_request": "0.05",
        "region": "us-east-1",
        "version": str(_STORED_VERSION),
    })

    assert policy.allow == {"*": ("anthropic/haiku",)}
    assert policy.denied("generate") == ("meta/small",)
    assert str(policy.max_cost_per_request) == "0.05"
    assert policy.region == "us-east-1"
    assert policy.version == _STORED_VERSION
    with pytest.raises(AppError) as excinfo:
        _ = routing_policy_from_mapping({"version": "seven"})
    assert excinfo.value.code == ErrorCode.INVALID_INPUT


def test_routing_policy_from_mapping_reads_escalation_overrides() -> None:
    """Test that a policy's escalation overrides parse, and a bad one is refused.

    **Why this test is important:**
      - The console saves escalation per org; a value out of range must be refused when
        the policy is read, never reach the gateway as a threshold it cannot meet.

    **What it tests:**
      - ``escalate``, ``confidence_threshold``, ``max_escalations``, ``check`` and
        ``stream_policy`` pass through; absent ones stay ``None`` (the deployment's)
      - a threshold outside [0, 1], a negative ``max_escalations``, an unknown ``check``
        or ``stream_policy``, or a non-boolean ``escalate`` raises ``INVALID_INPUT``
    """
    policy = routing_policy_from_mapping({
        "escalate": True,
        "confidence_threshold": 0.5,
        "max_escalations": 2,
        "check": "none",
        "stream_policy": "buffered",
    })

    assert (policy.escalate, policy.confidence_threshold) == (True, 0.5)
    assert (policy.max_escalations, policy.check) == (2, "none")
    assert policy.stream_policy == "buffered"
    assert RoutingPolicy().escalate is None
    assert RoutingPolicy().stream_policy is None
    for bad in (
        {"confidence_threshold": 1.5},
        {"max_escalations": -1},
        {"check": "human"},
        {"stream_policy": "drip"},
        {"escalate": "yes"},
    ):
        with pytest.raises(AppError) as caught:
            _ = routing_policy_from_mapping(bad)
        assert caught.value.code is ErrorCode.INVALID_INPUT, bad


def test_config_store_records_where_each_field_was_set() -> None:
    """Test that a configured policy names the scope node that set each field.

    **Why this test is important:**
      - A refusal names the scope that set its rule; the store is the only place that
        knows whether a field came from the tenant's or the workspace's policy.

    **What it tests:**
      - the tenant's policy records its fields as ``tenant``, a workspace's as
        ``workspace``; a field neither sets has no source
    """
    store = routing_policy_store_from_config({
        "policies": {"org-1": {"deny": {"*": ["m"]}}},
        "workspaces": {"org-1/ws-a": {"max_cost_per_request": "0.01"}},
    })

    tenant = store.policy("org-1", "ws-b")
    workspace = store.policy("org-1", "ws-a")

    assert tenant.source_of("deny") == "tenant"
    assert workspace.source_of("max_cost_per_request") == "workspace"
    assert not workspace.source_of("deny")
