# ADR-0003: Model adapter with an offline deterministic stub

## Status
Accepted

## Context
Tests and CI must not need a key, network or GPU, yet the tool-calling loop, guardrails and verifier have to be exercised for real.

## Considered options
1. Mock the LLM in tests only.
2. Provider SDKs directly.
3. One tiny adapter speaking the OpenAI chat-with-tools format, plus a rule-based stub (selected).

## Decision
`llm.py` has `OpenAICompatLLM` (works with OpenAI, Ollama `/v1`, vLLM) and `StubLLM`. The stub makes real tool calls through the same `Toolbox`, then answers with the same JSON schema a real model must produce (rules for missing index, function on column, `date(col)=`, filter plus sort). Model output is parsed defensively; garbage becomes zero proposals.

## Consequences
- Benchmarks measure the pipeline, not LLM quality. RESULTS.md says so. No real-model run was done for this project.
- The stub only knows the patterns it was written for; a real model can find more, and the verifier is what keeps it honest.
