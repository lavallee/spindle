"""The judge contract: lexical default, Somm model judge, judge commands."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from spindle import judge

CANDIDATES = [
    {"ref": "up/bughunt", "name": "bughunt", "description": "Diagnose a flaky test."},
    {"ref": "up/pptx", "name": "pptx", "description": "Make slide decks."},
]


@pytest.fixture(autouse=True)
def clean_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SPINDLE_HOME", str(tmp_path / "state"))
    for name in ("SPINDLE_JUDGE", "SPINDLE_JUDGE_SOMM_PROVIDER", "SPINDLE_JUDGE_SOMM_MODEL",
                 "SPINDLE_JUDGE_TIMEOUT_S", "SPINDLE_SOMM_BIN", "SOMM_BIN"):
        monkeypatch.delenv(name, raising=False)


def _house(tmp_path: Path, sourcing: str = "") -> Path:
    root = tmp_path / "house"
    (root / "bin").mkdir(parents=True)
    (root / "house.toml").write_text(
        'schema = "spindle.house/v1"\nversion = "1"\n' + sourcing, "utf-8"
    )
    return root


def _script(path: Path, body: str) -> Path:
    path.write_text(f"#!{sys.executable}\nimport json, sys\n{body}\n", "utf-8")
    path.chmod(0o755)
    return path


ECHO_JUDGE = (
    "request = json.load(sys.stdin)\n"
    "assert request['schema'] == 'spindle.judge-request/v1'\n"
    "print(json.dumps({'schema': 'spindle.judge-response/v1', 'judge': 'echo',"
    " 'policy': 'echo-v1', 'scores': {c['ref']: 0.9 if 'flaky' in c['question'] else 0.1"
    " for c in request['candidates']}}))"
)


def test_nothing_configured_is_lexical_and_says_so():
    verdict = judge.judge("fix a flaky test", CANDIDATES)
    assert verdict.scores is None and verdict.judge == "none"
    assert verdict.note == "no judge configured"


def test_explicit_none_and_lexical_are_silent(tmp_path):
    for spec in ("none", "lexical"):
        verdict = judge.judge("t", CANDIDATES, spec=spec)
        assert verdict == judge.Verdict(scores=None)


def test_request_carries_a_formed_question_per_candidate():
    request = judge.build_request("x" * 9000, CANDIDATES, {"name": "repo"})
    assert request["schema"] == judge.REQUEST_SCHEMA
    assert len(request["task"]) == judge.MAX_TASK_CHARS
    assert [c["id"] for c in request["candidates"]] == ["c0", "c1"]
    assert "Skill: bughunt. Diagnose a flaky test." in request["candidates"][0]["question"]


def test_named_judge_resolves_from_the_house_bin(tmp_path):
    root = _house(tmp_path, '[sourcing]\njudge = "echo"\n')
    _script(root / "bin" / "spindle-judge-echo", ECHO_JUDGE)
    verdict = judge.judge("fix a flaky test", CANDIDATES, house_root=root)
    assert verdict.scores == {"up/bughunt": 0.9, "up/pptx": 0.1}
    assert (verdict.judge, verdict.policy) == ("echo", "echo-v1")


def test_named_judge_resolves_on_path(tmp_path, monkeypatch):
    bindir = tmp_path / "pathbin"
    bindir.mkdir()
    _script(bindir / "spindle-judge-echo", ECHO_JUDGE)
    monkeypatch.setenv("PATH", f"{bindir}:{Path(sys.executable).parent}")
    verdict = judge.judge("fix a flaky test", CANDIDATES, spec="echo")
    assert verdict.judge == "echo"


def test_command_with_a_path_runs_relative_to_the_house(tmp_path):
    root = _house(tmp_path, '[sourcing]\njudge = "bin/my-judge --strict"\n')
    _script(root / "bin" / "my-judge", "assert sys.argv[1:] == ['--strict']\n" + ECHO_JUDGE)
    assert judge.judge("flaky", CANDIDATES, house_root=root).judge == "echo"


def test_precedence_env_then_machine_then_house(tmp_path, monkeypatch):
    root = _house(tmp_path, '[sourcing]\njudge = "house-one"\n')
    assert judge.configured("auto", root)[0] == ["house-one"]
    state = tmp_path / "state"
    state.mkdir()
    (state / "house.toml").write_text('judge = ["machine-one", "somm"]\n', "utf-8")
    assert judge.configured("auto", root)[0] == ["machine-one", "somm"]
    monkeypatch.setenv("SPINDLE_JUDGE", "env-one,none")
    assert judge.configured("auto", root)[0] == ["env-one", "none"]
    assert judge.configured("cli-one", root)[0] == ["cli-one"]


def test_chain_falls_through_failures_to_the_next_judge(tmp_path):
    root = _house(tmp_path)
    _script(root / "bin" / "spindle-judge-broken", "sys.exit(3)")
    _script(root / "bin" / "spindle-judge-echo", ECHO_JUDGE)
    verdict = judge.judge("flaky", CANDIDATES, spec="missing,broken,echo", house_root=root)
    assert verdict.judge == "echo"
    verdict = judge.judge("flaky", CANDIDATES, spec="missing,broken", house_root=root)
    assert verdict.scores is None
    assert "spindle-judge-missing" in verdict.note and "exited 3" in verdict.note


def test_chain_can_end_in_lexical(tmp_path):
    root = _house(tmp_path)
    verdict = judge.judge("flaky", CANDIDATES, spec="missing,none", house_root=root)
    assert verdict.scores is None and "missing" in verdict.note


@pytest.mark.parametrize("answer", [
    [],
    {"scores": []},
    {"scores": {"up/bughunt": 0.9}},
    {"scores": {"up/bughunt": 0.9, "up/pptx": 1.5}},
    {"scores": {"up/bughunt": True, "up/pptx": 0.1}},
    {"schema": "other/v9", "scores": {"c0": 0.1, "c1": 0.1}},
])
def test_malformed_answers_are_no_judgment(answer):
    verdict = judge.judge("t", CANDIDATES, provider=lambda request: answer)
    assert verdict.scores is None and "unavailable" in verdict.note


def test_timeout_is_no_judgment(tmp_path, monkeypatch):
    root = _house(tmp_path)
    _script(root / "bin" / "spindle-judge-slow", "import time; time.sleep(5)")
    monkeypatch.setenv("SPINDLE_JUDGE_TIMEOUT_S", "1")
    verdict = judge.judge("t", CANDIDATES, spec="slow", house_root=root)
    assert verdict.scores is None and "timed out" in verdict.note


def _somm_result(text: str, ok: bool = True) -> str:
    return json.dumps({"ok": ok, "text": text, "provider": "ollama", "model": "qwen2.5:7b",
                       "error_kind": None if ok else "SommProvidersExhausted"})


def test_somm_judge_asks_through_somm_with_the_pinned_model(tmp_path, monkeypatch):
    monkeypatch.setenv("SPINDLE_SOMM_BIN", "/opt/somm")
    state = tmp_path / "state"
    state.mkdir()
    (state / "house.toml").write_text(
        'judge = "somm"\njudge_somm_provider = "ollama"\njudge_somm_model = "qwen2.5:7b"\n',
        "utf-8",
    )
    seen = {}

    def run(argv, **kwargs):
        seen.update(argv=argv, **kwargs)
        return subprocess.CompletedProcess(
            argv, 0, _somm_result('Sure: {"c0": 0.85, "c1": 0.05}'), "")

    verdict = judge.judge("fix a flaky test", CANDIDATES, run=run)
    assert verdict.scores == {"up/bughunt": 0.85, "up/pptx": 0.05}
    assert verdict.judge == "somm" and verdict.policy == "spindle-find-somm-v1:qwen2.5:7b"
    argv = seen["argv"]
    assert argv[:2] == ["/opt/somm", "generate"]
    assert argv[argv.index("--workload") + 1] == judge.SOMM_WORKLOAD
    assert argv[argv.index("--provider") + 1] == "ollama"
    assert argv[argv.index("--model") + 1] == "qwen2.5:7b"
    assert "c0: bughunt - Diagnose a flaky test." in seen["input"]
    assert seen["cwd"] == state


@pytest.mark.parametrize("stdout,code", [
    (_somm_result("", ok=False), 0),
    (_somm_result("no idea"), 0),
    ("", 2),
])
def test_somm_failures_degrade_to_lexical(monkeypatch, stdout, code):
    monkeypatch.setenv("SPINDLE_SOMM_BIN", "/opt/somm")
    verdict = judge.judge(
        "t", CANDIDATES, spec="somm",
        run=lambda argv, **kw: subprocess.CompletedProcess(argv, code, stdout, ""),
    )
    assert verdict.scores is None and "judge somm" in verdict.note


def test_somm_missing_is_reported(monkeypatch):
    monkeypatch.setenv("PATH", "/nonexistent")
    verdict = judge.judge("t", CANDIDATES, spec="somm")
    assert verdict.scores is None and "somm is not installed" in verdict.note


def test_public_spindle_calls_no_vendor_judge():
    source = Path(judge.__file__).read_text("utf-8").lower()
    for word in ("typesafe", "jev-latest", "api_key", "https://"):
        assert word not in source
