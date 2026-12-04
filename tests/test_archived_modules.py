"""Archived modules stay archived.

Stage 1 of the open-core split (docs/archived.md) removed the work-routing
modules and the broker facade. This pins that nothing left in the package or
its tests imports one of them, and that the CLI no longer offers their
subcommands. Restoring a module belongs in a private repository, not here.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src" / "spindle"

ARCHIVED_MODULES = frozenset(
    {"broker", "fleet", "gates", "ingest", "scout", "scout_results"}
)
ARCHIVED_SUBCOMMANDS = ("acquisitions", "broker", "fleet", "gate", "ingest", "scout")


def _spindle_imports(source: str, *, in_package: bool) -> set[str]:
    """Top-level spindle submodules a source file imports, by any import form."""
    tree = ast.parse(source)
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if parts[0] == "spindle" and len(parts) > 1:
                    found.add(parts[1])
        elif isinstance(node, ast.ImportFrom):
            if node.level == 1 and in_package:
                if node.module:
                    found.add(node.module.split(".")[0])
                else:
                    found.update(alias.name for alias in node.names)
            elif node.level == 0 and node.module:
                parts = node.module.split(".")
                if parts[0] != "spindle":
                    continue
                if len(parts) > 1:
                    found.add(parts[1])
                else:
                    found.update(alias.name for alias in node.names)
    return found


def _python_files() -> list[Path]:
    return sorted(PACKAGE.rglob("*.py")) + sorted((ROOT / "tests").rglob("*.py"))


def test_archived_module_files_are_gone():
    present = sorted(m for m in ARCHIVED_MODULES if (PACKAGE / f"{m}.py").exists())
    assert present == [], f"archived modules reappeared: {present}"


@pytest.mark.parametrize("path", _python_files(), ids=lambda p: str(p.relative_to(ROOT)))
def test_no_module_imports_an_archived_one(path):
    imports = _spindle_imports(
        path.read_text(encoding="utf-8"), in_package=path.is_relative_to(PACKAGE)
    )
    bad = sorted(imports & ARCHIVED_MODULES)
    assert bad == [], f"{path.relative_to(ROOT)} imports archived module(s) {bad}"


@pytest.mark.parametrize(
    ("source", "in_package", "expected"),
    [
        ("from . import scout as scout_mod\n", True, "scout"),
        ("from . import scout_results, paths\n", True, "scout_results"),
        ("from .gates import file_gate\n", True, "gates"),
        ("import spindle.fleet as f\n", False, "fleet"),
        ("from spindle import ingest\n", False, "ingest"),
        ("from spindle.broker import broker\n", False, "broker"),
    ],
)
def test_import_scan_sees_every_form(source, in_package, expected):
    """The scan must catch each import form the package and tests use."""
    assert expected in _spindle_imports(source, in_package=in_package)


@pytest.mark.parametrize("command", ARCHIVED_SUBCOMMANDS)
def test_cli_no_longer_offers_archived_subcommands(command, capsys):
    from spindle import cli

    with pytest.raises(SystemExit) as exc:
        cli.main([command, "--help"])
    assert exc.value.code == 2
    assert "invalid choice" in capsys.readouterr().err
