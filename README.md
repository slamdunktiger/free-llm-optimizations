# free-llm-optimizations

Run Hermes Agent on free/cheap LLMs for **real autonomous work** without it constantly dying to truncation, rate limits, and context blowup.

**The problem Hermes-on-a-budget hits every time:** you have free tokens (via the pacer), but the agent runtime kills itself mid-task — truncation death spirals, iteration caps, compression false-positives. Two independent failure modes, one repo that fixes both.

**This repo fixes both layers:**

| Layer | What it solves | What's in it |
|---|---|---|
| **Supply-side** (infrastructure) | Free tokens exist but you keep getting 429'd | `scripts/free_pacer.py` — localhost token-bucket proxy that meters per-model and returns 429 cleanly so the client backs off. `scripts/update_free_caps.py` — daily caps crawler that keeps caps fresh. `scripts/caps_seed.json` — verified free-tier caps. |
| **Demand-side** (runtime, in `budget/`) | Hermes dies mid-task even with clean token supply | `budget/config/budget.yaml` — `max_tokens: 8192`, `max_turns: 500`, compression tuned for long tasks. `budget/SKILL.md` — skill that loads into Hermes sessions. `budget/scripts/adaptive_compress.py` — off for long builds, on for chatty. `budget/scripts/circuit_breaker.py` — stale/stall/turn_ceiling detection. `budget/scripts/rotation_helper.py` — task-type → model routing. `budget/scripts/monitor_tokens.py` — token spend tracking. `budget/scripts/session_launcher.py` — wires it all together at session start. |

## What this adds that the static free-LLM catalogs don't

1. **Client-side rate limiting** — `scripts/free_pacer.py` is a localhost token-bucket proxy. Point your OpenAI-compatible client at `http://127.0.0.1:8812/v1/<provider>/...`; the pacer meters per-model and returns `429 + x-ratelimit-*` so the client backs off cleanly. Auth-agnostic (forwards your bearer). Hot-reloads caps from `free_caps.json` on change.

2. **Daily caps crawler** — `scripts/update_free_caps.py` seeds from *verified* caps and optionally refreshes from upstream (Cloudflare pulls + Gemma rows from the cheahjs raw README). Applies a 0.97 safety factor, atomic-write, fails safe (never silently zeroes caps).

3. **Agent-grade curation** — we filter the catalog by **daily request quota**, because an agent fires many tool-call turns. Only providers with usable daily volume survive.

4. **Budget runtime** (`budget/`) — the missing half. Even with clean token supply from the pacer, Hermes dies mid-task on free models because `max_tokens` defaults to 2048 (truncation death spiral), `agent.max_turns` defaults to 20 (iteration cap), and compression runs always-on (false-positive "attempts" errors that feel identical to truncation). The budget runtime fixes all three: bigger output window, higher turn budget, adaptive compression, and a circuit breaker that catches stale/stuck tasks before they eat your token allowance.

## Scope & portability

The scripts here are stdlib-only and provider-agnostic — they run anywhere Python 3.9+ exists, with or without Hermes. The pacer + caps crawler are the supply-side infrastructure; the budget runtime (`budget/`) is the demand-side layer that slots into any Hermes install as a skill + config profile. The principles carry over: clean export (no PII / secrets in public forks), reproducible cron wiring, and a fail-safe caps refresh that never silently zeroes your limits. If you run a different agent (Claude Code, Codex, raw scripts), keep the pipeline logic, swap the orchestration layer, and calibrate every step to your own setup and risk tolerance. Don't cargo-cult the wiring.

## Groq is DISQUALIFIED (documented, don't re-litigate)

Groq's free tier caps TPM at ~6–8K. That is *smaller than a full agent system prompt*, so requests hit `413 Request payload too large` before the pacer even matters. Groq is fine for occasional calls, not a primary agent driver. This repo excludes it by design.

## The free rotation (what actually works for agents)

| Provider | Models | Free cap (verified 2026-07) | Path status |
|---|---|---|---|
| Google AI Studio (Gemma 4) | `gemma-4-31b-it`, `gemma-4-26b-a4b-it` | 14,400 req/day, 30 req/min, 16k tok/min | ✅ forward-tested |
| Cloudflare Workers AI | `gpt-oss-20b/120b`, `nemotron-3-120b`, `kimi-k2.6`, `glm-4.7-flash`, `qwen3-30b`, `gemma-4-26b` | 10,000 neurons/day (shared) — modeled as conservative per-model floor | ⚠ needs CF_ACCOUNT_ID |

⚠️ Cloudflare's per-model neuron cost varies; the seeded floor (~200 calls/day) is conservative. Measure real cost and tune up.

## Quick start

```bash
# ── Supply side: caps + pacer ──
# 1. generate caps (seed + optional live refresh)
UPDATE_FREE_CAPS_REFRESH=1 python3 scripts/update_free_caps.py

# 2. launch pacer
FREE_PACER_CAPS=scripts/caps_seed.json python3 scripts/free_pacer.py &

# ── Demand side: budget runtime ──
# 3. apply budget config defaults (one-time, persists in config.yaml)
hermes config set model.max_tokens 8192
hermes config set agent.max_turns 500
hermes config set compression.max_attempts 5

# 4. load the budget skill in a new session
hermes -s budget

# 5. or run a one-shot budget session
hermes -s budget -q "Build a FastAPI service that..."

# ── Point Hermes at the pacer ──
# Set the pacer as your OpenRouter/base_url in config.yaml so Hermes
# hits the rate-limited free endpoints instead of paid APIs directly.
# (Edit config.yaml: model.base_url = http://127.0.0.1:8812/v1)
```

