"""A starter house for a newcomer: ``spindle house init PATH`` on an empty path.

It writes a small, working house: a version, a few house rules, an empty kernel,
and a catalog with one local source holding one example skill. Nothing is ever
overwritten; existing files are left as they are and reported.
"""

from __future__ import annotations

from pathlib import Path

FILES: dict[str, str] = {
    "house.toml": '''# The house: rules every harness loads, a few always-on skills, and patterns.
#
#   RULES.md      loaded by every harness (spindle house setup)
#   [kernel]      skills linked into every harness; keep it small
#   [patterns.*]  rules and skills a kind of project vendors (setup --repo)
#   catalog.toml  everything else: pinned, searchable, loaded only on demand
#
# Bump `version` whenever RULES.md, the kernel, or a pattern changes.

schema = "spindle.house/v1"
version = "0.1.0"
rules = "RULES.md"
skill_roots = ["skills/kernel"]

[kernel]
skills = []

# Optional. A judge decides whether each candidate skill would help a task.
# Without one, `spindle find` returns a text-match shortlist.
# [sourcing]
# judge = "somm"                 # a model through Somm (https://github.com/lavallee/somm)
# expand = "bin/my-expander"     # task on stdin, search phrases on stdout

# [patterns.web-app]
# description = "A web application."
# rules = "patterns/web-app.md"
# skills = []
''',
    "RULES.md": '''# House rules

- Read the repository's own instructions (AGENTS.md, README) before changing it.
- Prefer the smallest change that meets the task; say what you left out.
- Run the project's tests before saying work is done, and report what ran.
- Never invent a result. If a check could not be run, say so plainly.
''',
    "catalog.toml": '''# Skills loaded only on demand: `spindle find "<task>"`, then `spindle use <ref>`.
# A Git source must pin a full commit:
#
# [[source]]
# slug = "superpowers"
# ref = "github:obra/superpowers@<40-hex commit>"
# include = ["skills/*"]

[[source]]
slug = "local"
path = "skills/catalog"
''',
    "skills/kernel/.gitkeep": "",
    "skills/catalog/debug-systematically/SKILL.md": '''---
name: debug-systematically
description: Use when a test fails, a bug report arrives, or behavior is unexpected. Find the root cause before proposing a fix.
---

# Debug systematically

1. Reproduce the failure and write down the exact command and output.
2. Read the error and the code it points at before forming a theory.
3. Form one hypothesis, test it with the smallest experiment, and record the result.
4. Fix the root cause, not the symptom, and add a test that failed before the fix.
5. Run the full test suite and report what ran.
''',
}


def scaffold(root: Path) -> tuple[list[Path], list[Path]]:
    """Write the starter house under *root*; return ``(written, kept)``."""
    written: list[Path] = []
    kept: list[Path] = []
    for relative, text in FILES.items():
        path = root / relative
        if path.exists():
            kept.append(path)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        written.append(path)
    return written, kept
