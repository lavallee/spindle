"""Verify package version sync, public exports, and --version on all CLI entrypoints."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

import spindle
from spindle import cli, tools

ROOT = Path(__file__).resolve().parent.parent


def test_package_version_matches_pyproject() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert spindle.__version__ == pyproject["project"]["version"]
    assert "__version__" in spindle.__all__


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
