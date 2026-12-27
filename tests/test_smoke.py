"""Runs scripts/smoke.py (the README quick start + a real MCP stdio session) against this source tree."""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_quick_start_and_mcp_stdio_session_work_for_a_new_user():
    env = dict(os.environ)
    extra = [os.path.abspath(x) for x in env.get("PYTHONPATH", "").split(os.pathsep) if x]  # ck runs in temp dirs
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT / "src"), *extra])
    p = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "smoke.py"), sys.executable, "-m", "compkeeper"],
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert p.returncode == 0, p.stdout + p.stderr
    assert "smoke test passed" in p.stdout
