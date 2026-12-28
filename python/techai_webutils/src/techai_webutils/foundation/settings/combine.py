"""The four settings operators over pre-resolved entries.

A port of Go ``settings.Combine`` and ``settings.CombineFloored``
(``go/foundation/settings/combine.go``); ``testdata/settings/combine_vectors.json``
drives both languages' tests, so the two cannot fold the same values differently.

A tighten-only key folds from a floor (:class:`CombineFloor`): its registry default,
the loosest value any node may hold, unless a scope root sets the key. A value stored
below an unset root that is looser than the default then cannot bind.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast

from techai_webutils.core.errors import InvalidInputError

if TYPE_CHECKING:
    from collections.abc import Sequence

_STRICTEST = "strictest"
_UNION = "union"
_INTERSECTION = "intersection"
_ALL = "all"
_LOWER = "lower"
_HIGHER = "higher"
_ANCESTOR = "ancestor"


@dataclass(frozen=True, slots=True)
class CombineEntry:
    """One stored value of a key at a node, as a reader receives it."""

    node: str
    """The node the value is set at, opaque (``"kind:id"`` by convention)."""

    resource: str = ""
    """The resource the value qualifies; ``""`` for an unqualified key or the bare
    entry."""

    value: object = None
    """The JSON value; ``None`` for a lock-only or bare entry."""

    locked: bool = False
    """Whether the entry locks its resource below its node."""


@dataclass(frozen=True, slots=True)
class CombineSpec:
    """The part of a constraint key's spec the fold reads, as Go's ``SettingsSpec``."""

    op: str
    """``strictest``, ``union``, ``intersection`` or ``all``."""

    order: str | None = None
    """For ``strictest``: ``lower``, ``higher`` or ``ancestor``."""

    ranks: Sequence[str] | None = None
    """Orders string values lowest first (an enum); others compare naturally, ``False``
    below ``True``."""

    resource_kind: str = ""
    """Set for a resource-qualified key."""

    lockable: bool = False
    """Whether locked entries count as locks (a lockable key)."""


@dataclass(frozen=True, slots=True)
class Combined:
    """The fold of a key's entries."""

    value: object
    """The folded value; ``None`` when no entry had one (the reader applies the key's
    default) or when ``universe`` is set."""

    universe: bool = False
    """Set on a resource-qualified intersection no node restricts."""

    binding: tuple[int, ...] = field(default_factory=tuple)
    """The indexes of the entries that bind."""


@dataclass(frozen=True, slots=True)
class CombineFloor:
    """The value a tighten-only fold starts from, and the nodes that may set past it."""

    value: object
    """The floor, the key's registry default; ``None`` means no floor."""

    roots: frozenset[str] = frozenset()
    """The scope roots (``"kind:id"``): a value stored at one turns the floor off,
    because a root may set any value the codec accepts."""


_NO_VALUE = Combined(value=None)


