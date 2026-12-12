"""Unit tests for the routed gateway's model catalog and routes.

Both are validated at boot.
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, cast

import pytest
from structlog.testing import capture_logs

from techai_webutils.clients.llm.builder import LlmKind
from techai_webutils.clients.model_gateway.routed.catalog import (
    ModelCatalog,
    parse_routes,
    parse_tiers,
)
from techai_webutils.core.errors import AppError, ErrorCode
from tests.json_path import dig

if TYPE_CHECKING:
    from collections.abc import Mapping

_PRICED = frozenset({"anthropic/sonnet", "anthropic/haiku", "meta/small"})


def _break(raw: dict[str, object], case: str) -> dict[str, object]:
    """Return a copy of ``raw`` with one boot-time defect named by ``case``.

    Args:
        raw: The catalog.
        case: The defect to introduce.

    Returns:
        A copy of ``raw`` with one boot-time defect named by ``case``.

    """
    broken = copy.deepcopy(raw)
    sonnet = cast("dict[str, object]", broken["anthropic/sonnet"])
    if case == "unknown_kind":
        cast("dict[str, object]", dig(sonnet, "endpoints", 0, "llm"))["kind"] = (
            "carrier-pigeon"
        )
    elif case == "duplicate_endpoint":
        cast("dict[str, object]", dig(sonnet, "endpoints", 1))["name"] = "use1"
    elif case == "missing_llm":
        del cast("dict[str, object]", dig(sonnet, "endpoints", 0))["llm"]
    return broken


@pytest.mark.parametrize(
    ("case", "priced", "names"),
    [
        ("unknown_kind", _PRICED, "anthropic/sonnet"),
        ("duplicate_endpoint", _PRICED, "anthropic/sonnet@use1"),
        ("missing_llm", _PRICED, "anthropic/sonnet@use1"),
        ("unpriced", frozenset({"anthropic/sonnet", "meta/small"}), "anthropic/haiku"),
    ],
)
def test_catalog_rejects_invalid_entries_at_boot(
    catalog_raw: dict[str, object], case: str, priced: frozenset[str], names: str
) -> None:
    """Test that a defective catalog fails the boot, naming the bad entry.

    **Why this test is important:**
      - A bad catalog must stop the service at start-up, not fail the first request that
        happens to route to the broken entry.

    **What it tests:**
      - an unknown ``LlmKind``, a duplicate endpoint, an endpoint without ``llm`` and an
        id missing from the price table each raise ``AppError(INVALID_INPUT)`` naming the
        entry

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        case: The defect to introduce.
        priced: Whether the catalog is priced.
        names: What the error names.

    """
    with pytest.raises(AppError) as caught:
        _ = ModelCatalog.from_mapping(_break(catalog_raw, case), priced_ids=priced)

    assert caught.value.code is ErrorCode.INVALID_INPUT
    assert names in str(caught.value)


def test_catalog_parses_refs_in_order_and_strips_fallback(
    catalog_raw: dict[str, object], routes_raw: dict[str, object]
) -> None:
    """Test that a valid catalog yields its endpoints in order.

    Each with its provider config.

    **Why this test is important:**
      - Catalog order is the static ranker's tie-break, and the routed chain replaces the
        LLM tier's own fallback, so an endpoint config must never carry one.

    **What it tests:**
      - the refs are ``sonnet@use1, sonnet@usw2, haiku@use1, small@local`` with their
        priors
      - an endpoint's ``LlmConfig`` keeps kind and model and has ``fallback_model``
        cleared
      - ``priced_ids=None`` skips the price check (an empty dev price table)
      - routes parse with their default and preferred models; an unknown model id is
        rejected

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.
        routes_raw: Routes named for the steps: generate → Sonnet (then Haiku).

    """
    llm = dig(catalog_raw, "anthropic/sonnet", "endpoints", 0, "llm")
    cast("dict[str, object]", llm)["fallback_model"] = "x"
    catalog = ModelCatalog.from_mapping(catalog_raw, priced_ids=None)
    routes = parse_routes(routes_raw, catalog)

    assert [ref.key for ref in catalog.refs] == [
        "anthropic/sonnet@use1",
        "anthropic/sonnet@usw2",
        "anthropic/haiku@use1",
        "meta/small@local",
    ]
    first = catalog.refs[0]
    assert (first.quality, first.ttft_ms, first.capabilities.tools) == (0.9, 900, True)
    llm = catalog.llm_config(first)
    assert (llm.kind, llm.model, llm.fallback_model) == (LlmKind.STUB, "sonnet-use1", "")
    assert routes["generate"].preferred == ("anthropic/haiku",)
    with pytest.raises(AppError) as caught:
        _ = parse_routes({"generate": {"default_model": "openai/none"}}, catalog)
    assert caught.value.code is ErrorCode.INVALID_INPUT


_ENDPOINT = {"name": "e", "llm": {"kind": "stub", "model": "m"}}
_CAPS = {"context_tokens": 1000, "max_output": 100}


@pytest.mark.parametrize(
    "raw",
    [
        [],
        {},
        {"m/a": "not a mapping"},
        {"m/a": {"capabilities": _CAPS, "ttft_ms": 1, "endpoints": [_ENDPOINT]}},
        {"m/a": {"capabilities": _CAPS, "quality": 1, "ttft_ms": 1, "endpoints": []}},
        {
            "m/a": {
                "capabilities": _CAPS,
                "quality": 1,
                "ttft_ms": 1,
                "endpoints": [{"name": "e", "llm": {"kind": "stub", "colour": "red"}}],
            }
        },
    ],
    ids=[
        "not-mapping",
        "empty",
        "model-not-mapping",
        "no-quality",
        "no-endpoints",
        "llm-field",
    ],
)
def test_catalog_rejects_malformed_shapes(raw: object) -> None:
    """Test that structurally malformed catalogs are coded errors, not crashes.

    **Why this test is important:**
      - The catalog is hand-written YAML; a shape mistake must read as a named config
        error.

    **What it tests:**
      - each malformed shape raises ``AppError(INVALID_INPUT)``

    Args:
        raw: The catalog.

    """
    with pytest.raises(AppError) as caught:
        _ = ModelCatalog.from_mapping(cast("Mapping[str, object]", raw), priced_ids=None)

    assert caught.value.code is ErrorCode.INVALID_INPUT


def test_routes_reject_a_non_list_preference(catalog_raw: dict[str, object]) -> None:
    """Test that a route's ``preferred`` must be a list of model ids.

    **Why this test is important:**
      - A bare string would be read character by character as model ids.

    **What it tests:**
      - ``preferred: "anthropic/haiku"`` raises ``AppError(INVALID_INPUT)``

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.

    """
    catalog = ModelCatalog.from_mapping(catalog_raw, priced_ids=None)

    with pytest.raises(AppError) as caught:
        _ = parse_routes(
            {
                "generate": {
                    "default_model": "anthropic/sonnet",
                    "preferred": "anthropic/haiku",
                }
            },
            catalog,
        )

    assert caught.value.code is ErrorCode.INVALID_INPUT


def test_catalog_refuses_distilled_endpoint_without_evaluation(
    catalog_raw: dict[str, object],
) -> None:
    """Test that a distilled model boots only with the evaluation that measured it.

    **Why this test is important:**
      - A distilled model's quality prior is what lets the ``cost_aware`` ranker prefer
        it; a prior no evaluation measured would route real traffic to an
        untested student model.

    **What it tests:**
      - ``meta/small`` marked ``distilled`` with no ``evaluation`` raises
        ``AppError(INVALID_INPUT)`` naming the model
      - with ``evaluation: eval-run-42`` its ref carries ``distilled=True`` and the
        evaluation id, and an undistilled model's ref carries neither

    Args:
        catalog_raw: A catalog: Sonnet (two regions), Haiku.

    """
    small = cast("dict[str, object]", catalog_raw["meta/small"])
    small["distilled"] = True

    with pytest.raises(AppError) as caught:
        _ = ModelCatalog.from_mapping(catalog_raw, priced_ids=None)
    assert caught.value.code is ErrorCode.INVALID_INPUT
    assert "meta/small" in str(caught.value)

    small["evaluation"] = "eval-run-42"
    refs = {
        ref.model_id: ref
        for ref in ModelCatalog.from_mapping(catalog_raw, priced_ids=None).refs
    }
    assert (refs["meta/small"].distilled, refs["meta/small"].evaluation) == (
        True,
        "eval-run-42",
    )
    assert (refs["anthropic/haiku"].distilled, refs["anthropic/haiku"].evaluation) == (
        False,
        "",
    )


def _served_entry(catalog_id: str, kind: str, model: str) -> dict[str, object]:
    """Return a one-endpoint catalog whose endpoint runs ``model`` on ``kind``.

    Args:
        catalog_id: The catalog id the entry sits under.
        kind: The endpoint's provider kind.
        model: The model the endpoint runs.

    Returns:
        The raw catalog.

    """
    return {
        catalog_id: {
            "capabilities": _CAPS,
            "quality": 0.5,
            "ttft_ms": 100,
            "endpoints": [{"name": "local", "llm": {"kind": kind, "model": model}}],
        }
    }


def test_catalog_refuses_an_endpoint_that_serves_another_model() -> None:
    """Test the served-model rule at the gateway boot: a lying entry stops the load.

    **Why this test is important:**
      - A catalog id that names one model while its endpoint runs another would bill,
        route and report the wrong model with no error anywhere.

    **What it tests:**
      - an honest ollama entry loads
      - an entry ``ollama/qwen2.5:7b`` served by ``llama3.2:1b`` and an unreadable
        Bedrock id each raise ``INVALID_INPUT`` naming the catalog id and the endpoint
    """
    honest = _served_entry("ollama/qwen2.5:7b", "ollama", "qwen2.5:7b")
    assert ModelCatalog.from_mapping(honest, priced_ids=None).model_ids == {
        "ollama/qwen2.5:7b"
    }

    for lie in (
        _served_entry("ollama/qwen2.5:7b", "ollama", "llama3.2:1b"),
        _served_entry("anthropic/x", "bedrock", "arn:aws:bedrock:us-east-1:1:profile/p"),
    ):
        with pytest.raises(AppError, match=r"catalog model .*endpoint local") as caught:
            _ = ModelCatalog.from_mapping(lie, priced_ids=None)
        assert caught.value.code is ErrorCode.INVALID_INPUT


def _tier(*models: str, priced_only: bool = False) -> dict[str, object]:
    """Return a raw tier of ``models``.

    Args:
        *models: The catalog or priced ids.
        priced_only: Whether the tier is priced but never routed.

    Returns:
        The raw tier.

    """
    return {"models": list(models), "priced_only": priced_only}


def test_a_route_naming_a_tier_plans_onto_its_models(
    catalog_raw: dict[str, object],
) -> None:
    """Test that a tier resolves to its ordered catalog ids and a route inherits them.

    **Why this test is important:**
      - A tier is how a deployment maps a capability to the models that serve it; the
        route must plan onto exactly the models the tier lists, in order.

    **What it tests:**
      - the tier's first model is the route's default and the rest its preferred models,
        followed by the route's own preferences, without duplicates

    Args:
        catalog_raw: A catalog: Sonnet, Haiku, a small model.

    """
    catalog = ModelCatalog.from_mapping(catalog_raw, priced_ids=None)
    tiers = parse_tiers(
        {"quality": _tier("anthropic/sonnet", "anthropic/haiku")}, catalog
    )

    routes = parse_routes(
        {"generate": {"tier": "quality", "preferred": ["meta/small", "anthropic/haiku"]}},
        catalog,
        tiers,
    )

    assert routes["generate"].default_model == "anthropic/sonnet"
    assert routes["generate"].preferred == ("anthropic/haiku", "meta/small")


@pytest.mark.parametrize(
    ("tiers", "routes", "message"),
    [
        ({}, {"generate": {"tier": "quality"}}, "tier 'quality' is not mapped"),
        (
            {"quality": _tier("openai/none")},
            {},
            "tier quality names models not in the catalog",
        ),
        (
            {"quality": _tier("anthropic/sonnet")},
            {"generate": {"tier": "quality", "default_model": "anthropic/haiku"}},
            "sets both tier and default_model",
        ),
        (
            {"embed": _tier("priced/embedder", priced_only=True)},
            {"generate": {"tier": "embed"}},
            "tier embed is priced only",
        ),
    ],
    ids=["unmapped", "outside-catalog", "tier-and-default", "priced-only-routed"],
)
def test_tier_defects_fail_the_load_naming_the_tier(
    catalog_raw: dict[str, object],
    tiers: dict[str, object],
    routes: dict[str, object],
    message: str,
) -> None:
    """Test that every tier defect is an ``INVALID_INPUT`` that names the tier.

    **Why this test is important:**
      - A typo in a tier must stop the boot, not route a call to the wrong model.

    **What it tests:**
      - an unmapped tier, an id outside the catalog, a route setting both ``tier`` and
        ``default_model``, and a route naming a ``priced_only`` tier

    Args:
        catalog_raw: A catalog.
        tiers: The raw tiers.
        routes: The raw routes.
        message: A fragment of the expected message.

    """
    catalog = ModelCatalog.from_mapping(catalog_raw, priced_ids=None)

    with pytest.raises(AppError, match=message) as caught:
        _ = parse_routes(routes, catalog, parse_tiers(tiers, catalog))
    assert caught.value.code is ErrorCode.INVALID_INPUT


def test_withheld_ids_leave_a_tier_but_an_empty_tier_fails(
    catalog_raw: dict[str, object],
) -> None:
    """Test that a withheld id is dropped from a tier and a tier left empty fails.

    **Why this test is important:**
      - A direct-provider model the consumer withheld (no key) must not fail the boot,
        but a tier with nothing left would serve nothing.

    **What it tests:**
      - one withheld id and one survivor loads with the survivor
      - every id withheld raises ``INVALID_INPUT``; a tier listing no model says so
        rather than blaming withheld ids

    Args:
        catalog_raw: A catalog.

    """
    catalog = ModelCatalog.from_mapping(catalog_raw, priced_ids=None)
    raw = {"quality": _tier("openai/withheld", "anthropic/sonnet")}

    tiers = parse_tiers(raw, catalog, withheld=frozenset({"openai/withheld"}))

    assert tiers["quality"].models == ("anthropic/sonnet",)
    with pytest.raises(AppError, match="tier quality has no model left"):
        _ = parse_tiers(
            {"quality": _tier("openai/withheld")},
            catalog,
            withheld=frozenset({"openai/withheld"}),
        )
    with pytest.raises(AppError, match=r"tier quality has no models$"):
        _ = parse_tiers({"quality": _tier()}, catalog)


def test_a_priced_only_tier_is_checked_against_prices_not_the_catalog(
    catalog_raw: dict[str, object],
) -> None:
    """Test that a ``priced_only`` tier needs prices, not catalog entries.

    **Why this test is important:**
      - Embedders are priced but never routed; they must load without a catalog entry,
        and an unpriced one must still fail.

    **What it tests:**
      - a priced id outside the catalog loads; an unpriced one raises ``INVALID_INPUT``

    Args:
        catalog_raw: A catalog.

    """
    catalog = ModelCatalog.from_mapping(catalog_raw, priced_ids=None)
    raw = {"embed": _tier("ollama/nomic-embed-text", priced_only=True)}

    tiers = parse_tiers(raw, catalog, priced_ids=frozenset({"ollama/nomic-embed-text"}))

    assert tiers["embed"].priced_only
    with pytest.raises(AppError, match="have no price"):
        _ = parse_tiers(raw, catalog, priced_ids=frozenset({"other"}))


def test_routes_warn_once_about_default_model_routes_and_unreferenced_tiers(
    catalog_raw: dict[str, object],
) -> None:
    """Test the load-time warnings: ``default_model`` deprecation and a dead tier.

    **Why this test is important:**
      - ``default_model`` routes keep working for one release and must say so once; a
        tier no route names is almost always a typo and must be visible at load.

    **What it tests:**
      - one warning lists every route still on ``default_model``
      - one warning names a routable tier no route uses; a clean load logs neither

    Args:
        catalog_raw: A catalog.

    """
    catalog = ModelCatalog.from_mapping(catalog_raw, priced_ids=None)
    tiers = parse_tiers(
        {"quality": _tier("anthropic/sonnet"), "spare": _tier("anthropic/haiku")},
        catalog,
    )

    with capture_logs() as logs:
        _ = parse_routes(
            {
                "generate": {"tier": "quality"},
                "rewrite": {"default_model": "anthropic/haiku"},
                "title": {"default_model": "anthropic/haiku"},
            },
            catalog,
            tiers,
        )

    warnings = [e for e in logs if e["log_level"] == "warning"]
    assert [(e["event"], e.get("routes"), e.get("tiers")) for e in warnings] == [
        ("routes name default_model; name a tier", ["rewrite", "title"], None),
        ("routable tiers no route names", None, ["spare"]),
    ]
    with capture_logs() as clean:
        _ = parse_routes(
            {"generate": {"tier": "quality"}}, catalog, {"quality": tiers["quality"]}
        )
    assert clean == []
