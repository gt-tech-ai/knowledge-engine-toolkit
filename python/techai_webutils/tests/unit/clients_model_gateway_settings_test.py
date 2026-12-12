"""Unit tests for the routed gateway's typed config models (``routed/settings.py``)."""

from __future__ import annotations

from typing import cast

import pytest
from pydantic import ValidationError

from techai_webutils.clients.llm.builder import LlmKind
from techai_webutils.clients.llm.stub import StubLlmProvider
from techai_webutils.clients.model_gateway import (
    GatewayConfig,
    GatewayKind,
    new_model_gateway_from_config,
)
from techai_webutils.clients.model_gateway.builder import ModelGatewayDependencies
from techai_webutils.clients.model_gateway.routed import RoutedGateway
from techai_webutils.clients.model_gateway.routed.catalog import ModelCatalog
from techai_webutils.clients.model_gateway.routed.served import (
    check_served,
    served_catalog_id,
)
from techai_webutils.clients.model_gateway.routed.settings import (
    CatalogModelSetting,
    EndpointLlmSetting,
    EscalationSettings,
    PlanCacheSettings,
    RoutedStagesSetting,
    RouteSetting,
    TierSetting,
)
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.types.routing import Route
from tests.json_path import dig

_DEFAULT_CHECK_TIMEOUT_MS = 1500
"""The documented default post-check timeout."""

_DEFAULT_PLAN_TTL_S = 900
"""The documented default sticky-plan TTL."""


def _catalog(raw: dict[str, object]) -> dict[str, CatalogModelSetting]:
    """Validate a raw catalog into its typed models.

    Args:
        raw: The settings.

    Returns:
        The models by key.

    """
    return {k: CatalogModelSetting.model_validate(v) for k, v in raw.items()}


def test_typed_config_builds_the_same_gateway_as_the_raw_mappings(
    catalog_raw: dict[str, object], routes_raw: dict[str, object]
) -> None:
    """Test that the typed catalog, routes and stages assemble a ``RoutedConfig``.

    The config boots.

    **Why this test is important:**
      - A consumer moves its settings from untyped mappings to these models; the gateway
        it boots must see exactly the catalog it saw before.

    **What it tests:**
      - ``RoutedStagesSetting.routed_config`` over the typed fixture catalog and routes
        boots a ``RoutedGateway`` whose catalog refs equal those parsed from the raw
        mapping
      - the stage fields (default route, ranker block, attempt bound) carry through

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        routes_raw: Routes named for the steps: generate → Sonnet (then Haiku).

    """
    stages = RoutedStagesSetting.model_validate({
        "default_route": "generate",
        "ranker": {"kind": "static_order"},
        "max_attempts": 3,
    })
    routes = {k: RouteSetting.model_validate(v) for k, v in routes_raw.items()}

    config = stages.routed_config(_catalog(catalog_raw), routes)
    gateway = new_model_gateway_from_config(
        GatewayConfig(kind=GatewayKind.ROUTED, routed=config),
        options=ModelGatewayDependencies(
            provider_factory=lambda llm: StubLlmProvider(llm.model), priced_ids=None
        ),
    )

    assert isinstance(gateway, RoutedGateway)
    typed = ModelCatalog.from_mapping(config.catalog, priced_ids=None)
    raw = ModelCatalog.from_mapping(catalog_raw, priced_ids=None)
    assert typed == raw
    assert (config.default_route, config.ranker, config.max_attempts) == (
        "generate",
        {"kind": "static_order"},
        3,
    )


@pytest.mark.parametrize(
    ("path", "patch"),
    [
        ("quality", {"quality": 1.5}),
        ("endpoints", {"endpoints": []}),
        ("endpoints.0.llm.modle", {"endpoints": [{"name": "a", "llm": {"modle": "x"}}]}),
        ("endpoints.0.llm.kind", {"endpoints": [{"name": "a", "llm": {"kind": "gpt"}}]}),
        ("capabilities.context_tokens", {"capabilities": {"max_output": 1}}),
        ("price", {"price": 1}),
    ],
)
def test_a_defective_catalog_model_fails_naming_its_path(
    catalog_raw: dict[str, object], path: str, patch: dict[str, object]
) -> None:
    """Test that a bad catalog entry fails validation with the offending path.

    **Why this test is important:**
      - A typo in a catalog YAML must stop the settings load with a message that says
        where, not reach the gateway or the first request.

    **What it tests:**
      - an out-of-range prior, no endpoints, an unknown or misspelled ``llm`` field, an
        unknown provider kind, a missing capability and an unknown key each raise
        ``ValidationError`` whose message names the path

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        path: The path the error names.
        patch: The defect to apply.

    """
    raw = {**cast("dict[str, object]", catalog_raw["anthropic/sonnet"]), **patch}

    with pytest.raises(ValidationError) as excinfo:
        _ = CatalogModelSetting.model_validate(raw)

    assert path in str(excinfo.value)


