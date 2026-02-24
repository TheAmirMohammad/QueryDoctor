"""Helpers over EXPLAIN (FORMAT JSON) output."""

from collections.abc import Iterator
from typing import Any

Plan = dict[str, Any]


def root(explain_json: Any) -> Plan:
    """EXPLAIN FORMAT JSON returns [{"Plan": {...}, "Execution Time": ...}]."""
    return explain_json[0] if isinstance(explain_json, list) else explain_json


def nodes(explain_json: Any) -> Iterator[Plan]:
    stack = [root(explain_json)["Plan"]]
    while stack:
        n = stack.pop()
        yield n
        stack.extend(reversed(n.get("Plans", [])))


def outline(explain_json: Any) -> list[dict[str, Any]]:
    """Compact node list for the model: no literal values survive in generic plans, and we drop nothing else."""
    keep = ("Node Type", "Relation Name", "Index Name", "Filter", "Index Cond", "Sort Key", "Plan Rows",
            "Total Cost", "Join Type")
    return [{k: n[k] for k in keep if k in n} for n in nodes(explain_json)]


def total_cost(explain_json: Any) -> float:
    return float(root(explain_json)["Plan"]["Total Cost"])


def exec_ms(explain_json: Any) -> float:
    return float(root(explain_json)["Execution Time"])


def node_types(explain_json: Any) -> list[str]:
    return [n["Node Type"] + (f" on {n['Relation Name']}" if "Relation Name" in n else "")
            + (f" using {n['Index Name']}" if "Index Name" in n else "") for n in nodes(explain_json)]


def used_indexes(explain_json: Any) -> set[str]:
    return {n["Index Name"] for n in nodes(explain_json) if "Index Name" in n}


def has_node(explain_json: Any, *types: str) -> bool:
    return any(n["Node Type"] in types for n in nodes(explain_json))
