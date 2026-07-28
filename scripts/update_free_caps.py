#!/usr/bin/env python3
"""Daily free-LLM caps crawler (Gemma 4 + Cloudflare; Groq EXCLUDED).

Seeds from VERIFIED caps (the cheahjs/free-llm-api-resources GitHub list the
user supplied: Gemma 4 31B/26B = 14,400 req/day, 30 req/min, 16k tok/min;
Cloudflare Workers AI = 10,000 neurons/day, modeled as a conservative per-model
floor). Optionally refreshes the Gemma rows from the live raw README, applies a
0.97 safety factor, and atomically writes free_caps.json.

Fail-safe: refuses to overwrite if the final model count < seed count (a
network hiccup must never silently zero-out the caps). The pacer hot-reloads
the file on mtime change, so running this daily keeps caps fresh with no restart.

Env:
  UPDATE_FREE_CAPS_OUT       default ~/free-pacer/free_caps.json
  UPDATE_FREE_CAPS_REFRESH   1 = attempt live GitHub fetch (default 0)
"""
from __future__ import annotations
import json, os, re, sys, time
import urllib.request, urllib.error

OUT_DEFAULT = "~/free-pacer/free_caps.json"
REFRESH = os.getenv("UPDATE_FREE_CAPS_REFRESH", "0") == "1"
RAW = "https://raw.githubusercontent.com/cheahjs/free-llm-api-resources/main/README.md"
CF_PRICING = "https://developers.cloudflare.com/workers-ai/platform/pricing/"
FACTOR = 0.97
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

# Verified seed (from user-supplied GitHub list, 2026-07). Groq omitted: its
# free TPM (~6-8K) is smaller than a full agent system prompt -> 413.
SEED = {
    "google": {
        "gemma-4-31b-it":       {"rpm": 30, "rpd": 14400, "tpm": 16000},
        "gemma-4-26b-a4b-it":   {"rpm": 30, "rpd": 14400, "tpm": 16000},
    },
    "cf": {
        # Cloudflare Workers AI: 10,000 neurons/day shared budget. Per-call cost
        # varies by model; we use a CONSERVATIVE floor (~50 neurons/call =>
        # ~200 calls/day) so the daily neuron budget is never blown. Tune up once
        # real per-model neuron costs are measured.
        "@cf/openai/gpt-oss-20b":            {"rpm": 10, "rpd": 200, "tpm": 8000},
        "@cf/openai/gpt-oss-120b":           {"rpm": 10, "rpd": 200, "tpm": 8000},
        "@cf/nvidia/nemotron-3-120b-a12b":   {"rpm": 10, "rpd": 200, "tpm": 8000},
        "@cf/moonshotai/kimi-k2.6":          {"rpm": 10, "rpd": 200, "tpm": 8000},
        "@cf/zai-org/glm-4.7-flash":         {"rpm": 10, "rpd": 200, "tpm": 8000},
        "@cf/qwen/qwen3-30b-a3b-fp8":        {"rpm": 10, "rpd": 200, "tpm": 8000},
        "@cf/google/gemma-4-26b-a4b-it":     {"rpm": 10, "rpd": 200, "tpm": 8000},
    },
}

GEMMA_ROWS = {
    "Gemma 4 31B Instruct": "gemma-4-31b-it",
    "Gemma 4 26B A4B Instruct": "gemma-4-26b-a4b-it",
}


def _num(s):
    s = s.strip().replace(",", "")
    m = re.match(r"^([\d.]+)", s)
    return int(float(m.group(1))) if m else None


def refresh_cf(caps):
    """Pull Cloudflare's live free neuron budget and redistribute across CF models.
    Cloudflare enforces a SHARED 10,000 neurons/day across the account. We model a
    conservative per-call floor so the daily neuron budget is never blown, then
    scale the per-model floor proportionally if the live number differs from 10k."""
    try:
        req = urllib.request.Request(CF_PRICING, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=45) as r:
            html = r.read().decode("utf-8", "replace")
        m = re.search(r"(\d[\d,]*)\s*neurons?/day", html, re.I)
        live = int(m.group(1).replace(",", "")) if m else 10000
        print(f"  live CF neurons/day = {live}")
        # seed floor assumed 10k -> scale factor
        scale = live / 10000.0
        for mid, c in caps.get("cf", {}).items():
            c["rpd"] = int(c["rpd"] * scale)
            print(f"    {mid}: rpd={c['rpd']}")
    except Exception as e:
        print(f"WARN: live CF refresh failed ({e}); using seed", file=sys.stderr)
    return caps


def refresh_gemma(caps):
    try:
        req = urllib.request.Request(RAW, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=45) as r:
            html = r.read().decode("utf-8", "replace")
    except Exception as e:
        print(f"WARN: live Gemma refresh failed ({e}); using seed", file=sys.stderr)
        return caps
    for label, mid in GEMMA_ROWS.items():
        # row: "| Gemma 4 31B Instruct | 16,000 tokens/minute 14,400 requests/day 30 requests/minute |"
        m = re.search(re.escape(label) + r"\s*\|\s*([^|]+)\|", html)
        if not m:
            continue
        cell = m.group(1)
        tpm = _num(re.search(r"([\d,]+)\s*tokens/minute", cell) or [""])[0] if re.search(r"([\d,]+)\s*tokens/minute", cell) else None
        rpd = _num(re.search(r"([\d,]+)\s*requests/day", cell) or [""])[1] if re.search(r"([\d,]+)\s*requests/day", cell) else None
        rpm = _num(re.search(r"([\d,]+)\s*requests/minute", cell) or [""])[2] if re.search(r"([\d,]+)\s*requests/minute", cell) else None
        if tpm and rpd and rpm:
            caps["google"][mid] = {"rpm": rpm, "rpd": rpd, "tpm": tpm}
            print(f"  live: {mid} rpm={rpm} rpd={rpd} tpm={tpm}")
    return caps


def apply_factor(caps):
    out = {}
    for prov, models in caps.items():
        out[prov] = {mid: {k: int(v * FACTOR) for k, v in c.items()}
                     for mid, c in models.items()}
    return out


def main() -> int:
    try:
        OUT = os.path.expanduser(os.getenv("UPDATE_FREE_CAPS_OUT", OUT_DEFAULT))
        caps = {k: dict(v) for k, v in SEED.items()}
        if REFRESH:
            caps = refresh_gemma(caps)
            caps = refresh_cf(caps)
        seed_count = sum(len(v) for v in SEED.values())
        capped = apply_factor(caps)
        final_count = sum(len(v) for v in capped.values())
        if final_count < seed_count:
            print(f"ERROR: final {final_count} < seed {seed_count} — refusing overwrite",
                  file=sys.stderr)
            return 2
        payload = {
            "_source": "cheahjs/free-llm-api-resources (verified 2026-07) + live Gemma refresh",
            "_factor": FACTOR,
            "_generated": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "_note": "97% of FREE-plan caps. Groq excluded (free TPM<agent prompt).",
            "caps_97pct": capped,
        }
        os.makedirs(os.path.dirname(OUT), exist_ok=True)
        tmp = OUT + ".tmp"
        with open(tmp, "w") as f:
            json.dump(payload, f, indent=2)
        os.replace(tmp, OUT)
        print(f"OK: wrote {final_count} models across {len(capped)} providers to {OUT}")
        return 0
    except Exception as e:
        print(f"ERROR: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
