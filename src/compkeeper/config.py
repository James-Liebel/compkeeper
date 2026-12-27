# Copyright 2026 James Liebel
# Licensed under the Apache License, Version 2.0. See LICENSE.
"""ck.toml: the project settings. Found by walking up from the current folder."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from .errors import UsageError

CONFIG_NAME = "ck.toml"
STATE_DIR = ".ck"


@dataclass
class Config:
    competition: str
    root: Path
    reserve: int = 0
    allow_submit: bool = True
    fill_queue: str = "fill_queue.txt"
    display_tz: str = "UTC"
    output_file: str = "submission.csv"  # code competitions: the file your notebook writes
    team: str = ""  # optional: your team name on the leaderboard (auto-detected if empty)

    @property
    def state_dir(self) -> Path:
        return self.root / STATE_DIR

    @property
    def db_path(self) -> Path:
        return self.state_dir / "state.db"

    @property
    def queue_path(self) -> Path:
        return self.root / self.fill_queue


TEMPLATE = """# compkeeper settings. Docs: https://github.com/James-Liebel/compkeeper
competition = "{competition}"

# Daily submission slots ck will never use. They stay free for you.
reserve = 0

# true: `ck submit --yes`, `ck fill --yes` and AI agents (through `ck mcp`) may submit.
# false: ck never submits; it only shows what it would do. Safety checks run either way.
allow_submit = true

# Text file used by `ck fill`, relative to this folder. One submission per line; see the README.
fill_queue = "fill_queue.txt"

# Code competitions: the file name your notebook writes (ck init fills this in from the sample submission).
output_file = "{output_file}"

# Only changes how times are shown. Stored times are always UTC. Example: "America/Chicago"
display_tz = "UTC"
"""


def write_default(root: Path, competition: str, output_file: str = "submission.csv") -> Path:
    path = root / CONFIG_NAME
    path.write_text(TEMPLATE.format(competition=competition, output_file=output_file), encoding="utf-8")
    return path


def find_root(start: Path) -> Path | None:
    for folder in [start, *start.parents]:
        if (folder / CONFIG_NAME).is_file():
            return folder
    return None


def load(start: Path) -> Config:
    root = find_root(start.resolve())
    if root is None:
        raise UsageError("No ck.toml found in this folder or above it.", "Run: ck init <competition-name>")
    try:
        data = tomllib.loads((root / CONFIG_NAME).read_text(encoding="utf-8-sig"))  # -sig: Notepad may add a BOM
    except tomllib.TOMLDecodeError as e:
        raise UsageError(
            f"ck.toml is not valid TOML: {e}",
            "Fix the line it names, or delete ck.toml and run: ck init <competition-name>",
        ) from e
    comp = data.get("competition")
    if not isinstance(comp, str) or not comp:
        raise UsageError("ck.toml needs a competition name.", 'Add a line like: competition = "titanic"')
    reserve = data.get("reserve", 0)
    if not isinstance(reserve, int) or isinstance(reserve, bool) or reserve < 0:
        raise UsageError("reserve in ck.toml must be a whole number, 0 or more.", "Set for example: reserve = 1")
    allow = data.get("allow_submit", True)
    if not isinstance(allow, bool):
        raise UsageError(
            f"allow_submit in ck.toml must be true or false without quotes, not {allow!r}.",
            "Write it like this: allow_submit = false",
        )
    return Config(
        competition=comp,
        root=root,
        reserve=reserve,
        allow_submit=allow,
        fill_queue=str(data.get("fill_queue", "fill_queue.txt")),
        display_tz=str(data.get("display_tz", "UTC")),
        output_file=str(data.get("output_file", "submission.csv")),
        team=str(data.get("team", "")),
    )
