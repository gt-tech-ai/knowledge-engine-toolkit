"""The routed gateway's model catalog and routes, parsed and validated at boot.

A catalog maps stable ``provider/model`` ids to capabilities, priors and one or more
endpoints, each with an ``LlmConfig`` fragment, a region and data-policy facts. Price is
not in the catalog: it comes from the token-economy price table, and ``priced_ids`` makes
every model prove it has a price (``None`` skips the check while a dev price table is
empty). Any defect raises ``AppError(INVALID_INPUT)`` naming the entry, so a bad catalog
stops the boot.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, fields
from types import MappingProxyType
from typing import cast

from techai_webutils.clients.model_gateway.routed.config import Tier
from techai_webutils.clients.model_gateway.routed.served import check_served
from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.core.types.llm import DIRECT_PROVIDER_KINDS, LlmConfig, LlmKind
from techai_webutils.core.types.routing import Capabilities, CatalogEndpointRef, Route
from techai_webutils.foundation.logger import get_logger

logger = get_logger(__name__)

_LLM_FIELDS = frozenset(f.name for f in fields(LlmConfig))
"""``LlmConfig`` fields an endpoint may set."""


def invalid(message: str) -> AppError:
    """Return the coded error every catalog, route and policy defect raises.

    Args:
        message: What is wrong with the catalog.

    Returns:
        The coded error every catalog, route and policy defect raises.

    """
    return AppError(ErrorCode.INVALID_INPUT, message)


def as_mapping(raw: object, what: str) -> Mapping[str, object]:
    """Return ``raw`` as a mapping, or raise ``INVALID_INPUT`` naming ``what``.

    Args:
        raw: The value.
        what: What it is, for the error.

    Returns:
        ``raw`` as a mapping, or raise ``INVALID_INPUT`` naming ``what``.

    Raises:
        invalid: ``what`` must be a mapping.

    """
    if not isinstance(raw, Mapping):
        msg = f"{what} must be a mapping"
        raise invalid(msg)
    return cast("Mapping[str, object]", raw)


def as_strings(raw: object, what: str) -> tuple[str, ...]:
    """Return ``raw`` (a list of strings) as a tuple, or raise ``INVALID_INPUT``.

    Args:
        raw: The value.
        what: What it is, for the error.

    Returns:
        ``raw`` (a list of strings) as a tuple, or raise ``INVALID_INPUT``.

    Raises:
        invalid: ``what`` must be a list.

    """
    if isinstance(raw, str) or not isinstance(raw, Sequence):
        msg = f"{what} must be a list"
        raise invalid(msg)
    items = cast("Sequence[object]", cast("object", raw))
    return tuple(str(item) for item in items)


def _llm_config(raw: object, key: str) -> LlmConfig:
    """Build an endpoint's ``LlmConfig`` from its fragment, stripping ``fallback_model``.

    The routed chain fails over across endpoints itself, so an endpoint never also carries
    the LLM tier's own fallback (the two would stack).

    Args:
        raw: The endpoint's fragment.
        key: The endpoint's key, for the error.

    Returns:
        An endpoint's ``LlmConfig`` from its fragment, stripping ``fallback_model``.

    Raises:
        invalid: Catalog endpoint ``key`` llm has unknown fields ``sorted(unknown)``;
            catalog endpoint ``key`` has unknown llm kind ``spec.get('kind')``.

    """
    spec = as_mapping(raw, f"catalog endpoint {key} llm")
    unknown = set(spec) - _LLM_FIELDS
    if unknown:
        msg = f"catalog endpoint {key} llm has unknown fields {sorted(unknown)}"
        raise invalid(msg)
    try:
        kind = LlmKind(str(spec.get("kind", "")))
    except ValueError:
        msg = f"catalog endpoint {key} has unknown llm kind {spec.get('kind')!r}"
        raise invalid(msg) from None
    values = cast("dict[str, object]", {**spec, "kind": kind, "fallback_model": ""})
    return cast("Callable[..., LlmConfig]", LlmConfig)(**values)


def _endpoint_config(endpoint: Mapping[str, object], key: str) -> LlmConfig:
    """Return an endpoint's ``LlmConfig``, refusing a direct provider kept in-cloud.

    A direct-provider kind calls a public API outside the cloud account, so its endpoint
    must say so (``leaves_cloud_boundary: true``); the data-policy filter trusts that
    flag to keep in-cloud tenants off it.

    Args:
        endpoint: The endpoint's spec.
        key: The endpoint's key, for the error.

    Returns:
        The endpoint's provider config.

    Raises:
        invalid: Catalog endpoint ``key`` has no llm config; catalog endpoint ``key``
            uses a direct provider but does not declare leaves_cloud_boundary.

    """
    if "llm" not in endpoint:
        msg = f"catalog endpoint {key} has no llm config"
        raise invalid(msg)
    config = _llm_config(endpoint["llm"], key)
    if config.kind in DIRECT_PROVIDER_KINDS and not endpoint.get("leaves_cloud_boundary"):
        msg = (
            f"catalog endpoint {key} uses direct provider {config.kind} but does not "
            "declare leaves_cloud_boundary: true"
        )
        raise invalid(msg)
    return config


@dataclass(frozen=True, slots=True)
class ModelCatalog:
    """The validated catalog: endpoint refs in catalog order.

    Each carries its provider config.
    """

    refs: tuple[CatalogEndpointRef, ...]
    """Every endpoint, model by model, in the order the catalog lists them."""
    llm_configs: MappingProxyType[str, LlmConfig] | Mapping[str, LlmConfig]
    """Endpoint key → the provider config it is built from."""

    def llm_config(self, ref: CatalogEndpointRef) -> LlmConfig:
        """Return the provider config of ``ref``.

        Args:
            ref: The endpoint.

        Returns:
            The provider config of ``ref``.

        """
        return self.llm_configs[ref.key]

    @property
    def model_ids(self) -> frozenset[str]:
        """The catalog's model ids."""
        return frozenset(ref.model_id for ref in self.refs)

    @classmethod
    def from_mapping(
        cls, raw: Mapping[str, object], *, priced_ids: frozenset[str] | None
    ) -> ModelCatalog:
        """Parse and validate ``raw`` (model id → spec).

        A callee raises ``AppError``: ``INVALID_INPUT`` naming the first defective entry.

        Args:
            raw: Model id to spec.
            priced_ids: The ids the price table knows; ``None`` skips the check.

        Returns:
            The validated catalog.

        Raises:
            invalid: Catalog model ``model_id`` has no price in the price table; catalog
                has no endpoints.

        """
        refs: list[CatalogEndpointRef] = []
        configs: dict[str, LlmConfig] = {}
        for model_id, model_raw in as_mapping(raw, "catalog").items():
            if priced_ids is not None and model_id not in priced_ids:
                msg = f"catalog model {model_id} has no price in the price table"
                raise invalid(msg)
            refs.extend(_parse_model(model_id, as_mapping(model_raw, model_id), configs))
        if not refs:
            msg = "catalog has no endpoints"
            raise invalid(msg)
        return cls(refs=tuple(refs), llm_configs=configs)


