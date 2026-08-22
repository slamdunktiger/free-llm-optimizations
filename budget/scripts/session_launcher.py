#!/usr/bin/env python3
"""
Session launcher for Hermes budget sessions.

Wires together: adaptive compression classification + circuit breaker log init
+ optional rotation model recommendation. Called by the skill at session start.

Usage (stdin):
    echo "Build a FastAPI service that..." | python session_launcher.py

Usage (heredoc):
    python session_launcher.py << 'EOF'
    Build a FastAPI service that...
    EOF
"""

import sys
import json
from pathlib import Path


def main():
    # Read prompt from stdin only (avoids argv escaping issues with spaces in paths)
    if sys.stdin.isatty():
        print("Usage: echo '<prompt>' | python session_launcher.py", file=sys.stderr)
        print("   or: python session_launcher.py << 'EOF'", file=sys.stderr)
        print("               <prompt>", file=sys.stderr)
        print("               EOF", file=sys.stderr)
        return 1

    prompt = sys.stdin.read().strip()
    if not prompt:
        print("Error: empty prompt", file=sys.stderr)
        return 1

    base = Path(__file__).resolve().parent.parent
    scripts = base / "scripts"

    # 1. Classify task for adaptive compression
    compress_script = scripts / "adaptive_compress.py"
    compress_result = "on"  # default
    if compress_script.exists():
        import subprocess
        cp = subprocess.run(
            [sys.executable, str(compress_script)],
            input=prompt,
            capture_output=True,
            text=True,
        )
        if cp.returncode == 0:
            compress_result = cp.stdout.strip() or "on"

    # 2. Rotation model recommendation
    rotation_script = scripts / "rotation_helper.py"
    rotation_model = ""
    if rotation_script.exists():
        import subprocess
        rp = subprocess.run(
            [sys.executable, str(rotation_script)],
            input=prompt,
            capture_output=True,
            text=True,
        )
        if rp.returncode == 0:
            for line in rp.stdout.splitlines():
                if line.startswith("ROTATION_MODEL="):
                    rotation_model = line.split("=", 1)[1]

    # 3. Init circuit breaker log
    log_path = base / "session_turn_log.json"
    log_entry = {
        "started_at": __import__("datetime").datetime.now().isoformat(),
        "prompt": prompt,
        "compression_mode": compress_result,
        "rotation_model": rotation_model,
        "turns": 0,
    }
    log_path.write_text(json.dumps(log_entry) + "\n")

    # 4. Print summary
    print("=" * 60)
    print("HERMES BUDGET SESSION STARTING")
    print("=" * 60)
    print(f"Prompt: {prompt[:200]}{'...' if len(prompt) > 200 else ''}")
    print(f"Compression mode: {compress_result}")
    print(f"Rotation model: {rotation_model or 'not set'}")
    print(f"Turn log: {log_path}")
    print("=" * 60)
    print()
    print("Load the hermes-budget-llm skill with: hermes -s hermes-budget-llm")
    print("Or apply config manually and /reset")
    print()

    return 0


if __name__ == "__main__":
    sys.exit(main())