def combine(
    spec: CombineSpec,
    entries: Sequence[CombineEntry],
    floor: CombineFloor | None = None,
) -> Combined:
    """Fold a constraint key's entries, root first, by its operator.

    Entries with no value are skipped, except on a resource-qualified intersection,
    where a node restricts when it holds at least one resource, a resource is in when
    every restricting node holds it or a lock guarantees it there (the node's own lock,
    or one earlier in the entries; locks count only when ``spec.lockable``), and no
    restricting node is the universe. ``strictest`` binds every entry equal
    to the result, except the ancestor order, where the first non-empty value binds;
    ``union`` binds every non-empty set, ``intersection`` every set, ``all`` its false
    values (or every value when none is false). A set holds strings or numbers and
    folds to its members in order, numbers by value (an integral float as an ``int``)
    and strings by text, as Go does. A ``None`` value is no value.

    With a ``floor`` whose value is not ``None`` and no valued entry at one of its
    ``roots``, the floor is folded as a first entry and dropped from ``binding``
    afterwards, so the indexes still point into ``entries``; an empty ``binding`` with
    a value means the floor binds.

    Args:
        spec: The key's operator, order, ranks, resource kind and lockability.
        entries: The applicable entries, root first.
        floor: The tighten-only floor; ``None`` folds the entries alone.

    Returns:
        The folded value, universe flag and binding indexes.

    Raises:
        InvalidInputError: On an unknown operator, ``strictest`` with no valid order, a
            string value outside ``ranks``, or a floor on a union or a
            resource-qualified intersection.

    """
    if floor is None or floor.value is None:
        return _combine(spec, entries)
    if spec.op == _UNION:
        msg = "settings: a union takes no floor"
        raise InvalidInputError(msg)
    if spec.op == _INTERSECTION and spec.resource_kind:
        msg = "settings: a qualified intersection takes no floor"
        raise InvalidInputError(msg)
    if any(entry.value is not None and entry.node in floor.roots for entry in entries):
        return _combine(spec, entries)
    folded = _combine(spec, [CombineEntry(node="", value=floor.value), *entries])
    return Combined(
        value=folded.value,
        universe=folded.universe,
        binding=tuple(at - 1 for at in folded.binding if at > 0),
    )


def _combine(spec: CombineSpec, entries: Sequence[CombineEntry]) -> Combined:
    qualified = bool(spec.resource_kind)
    if spec.op == _STRICTEST:
        return _strictest(entries, spec.order, spec.ranks)
    if spec.op == _UNION:
        return _qualified_union(entries) if qualified else _union(entries)
    if spec.op == _INTERSECTION:
        if qualified:
            return _qualified_intersection(entries, lockable=spec.lockable)
        return _intersection(entries)
    if spec.op == _ALL:
        return _all(entries)
    msg = f"settings: unknown operator {spec.op}"
    raise InvalidInputError(msg)


def _valued(entries: Sequence[CombineEntry]) -> list[int]:
    return [i for i, entry in enumerate(entries) if entry.value is not None]


def _is_empty(value: object) -> bool:
    return value is None or (isinstance(value, str | list) and not value)


_Item = str | int | float
"""A set member: a string, or a number (Go's set codecs admit no other kind)."""


def _items(value: object) -> list[_Item]:
    """Read a set's members, an integral float as an int so 80.0 is 80.

    Go's set codecs refuse every other kind (a boolean included) before a value is
    stored, so none reaches the fold; one that did is not a member.

    Args:
        value: The entry's JSON value.

    Returns:
        The strings and numbers of a list; none for any other value.

    """
    if not isinstance(value, list):
        return []
    out: list[_Item] = []
    for item in cast("list[object]", value):
        if isinstance(item, bool):
            continue
        if isinstance(item, float) and item.is_integer():
            out.append(int(item))
        elif isinstance(item, str | int | float):
            out.append(item)
    return out


def _item_key(item: _Item) -> tuple[int, float, str]:
    """Order a set member as Go does: numbers by value, then strings by text.

    Args:
        item: The member.

    Returns:
        A key that sorts and de-duplicates members (-0 and 0 are one).

    """
    if isinstance(item, str):
        return (1, 0.0, item)
    return (0, float(item), "")


def _sorted_items(items: dict[tuple[int, float, str], _Item]) -> list[_Item]:
    return [items[key] for key in sorted(items)]


def _rank(value: object, ranks: Sequence[str] | None) -> tuple[float, str]:
    """Order a value: by its place in ``ranks``, as a number, or as a string.

    Args:
        value: The value to order.
        ranks: The enum's values, lowest first, or ``None``.

    Returns:
        A key that sorts values in the key's order.

    Raises:
        InvalidInputError: When ``value`` is a string outside ``ranks``.

    """
    if ranks is not None and isinstance(value, str):
        if value not in ranks:
            msg = f"settings: value {value!r} is not one of {', '.join(ranks)}"
            raise InvalidInputError(msg)
        return (float(ranks.index(value)), "")
    if isinstance(value, bool | int | float):
        return (float(value), "")
    return (0.0, str(value))


