#!/usr/bin/env python3
"""
Rotation helper for Hermes budget sessions.

Picks the right free LLM for the task type, with graceful fallbacks.
Reads the current free-model list (from free_llm_updater.py output or a static
cache) and routes queries by task shape.

Used by the hermes-budget-llm skill at session start to suggest a model.
Outputs: ROTATION_MODEL=<model_name>
"""

import sys
import json
from pathlib import Path

# ---------- task classification (mirrors adaptive_compress.py) ----------

TASK_TYPES = {
    "coding": ["build", "implement", "write code", "generate code", "create a service",
                "api", "cli", "script", "module", "class", "function", "refactor",
                "scaffold", "prototype", "deploy", "setup"],
    "writing": ["write", "author", "draft", "compose", "generate a", "create a",
                "produce", "full", "complete", "entire", "whole"],
    "analysis": ["analyze", "evaluate", "compare", "research", "investigate",
                 "look into", "check", "what do you think", "opinion", "pros and cons",
                 "tradeoff", "trade-off", "alternatives", "explore"],
    "math_proof": ["theorem", "proof", "lean", "formal", "verify", "math", "equation",
                   "derive", "solve"],
    "data": ["extract", "parse", "scrape", "crawl", "query", "dataset", "csv", "json",
             "transform", "aggregate", "summarize", "summarise"],
    "general": [],  # fallback
}


def classify_task(prompt: str) -> str:
    p = prompt.strip().lower()
    if not p:
        return "general"

    scores = {}
    for task_type, cues in TASK_TYPES.items():
        if task_type == "general":
            continue
        score = sum(1 for c in cues if c in p)
        # Bonus for structural cues
        if task_type == "coding":
            for pat in [r"\bdef\s+\w+", r"\bclass\s+\w+", r"\bimport\s+\w+",
                        r"```", r"\bapi\s+endpoint", r"\btest\s+"]:
                import re
                if re.search(pat, p):
                    score += 1
        if task_type == "math_proof":
            for pat in [r"\btheorem\b", r"\bproof\b", r"\b lemma\b", r"\bqed\b",
                        r"\b∀\b", r"\b∃\b", r"\b∈\b", r"\b⊆\b"]:
                import re
                if re.search(pat, p):
                    score += 2
        scores[task_type] = score

    best = max(scores, key=scores.get)
    if scores[best] == 0:
        return "general"
    return best


# ---------- model routing ----------

# Static fallback model list — updated by free_llm_updater.py or manual edit.
# Format: {task_type: [model_name, ...]}  (best → fallback)
FALLBACK_MODELS = {
    "coding": ["solar-pro4:free", "laguna-xs:latest", "hy3:free"],
    "writing": ["solar-pro4:free", "laguna-s:latest", "hy3:free"],
    "analysis": ["solar-pro4:free", "laguna-s:latest", "hy3:free"],
    "math_proof": ["hy3:free", "solar-pro4:free", "laguna-xs:latest"],
    "data": ["hy3:free", "laguna-xs:latest", "solar-pro4:free"],
    "general": ["solar-pro4:free", "laguna-s:latest", "hy3:free"],
}

# Track which models are known-down (manual or auto-populated)
KNOWN_DOWN = set()


def recommend_model(task_type: str) -> str:
    """Return the best available model for the task type."""
    candidates = FALLBACK_MODELS.get(task_type, FALLBACK_MODELS["general"])
    for model in candidates:
        if model not in KNOWN_DOWN:
            return model
    # All down — return first candidate anyway; operator decides
    return candidates[0]


def main():
    # Read prompt from stdin or argv
    if not sys.stdin.isatty():
        prompt = sys.stdin.read()
    elif len(sys.argv) > 1:
        prompt = " ".join(sys.argv[1:])
    else:
        print("ROTATION_MODEL=solar-pro4:free", file=sys.stdout)
        return 0

    task_type = classify_task(prompt)
    model = recommend_model(task_type)

    print(f"ROTATION_MODEL={model}", file=sys.stdout)
    print(f"TASK_TYPE={task_type}", file=sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