def _parse_model(
    model_id: str, spec: Mapping[str, object], configs: dict[str, LlmConfig]
) -> list[CatalogEndpointRef]:
    """Parse one model's endpoints into refs, recording each endpoint's config.

    Args:
        model_id: The model's id.
        spec: Its spec.
        configs: Collects each endpoint's config.

    Returns:
        One model's endpoints into refs, recording each endpoint's config.

    Raises:
        invalid: Catalog model ``model_id`` is malformed: ``exc``; catalog model
            ``model_id`` is distilled but names no evaluation record; catalog endpoint
            ``key`` is listed twice; catalog model ``model_id`` has no endpoints. A callee
            raises it for an endpoint with no llm config, a direct provider that does
            not declare leaves_cloud_boundary, or an endpoint that serves another model
            than ``model_id`` (the served-model rule).

    """
    try:
        capabilities = cast("Callable[..., Capabilities]", Capabilities)(
            **as_mapping(spec.get("capabilities"), model_id)
        )
        quality = float(cast("float", spec["quality"]))
        ttft_ms = int(cast("int", spec["ttft_ms"]))
    except (KeyError, TypeError, ValueError) as exc:
        msg = f"catalog model {model_id} is malformed: {exc}"
        raise invalid(msg) from None
    scores = _scores(model_id, spec.get("scores"))
    distilled = bool(spec.get("distilled", False))
    evaluation = str(spec.get("evaluation", ""))
    if distilled and not evaluation:
        msg = f"catalog model {model_id} is distilled but names no evaluation record"
        raise invalid(msg)
    refs: list[CatalogEndpointRef] = []
    for endpoint_raw in cast("Sequence[object]", spec.get("endpoints") or ()):
        endpoint = as_mapping(endpoint_raw, f"catalog model {model_id} endpoint")
        key = f"{model_id}@{endpoint.get('name', '')}"
        if key in configs:
            msg = f"catalog endpoint {key} is listed twice"
            raise invalid(msg)
        configs[key] = _endpoint_config(endpoint, key)
        check_served(
            model_id, str(endpoint.get("name", "")), configs[key].kind, configs[key].model
        )
        refs.append(
            CatalogEndpointRef(
                model_id=model_id,
                endpoint=str(endpoint["name"]),
                capabilities=capabilities,
                quality=quality,
                ttft_ms=ttft_ms,
                region=str(endpoint.get("region", "")),
                zero_retention=bool(endpoint.get("zero_retention", False)),
                leaves_cloud_boundary=bool(endpoint.get("leaves_cloud_boundary", False)),
                distilled=distilled,
                evaluation=evaluation,
                scores=scores,
            )
        )
    if not refs:
        msg = f"catalog model {model_id} has no endpoints"
        raise invalid(msg)
    return refs


