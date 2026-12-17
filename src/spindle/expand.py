"""Optional query expansion for skill search.

A commission says what to deliver; a skill's description says what kind of work
it is for. The two often share no words, so text search over the commission
alone misses skills that plainly fit. An *expander* closes that gap: a command
the house names (``[sourcing] expand = "bin/..."`` in ``house.toml``) that reads
the task on stdin and prints a few short search phrases, one per line, naming
the kinds of skill that would help. It is usually a small model call.

Spindle does not care how the command works and never fails because of it: a
missing command, a non-zero exit, a timeout, or empty output all mean "no
expansion".
"""

from __future__ import annotations

import math
import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path

TIMEOUT_S = 12.0
MAX_TIMEOUT_S = 30.0
TIMEOUT_ENV = "SPINDLE_EXPAND_TIMEOUT_S"
MAX_PHRASES = 6
MAX_TASK_CHARS = 6000
_LEAD = re.compile(r"^\s*(?:[-*\u2022]+|\d+[.)])\s*")
Runner = Callable[..., subprocess.CompletedProcess]


def configured_timeout(value: object) -> float:
    """Use the default for invalid values; bound even trusted house settings."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return TIMEOUT_S
    try:
        timeout = float(value)
    except OverflowError:
        return TIMEOUT_S
    if not math.isfinite(timeout) or timeout < 1:
        return TIMEOUT_S
    return min(timeout, MAX_TIMEOUT_S)


def parse(output: str) -> list[str]:
    phrases: list[str] = []
    for raw in output.splitlines():
        line = _LEAD.sub("", raw).strip().strip("\"'`").strip()
        if 2 < len(line) <= 80 and line.lower() not in {p.lower() for p in phrases}:
            phrases.append(line)
    return phrases[:MAX_PHRASES]


def expand(
    task: str, command: Path | None, *, timeout_s: float = TIMEOUT_S,
    run: Runner = subprocess.run,
) -> tuple[list[str], str]:
    """Return ``(phrases, note)``; ``note`` says why there are none."""
    if command is None:
        return [], ""
    timeout_s = configured_timeout(timeout_s)
    try:
        done = run(
            [str(command)], input=task[:MAX_TASK_CHARS], capture_output=True,
            text=True, timeout=timeout_s,
            env={**os.environ, TIMEOUT_ENV: str(timeout_s)},
        )
    except subprocess.TimeoutExpired:
        return [], f"expander timed out after {timeout_s:g}s"
    except (OSError, subprocess.SubprocessError) as exc:
        return [], f"expander unavailable: {type(exc).__name__}"
    if done.returncode != 0:
        return [], f"expander exited {done.returncode}"
    phrases = parse(done.stdout)
    return phrases, "" if phrases else "expander returned nothing usable"