def _strictest(
    entries: Sequence[CombineEntry], order: str | None, ranks: Sequence[str] | None
) -> Combined:
    if order not in {_LOWER, _HIGHER, _ANCESTOR}:
        msg = f"settings: strictest needs an order, got {order}"
        raise InvalidInputError(msg)
    idx = _valued(entries)
    if not idx:
        return _NO_VALUE
    if order == _ANCESTOR:
        return _nearest_root(entries, idx)
    keyed = [(_rank(entries[i].value, ranks), i) for i in idx]
    ranked = [rank for rank, _ in keyed]
    best = min(ranked) if order == _LOWER else max(ranked)
    binding = tuple(i for rank, i in keyed if rank == best)
    return Combined(value=entries[binding[0]].value, binding=binding)


def _nearest_root(entries: Sequence[CombineEntry], idx: list[int]) -> Combined:
    for i in idx:
        if not _is_empty(entries[i].value):
            return Combined(value=entries[i].value, binding=(i,))
    return Combined(value=entries[idx[0]].value, binding=tuple(idx))


def _union(entries: Sequence[CombineEntry]) -> Combined:
    idx = _valued(entries)
    if not idx:
        return _NO_VALUE
    binding = tuple(i for i in idx if _items(entries[i].value))
    items = {_item_key(item): item for i in binding for item in _items(entries[i].value)}
    return Combined(value=_sorted_items(items), binding=binding)


def _intersection(entries: Sequence[CombineEntry]) -> Combined:
    idx = _valued(entries)
    if not idx:
        return _NO_VALUE
    items = {_item_key(item): item for item in _items(entries[idx[0]].value)}
    for i in idx[1:]:
        held = {_item_key(item) for item in _items(entries[i].value)}
        items = {key: item for key, item in items.items() if key in held}
    return Combined(value=_sorted_items(items), binding=tuple(idx))


def _all(entries: Sequence[CombineEntry]) -> Combined:
    idx = _valued(entries)
    if not idx:
        return _NO_VALUE
    falses = tuple(i for i in idx if entries[i].value is not True)
    if falses:
        return Combined(value=False, binding=falses)
    return Combined(value=True, binding=tuple(idx))


def _qualified_union(entries: Sequence[CombineEntry]) -> Combined:
    if not entries:
        return _NO_VALUE
    binding = tuple(
        i for i, entry in enumerate(entries) if entry.resource and entry.value is not None
    )
    return Combined(value=sorted({entries[i].resource for i in binding}), binding=binding)


def _qualified_intersection(
    entries: Sequence[CombineEntry], *, lockable: bool
) -> Combined:
    first: dict[str, int] = {}
    holds: dict[str, set[str]] = {}
    locks: dict[str, list[tuple[str, int]]] = {}
    resources: list[str] = []
    binding: list[int] = []
    for i, entry in enumerate(entries):
        _ = first.setdefault(entry.node, i)
        if not entry.resource:
            continue
        if entry.locked and lockable:
            locks.setdefault(entry.resource, []).append((entry.node, i))
        if entry.value is not None:
            holds.setdefault(entry.node, set()).add(entry.resource)
            binding.append(i)
        if (
            (entry.locked and lockable) or entry.value is not None
        ) and entry.resource not in resources:
            resources.append(entry.resource)
    if not holds:
        return Combined(value=None, universe=True)

    def guaranteed(resource: str, node: str) -> bool:
        return any(
            lock_node == node or index < first[node]
            for lock_node, index in locks.get(resource, [])
        )

    members = [
        resource
        for resource in resources
        if all(
            resource in held or guaranteed(resource, node) for node, held in holds.items()
        )
    ]
    return Combined(value=sorted(members), binding=tuple(binding))