def _scores(model_id: str, raw: object) -> Mapping[str, float]:
    """Parse a model's per-class quality scores (absent: none, the prior serves).

    Args:
        model_id: The model's id.
        raw: Its ``scores`` value (task class → score).

    Returns:
        The scores, read-only.

    Raises:
        invalid: A score that is not a number in ``[0, 1]``.

    """
    if raw is None:
        return MappingProxyType({})
    parsed: dict[str, float] = {}
    for task_class, score in as_mapping(raw, f"catalog model {model_id} scores").items():
        if (
            isinstance(score, bool)
            or not isinstance(score, int | float)
            or not 0 <= score <= 1
        ):
            msg = f"catalog model {model_id} score {task_class!r} must be in [0, 1]"
            raise invalid(msg)
        parsed[task_class] = float(score)
    return MappingProxyType(parsed)


def _check_scores(route: Route, catalog: ModelCatalog) -> None:
    """Check every scored model the route names scores the route's class.

    A model with no scores ranks on its flat prior; one that declares scores but not
    this class would rank the class on a number nobody measured.

    Args:
        route: The parsed route.
        catalog: The models.

    Raises:
        invalid: A named model declares scores but none for ``route.name``.

    """
    named = {route.default_model, *route.preferred}
    unscored = sorted({
        ref.model_id
        for ref in catalog.refs
        if ref.model_id in named and ref.scores and route.name not in ref.scores
    })
    if unscored:
        msg = f"route {route.name}: models {unscored} declare scores but not this class"
        raise invalid(msg)


NOT_WITHHELD: frozenset[str] = frozenset()
"""The default for ``withheld``: the consumer dropped no id."""


def drop_withheld(
    tier: str, models: Sequence[str], withheld: frozenset[str]
) -> tuple[str, ...]:
    """Return ``models`` without the ids the consumer withheld.

    Args:
        tier: The tier's name, for the error.
        models: The tier's ids in preference order.
        withheld: Ids the consumer dropped (a direct provider with no key).

    Returns:
        The ids that remain, in order.

    Raises:
        invalid: Tier ``tier`` lists no model, or has none left once the withheld ones
            are removed.

    """
    if not models:
        msg = f"tier {tier} has no models"
        raise invalid(msg)
    kept = tuple(m for m in models if m not in withheld)
    if not kept:
        msg = f"tier {tier} has no model left: every id is withheld ({sorted(withheld)})"
        raise invalid(msg)
    return kept


def parse_tiers(
    raw: Mapping[str, object],
    catalog: ModelCatalog,
    *,
    withheld: frozenset[str] = NOT_WITHHELD,
    priced_ids: frozenset[str] | None = None,
) -> dict[str, Tier]:
    """Parse ``raw`` (tier name → ``{models, priced_only}``) into checked tiers.

    A routable tier's ids must be catalog ids; a ``priced_only`` tier's must be priced
    (checked only when ``priced_ids`` is given, as the catalog's own price check is).
    Withheld ids are removed first.

    Args:
        raw: Tier name to spec.
        catalog: The models routable tiers may name.
        withheld: Ids the consumer dropped; they are removed from every tier.
        priced_ids: The ids the price table knows; ``None`` skips the price check.

    Returns:
        The tiers by name.

    Raises:
        invalid: A tier that is malformed, names ids outside the catalog (routable) or
            without a price (priced only), or has no id left once the withheld ones are
            removed.

    """
    tiers: dict[str, Tier] = {}
    for name, tier_raw in as_mapping(raw, "tiers").items():
        spec = as_mapping(tier_raw, f"tier {name}")
        models = drop_withheld(
            name, as_strings(spec.get("models", ()), f"tier {name} models"), withheld
        )
        priced_only = bool(spec.get("priced_only", False))
        if priced_only:
            if priced_ids is not None and (missing := set(models) - priced_ids):
                msg = f"tier {name} names models that have no price: {sorted(missing)}"
                raise invalid(msg)
        elif unknown := set(models) - catalog.model_ids:
            msg = f"tier {name} names models not in the catalog: {sorted(unknown)}"
            raise invalid(msg)
        tiers[name] = Tier(models=models, priced_only=priced_only)
    return tiers


