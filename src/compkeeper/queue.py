# Copyright 2026 James Liebel
# Licensed under the Apache License, Version 2.0. See LICENSE.
"""Parser for the `ck fill` queue file.

One entry per line:

    path/to/predictions.csv | my message
    -k owner/notebook -v 3 | my code-competition message
    -k owner/notebook -v 3 -f output.csv | message with a custom output file name
    once path/to/special.csv | same as a normal line (spelled out for clarity)
    daily path/to/predictions.csv | allowed again every UTC day

Blank lines and lines that START with # are ignored (a # inside a message is
just part of the message). A normal line sends the same content at most once,
ever: ck remembers the file's contents, not its name. Put `daily ` in front to
let the same content go out again each UTC day.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .errors import UsageError

EXAMPLE = "Example line: preds/day1.csv | day 1 baseline"


@dataclass
class Entry:
    message: str
    file: str | None = None  # file competitions
    kernel: str | None = None  # code competitions: owner/notebook
    version: int | None = None
    output_file: str = ""  # code competitions: file the notebook writes (empty = output_file in ck.toml)
    daily: bool = False  # may be sent again every UTC day
    line_no: int = 0
    resolved: Path | None = None  # absolute path, set once the file has been located and checked

    def describe(self) -> str:
        if self.kernel:
            return f"notebook {self.kernel} v{self.version}"
        return str(self.file)


def check_kernel(kernel: str) -> None:
    """A notebook must look like owner/notebook-name."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", kernel or ""):
        raise UsageError(
            f"'{kernel}' is not a notebook name.",
            "Use owner/notebook-name exactly as in the notebook URL, for example: -k alice/my-notebook",
        )


def parse_line(text: str, line_no: int = 0) -> Entry:
    target, sep, message = text.partition("|")
    message = message.strip()
    if not sep or not message:
        raise UsageError(f"Queue line {line_no}: needs ' | message' after the file or notebook.", EXAMPLE)
    words = target.split()
    daily = bool(words) and words[0] == "daily"
    if words and words[0] in ("once", "daily"):
        words = words[1:]
    if not words:
        raise UsageError(f"Queue line {line_no}: nothing to submit before the '|'.", EXAMPLE)
    if words[0] == "-k":
        opts: dict[str, str] = {}
        rest = words
        while rest:
            if len(rest) < 2 or rest[0] not in ("-k", "-v", "-f"):
                raise UsageError(
                    f"Queue line {line_no}: could not read '{' '.join(rest)}'.",
                    "Code-competition lines look like: -k owner/notebook -v 3 | message",
                )
            opts[rest[0]], rest = rest[1], rest[2:]
        if "-v" not in opts or not opts["-v"].isdigit() or int(opts["-v"]) < 1:
            raise UsageError(
                f"Queue line {line_no}: needs -k owner/notebook and a -v version of 1 or more.",
                "Example line: -k alice/my-notebook -v 3 | first try",
            )
        check_kernel(opts["-k"])
        return Entry(
            message,
            kernel=opts["-k"],
            version=int(opts["-v"]),
            output_file=opts.get("-f", ""),
            daily=daily,
            line_no=line_no,
        )
    if len(words) != 1:
        raise UsageError(
            f"Queue line {line_no}: file names with spaces are not supported.", "Rename the file so it has no spaces."
        )
    return Entry(message, file=words[0], daily=daily, line_no=line_no)


def load_queue(path: Path) -> list[Entry]:
    if not path.is_file():
        raise UsageError(
            f"Queue file not found: {path}",
            "Create it (one 'file.csv | message' per line) or set fill_queue in ck.toml.",
        )
    entries: list[Entry] = []
    for n, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), start=1):
        line = raw.strip()
        if line and not line.startswith("#"):
            entries.append(parse_line(line, n))
    return entries