@pytest.mark.parametrize(
    "raw",
    [
        {"max_attempts": 0},
        {"breaker_recovery_s": 0},
        {"planer": {"kind": "local"}},
        {"escalation": {"confidence_threshold": 1.5}},
        {"escalation": {"confidence_threshold": -0.1}},
        {"escalation": {"max_escalations": -1}},
        {"escalation": {"check": "judge"}},
        {"escalation": {"stream_policy": "hold"}},
        {"escalation": {"check_timeout_ms": 0}},
        {"plan_cache": {"ttl_s": 0}},
        {"plan_cache": {"kind": "redis", "ttls": 60}},
    ],
)
def test_defective_stages_fail_validation(raw: dict[str, object]) -> None:
    """Test that a misspelled stage or an out-of-range bound fails the stages' validation.

    **Why this test is important:**
      - A misspelled stage key would otherwise be dropped silently and the default stage
        would run in its place.

    **What it tests:**
      - zero attempts, a zero breaker recovery and an unknown key each raise
        ``ValidationError``
      - so does an escalation threshold outside ``[0, 1]``, a negative escalation bound,
        an unknown check or stream policy, a zero check timeout, a zero plan-cache TTL
        and an unknown plan-cache key

    Args:
        raw: The settings.

    """
    with pytest.raises(ValidationError):
        _ = RoutedStagesSetting.model_validate(raw)


def test_route_setting_validates_and_builds_the_route() -> None:
    """Test that a route entry validates its bounds and becomes the engine's ``Route``.

    **Why this test is important:**
      - Routes are keyed by name in the YAML; the entry must carry everything else.

    **What it tests:**
      - an entry becomes a ``Route`` named for its key with every field carried,
        ``step_bound`` included
      - a threshold above 1 raises ``ValidationError``
    """
    entry = RouteSetting.model_validate({
        "default_model": "a/b",
        "preferred": ["c/d"],
        "exemplars": ["summarize"],
        "threshold": 0.4,
        "quality_floor": 0.2,
        "step_bound": True,
    })

    assert entry.route("generate") == Route(
        "generate", "a/b", ("c/d",), ("summarize",), 0.4, 0.2, step_bound=True
    )
    with pytest.raises(ValidationError):
        _ = RouteSetting.model_validate({"threshold": 2})


def test_llm_defaults_fill_only_what_an_endpoint_leaves_unset() -> None:
    """Test that an endpoint inherits the consumer's LLM defaults field by field.

    **Why this test is important:**
      - The catalog names models only; the connection (kind, region, host) follows the
        consumer's LLM tier, so one config change moves every endpoint, yet an endpoint
        that sets a field keeps it.

    **What it tests:**
      - an endpoint naming only its model takes the defaults' kind and region
      - an endpoint naming its own region keeps it
      - ``served_models`` lists each endpoint's provider model id
      - the ``json`` capability round-trips under its config key
    """
    model = CatalogModelSetting.model_validate({
        "capabilities": {"context_tokens": 1000, "max_output": 100, "json": True},
        "quality": 0.5,
        "ttft_ms": 100,
        "endpoints": [
            {"name": "a", "llm": {"model": "m-a"}},
            {"name": "b", "llm": {"model": "m-b", "region": "us-west-2"}},
        ],
    })
    defaults = EndpointLlmSetting(kind=LlmKind.BEDROCK, region="us-east-1")

    filled = model.with_llm_defaults(defaults).as_mapping()

    assert [e["llm"] for e in cast("list[dict[str, object]]", filled["endpoints"])] == [
        {"kind": "bedrock", "region": "us-east-1", "model": "m-a"},
        {"kind": "bedrock", "region": "us-west-2", "model": "m-b"},
    ]
    assert model.served_models() == ("m-a", "m-b")
    assert dig(filled, "capabilities", "json") is True


