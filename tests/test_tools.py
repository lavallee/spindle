"""The selector, the control plane and the lab are separately runnable tools."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

from spindle import tools

PACKAGE = Path(tools.__file__).parent
# Commands of the legacy composition generation, kept only in `spindle` until
# they are archived (docs/archive-inventory.md); no tool owns them.
LEGACY = frozenset({
    "status", "preempt", "unpreempt", "peers", "verdict", "doctrine", "appclass",
    "bind", "unbind", "advance", "liaison", "roster", "rate", "state",
})
SELECTOR_MODULES = frozenset({
    "spindle", "spindle.tools", "spindle.house_cli", "spindle.contracts",
    "spindle.catalog", "spindle.expand", "spindle.house", "spindle.intent",
    "spindle.judge", "spindle.lifecycle", "spindle.paths", "spindle.sources",
    "spindle.sourcing", "spindle.trust",
})


def _full_commands() -> set[str]:
    from spindle import cli

    seen: set[str] = set()
    import argparse
    original = argparse.ArgumentParser.parse_args

    def capture(self, args=None, namespace=None):
        for action in self._subparsers._group_actions:
            seen.update(action.choices)
        raise SystemExit(0)

    argparse.ArgumentParser.parse_args = capture
    try:
        with pytest.raises(SystemExit):
            cli.main(["house"])
    finally:
        argparse.ArgumentParser.parse_args = original
    return seen


def test_every_command_has_exactly_one_owner():
    groups = [tools.SELECTOR_COMMANDS, tools.CONTROL_PLANE_COMMANDS, tools.LAB_COMMANDS, LEGACY]
    for i, a in enumerate(groups):
        for b in groups[i + 1:]:
            assert not a & b
    assert _full_commands() == set().union(*groups)


def test_selector_loads_only_selector_modules(tmp_path):
    code = (
        "import sys\n"
        "from spindle import tools\n"
        "try:\n    tools.select_main(['find', '--help'])\nexcept SystemExit:\n    pass\n"
        "print(sorted(m for m in sys.modules if m == 'spindle' or m.startswith('spindle.')))"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          env={"SPINDLE_HOME": str(tmp_path), "PATH": ""}, check=True)
    loaded = set(json.loads(done.stdout.strip().splitlines()[-1].replace("'", '"')))
    assert loaded <= SELECTOR_MODULES, sorted(loaded - SELECTOR_MODULES)


@pytest.mark.parametrize("main,ok,refused", [
    (tools.select_main, "brief", "try"),
    (tools.ctl_main, "try", "brief"),
    (tools.lab_main, "eval", "adopt"),
])
def test_each_tool_offers_only_its_commands(main, ok, refused, capsys):
    with pytest.raises(SystemExit) as exc:
        main([ok, "--help"])
    assert exc.value.code == 0
    with pytest.raises(SystemExit) as exc:
        main([refused, "--help"])
    assert exc.value.code == 2 and "invalid choice" in capsys.readouterr().err


def _imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.level == 1:
            found.update([node.module.split(".")[0]] if node.module
                         else [alias.name for alias in node.names])
    return found


def test_only_the_house_writes_the_rules_block_and_the_control_plane_never_imports_it():
    writers = [p.name for p in PACKAGE.glob("*.py")
               if "spindle:house:begin" in p.read_text("utf-8")]
    assert writers == ["house.py"]
    control = ["lifecycle", "leases", "startup", "realization", "adapters", "operator",
               "materialize", "maintenance", "inventory", "hooks", "custody", "policy"]
    for name in control:
        assert "house" not in _imports(PACKAGE / f"{name}.py"), name


def test_a_retried_report_is_recorded_once(tmp_path, monkeypatch):
    from spindle import sourcing

    monkeypatch.setenv("SPINDLE_HOME", str(tmp_path))
    for _ in range(3):
        sourcing.report(outcome="accepted", job="j1", loaded=["up/a"], helped=["up/a"])
    outcomes = [e for e in sourcing.read_events() if e["kind"] == "outcome"]
    assert len(outcomes) == 1
    assert sourcing.usage_summary()["up/a"]["helped"] == 1
    sourcing.report(outcome="rejected", job="j1", loaded=["up/a"])
    assert len([e for e in sourcing.read_events() if e["kind"] == "outcome"]) == 2
