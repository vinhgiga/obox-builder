from __future__ import annotations

import json

import pytest
import sqlalchemy as sa
from obox.core.exceptions import BuilderValidationError
from obox.db.filters import FilterGroup, FilterTerm, compile_filter, parse_filter


def group(*children: dict[str, object], conjunction: str = "and") -> dict[str, object]:
    return {"conjunction": conjunction, "children": list(children)}


def term(index: int) -> dict[str, object]:
    return {"field": f"field_{index}", "op": "is", "value": index}


def test_filter_tree_uses_shared_depth_and_node_limits() -> None:
    three_levels = group(group(group(term(1))))
    four_levels = group(group(group(group(term(1)))))
    assert parse_filter(json.dumps(three_levels)) is not None
    with pytest.raises(BuilderValidationError):
        parse_filter(json.dumps(four_levels))
    assert len(parse_filter(json.dumps(group(*(term(i) for i in range(50))))).children) == 50
    with pytest.raises(BuilderValidationError):
        parse_filter(json.dumps(group(*(term(i) for i in range(51)))))


def test_compiler_prunes_empty_terms() -> None:
    tree = FilterGroup(
        "or",
        (FilterTerm("a", "is", 1), FilterTerm("b", "is", 2)),
    )
    clean, expression = compile_filter(
        tree, lambda node: sa.literal(node.value == 1) if node.field == "a" else None
    )
    assert clean == FilterGroup("or", (FilterTerm("a", "is", 1),))
    assert expression is not None