def test_escalation_and_plan_cache_default_to_todays_behaviour() -> None:
    """Test that the escalation and plan-cache settings default to off.

    **Why this test is important:**
      - The defaults are the rollback switches: a config that never names either block
        must route exactly as before (no escalation, no check, no sticky plan).

    **What it tests:**
      - ``EscalationSettings()`` is disabled, threshold 0.72, one escalation, no check,
        a 1500 ms check timeout and the passthrough stream policy
      - ``PlanCacheSettings()`` is the ``noop`` kind with a 900 s TTL
      - ``RoutedStagesSetting.routed_config`` carries both blocks into ``RoutedConfig``
        as plain mappings

    """
    escalation = EscalationSettings()
    plan_cache = PlanCacheSettings()

    assert not escalation.enabled
    assert escalation.confidence_threshold == pytest.approx(0.72)
    assert escalation.max_escalations == 1
    assert escalation.check == "none"
    assert escalation.check_timeout_ms == _DEFAULT_CHECK_TIMEOUT_MS
    assert escalation.stream_policy == "passthrough"
    assert plan_cache.kind == "noop"
    assert plan_cache.ttl_s == _DEFAULT_PLAN_TTL_S
    config = RoutedStagesSetting(
        plan_cache=PlanCacheSettings(kind="redis", ttl_s=60)
    ).routed_config({}, {})
    assert dig(config.plan_cache, "kind") == "redis"
    assert dig(config.escalation, "enabled") is False


@pytest.mark.parametrize(
    ("kind", "model", "catalog_id"),
    [
        (
            LlmKind.BEDROCK,
            "us.anthropic.claude-sonnet-4-6",
            "anthropic/claude-sonnet-4-6",
        ),
        (
            LlmKind.BEDROCK,
            "us.anthropic.claude-haiku-4-5-20251001-v1:0",
            "anthropic/claude-haiku-4-5",
        ),
        (LlmKind.BEDROCK, "us.anthropic.claude-opus-4-6-v1", "anthropic/claude-opus-4-6"),
        (LlmKind.ANTHROPIC, "claude-sonnet-5-5", "anthropic/claude-sonnet-5-5"),
        (LlmKind.OPENAI, "gpt-6.2-sol", "openai/gpt-6.2-sol"),
        (LlmKind.GOOGLE, "gemini-4-carbon", "google/gemini-4-carbon"),
        (LlmKind.OLLAMA, "qwen2.5:7b", "ollama/qwen2.5:7b"),
        (LlmKind.OPENROUTER, "meta/llama-9", "meta/llama-9"),
    ],
)
def test_served_catalog_id_maps_each_provider_model_to_its_catalog_id(
    kind: LlmKind, model: str, catalog_id: str
) -> None:
    """Test the served-model table: the catalog id an endpoint of each kind serves.

    **Why this test is important:**
      - The served-model rule compares this id with the catalog's key; a wrong row would
        refuse an honest catalog or admit a lying one.

    **What it tests:**
      - region prefix, release date and version suffix are dropped from Bedrock ids, and
        every direct kind prefixes its own family

    Args:
        kind: The endpoint's provider kind.
        model: The provider's model id.
        catalog_id: The catalog id it serves.

    """
    assert served_catalog_id(kind, model) == catalog_id


@pytest.mark.parametrize(
    ("kind", "model"),
    [
        (LlmKind.BEDROCK, "arn:aws:bedrock:us-east-1:1:inference-profile/x"),
        (LlmKind.OLLAMA, ""),
        (LlmKind.OPENROUTER, "bare"),
        (LlmKind.STUB, "anything"),
    ],
)
def test_served_catalog_id_is_none_for_an_id_it_cannot_read(
    kind: LlmKind, model: str
) -> None:
    """Test that an unreadable id, or an exempt kind, has no served catalog id.

    **Why this test is important:**
      - ``None`` is what makes ``check_served`` refuse an unverifiable entry.

    **What it tests:**
      - an ARN, an empty model, a bare OpenRouter id and the stub kind return ``None``

    Args:
        kind: The endpoint's provider kind.
        model: The provider's model id.

    """
    assert served_catalog_id(kind, model) is None


