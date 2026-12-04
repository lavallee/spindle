"""`spindle house init` on an empty path starts a working house."""

from __future__ import annotations

import json

from spindle import starter
from spindle.cli import main


def _clean(monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SPINDLE_HOME", str(tmp_path / "state"))
    for name in ("SPINDLE_HOUSE_DIR", "SPINDLE_JUDGE", "CLAUDE_SKILLS_DIR", "CLAUDE_MD_PATH"):
        monkeypatch.delenv(name, raising=False)


def test_init_on_a_new_path_scaffolds_a_house_that_works(tmp_path, monkeypatch, capsys):
    _clean(monkeypatch, tmp_path)
    root = tmp_path / "my-house"
    assert main(["house", "init", str(root)]) == 0
    out = capsys.readouterr().out
    assert "created" in out and "house v0.1.0" in out
    assert sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()) \
        == sorted(starter.FILES)
    assert main(["house", "setup", "--harness", "claude", "--json"]) == 0
    capsys.readouterr()
    assert "Never invent a result" in (tmp_path / "home" / ".claude" / "CLAUDE.md").read_text()
    assert main(["catalog", "sync"]) == 0
    capsys.readouterr()
    assert main(["find", "--json", "a test fails and I need the root cause"]) == 0
    selection = json.loads(capsys.readouterr().out)
    assert selection["candidates"][0]["ref"] == "local/debug-systematically"


def test_non_empty_directory_needs_new_and_nothing_is_overwritten(tmp_path, monkeypatch, capsys):
    _clean(monkeypatch, tmp_path)
    root = tmp_path / "repo"
    root.mkdir()
    (root / "RULES.md").write_text("# Mine\n", "utf-8")
    assert main(["house", "init", str(root)]) == 1
    assert "--new" in capsys.readouterr().err
    assert main(["house", "init", str(root), "--new"]) == 0
    assert (root / "RULES.md").read_text() == "# Mine\n"
    assert (root / "house.toml").is_file()


def test_an_existing_house_is_only_registered(tmp_path, monkeypatch, capsys):
    _clean(monkeypatch, tmp_path)
    root = tmp_path / "h"
    starter.scaffold(root)
    (root / "house.toml").write_text(
        (root / "house.toml").read_text().replace('"0.1.0"', '"2.0.0"'), "utf-8")
    assert main(["house", "init", str(root)]) == 0
    out = capsys.readouterr().out
    assert "created" not in out and "house v2.0.0" in out
