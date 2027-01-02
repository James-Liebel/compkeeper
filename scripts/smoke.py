"""First-run smoke test: walks the README quick start and talks to `ck mcp` over stdio.

    python scripts/smoke.py                       # uses the `ck` on your PATH (an installed wheel)
    python scripts/smoke.py python -m compkeeper  # or any command that runs ck

It uses empty temporary folders and an empty home folder, so no Kaggle login is found and nothing is sent.
Exits 0 when every step behaves like a new user would expect. Standard library only.
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

TOOLS = {
    "get_submission_budget",
    "get_competition_profile",
    "list_submissions",
    "save_leaderboard_snapshot",
    "get_leaderboard_history",
    "check_submission_file",
    "preview_fill_queue",
    "submit_predictions",
    "list_submit_attempts",
    "fetch_submission_results",
    "get_daily_recap",
    "suggest_final_picks",
    "get_monitor_state",
    "get_accelerator_quota",
    "list_notebook_runs",
    "list_push_queue",
    "add_to_push_queue",
    "check_setup",
}


def fail(step: str, detail: str) -> None:
    print(f"FAIL {step}: {detail}")
    raise SystemExit(1)


def clean_env(home: Path) -> dict:
    """An environment with no Kaggle login anywhere."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("KAGGLE_")}
    env.update(HOME=str(home), USERPROFILE=str(home), KAGGLE_CONFIG_DIR=str(home / ".kaggle"))
    env["PYTHONIOENCODING"] = "cp1252" if sys.platform == "win32" else "ascii"  # a strict, old-style console
    return env


def run(ck: list[str], args: list[str], cwd: Path, env: dict, code: int, step: str) -> subprocess.CompletedProcess:
    p = subprocess.run([*ck, *args], cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", timeout=180)
    if p.returncode != code:
        fail(step, f"exit {p.returncode}, wanted {code}\nstdout: {p.stdout[-800:]}\nstderr: {p.stderr[-800:]}")
    if "Traceback" in p.stdout + p.stderr:
        fail(step, "printed a traceback:\n" + p.stderr[-1500:])
    print(f"ok   {step}")
    return p


class Mcp:
    """A tiny MCP client: one JSON-RPC message per line over the server's stdin/stdout."""

    def __init__(self, ck: list[str], args: list[str], cwd: Path, env: dict):
        self.err = tempfile.TemporaryFile(mode="w+", encoding="utf-8")
        self.p = subprocess.Popen(
            [*ck, "mcp", *args],
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.err,
            text=True,
            encoding="utf-8",
        )
        self.lines: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        self.next_id = 0

    def _read(self) -> None:
        for line in self.p.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def send(self, method: str, params: dict | None = None, notify: bool = False):
        msg = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notify:
            self.next_id += 1
            msg["id"] = self.next_id
        self.p.stdin.write(json.dumps(msg) + "\n")
        self.p.stdin.flush()
        while not notify:
            try:
                line = self.lines.get(timeout=120)
            except queue.Empty:
                line = None
            if line is None:
                self.p.kill()
                fail(f"mcp {method}", "no answer from the server. Its stderr:\n" + self.stderr())
            try:
                reply = json.loads(line)
            except ValueError:
                fail(f"mcp {method}", f"non-protocol text on stdout: {line[:200]!r}")
            if reply.get("id") == msg["id"]:
                if "error" in reply:
                    fail(f"mcp {method}", str(reply["error"]))
                return reply["result"]

    def call(self, tool: str) -> dict:
        result = self.send("tools/call", {"name": tool, "arguments": {}})
        texts = [c["text"] for c in result["content"] if c.get("type") == "text"]
        try:
            body = json.loads(texts[0])
        except (IndexError, ValueError):
            fail(f"mcp tool {tool}", f"answer is not ck JSON: {result}")
        if bool(result.get("isError")) != (body.get("ok") is False):
            fail(f"mcp tool {tool}", f"isError is {result.get('isError')} but ok is {body.get('ok')}")
        return body

    def stderr(self) -> str:
        self.err.seek(0)
        return self.err.read()[-1500:]

    def close(self) -> int:
        self.p.stdin.close()
        try:
            code = self.p.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.p.kill()
            fail("mcp exit", "server did not exit within 30 s after stdin closed")
        rest = [x for x in iter(self.lines.get, None) if x.strip()]
        if rest:
            fail("mcp exit", f"text on stdout after the last reply: {rest[:2]}")
        return code


def mcp_session(ck: list[str], args: list[str], cwd: Path, env: dict) -> dict:
    s = Mcp(ck, args, cwd, env)
    init = s.send(
        "initialize",
        {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "smoke", "version": "0"}},
    )
    if init.get("serverInfo", {}).get("name") != "compkeeper":
        fail("mcp initialize", str(init))
    if "confirm=true" not in (init.get("instructions") or ""):
        fail("mcp initialize", "no server instructions for the agent")
    s.send("notifications/initialized", notify=True)
    listed = s.send("tools/list")["tools"]
    names = {t["name"] for t in listed}
    if names != TOOLS:
        fail("mcp tools/list", f"got {sorted(names)}")
    for t in listed:
        props = t.get("inputSchema", {}).get("properties", {})
        if not t.get("description") or any(not p.get("description") for p in props.values()):
            fail("mcp tools/list", f"tool {t['name']} or one of its parameters has no description")
    status = s.call("get_submission_budget")
    code = s.close()
    if code != 0:
        fail("mcp exit", f"exit code {code}. stderr:\n{s.stderr()}")
    return status


