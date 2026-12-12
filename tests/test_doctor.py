"""Tests for ``spindle doctor`` fast read-only local diagnostics."""

from __future__ import annotations

import json
from pathlib import Path

from spindle import __version__, catalog, cli, house


def _isolate(monkeypatch, tmp_path: Path) -> tuple[Path, Path]:
    home = tmp_path / "home"
    home.mkdir()
    spindle_home = tmp_path / "spindle-home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SPINDLE_HOME", str(spindle_home))
    monkeypatch.delenv("SPINDLE_HOUSE_DIR", raising=False)
    for var in (
        "CLAUDE_MD_PATH",
        "CLAUDE_SKILLS_DIR",
        "CODEX_HOME",
        "SPINDLE_CODEX_SKILLS_DIR",
        "HERMES_HOME",
        "SPINDLE_HERMES_SKILLS_DIR",
        "PI_CODING_AGENT_DIR",
        "OPENCODE_CONFIG_DIR",
        "GEMINI_HOME",
    ):
        monkeypatch.delenv(var, raising=False)
    return home, spindle_home


def _setup_healthy_house(tmp_path: Path, home: Path) -> Path:
    (home / ".claude").mkdir()
    house_root = tmp_path / "my-house"
    assert cli.main(["house", "init", str(house_root)]) == 0
    assert cli.main(["house", "setup", "--harness", "claude"]) == 0
    assert cli.main(["catalog", "sync"]) == 0
    return house_root


def test_doctor_healthy_text_and_json(tmp_path, monkeypatch, capsys):
    home, _ = _isolate(monkeypatch, tmp_path)
    _setup_healthy_house(tmp_path, home)
    capsys.readouterr()

    rc = cli.main(["doctor"])
    text = capsys.readouterr().out
    assert rc == 0
    assert f"spindle {__version__}" in text
    assert "[ok]" in text
    assert "runtime" in text
    assert "harnesses" in text
    assert "house" in text
    assert "catalog" in text
    assert "status: OK" in text

    rc_json = cli.main(["doctor", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert rc_json == 0
    assert payload["schema"] == "spindle.doctor/v1"
    assert payload["ok"] is True
    assert payload["status"] == "ok"
    assert payload["environment"]["spindle_version"] == __version__
    assert payload["environment"]["python_version"]
    by_name = {c["name"]: c for c in payload["checks"]}
    assert set(by_name) == {"runtime", "harnesses", "house", "catalog"}
    assert all(c["status"] == "ok" for c in by_name.values())
    assert "claude" in by_name["harnesses"]["details"]["detected"]
    assert "claude" in by_name["harnesses"]["details"]["configured"]
    assert by_name["house"]["details"]["house"]["digest"].startswith("sha256:")
    assert by_name["catalog"]["details"]["skill_count"] >= 1


def test_doctor_fresh_unconfigured_is_read_only_and_warns(tmp_path, monkeypatch, capsys):
    _, spindle_home = _isolate(monkeypatch, tmp_path)

    rc = cli.main(["doctor", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 0
    assert payload["ok"] is True
    assert payload["status"] == "warn"
    assert not spindle_home.exists(), "doctor must stay strictly read-only"
    by_name = {c["name"]: c for c in payload["checks"]}
    assert by_name["runtime"]["status"] == "ok"
    assert by_name["harnesses"]["status"] == "warn"
    assert by_name["house"]["status"] == "warn"
    assert by_name["catalog"]["status"] == "warn"


def test_doctor_fails_on_house_rules_drift(tmp_path, monkeypatch, capsys):
    home, _ = _isolate(monkeypatch, tmp_path)
    house_root = _setup_healthy_house(tmp_path, home)
    (house_root / "RULES.md").write_text("# House rules\n\n- Updated rule.\n", encoding="utf-8")
    capsys.readouterr()

    rc = cli.main(["doctor", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 1
    assert payload["ok"] is False
    assert payload["status"] == "fail"
    by_name = {c["name"]: c for c in payload["checks"]}
    assert by_name["house"]["status"] == "fail"
    assert by_name["house"]["details"]["harnesses"]["claude"]["rules"]["state"] == "stale"


def test_doctor_fails_when_catalog_index_missing_with_declared_sources(
    tmp_path, monkeypatch, capsys
):
    home, _ = _isolate(monkeypatch, tmp_path)
    _setup_healthy_house(tmp_path, home)
    catalog.index_file().unlink()
    capsys.readouterr()

    rc = cli.main(["doctor", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 1
    assert payload["ok"] is False
    by_name = {c["name"]: c for c in payload["checks"]}
    assert by_name["catalog"]["status"] == "fail"
    assert by_name["catalog"]["details"]["index_exists"] is False


def test_doctor_fails_on_corrupt_catalog_index(tmp_path, monkeypatch, capsys):
    home, _ = _isolate(monkeypatch, tmp_path)
    _setup_healthy_house(tmp_path, home)
    catalog.index_file().write_text("{not-json", encoding="utf-8")
    capsys.readouterr()

    rc = cli.main(["doctor", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 1
    by_name = {c["name"]: c for c in payload["checks"]}
    assert by_name["catalog"]["status"] == "fail"


def test_doctor_fails_on_invalid_house_dir(tmp_path, monkeypatch, capsys):
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setenv("SPINDLE_HOUSE_DIR", str(tmp_path / "does-not-exist"))

    rc = cli.main(["doctor", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 1
    assert payload["ok"] is False
    by_name = {c["name"]: c for c in payload["checks"]}
    assert by_name["house"]["status"] == "fail"


def test_doctor_warns_on_detected_but_unconfigured_harness(tmp_path, monkeypatch, capsys):
    home, _ = _isolate(monkeypatch, tmp_path)
    _setup_healthy_house(tmp_path, home)
    # Create a second harness dir without running `spindle house setup` for it
    (home / ".codex").mkdir()
    capsys.readouterr()

    rc = cli.main(["doctor", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 0
    assert payload["ok"] is True
    assert payload["status"] == "warn"
    by_name = {c["name"]: c for c in payload["checks"]}
    assert by_name["house"]["status"] == "warn"
    assert "codex" in by_name["harnesses"]["details"]["detected"]
    assert "codex" not in by_name["harnesses"]["details"]["configured"]
    assert house.rules_target("codex").exists() is False