def test_check_served_refuses_a_mismatch_and_an_unreadable_id_naming_the_entry() -> None:
    """Test the rule's verdicts: honest passes; a lie or an unreadable id is refused.

    **Why this test is important:**
      - A mis-declared catalog would bill and report the wrong model; the message must
        name the entry so the operator can act on one log line.

    **What it tests:**
      - an honest ollama entry, a stub entry and a matching openai-compatible entry pass
      - a mismatch and an unparseable Bedrock id raise ``INVALID_INPUT`` naming the
        catalog id, the endpoint and the served model
    """
    check_served("ollama/qwen2.5:7b", "local", LlmKind.OLLAMA, "qwen2.5:7b")
    check_served("anything/x", "e", LlmKind.STUB, "")
    check_served("acme/m-1", "e", LlmKind.OPENAI_COMPATIBLE, "m-1")

    with pytest.raises(AppError, match=r"ollama/qwen2.5:7b.*local.*llama3.2:1b") as lie:
        check_served("ollama/qwen2.5:7b", "local", LlmKind.OLLAMA, "llama3.2:1b")
    assert lie.value.code is ErrorCode.INVALID_INPUT
    with pytest.raises(AppError, match=r"cannot tell.*a/b.*prod"):
        check_served("a/b", "prod", LlmKind.BEDROCK, "arn:aws:bedrock:x")
    with pytest.raises(AppError, match=r"acme/m-1.*e"):
        check_served("acme/m-1", "e", LlmKind.OPENAI_COMPATIBLE, "other")


def test_routed_config_refuses_a_catalog_entry_its_endpoint_does_not_serve() -> None:
    """Test the served-model rule at the settings load.

    **Why this test is important:**
      - The settings load is the first place a consumer's catalog is assembled; a lying
        entry must fail there, naming the entry, not only at the gateway boot.

    **What it tests:**
      - a catalog id ``ollama/qwen2.5:7b`` whose endpoint runs ``llama3.2:1b`` fails
        ``routed_config`` with ``INVALID_INPUT`` naming the catalog id and the endpoint
      - the honest entry assembles
    """

    def entry(model: str) -> dict[str, CatalogModelSetting]:
        """Return a one-entry typed catalog served by ollama ``model``.

        Args:
            model: The model the endpoint runs.

        Returns:
            The typed catalog.

        """
        return _catalog({
            "ollama/qwen2.5:7b": {
                "capabilities": {"context_tokens": 1000, "max_output": 100},
                "quality": 0.5,
                "ttft_ms": 100,
                "endpoints": [
                    {"name": "local", "llm": {"kind": "ollama", "model": model}}
                ],
            }
        })

    stages = RoutedStagesSetting()
    assert stages.routed_config(entry("qwen2.5:7b"), {}).catalog
    with pytest.raises(AppError, match=r"ollama/qwen2.5:7b endpoint local") as caught:
        _ = stages.routed_config(entry("llama3.2:1b"), {})
    assert caught.value.code is ErrorCode.INVALID_INPUT


def test_tier_settings_load_and_refuse_a_malformed_tier() -> None:
    """Test that tiers load from settings, including a priced-only one, and fail loudly.

    **Why this test is important:**
      - Tiers are hand-written YAML; an empty list or a typo must fail the settings load
        naming its path, and the tiers must reach the ``RoutedConfig`` the gateway boots.

    **What it tests:**
      - a ``quality`` tier and a ``priced_only`` ``embed`` tier reach ``routed_config``
      - an empty ``models`` list and an unknown key raise ``ValidationError``
      - a route's ``tier`` is carried to its raw mapping
    """
    tiers = {
        "quality": TierSetting.model_validate({"models": ["ollama/qwen2.5:7b"]}),
        "embed": TierSetting.model_validate({
            "models": ["ollama/nomic-embed-text"],
            "priced_only": True,
        }),
    }
    config = RoutedStagesSetting().routed_config(
        {}, {"generate": RouteSetting(tier="quality")}, tiers
    )

    assert config.tiers == {
        "quality": {"models": ["ollama/qwen2.5:7b"], "priced_only": False},
        "embed": {"models": ["ollama/nomic-embed-text"], "priced_only": True},
    }
    assert dig(config.routes, "generate", "tier") == "quality"
    for bad in ({"models": []}, {"models": ["a"], "colour": 1}):
        with pytest.raises(ValidationError):
            _ = TierSetting.model_validate(bad)