def main(ck: list[str]) -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        base = Path(tmp)
        home, empty, proj = base / "home", base / "empty", base / "proj"
        for d in (home, empty, proj):
            d.mkdir()
        env = clean_env(home)

        out = run(ck, ["--version"], empty, env, 0, "ck --version").stdout
        if not out.startswith("compkeeper "):
            fail("ck --version", out)
        if "Safe by default" not in run(ck, ["--help"], empty, env, 0, "ck --help").stdout:
            fail("ck --help", "help text is missing")
        if "DEMO" not in run(ck, ["demo"], empty, env, 0, "ck demo").stdout:
            fail("ck demo", "no demo output")
        demo = json.loads(run(ck, ["demo", "--json"], empty, env, 0, "ck demo --json").stdout)
        if demo["schema"] != "ck/1" or not demo["ok"]:
            fail("ck demo --json", str(demo)[:300])

        err = run(ck, ["status"], empty, env, 2, "ck status without ck.toml").stderr
        if "Fix: Run: ck init" not in err:
            fail("ck status without ck.toml", err)
        p = run(ck, ["init", "titanic"], proj, env, 3, "ck init without a Kaggle login")
        if p.stdout.strip() or "kaggle auth login" not in p.stderr or (proj / "ck.toml").exists():
            fail("ck init without a Kaggle login", f"stdout={p.stdout!r} stderr={p.stderr!r}")
        data = json.loads(run(ck, ["init", "titanic", "--json"], proj, env, 3, "ck init --json").stdout)
        if data["ok"] or data["error"]["code"] != "auth":
            fail("ck init --json", str(data))

        status = mcp_session(ck, [], empty, env)  # launched from a folder with no ck.toml, no --dir
        if status["ok"] or "--dir" not in status["error"]["fix"]:
            fail("mcp status without ck.toml", str(status))
        print("ok   ck mcp from a folder without ck.toml (tells the agent to use --dir)")

        (proj / "ck.toml").write_text('competition = "titanic"\n', encoding="utf-8")
        status = mcp_session(ck, ["--dir", str(proj)], empty, env)
        if status["ok"] or status["error"]["code"] != "auth":
            fail("mcp status without a Kaggle login", str(status))
        print("ok   ck mcp --dir <folder> without a Kaggle login (auth error with a fix, clean stdout, clean exit)")
    print("smoke test passed")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        command = sys.argv[1:]
    else:
        found = shutil.which("ck")
        if not found:
            fail("setup", "no `ck` on PATH. Install compkeeper first, or pass a command: python -m compkeeper")
        command = [found]
    main(command)
