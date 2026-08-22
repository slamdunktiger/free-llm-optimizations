#!/usr/bin/env python3
"""
Circuit breaker for Hermes budget sessions.

Watches a session for:
- Stale tasks: N turns without a real artifact (file, code change, substantive output)
- Stall patterns: consecutive turns producing similar-sized outputs (going in circles)
- Hard cap: stop at the turn ceiling (default 500) regardless of progress

When triggered, prints a FLAG block to stdout with a summary and hands control back.
Does NOT kill the session — it flags and lets the operator decide.

Designed to be called periodically from a cron job or wired into a session monitor.
Reads session state from a JSONL log that the launcher writes each turn.
"""

import json
import sys
import math
import re
from pathlib import Path
from datetime import datetime, timezone
from collections import deque

# ---------- config (read from budget.yaml if present, else defaults) ----------

DEFAULTS = {
    "turn_ceiling": 500,
    "stale_turns": 40,
    "stall_window": 5,
    "stall_similarity": 0.85,
}

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "budget.yaml"


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        try:
            import yaml
            with open(CONFIG_PATH) as f:
                data = yaml.safe_load(f)
            cb = data.get("circuit_breaker", {})
            for k in DEFAULTS:
                if k in cb:
                    cfg[k] = cb[k]
        except Exception:
            pass  # yaml not available or file malformed — use defaults
    return cfg


# ---------- artifact detection ----------

# Patterns that indicate a "real artifact" was produced this turn.
# A turn is "productive" if the model output or tool results contain one of these.
ARTIFACT_PATTERNS = [
    r"created\s+file", r"wrote\s+file", r"saved\s+file", r"wrote\s+to",
    r"patched\s+file", r"modified\s+file", r"updated\s+file",
    r"file\s+:\s*\S+", r"path\s+:\s*\S+", r"saved\s+to\s+:?",
    r"\bdef\s+\w+\s*\(", r"\bclass\s+\w+\s*\(", 
    r"\benum\s+\w+\s*:", r"\bimport\s+\w+",
    r"\bfrom\s+\w+\s+import",
    r"```\w*",  # code fence
    r"###\s+\w+",  # markdown heading (substantive structure)
    r"\bTODO\b", r"\bFIXME\b", r"\bHACK\b",
    r"output\s+:?", r"result\s+:?", r"summary\s+:?",
]


def _has_artifact(text: str) -> bool:
    if not text:
        return False
    t = text.lower()
    for pat in ARTIFACT_PATTERNS:
        if re.search(pat, t):
            return True
    return False


# ---------- stall detection ----------

def _output_size(text: str) -> int:
    return len(text.strip()) if text else 0


def _is_stall(sizes: list, threshold: float, window: int) -> bool:
    """True if consecutive output sizes are too similar (agent going in circles)."""
    if len(sizes) < 2:
        return False
    recent = list(sizes)[-window:]
    if len(recent) < 2:
        return False
    mean = sum(recent) / len(recent)
    if mean == 0:
        return False
    # coefficient of variation: low CV = similar sizes = stall
    variance = sum((s - mean) ** 2 for s in recent) / len(recent)
    cv = math.sqrt(variance) / mean
    return cv < (1.0 - threshold)


# ---------- main breaker ----------

