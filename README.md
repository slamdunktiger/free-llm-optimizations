# free-llm-optimizations

A *working* companion to the static free-LLM catalogs (e.g.
[cheahjs/free-llm-api-resources](https://github.com/cheahjs/free-llm-api-resources)).
That repo tells you *where* the free endpoints are. This repo makes them
*usable for an agentic workload* — by enforcing each provider's free-tier
limits client-side so you never trip a 429, and by curating the subset that
actually survives an agent's request volume.

## What this adds that the catalog doesn't

1. **Client-side rate limiting** — `scripts/free_pacer.py` is a localhost
   token-bucket proxy. Point your OpenAI-compatible client at
   `http://127.0.0.1:8812/v1/<provider>/...`; the pacer meters per-model and
   returns `429 + x-ratelimit-*` so the client backs off cleanly. Auth-agnostic
   (forwards your bearer). Hot-reloads caps from `free_caps.json` on change.
2. **Daily caps crawler** — `scripts/update_free_caps.py` seeds from *verified*
   caps and optionally refreshes from upstream (Cloudflare pulls + Gemma rows
   from the cheahjs raw README). Applies a 0.97 safety factor, atomic-write,
   fails safe (never silently zeroes caps).
3. **Agent-grade curation** — we filter the catalog by **daily request quota**,
   because an agent fires many tool-call turns. Only providers with usable daily
   volume survive.

## Scope & portability

The scripts here are stdlib-only and provider-agnostic — they run anywhere
Python 3.9+ exists, with or without Hermes. The *only* Hermes-specific bits are
the default log path (`~/.hermes/logs/`) and the README framing; both are
trivial to repoint. The principles carry over: clean export (no PII / secrets in
public forks), reproducible cron wiring, and a fail-safe caps refresh that never
silently zeroes your limits. If you run a different agent (Claude Code, Codex,
raw scripts), keep the pipeline logic, swap the orchestration layer, and
calibrate every step to your own setup and risk tolerance. Don't cargo-cult the
wiring.

## Groq is DISQUALIFIED (documented, don't re-litigate)

Groq's free tier caps TPM at ~6–8K. That is *smaller than a full agent system
prompt*, so requests hit `413 Request payload too large` before the pacer even
matters. Groq is fine for occasional calls, not a primary agent driver. This
repo excludes it by design.

## The free rotation (what actually works for agents)

| Provider | Models | Free cap (verified 2026-07) | Path status |
|---|---|---|---|
| Google AI Studio (Gemma 4) | `gemma-4-31b-it`, `gemma-4-26b-a4b-it` | 14,400 req/day, 30 req/min, 16k tok/min | ✅ forward-tested |
| Cloudflare Workers AI | `gpt-oss-20b/120b`, `nemotron-3-120b`, `kimi-k2.6`, `glm-4.7-flash`, `qwen3-30b`, `gemma-4-26b` | 10,000 neurons/day (shared) — modeled as conservative per-model floor | ⚠ needs CF_ACCOUNT_ID |

⚠️ Cloudflare's per-model neuron cost varies; the seeded floor (~200 calls/day)
is conservative. Measure real cost and tune up.

## Quick start

```bash
# 1. generate caps (seed + optional live refresh)
UPDATE_FREE_CAPS_REFRESH=1 python3 scripts/update_free_caps.py

# 2. launch pacer
FREE_PACER_CAPS=scripts/caps_seed.json python3 scripts/free_pacer.py

# 3. point client at the pacer (Google example, no key needed for path test)
curl -X POST http://127.0.0.1:8812/v1/google/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"gemma-4-31b-it","messages":[{"role":"user","content":"hi"}]}'
```

## Automation

- Cron `update_free_caps.py` daily → keeps `free_caps.json` fresh, pacer hot-reloads.
- Persist the pacer as a launchd/systemd service (KeepAlive) so it's always up.

## Reuse note

Built for Hermes Agent free-LLM rotation; stdlib-only, no deps. Drop the two
scripts on any VPS (e.g. a $2.50/mo tier) and the rotation runs zero-cost.
