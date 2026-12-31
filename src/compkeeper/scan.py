# Copyright 2026 James Liebel
# Licensed under the Apache License, Version 2.0. See LICENSE.
"""Read a finished notebook's log: decode Kaggle's JSON lines, find errors, find and mask secrets.

Pure functions, no I/O. Everything ck prints or stores from a log goes through redact() first, so a token a
notebook printed never ends up in ck's output, its history file or a notification.
"""

from __future__ import annotations

import json
import re
from bisect import bisect_right
from heapq import merge

# Tokens and keys people print by accident. Order matters: the more specific pattern first. A pattern with a group
# masks only the group (the value), so the variable's name stays readable.
SECRETS = [
    # KAGGLE_KEY=..., export WANDB_API_KEY=..., a dict repr with HF_TOKEN, db_password: ... (what `!env` and
    # printing the environment show). The name must end in KEY, TOKEN, SECRET or PASSWORD; the value is 16+ characters.
    (
        "env_secret",
        re.compile(
            r"(?i)\b[A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD)['\"]?\s*[=:]\s*['\"]?"
            r"([A-Za-z0-9_\-+]{16,})(?![A-Za-z0-9_\-./+])"
        ),
    ),
    ("bearer", re.compile(r"(?i)\bauthorization['\"]?\s*:\s*['\"]?bearer[ \t]+([A-Za-z0-9._~+/=-]{12,})")),
    ("kaggle_token", re.compile(r"KGAT_[A-Za-z0-9]{16,}")),
    ("kaggle_key", re.compile(r'(?<="key": ")[0-9a-f]{32}(?=")|(?<="key":")[0-9a-f]{32}(?=")')),
    ("huggingface", re.compile(r"\bhf_[A-Za-z0-9]{30,}")),
    ("anthropic", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}")),
    ("openai", re.compile(r"\bsk-(?!ant-)(?:proj-)?[A-Za-z0-9_\-]{20,}")),
    ("github", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})")),
    ("aws_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("google_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}")),
    ("slack_token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("webhook", re.compile(r"https://(?:discord(?:app)?\.com/api/webhooks|hooks\.slack\.com/services)/[^\s\"'\\]+")),
]

# Lines that mean a run went wrong. Each is matched on one decoded log line.
ERRORS = [
    ("traceback", re.compile(r"Traceback \(most recent call last\)")),
    ("out_of_memory", re.compile(r"CUDA out of memory|OutOfMemoryError|tried to allocate more memory", re.I)),
    ("killed", re.compile(r"^\s*Killed\s*$")),
    ("missing_file", re.compile(r"No such file or directory")),
    ("missing_module", re.compile(r"ModuleNotFoundError|ImportError")),
    ("exception", re.compile(r"^\w+(?:Error|Exception): ")),
]


def mask(secret: str) -> str:
    """hf_abcdef...xyz -> hf_ab...yz: enough to recognise it, not enough to use it."""
    if len(secret) <= 2:
        return "..."
    if len(secret) <= 10:
        return secret[:2] + "..."
    return secret[:5] + "..." + secret[-2:]


def _value(m: re.Match) -> str:
    return m.group(1) if m.re.groups else m.group(0)


def _masked(m: re.Match) -> str:
    if not m.re.groups:
        return mask(m.group(0))
    start, end = m.span(1)
    whole = m.group(0)
    return whole[: start - m.start()] + mask(m.group(1)) + whole[end - m.start() :]


def redact(text: str) -> str:
    for _, pattern in SECRETS:
        text = pattern.sub(_masked, text)
    return text


def decode_log(raw: str) -> tuple[str, float | None]:
    """Kaggle's log is a JSON list of {"stream_name", "time", "data"}. Returns (plain text, last time in seconds).

    Falls back to reading one JSON object per line, and to the raw text when it isn't JSON at all. Decoding turns
    escaped text like \\u003e and \\" back into what the notebook printed, so patterns match what people see."""
    raw = raw or ""
    items = None
    try:
        parsed = json.loads(raw)
        items = parsed if isinstance(parsed, list) else None
    except ValueError:
        items = []
        for line in raw.splitlines():
            line = line.strip().lstrip(",").rstrip(",")
            if line.startswith("{"):
                try:
                    items.append(json.loads(line))
                except ValueError:
                    continue
        if not items:
            items = None
    if items is None:
        return raw, None
    parts, last = [], None
    for item in items:
        if not isinstance(item, dict):
            continue
        parts.append(str(item.get("data", "")))
        t = item.get("time")
        if isinstance(t, int | float):
            last = float(t) if last is None else max(last, float(t))
    return "".join(parts), last


def find_errors(text: str, limit: int = 5) -> list[dict]:
    out = []
    for n, line in enumerate(redact(text).splitlines(), 1):
        for kind, pattern in ERRORS:
            if pattern.search(line):
                out.append({"line": n, "kind": kind, "text": line.strip()[:200]})
                break
        if len(out) >= limit:
            break
    return out


def find_secrets(text: str, limit: int = 10) -> list[dict]:
    if limit <= 0:
        return []
    # Match complete text, just like redact(), so a value on the next line is not missed.
    starts = [0]
    for line in text.splitlines(keepends=True):
        starts.append(starts[-1] + len(line))

    def matches(priority: int, kind: str, pattern: re.Pattern):
        for m in pattern.finditer(text):
            span = m.span(1) if m.re.groups else m.span()
            yield (bisect_right(starts, span[0]), priority, span, kind, mask(_value(m)))

    # Merge in line order, keeping the existing pattern priority within a line and
    # stopping at the report limit instead of storing every match in a large log.
    streams = (matches(i, kind, pattern) for i, (kind, pattern) in enumerate(SECRETS))
    out = []
    last_line = 0
    taken: list[tuple[int, int]] = []
    for n, _, span, kind, masked in merge(*streams):
        if n != last_line:
            taken.clear()
            last_line = n
        if any(span[0] < b and a < span[1] for a, b in taken):
            continue
        taken.append(span)
        out.append({"line": n, "kind": kind, "masked": masked})
        if len(out) >= limit:
            break
    return out


def tail(text: str, n: int = 20) -> list[str]:
    lines = [ln for ln in redact(text).splitlines() if ln.strip()]
    return [ln[:300] for ln in lines[-n:]]


def scan(raw_log: str) -> dict:
    """Everything ck keeps from a log: the redacted text, runtime, errors, masked secrets and the last lines."""
    text, runtime = decode_log(raw_log)
    return {
        "text": redact(text),
        "runtime_s": runtime,
        "errors": find_errors(text),
        "secrets": find_secrets(text),
        "tail": tail(text),
    }