## Automation

- Cron `update_free_caps.py` daily → keeps `free_caps.json` fresh, pacer hot-reloads.
- Persist the pacer as a launchd/systemd service (KeepAlive) so it's always up.
- Run `budget/scripts/monitor_tokens.py` per-session or cron to track where the sandwich goes.

## Budget runtime (`budget/`)

### Adaptive compression

The default Hermes compression is **always on** and compresses when context crosses a threshold. Good for chatty sessions, bad for long single-run builds where the real enemy is truncation, not context pressure.

`budget/scripts/adaptive_compress.py` runs at session start and classifies the task:

- **Long single-run build** (code generation, large document authoring, theorem proving, multi-step analysis) → compression **off**, because truncation is the enemy and you want every token to go to output, not to compression overhead.
- **Chatty multi-turn session** (exploration, Q&A, iterative refinement, review) → compression **on** at the standard threshold, because context pressure is the enemy and you want the session to survive many turns.

The classification is a prompt heuristic — keyword + structure cues — not a magic classifier. It errs toward "off" for tasks that look like generation, "on" for tasks that look like conversation. You can override per-session with `/reset` + `hermes config set compression.enabled false`.

### Circuit breaker

`max_turns: 500` is generous. A genuinely huge build deserves that budget. But a stuck task in a runaway loop shouldn't silently eat 500 turns of your token allowance.

The circuit breaker (`budget/scripts/circuit_breaker.py`) watches each task for:

- **Turn count vs. artifact production** — if the task has burned N turns without producing a file, a real code change, or a substantive output, flag it.
- **Stall detection** — if consecutive turns are producing similar-sized, similar-content outputs (the agent is going in circles), flag it.
- **Budget cap** — even without stalls, enforce a hard ceiling (configurable, default 500) so a runaway can't spin forever.

When triggered, the breaker doesn't kill the session — it flags the task and hands control back to you with a summary of what it's seen. You decide whether to continue, pivot, or kill it.

### Defaults for budget runs

| Setting | Default | Why |
|---|---|---|
| `model.max_tokens` | 8192 | Prevents the truncation death spiral on most free models (many default to 2048) |
| `agent.max_turns` | 500 | Gives marathon builds room to finish without hitting the iteration cap |
| `compression.enabled` | adaptive | On for chatty, off for long builds — set by the session-start heuristic |
| `compression.max_attempts` | 5 | More retry headroom than the default 3, so compression failures don't masquerade as truncation errors |
| `compression.threshold` | 0.50 | Standard — compress when context is half full |
| `compression.target_ratio` | 0.20 | Compress down to 20% — aggressive but safe for chatty sessions |

### Who this is for

- **Hermes users on free/cheap LLMs** who are doing real autonomous work and getting killed by truncation, rate limits, and context blowup.
- **People who want Hermes to actually finish long tasks** instead of dying at turn 20 or after 4 continuation attempts.
- **Anyone building on top of Hermes** who wants a budget-friendly runtime they can drop into a session.

### What this is NOT

- Not a Hermes core change. No PRs to `hermes-agent` needed — this is an extension that works with any Hermes install.
- Not a model provider. It doesn't give you free tokens; it makes the tokens you have (free or cheap) go further by preventing the common failure modes that waste them.
- Not a silver bullet. If a task genuinely needs >8192 output tokens or >500 turns, you still need to chunk it. The layer makes the common case work; the exceptional case still needs you.

## Reuse note

Built for Hermes Agent free-LLM rotation; stdlib-only, no deps. Drop the two infrastructure scripts on any VPS (e.g. a $2.50/mo tier) and the rotation runs zero-cost. The budget runtime (`budget/`) is a HermEs skill + config profile that slots into any Hermes install — load it with `hermes -s budget`.

## Roadmap

- [x] Supply-side: pacer + daily caps crawler + verified caps seed
- [x] Demand-side: config defaults (`max_tokens`, `max_turns`, compression tuning)
- [x] Demand-side: adaptive compression heuristic
- [x] Demand-side: circuit breaker (turn counter + stall detection)
- [x] Demand-side: rotation helper (task-type → model routing)
- [x] Demand-side: session launcher (wires it all together)
- [ ] Token spend tracker with per-session breakdown (monitor_tokens.py is a start)
- [ ] Rotation helper with live free-model list (pulls from `update_free_caps.py` output)
- [ ] One-shot budget session launcher (`hermes-budget` CLI shim)
- [ ] Session recovery guide — what to do when a budget session dies mid-task

## Credits

Built for Hermes Agent by Nous Research. Hermes is the agent framework; the pacer + caps crawler are the supply-side infrastructure; the budget runtime (`budget/`) is the demand-side layer on top of it.

Co-Authored-By: Hermes Agent (upstage/solar-pro4:free via Nous)
