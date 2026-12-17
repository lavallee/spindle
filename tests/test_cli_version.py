"""Verify package version sync, public exports, and --version on all CLI entrypoints."""

from __future__ import annotations

import importlib.util
import json
import runpy
import shutil
import tomllib
from pathlib import Path

import pytest

import spindle
from spindle import cli, tools

ROOT = Path(__file__).resolve().parent.parent


def _load_version_sync_module():
    script = ROOT / "scripts" / "check_version_sync.py"
    spec = importlib.util.spec_from_file_location("check_version_sync", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_package_version_matches_pyproject() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert spindle.__version__ == pyproject["project"]["version"]
    assert "__version__" in spindle.__all__


def test_runtime_looks_up_the_install_distribution(monkeypatch: pytest.MonkeyPatch) -> None:
    from importlib import metadata

    calls = []

    def fake_version(name: str) -> str:
        calls.append(name)
        return {"spindle": "9.9.9", "spindle-skills": "8.8.8"}[name]

    monkeypatch.setattr(metadata, "version", fake_version)
    module = runpy.run_path(str(ROOT / "src/spindle/__init__.py"))
    assert module["__version__"] == "8.8.8"
    assert calls == ["spindle-skills"]


@pytest.mark.parametrize(
    ("fn", "prog"),
    [
        (cli.main, "spindle"),
        (tools.select_main, "spindle-select"),
        (tools.ctl_main, "spindle-ctl"),
        (tools.lab_main, "spindle-lab"),
    ],
)
@pytest.mark.parametrize("flag", ["--version", "-V"])
def test_entrypoint_version_flag(
    fn, prog: str, flag: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        fn([flag])
    assert exc.value.code == 0
    captured = capsys.readouterr()
    assert captured.out.strip() == f"{prog} {spindle.__version__}"


def test_version_sync_guard_passes_on_repo() -> None:
    mod = _load_version_sync_module()
    assert mod.check_version_sync(ROOT) == []


def test_version_sync_guard_catches_synthetic_drift(tmp_path: Path) -> None:
    mod = _load_version_sync_module()
    rel_files = (
        "pyproject.toml",
        "src/spindle/__init__.py",
        ".claude-plugin/plugin.json",
        ".codex-plugin/plugin.json",
        "README.md",
        "llms.txt",
        "docs/llms.txt",
    )
    for rel in rel_files:
        dst = tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, dst)

    # Clean copy passes
    assert mod.check_version_sync(tmp_path, package_version=spindle.__version__) == []

    # Introduce synthetic drift across runtime version, plugin manifest, README, and llms.txt parity
    claude_plugin = tmp_path / ".claude-plugin" / "plugin.json"
    plugin_data = json.loads(claude_plugin.read_text(encoding="utf-8"))
    plugin_data["version"] = "0.0.0-drift"
    claude_plugin.write_text(json.dumps(plugin_data), encoding="utf-8")

    readme = tmp_path / "README.md"
    readme.write_text(
        readme.read_text(encoding="utf-8").replace(
            f"spindle@v{spindle.__version__}", "spindle@v0.0.0-drift"
        ),
        encoding="utf-8",
    )

    root_llms = tmp_path / "llms.txt"
    root_llms.write_text(
        "\n".join(
            line
            for line in root_llms.read_text(encoding="utf-8").splitlines()
            if "explorer.html" not in line
        )
        + "\n",
        encoding="utf-8",
    )

    errors = mod.check_version_sync(tmp_path, package_version="0.0.0-runtime")
    joined = "\n".join(errors)
    assert "spindle.__version__" in joined
    assert ".claude-plugin/plugin.json" in joined
    assert "README.md" in joined
    assert "llms.txt <-> docs/llms.txt parity drift" in joined


def test_install_tag_regex_ignores_trailing_sentence_period() -> None:
    mod = _load_version_sync_module()
    assert mod._INSTALL_TAG_RE.findall("Install spindle@v0.12.0.") == ["0.12.0"]
    assert mod._INSTALL_TAG_RE.findall("Install spindle@v0.12.0-rc.1.") == [
        "0.12.0-rc.1"
    ]
