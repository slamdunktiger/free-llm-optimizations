#!/usr/bin/env python3
"""
Token spend tracker for Hermes budget sessions.

Logs per-session token usage from Hermes gateway logs or session dumps.
Run periodically (cron) or at session end to see where the sandwich goes.

Outputs a one-line summary + optional detailed CSV.
"""

import sys
import json
import re
from pathlib import Path
from datetime import datetime, timezone
from collections import defaultdict

# ---------- log parsing ----------

# Hermes gateway logs contain lines like:
#   INFO ... token_count=... input_tokens=... output_tokens=...
# Session dumps (JSONL) contain per-turn token counts.

TOKEN_RE = re.compile(r"(?:token_count|input_tokens|output_tokens)\s*[:=]\s*(\d+)", re.IGNORECASE)


def parse_gateway_log(path: Path) -> dict:
    """Parse gateway.log for token counts per session."""
    sessions = defaultdict(lambda: {"input": 0, "output": 0, "turns": 0})
    if not path.exists():
        return dict(sessions)

    with open(path, errors="replace") as f:
        current_session = None
        for line in f:
            # Try to identify session boundaries
            m = TOKEN_RE.findall(line)
            if len(m) >= 2:
                # Assume first is input, second is output (heuristic)
                inp = int(m[0])
                out = int(m[1]) if len(m) > 1 else 0
                if current_session:
                    sessions[current_session]["input"] += inp
                    sessions[current_session]["output"] += out
                    sessions[current_session]["turns"] += 1
            # Session ID markers (heuristic)
            if "session_id" in line.lower():
                sid_match = re.search(r"[\w]{20,}", line)
                if sid_match:
                    current_session = sid_match.group(0)[:20]

    return dict(sessions)


def parse_session_jsonl(path: Path) -> dict:
    """Parse a session JSONL dump for per-turn token counts."""
    totals = {"input": 0, "output": 0, "turns": 0}
    if not path.exists():
        return totals

    with open(path, errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            # Try common token fields
            for key in ["input_tokens", "output_tokens", "prompt_tokens", "completion_tokens",
                        "total_tokens", "token_count"]:
                val = rec.get(key)
                if isinstance(val, (int, float)):
                    if "input" in key or "prompt" in key:
                        totals["input"] += int(val)
                    elif "output" in key or "completion" in key:
                        totals["output"] += int(val)
                    elif "total" in key:
                        totals["output"] += int(val)  # rough
                    elif "token_count" in key:
                        totals["output"] += int(val)
            totals["turns"] += 1

    return totals


def summarize(totals: dict, label: str = "session") -> str:
    """One-line human summary."""
    inp = totals.get("input", 0)
    out = totals.get("output", 0)
    turns = totals.get("turns", 0)
    total = inp + out
    return f"[{label}] turns={turns} input_tokens={inp} output_tokens={out} total_tokens={total}"


def main():
    # Look for session dumps in ~/.hermes/sessions/
    sessions_dir = Path.home() / ".hermes" / "sessions"
    if not sessions_dir.exists():
        print("No sessions dir found", file=sys.stderr)
        return 1

    # Find the most recent JSONL dump
    jsonl_files = sorted(sessions_dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    if jsonl_files:
        latest = jsonl_files[0]
        totals = parse_session_jsonl(latest)
        print(summarize(totals, label=latest.name))
        # Also write a CSV row for aggregation
        csv_path = sessions_dir / "token_spend.csv"
        import csv
        file_exists = csv_path.exists()
        with open(csv_path, "a", newline="") as f:
            writer = csv.writer(f)
            if not file_exists:
                writer.writerow(["timestamp", "session", "turns", "input_tokens", "output_tokens", "total_tokens"])
            writer.writerow([
                datetime.now(timezone.utc).isoformat(),
                latest.name,
                totals["turns"],
                totals["input"],
                totals["output"],
                totals["input"] + totals["output"],
            ])
    else:
        # Fall back to gateway log
        gateway_log = Path.home() / ".hermes" / "logs" / "gateway.log"
        sessions = parse_gateway_log(gateway_log)
        if sessions:
            for sid, totals in list(sessions.items())[:5]:
                print(summarize(totals, label=sid))
        else:
            print("No token data found", file=sys.stderr)
            return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
