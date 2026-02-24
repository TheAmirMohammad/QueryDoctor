"""LLM adapter. Providers: deterministic stub (default, offline) and any OpenAI-compatible endpoint
(OpenAI, Ollama's /v1, vLLM...). Both speak the OpenAI chat-with-tools message format."""

import json
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from .config import Settings
from .metrics import LLM_REQUESTS


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]


@dataclass
class LLMResponse:
    content: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)


class LLM(Protocol):
    name: str

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse: ...


class OpenAICompatLLM:
    name = "openai"

    def __init__(self, s: Settings, client: httpx.Client | None = None):
        self.s = s
        self.client = client or httpx.Client(timeout=s.llm_timeout_s)

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
        try:
            r = self.client.post(
                f"{self.s.openai_base_url.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {self.s.openai_api_key}"},
                json={"model": self.s.openai_model, "messages": messages, "tools": tools, "temperature": 0},
            )
            r.raise_for_status()
            msg = r.json()["choices"][0]["message"]
        except (httpx.HTTPError, KeyError, ValueError):
            LLM_REQUESTS.labels(self.name, "error").inc()
            raise
        LLM_REQUESTS.labels(self.name, "ok").inc()
        calls = [ToolCall(tc["id"], tc["function"]["name"], json.loads(tc["function"]["arguments"] or "{}"))
                 for tc in msg.get("tool_calls") or []]
        return LLMResponse(msg.get("content"), calls)


# ---------------------------------------------------------------------------------------------------------
# Deterministic stub: a rule-based stand-in for the model. It makes real tool calls and returns the same
# structured JSON a real model must return, so the loop, guardrails and verifier are exercised identically.


class StubLLM:
    name = "stub"

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
        LLM_REQUESTS.labels(self.name, "ok").inc()
        payload = json.loads(next(m["content"] for m in messages if m["role"] == "user"))
        if not any(m["role"] == "tool" for m in messages):
            tabs = [t["table"] for t in payload["schema"]["tables"]][:1]
            calls = [ToolCall("c1", "run_readonly_sql", {"sql": payload["query"]})]
            calls += [ToolCall(f"c{i + 2}", "list_indexes", {"table": t}) for i, t in enumerate(tabs)]
            return LLMResponse(tool_calls=calls)
        return LLMResponse(content=json.dumps({"proposals": stub_proposals(payload)}))


_EQ = re.compile(r"(?<![\w)])([a-z_]\w*)\s*=\s*\$\d+")


def _owner(schema: dict[str, Any], col: str) -> str | None:
    for t in schema["tables"]:
        if any(c["name"] == col for c in t["columns"]):
            return t["table"]
    return None


def _idx_name(table: str, cols: list[str]) -> str:
    return re.sub(r"\W+", "_", f"idx_{table}_{'_'.join(cols)}").strip("_")[:60]


def stub_proposals(payload: dict[str, Any]) -> list[dict[str, Any]]:
    q = payload["query"].lower()
    schema = payload["schema"]
    plan = payload["plan"]
    big = {t["table"] for t in schema["tables"] if t["row_estimate"] > 1000}
    seq = [n for n in plan if n["Node Type"] == "Seq Scan" and n.get("Relation Name") in big]
    sort = any(n["Node Type"] in ("Sort", "Incremental Sort") for n in plan)
    if not seq and not sort:
        return []
    risk = "Every extra index adds write cost and storage on this table."
    if m := re.search(r"lower\(([a-z_]\w*)\)\s*=\s*\$\d+", q):
        t = _owner(schema, m[1]) or seq[0]["Relation Name"]
        return [{"problem": f"lower({m[1]}) in the filter cannot use the plain index on {m[1]}.",
                 "change_type": "create_index",
                 "statements": [f"CREATE INDEX {_idx_name(t, ['lower', m[1]])} ON {t} (lower({m[1]}))"],
                 "expected_effect": "Index scan on the expression instead of a sequential scan.", "risk": risk}]
    if m := re.search(r"(?:date\(([a-z_]\w*)\)|([a-z_]\w*)::date)\s*=\s*(\$\d+)", q):
        col, p = m[1] or m[2], m[3]
        t = _owner(schema, col) or seq[0]["Relation Name"]
        rewritten = re.sub(re.escape(m[0]), f"{col} >= {p}::date AND {col} < {p}::date + 1", payload["query"],
                           flags=re.I)
        return [{"problem": f"date({col}) = ... wraps the column in a function, so no index on {col} can be used.",
                 "change_type": "both", "rewritten_sql": rewritten,
                 "statements": [f"CREATE INDEX {_idx_name(t, [col])} ON {t} ({col})"],
                 "expected_effect": "Range predicate on the raw column enables an index range scan.", "risk": risk}]
    where = re.search(r"\bwhere\b(.*?)(?:\border by\b|\bgroup by\b|\blimit\b|$)", q, re.S)
    eq = list(dict.fromkeys(_EQ.findall(where[1]))) if where else []
    if not eq:
        return []
    t = _owner(schema, eq[0]) or seq[0]["Relation Name"]
    cols = list(eq)
    order = re.search(r"order by\s+([a-z_]\w*)(\s+desc)?", q)
    ordered = bool(order and sort)
    if ordered and order:
        cols.append(order[1] + (" DESC" if order[2] else ""))
    return [{"problem": ("Filter followed by an explicit sort over the whole match set." if ordered
                         else f"Sequential scan on {t} filtered by {', '.join(eq)}."),
             "change_type": "create_index",
             "statements": [f"CREATE INDEX {_idx_name(t, [c.split()[0] for c in cols])} ON {t} ({', '.join(cols)})"],
             "expected_effect": ("Index delivers rows already ordered; the sort disappears." if ordered
                                 else "Index scan replaces the sequential scan."), "risk": risk}]


def make_llm(s: Settings) -> LLM:
    if s.llm_provider == "stub":
        return StubLLM()
    if s.llm_provider == "openai":
        return OpenAICompatLLM(s)
    raise ValueError(f"unknown LLM_PROVIDER {s.llm_provider!r}")