def run(log_path: Path, config: dict) -> dict:
    """
    Read the session turn log, evaluate, return flag dict.
    log_path: JSONL file where each line is a turn record.
    Returns: {"flagged": bool, "reason": str, "turns": int, "detail": dict}
    """
    cfg = config
    turns = 0
    last_artifact_turn = -1
    output_sizes = deque()
    last_record = None
    stall_window = cfg["stall_window"]

    if log_path.exists():
        with open(log_path) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                turns += 1
                last_record = rec

                # Track output size for stall detection
                out_text = ""
                if isinstance(rec, dict):
                    out_text = rec.get("output", "")
                    # Also check tool results
                    tools = rec.get("tool_results", [])
                    if isinstance(tools, list):
                        for tr in tools:
                            if isinstance(tr, dict):
                                rt = tr.get("result", "")
                                if isinstance(rt, str) and len(rt) > len(out_text):
                                    out_text = rt
                size = _output_size(out_text)
                output_sizes.append(size)

                # Track last artifact
                if _has_artifact(out_text):
                    last_artifact_turn = turns

    # Edge case: no log yet
    if turns == 0:
        return {"flagged": False, "reason": "no_turns_yet", "turns": 0, "detail": {}}

    # Check hard ceiling
    if turns >= cfg["turn_ceiling"]:
        return {
            "flagged": True,
            "reason": "turn_ceiling",
            "turns": turns,
            "detail": {
                "ceiling": cfg["turn_ceiling"],
                "last_artifact_turn": last_artifact_turn + 1 if last_artifact_turn >= 0 else None,
            },
        }

    # Check stale (no artifact in a while)
    if last_artifact_turn < 0:
        # Never produced an artifact
        if turns >= cfg["stale_turns"]:
            return {
                "flagged": True,
                "reason": "never_artifact",
                "turns": turns,
                "detail": {"stale_turns": cfg["stale_turns"]},
            }
    else:
        turns_since_artifact = turns - last_artifact_turn - 1
        if turns_since_artifact >= cfg["stale_turns"]:
            return {
                "flagged": True,
                "reason": "stale",
                "turns": turns,
                "detail": {
                    "turns_since_artifact": turns_since_artifact,
                    "stale_turns": cfg["stale_turns"],
                    "last_artifact_turn": last_artifact_turn + 1,
                },
            }

    # Check stall
    if len(output_sizes) >= stall_window:
        sizes_list = list(output_sizes)
        if _is_stall(sizes_list, cfg["stall_similarity"], stall_window):
            return {
                "flagged": True,
                "reason": "stall",
                "turns": turns,
                "detail": {
                    "window_sizes": sizes_list[-stall_window:],
                    "similarity": cfg["stall_similarity"],
                },
            }

    return {"flagged": False, "reason": "ok", "turns": turns, "detail": {}}


def emit_flag(result: dict) -> str:
    """Format a flag block for stdout."""
    if not result["flagged"]:
        return ""
    turns = result["turns"]
    reason = result["reason"]
    detail = result["detail"]

    lines = [
        "",
        "⚠️  CIRCUIT BREAKER FLAG",
        f"   Turns burned: {turns}",
        f"   Reason: {reason}",
    ]
    if reason == "turn_ceiling":
        lines.append(f"   Hard ceiling reached: {detail.get('ceiling')} turns")
        if detail.get("last_artifact_turn"):
            lines.append(f"   Last artifact produced at turn: {detail['last_artifact_turn']}")
    elif reason == "never_artifact":
        lines.append(f"   No artifact produced in {detail.get('stale_turns')} turns")
    elif reason == "stale":
        lines.append(f"   {detail.get('turns_since_artifact')} turns since last artifact (threshold: {detail.get('stale_turns')})")
        lines.append(f"   Last artifact at turn: {detail.get('last_artifact_turn')}")
    elif reason == "stall":
        sizes = detail.get("window_sizes", [])
        lines.append(f"   Output sizes (last {len(sizes)} turns): {sizes}")
        lines.append(f"   Similarity threshold: {detail.get('similarity')}")

    lines.append("")
    lines.append("   → Session is not dead. Review the last few turns and decide:")
    lines.append("     - Continue if the task is making slow but real progress")
    lines.append("     - Pivot if you're going in circles")
    lines.append("     - Kill and restart if the approach is wrong")
    lines.append("")
    return "\n".join(lines)


def main():
    cfg = load_config()

    # Log path: default to a per-session file in the repo root
    # Override with env var BUDGET_LOG_PATH
    log_path = Path(__file__).resolve().parent.parent / "session_turn_log.json"
    if "BUDGET_LOG_PATH" in __import__("os").environ:
        log_path = Path(__import__("os").environ["BUDGET_LOG_PATH"])

    log_path = Path(log_path)
    result = run(log_path, cfg)

    if result["flagged"]:
        flag_text = emit_flag(result)
        print(flag_text, file=sys.stdout)
        # Also write a flag file for the session monitor to pick up
        flag_file = log_path.parent / "circuit_breaker_flag.txt"
        flag_file.write_text(flag_text)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
