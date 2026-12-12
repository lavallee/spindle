"""Smoke tests exercising the documented examples in examples/README.md."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from spindle import cli, tools

ROOT = Path(__file__).resolve().parent.parent


def test_starter_house_keyless_walkthrough(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    house = tmp_path / "house"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("SPINDLE_HOUSE", raising=False)
    monkeypatch.delenv("SPINDLE_JUDGE", raising=False)

    assert tools.select_main(["house", "init", str(house)]) == 0
    assert tools.select_main(["house", "setup", "--harness", "claude"]) == 0
    assert "spindle:house:begin" in (home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8")

    assert tools.select_main(["catalog", "sync"]) == 0
    capsys.readouterr()

    assert tools.select_main(["find", "--json", "reproduce a flaky test before editing code"]) == 0
    payload = json.loads(capsys.readouterr().out)
    refs = [c["ref"] for c in payload["candidates"]]
    assert "local/debug-systematically" in refs

    assert tools.select_main(["use", "local/debug-systematically"]) == 0
    skill_path = Path(capsys.readouterr().out.strip())
    assert skill_path.is_file()


def test_evaluation_sample_smoke(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    manifest = ROOT / "examples" / "evaluation-sample" / "eval.toml"
    receipt = tmp_path / "receipt.json"
    assert cli.main(["eval", "run", "--receipt", str(receipt), str(manifest)]) == 0
    out = capsys.readouterr().out
    assert "promotion: eligible" in out
    assert receipt.is_file()
