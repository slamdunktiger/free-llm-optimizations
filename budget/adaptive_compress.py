#!/usr/bin/env python3
"""
Adaptive compression heuristic for Hermes budget sessions.

Classifies a task prompt as either:
- "long single-run build" → compression OFF (truncation is the enemy)
- "chatty multi-turn session" → compression ON (context pressure is the enemy)

Run at session start by the hermes-budget-llm skill. Outputs a single line:
  off   or   on

Errs toward "off" for generation-looking tasks, "on" for conversation-looking tasks.
Override manually with: hermes config set compression.enabled false
"""

import sys
import re


# ---------- classification cues ----------

GENERATION_CUE_WORDS = [
    "build", "implement", "write", "generate", "create", "produce", "compose",
    "author", "draft", "code", "module", "service", "api", "cli",
    "script", "function", "class", "library", "package", "deploy", "setup",
    "scaffold", "prototype", "mockup", "refactor", "migrate", "port", "rewrite",
    "generate a", "write a", "create a", "build a", "implement a",
    "full", "complete", "entire", "whole", "end-to-end", "from scratch",
    "theorem", "proof", "lean", "formal", "verify",
]

CONVERSATION_CUE_WORDS = [
    "explore", "discuss", "explain", "compare", "review", "analyze", "evaluate",
    "summarize", "summarise", "research", "look into", "investigate", "check",
    "what do you think", "thoughts on", "opinion", "pros and cons", "tradeoff",
    "trade-off", "should i", "would you", "how would", "why did", "help me understand",
    "brainstorm", "ideas for", "options for", "alternatives", "iterate",
    "refine", "improve", "edit", "revise", "tweak",
]

GENERATION_STRUCTURE_PATTERNS = [
    r"\bwrite\s+(the\s+)?(first|second|next|rest|remaining|whole|complete)\b",
    r"\bgenerate\s+(the\s+)?(full|complete|entire|whole)\b",
    r"\bimplement\s+(the\s+)?(full|complete|entire)\b",
    r"\bcode\s+(for|that|which|for\s+a)\b",
    r"\bapi\s+(endpoint|route|service|server|client)\b",
    r"\bfunction\s+(that|which|to|for)\b",
    r"\bclass\s+(that|which|to|for)\b",
    r"\bmodule\s+(that|which|to|for)\b",
    r"\btest\s+(for|that|which|the)\b",
    r"\bdoc(ument|s)\s+(for|that|which|the|string)\b",
]

CONVERSATION_STRUCTURE_PATTERNS = [
    r"\bwhat|how|why|should|could|would|do you|can you|is it|are there|where|when\b",
    r"\bcompare\s+", r"\bwant\s+(to\s+)?(understand|know|learn|get\s+a\s+)?",
    r"\bopinion\s+on|thoughts\s+on|view\s+on|take\s+on\b",
    r"\bpros\s+and\s+cons|tradeoff|trade-off|advantage\s+disadvantage\b",
    r"\balternativ|follow.?up|next\s+step|what\s+else|any\s+other\b",
]


def classify_prompt(prompt: str) -> str:
    """Return 'off' (long build) or 'on' (chatty session)."""
    p = prompt.strip()
    if not p:
        return "on"  # empty → default to chatty-safe

    p_lower = p.lower()

    # Length heuristic: very long single prompts often describe big builds
    if len(p) > 800:
        return "off"

    # Word counts
    gen_hits = sum(1 for w in GENERATION_CUE_WORDS if w in p_lower)
    conv_hits = sum(1 for w in CONVERSATION_CUE_WORDS if w in p_lower)

    # Structure patterns
    gen_struct = sum(1 for pat in GENERATION_STRUCTURE_PATTERNS if re.search(pat, p_lower))
    conv_struct = sum(1 for pat in CONVERSATION_STRUCTURE_PATTERNS if re.search(pat, p_lower))

    gen_score = gen_hits + gen_struct * 2
    conv_score = conv_hits + conv_struct * 2

    # Decision
    if gen_score > conv_score:
        return "off"
    elif conv_score > gen_score:
        return "on"
    else:
        # Tie → err toward off for tasks that look like they want output
        if len(p) > 200:
            return "off"
        return "on"


def main():
    # Priority: 1) stdin pipe, 2) argv, 3) default
    if not sys.stdin.isatty():
        prompt = sys.stdin.read()
    elif len(sys.argv) > 1:
        prompt = " ".join(sys.argv[1:])
    else:
        print("on", file=sys.stdout)
        return 0

    mode = classify_prompt(prompt)
    print(mode, file=sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
