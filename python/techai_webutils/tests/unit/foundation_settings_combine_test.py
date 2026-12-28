"""Unit tests for the settings combine half, against the vectors the Go suite reads."""

import json
from pathlib import Path
from typing import cast

import pytest

from techai_webutils.core.errors import AppError, ErrorCode
from techai_webutils.foundation.settings import (
    Combined,
    CombineEntry,
    CombineFloor,
    CombineSpec,
    combine,
)

_VECTORS = (
    Path(__file__).resolve().parents[4] / "testdata" / "settings" / "combine_vectors.json"
)


def _vectors() -> list[dict[str, object]]:
    return cast(
        "list[dict[str, object]]", json.loads(_VECTORS.read_text(encoding="utf-8"))
    )


def _entries(vector: dict[str, object]) -> list[CombineEntry]:
    raw = cast("list[dict[str, object]]", vector["entries"])
    return [
        CombineEntry(
            node=cast("str", entry["node"]),
            resource=cast("str", entry.get("resource", "")),
            value=entry.get("value"),
            locked=cast("bool", entry.get("locked", False)),
        )
        for entry in raw
    ]


def _fold(vector: dict[str, object]) -> Combined:
    spec = CombineSpec(
        op=cast("str", vector["op"]),
        order=cast("str | None", vector.get("order")),
        ranks=cast("list[str] | None", vector.get("ranks")),
        resource_kind=cast("str", vector.get("resource_kind", "")),
        lockable=cast("bool", vector.get("lockable", False)),
    )
    if "floor" not in vector:
        return combine(spec, _entries(vector))
    floor = CombineFloor(
        value=vector["floor"],
        roots=frozenset(cast("list[str]", vector.get("roots", []))),
    )
    return combine(spec, _entries(vector), floor=floor)


def test_combine_matches_go_vectors() -> None:
    """Test that ``combine`` folds every shared vector exactly as Go ``Combine`` does.

    **Why this test is important:**
      - Hot-path readers fold pre-resolved entries in Python while the api resolves in
        Go; one vector file keeps the two from enforcing different values.

    **What it tests:**
      - for each case in ``testdata/settings/combine_vectors.json`` (also read by the Go
        suite), folded with a ``CombineFloor`` when the case names a ``floor`` and its
        ``roots``, the value, universe flag and binding indexes match ``expect``; a
        case that expects an error raises an ``AppError`` coded ``INVALID_INPUT``.
    """
    vectors = _vectors()
    assert vectors
    for vector in vectors:
        expect = cast("dict[str, object]", vector["expect"])
        name = vector["name"]
        if expect.get("error"):
            with pytest.raises(AppError) as raised:
                _ = _fold(vector)
            assert raised.value.code == ErrorCode.INVALID_INPUT, name
            continue
        got = _fold(vector)
        assert got.value == expect["value"], name
        assert got.universe == expect["universe"], name
        assert list(got.binding) == expect["binding"], name


@pytest.mark.parametrize(
    ("op", "order"), [("most", None), ("strictest", None), ("strictest", "sideways")]
)
def test_unknown_operator_is_refused(op: str, order: str | None) -> None:
    """Test that an operator or order ``combine`` does not know is refused.

    **Why this test is important:**
      - A misspelled operator folded as some default would enforce a value nobody
        declared; it must fail loudly, coded, as Go's ``Combine`` does.

    **What it tests:**
      - an unknown operator, and ``strictest`` with no or an unknown order, raise an
        ``AppError`` coded ``INVALID_INPUT``.

    Args:
        op: The operator to fold by.
        order: The strictest order, or ``None``.

    """
    with pytest.raises(AppError) as raised:
        _ = combine(
            CombineSpec(op=op, order=order), [CombineEntry(node="root:r", value=1)]
        )
    assert raised.value.code == ErrorCode.INVALID_INPUT
