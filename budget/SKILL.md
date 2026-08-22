---
name: hermes-budget-llm
description: "Run Hermes on free/cheap LLMs for real autonomous work without truncation, rate-limit, and context blowup deaths. Loads budget config defaults, adaptive compression, and circuit breaker."
version: 0.1.0
author: Warren G + Hermes
tags: [hermes, budget, free-llm, truncation, compression, circuit-breaker, marathon-sessions]
---

# Hermes Budget LLM — Skill

## What this skill does

When you load this skill, your session runs with budget-optimized defaults that prevent the three most common ways Hermes-on-a-budget dies:

1. **Truncation death spiral** — model hits `max_tokens`, gets cut off, Hermes retries continuation up to 4×, each retry makes context bigger, next response even longer, next truncation worse. Fixed by `max_tokens: 8192`.
2. **Tool-iteration cap** — long autonomous builds get nuked by `agent.max_turns` before they finish. Fixed by `max_turns: 500`.
3. **Compression false-positives** — chatty compression triggers "attempts" errors that feel identical to truncation. Fixed by adaptive compression + higher retry headroom.

## How to use

**New budget session:**
```
/reset
Load skill: hermes-budget-llm
```

**One-shot budget task:**
```
hermes -s hermes-budget-llm -q "Build a FastAPI service that..."
```

**Check current budget config:**
```
hermes config get model.max_tokens
hermes config get agent.max_turns
hermes config get compression.enabled
hermes config get compression.max_attempts
```

**Override for a specific session:**
```
hermes config set compression.enabled false
/reset
```

## Current defaults (applied at session start)

| Setting | Value | Why |
|---|---|---|
| `model.max_tokens` | 8192 | Prevents truncation death spiral on free models (many default to 2048) |
| `agent.max_turns` | 500 | Marathon builds get room to finish |
| `compression.enabled` | adaptive | On for chatty, off for long builds |
| `compression.max_attempts` | 5 | More retry headroom than default 3 |
| `compression.threshold` | 0.50 | Compress when context half full |
| `compression.target_ratio` | 0.20 | Compress down to 20% |

## Adaptive compression

At session start, the skill classifies your task:

- **Long single-run build** (code generation, large document authoring, theorem proving, multi-step analysis) → compression **off**. Truncation is the enemy; every token should go to output.
- **Chatty multi-turn session** (exploration, Q&A, iterative refinement, review) → compression **on** at standard threshold. Context pressure is the enemy; the session needs to survive many turns.

If the heuristic gets it wrong, override manually with the config commands above.

## Circuit breaker

The circuit breaker watches for:
- **Stale tasks** — N turns without a real artifact (file, code change, substantive output)
- **Stall patterns** — consecutive turns producing similar outputs (going in circles)
- **Hard cap** — even without stalls, stop at the turn ceiling (default 500)

When triggered, it flags the task and hands control back to you with a summary. You decide: continue, pivot, or kill.

## Known issues this fixes

- "Response remained truncated after 4 continuation attempts" → `max_tokens: 8192` + adaptive compression
- "You've reached the maximum number of tool-calling iterations" → `max_turns: 500`
- Compression "attempts" errors masquerading as truncation → `compression.max_attempts: 5` + adaptive on/off

## When you still need to chunk

If a task genuinely needs >8192 output tokens or >500 turns, split it yourself:
- "Write the first half of the module, then I'll ask for the second half"
- "Sketch the architecture first, then implement each piece separately"

The layer makes the common case work. The exceptional case still needs you.