def _tiered(name: str, spec: Mapping[str, object], tiers: Mapping[str, Tier]) -> Route:
    """Return the route ``spec`` describes, its models taken from its tier.

    The tier's first id is the default and the rest precede the route's own
    ``preferred`` ids, de-duplicated in order.

    Args:
        name: The route's name.
        spec: Its raw spec, which names a tier.
        tiers: The checked tiers.

    Returns:
        The route.

    Raises:
        invalid: The route also sets ``default_model``, names an unmapped tier or names a
            priced-only tier.

    """
    tier_name = str(spec["tier"])
    if spec.get("default_model"):
        msg = f"route {name} sets both tier and default_model"
        raise invalid(msg)
    tier = tiers.get(tier_name)
    if tier is None:
        msg = f"route {name}: tier {tier_name!r} is not mapped"
        raise invalid(msg)
    if tier.priced_only:
        msg = f"route {name}: tier {tier_name} is priced only; no route can name it"
        raise invalid(msg)
    own = as_strings(spec.get("preferred", ()), f"route {name} preferred")
    ordered = dict.fromkeys((*tier.models[1:], *own))
    return Route(
        name=name,
        default_model=tier.models[0],
        preferred=tuple(m for m in ordered if m != tier.models[0]),
        exemplars=as_strings(spec.get("exemplars", ()), f"route {name} exemplars"),
        threshold=float(cast("float", spec.get("threshold", 0.0))),
        quality_floor=float(cast("float", spec.get("quality_floor", 0.0))),
        description=str(spec.get("description", "")),
        step_bound=bool(spec.get("step_bound", False)),
    )


def parse_routes(
    raw: Mapping[str, object],
    catalog: ModelCatalog,
    tiers: Mapping[str, Tier] | None = None,
) -> dict[str, Route]:
    """Parse ``raw`` (route name → spec) into routes whose models are all in ``catalog``.

    A route names a tier (its models come from ``tiers``) or, deprecated, a
    ``default_model``. One warning lists the routes still on ``default_model`` and one
    names the routable tiers no route uses (a typo is visible at load).

    A callee raises ``AppError``: ``INVALID_INPUT`` for a malformed route or an unknown
    model id.

    Args:
        raw: Route name to spec.
        catalog: The models the routes may name.
        tiers: The checked tiers a route may name; ``None`` means none are configured.

    Returns:
        The routes by name.

    Raises:
        invalid: Route ``name`` names models not in the catalog: ``sorted(unknown)``.

    """
    routes: dict[str, Route] = {}
    on_default_model: list[str] = []
    named_tiers: set[str] = set()
    for name, route_raw in as_mapping(raw, "routes").items():
        spec = as_mapping(route_raw, f"route {name}")
        if spec.get("tier"):
            route = _tiered(name, spec, tiers or {})
            named_tiers.add(str(spec["tier"]))
        else:
            on_default_model.append(name)
            route = Route(
                name=name,
                default_model=str(spec.get("default_model", "")),
                preferred=as_strings(
                    spec.get("preferred", ()), f"route {name} preferred"
                ),
                exemplars=as_strings(
                    spec.get("exemplars", ()), f"route {name} exemplars"
                ),
                threshold=float(cast("float", spec.get("threshold", 0.0))),
                quality_floor=float(cast("float", spec.get("quality_floor", 0.0))),
                description=str(spec.get("description", "")),
                step_bound=bool(spec.get("step_bound", False)),
            )
        unknown = {route.default_model, *route.preferred} - catalog.model_ids
        if unknown:
            msg = f"route {name} names models not in the catalog: {sorted(unknown)}"
            raise invalid(msg)
        _check_scores(route, catalog)
        routes[name] = route
    if on_default_model:
        logger.warning("routes name default_model; name a tier", routes=on_default_model)
    unused = sorted(
        n for n, t in (tiers or {}).items() if not t.priced_only and n not in named_tiers
    )
    if unused:
        logger.warning("routable tiers no route names", tiers=unused)
    return routes
