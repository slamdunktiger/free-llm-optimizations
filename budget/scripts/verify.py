#!/usr/bin/env python3
"""
Ad-hoc verification for hermes-budget-llm — run after any change.
Not a suite. Smoke-tests the 4 scripts against canned inputs and checks
the circuit breaker's stale / stall / turn_ceiling / clean paths.

Usage:
    python3 verify.py
"""

import json, os, subprocess, sys, shutil, tempfile
from pathlib import Path

# This script lives at budget/scripts/verify.py.
# The budget scripts it tests live in the same directory.
REPO = Path(__file__).resolve().parent.parent  # budget/
SCRIPTS = Path(__file__).resolve().parent      # budget/scripts/

PASSED = []
FAILED = []

def run(script, stdin=None):
    p = subprocess.run(
        [sys.executable, str(SCRIPTS / script)],
        input=stdin, capture_output=True, text=True, timeout=30,
    )
    return p.returncode, p.stdout.strip(), p.stderr.strip()

def cb_run(log_path):
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "circuit_breaker.py")],
        env={**os.environ, "BUDGET_LOG_PATH": str(log_path)},
        capture_output=True, text=True, timeout=30,
    )

def write_turns(log_path, n, artifact_every=None, base_size=100, jitter=True):
    data = {"output": "", "tool_results": []}
    with open(log_path, "w") as f:
        for i in range(n):
            data["turns"] = i + 1
            size = base_size + (i % 7) * 15 + (30 if (i % 3 == 0) else 0)
            if artifact_every and (i + 1) % artifact_every == 0:
                data["output"] = "def new_function():\n    pass\n" + "x" * max(0, size - 40)
            else:
                data["output"] = "x" * size
            data["tool_results"] = []
            f.write(json.dumps(data) + "\n")

# ── adaptive_compress ──
for prompt, expected in [
    ("build a FastAPI service with auth and PostgreSQL", "off"),
    ("what do you think about tradeoffs between REST and GraphQL", "on"),
    ("explore different approaches to structuring a monorepo", "on"),
    ("hello", "on"),
    ("x" * 900, "off"),
    ("write a", "off"),
    ("explore", "on"),
]:
    rc, out, err = run("adaptive_compress.py", prompt)
    if rc != 0 or out != expected:
        FAILED.append(f"adaptive_compress: {prompt[:40]!r} → {out!r} (expected {expected!r}) rc={rc}")
    else:
        PASSED.append(f"adaptive_compress ✅ {prompt[:50]!r} → {out}")

# ── rotation_helper ──
for prompt, expected_task in [
    ("write a Python module that parses CSV and aggregates by date", "data"),
    ("theorem: for any regular polygon the chord eq holds", "math_proof"),
    ("build a FastAPI service with auth and postgres", "coding"),
    ("help me understand quantum computing basics", "general"),
]:
    rc, out, err = run("rotation_helper.py", prompt)
    task_type = next((l.split("=", 1)[1] for l in out.splitlines() if l.startswith("TASK_TYPE=")), None)
    if rc != 0 or task_type != expected_task:
        FAILED.append(f"rotation_helper: {prompt[:40]!r} → {task_type!r} (expected {expected_task!r}) rc={rc}")
    else:
        PASSED.append(f"rotation_helper ✅ {prompt[:50]!r} → {task_type}")

# ── circuit_breaker ──
tmpdir = Path(tempfile.mkdtemp(prefix="hermes-verify-"))
log_path = tmpdir / "turn_log.jsonl"

write_turns(log_path, 45, artifact_every=10)
rc, out, err = cb_run(log_path).returncode, cb_run(log_path).stdout.strip(), ""
if rc != 0 or "FLAG" in out:
    FAILED.append(f"cb: expected clean with artifact every 10, got rc={rc} FLAG={'FLAG' in out}")
else:
    PASSED.append("cb ✅ clean with artifact every 10 turns")

write_turns(log_path, 45, artifact_every=None)
rc, out, err = cb_run(log_path).returncode, cb_run(log_path).stdout.strip(), ""
if rc != 1 or "never_artifact" not in out:
    FAILED.append(f"cb: expected never_artifact at 45 turns, got rc={rc} out={out[:100]!r}")
else:
    PASSED.append("cb ✅ stale (never_artifact) at 45 turns")

write_turns(log_path, 20, artifact_every=None, base_size=200, jitter=False)
rc, out, err = cb_run(log_path).returncode, cb_run(log_path).stdout.strip(), ""
if rc != 1 or "stall" not in out:
    FAILED.append(f"cb: expected stall, got rc={rc} out={out[:100]!r}")
else:
    PASSED.append("cb ✅ stall with constant output sizes")

write_turns(log_path, 500, artifact_every=10)
rc, out, err = cb_run(log_path).returncode, cb_run(log_path).stdout.strip(), ""
if rc != 1 or "turn_ceiling" not in out:
    FAILED.append(f"cb: expected turn_ceiling at 500 turns, got rc={rc}")
else:
    PASSED.append("cb ✅ turn_ceiling at 500 turns")

shutil.rmtree(tmpdir, ignore_errors=True)

# ── session_launcher ──
log_path = REPO / "session_turn_log.json"
log_path.unlink(missing_ok=True)
rc, out, err = subprocess.run(
    [sys.executable, str(SCRIPTS / "session_launcher.py")],
    input="implement a full CLI tool for managing a todo list with SQLite backend\n",
    capture_output=True, text=True, timeout=30,
).returncode, subprocess.run(
    [sys.executable, str(SCRIPTS / "session_launcher.py")],
    input="implement a full CLI tool for managing a todo list with SQLite backend\n",
    capture_output=True, text=True, timeout=30,
).stdout.strip(), subprocess.run(
    [sys.executable, str(SCRIPTS / "session_launcher.py")],
    input="implement a full CLI tool for managing a todo list with SQLite backend\n",
    capture_output=True, text=True, timeout=30,
).stderr.strip()

ok = rc == 0 and "HERMES BUDGET SESSION STARTING" in out and "Compression mode: off" in out
if ok and log_path.exists():
    lines = [l for l in log_path.read_text().splitlines() if l.strip()]
    data = json.loads(lines[0])
    ok = ok and data.get("compression_mode") == "off" and data.get("turns") == 0 and data.get("rotation_model")
    log_path.unlink(missing_ok=True)
if not ok:
    FAILED.append(f"session_launcher: rc={rc} err={err} out={out[:200]!r}")
else:
    PASSED.append("session_launcher ✅ end-to-end log + summary verified")

# ── required files ──
required = [
    "SKILL.md",
    "config/budget.yaml",
    "scripts/adaptive_compress.py",
    "scripts/circuit_breaker.py",
    "scripts/rotation_helper.py",
    "scripts/monitor_tokens.py",
    "scripts/session_launcher.py",
    "scripts/verify.py",
]
missing = [f for f in required if not (REPO / f).exists()]
if missing:
    FAILED.append(f"Missing files: {missing}")
else:
    PASSED.append(f"All {len(required)} required files present under budget/")

# ── summary ──
print(f"\n{'=' * 60}")
if FAILED:
    print(f"❌ VERIFICATION FAILED — {len(FAILED)} failure(s)")
    for f in FAILED:
        print(f"   {f}")
    sys.exit(1)
else:
    print(f"✅ VERIFICATION PASSED — ad-hoc smoke test (not a suite)")
    print(f"   {len(PASSED)} checks across 4 scripts + file inventory")
    for p in PASSED:
        print(f"     {p}")
