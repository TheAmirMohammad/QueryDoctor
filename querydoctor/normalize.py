"""Query-text normalization: group equivalent statements, extract/bind literals."""

import hashlib
import re

# One pass so comments inside strings and strings inside comments are handled correctly.
_TOK = re.compile(
    r"""(?P<com>--[^\n]*|/\*.*?\*/)|(?P<lit>'(?:[^']|'')*'|(?<![\w.$"])\d+(?:\.\d+)?(?![\w"])|\$\d+)""",
    re.S,
)
_IN_LIST = re.compile(r"\(\s*\?(?:\s*,\s*\?)+\s*\)")


def normalize(sql: str) -> str:
    s = _TOK.sub(lambda m: " " if m["com"] else "?", sql)
    s = re.sub(r"\s+", " ", s).strip().rstrip(";").strip().lower()
    return _IN_LIST.sub("(?)", s)


def fingerprint(sql: str) -> str:
    return hashlib.sha1(normalize(sql).encode()).hexdigest()[:12]  # noqa: S324 - grouping key only


def literals(sql: str) -> list[str]:
    """Constants of a literal query in left-to-right order (matches pg_stat_statements $n numbering)."""
    return [m["lit"] for m in _TOK.finditer(sql) if m["lit"] and not m["lit"].startswith("$")]


def bind(template: str, values: list[str]) -> str:
    """Substitute $n placeholders with literal SQL text. Raises IndexError if values are missing."""
    return re.sub(r"\$(\d+)", lambda m: values[int(m[1]) - 1], template)


def tables_in(sql: str) -> list[str]:
    seen: list[str] = []
    for m in re.finditer(r"\b(?:from|join)\s+([a-z_][\w.]*)", sql.lower()):
        name = m[1].removeprefix("public.")
        if name not in seen:
            seen.append(name)
    return seen
