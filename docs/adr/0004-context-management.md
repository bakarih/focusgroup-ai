# ADR-0004: Context as a budget: truncate at insertion, compact append-only, measure the peak

- **Status:** Accepted
- **Date:** 2026-11-18
- **Deciders:** Bakari Holmes

## Context

The context window is a budget. A Moderator run accumulates tool results: a simulation's scorecard and transcript, a critique, a draft memo. The transcript alone grows as personas × candidates × phases. Without a policy, requests get slower and costlier every step, and eventually fail.

There's a constraint specific to current Claude models: **preserved thinking**. Opus 5.5 checks that every earlier message is byte-identical to when a thinking block was produced. A harness that edits or trims earlier turns gets a 400 (or silently loses the thinking). So "go back and shorten old tool results" is off the table.

## Decision

Three append-only mechanisms, plus a measurement (`backend/app/agent/context.py`):

1. **Truncate at insertion.** A tool result is cut to its `max_output_chars` *before* it enters the history ([ADR-0003](0003-secure-tool-calling.md)). Big payloads go to the durable artifact store, and the model gets an id plus a summary. `run_focus_group` returns the scorecard and a short digest, not the full transcript.
2. **Compact by replacement, not by editing.** Before each model call, the loop estimates the request's size. If it's over `max_context_tokens`, it records a `context_compacted` event with a summary of the run so far, and **starts a fresh history**: one user message holding the goal plus the summary. No earlier turn is replayed, so no thinking block is replayed into an edited prefix. The summarizer is injectable: the default is deterministic (tool calls and their key results), so it's free and testable.
3. **Budget the Critic's input.** `budget_transcript` keeps every Phase 3 verdict turn and the most recent turns per persona, and drops the oldest Phase 1–2 turns first, until the transcript fits the Critic's token budget.
4. **Measure it.** The loop records the estimated size of every request and writes `peak_context_tokens` on `run_completed`. Tests assert no request exceeds the budget.

Token estimates use a characters ÷ 4 heuristic, so tests stay offline. `AnthropicLLM.count_tokens` (the `count_tokens` endpoint) is there for calibrating the heuristic in a paid smoke run.

## Consequences

- The history stays append-only, which keeps thinking blocks valid and prompt-cache hit rates high.
- Compaction loses detail by design. The summary keeps what the Moderator needs to finish (which simulation ran, the scores, what's left to do), and the artifacts keep the rest.
- The heuristic can be off for non-English text or dense JSON. The budget leaves headroom (default 60K tokens on a 1M-token model), and the calibration hook exists for when it matters.
- Server-side compaction (beta) would do this inside the API. We do it client-side because the goal is to show the mechanism, and because a client-side summary is one more event we can replay.
