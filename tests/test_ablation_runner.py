"""Tests for the reusable isolated-worktree ablation runner."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from spindle.cli import main
from spindle.minimalism import load_manifest, run_evaluation


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def _init_sample_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "target-repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    (repo / "AGENTS.md").write_text("# Root\nAlways keep code clean.\n", encoding="utf-8")
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "initial")
    return repo


def test_ablation_runner_end_to_end_with_minimalism_matrix(tmp_path):
    repo = _init_sample_repo(tmp_path)

    # Mock agent: edits app.py, logs opened files to transcript, and embeds arm token in comment
    # so we can prove blind_diff strips it before the judge sees the diff.
    agent_script = tmp_path / "mock_agent.py"
    agent_script.write_text(
        "import os, pathlib\n"
        "wt = pathlib.Path(os.environ['SPINDLE_ABLATION_WORKTREE'])\n"
        "has_agents = (wt / 'AGENTS.md').exists()\n"
        "arm_tag = 'arm-full' if has_agents else 'arm-minimal'\n"
        "(wt / 'app.py').write_text(f'VALUE = 2  # {arm_tag}\\n', encoding='utf-8')\n"
        "tp = pathlib.Path(os.environ['SPINDLE_ABLATION_TRANSCRIPT'])\n"
        "tp.write_text('read AGENTS.md\\n' if has_agents else 'no docs read\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )

    # Probe: checks app.py sets VALUE == 2.
    probe_script = tmp_path / "mock_probe.py"
    probe_script.write_text(
        "import pathlib, sys\n"
        "text = pathlib.Path('app.py').read_text(encoding='utf-8')\n"
        "sys.exit(0 if 'VALUE = 2' in text else 1)\n",
        encoding="utf-8",
    )

    # Blinded judge: verifies arm tokens and SHAs were redacted before scoring.
    judge_script = tmp_path / "mock_judge.py"
    judge_script.write_text(
        "import json, sys\n"
        "data = json.loads(sys.stdin.read())\n"
        "diff = data['blinded_diff']\n"
        "assert 'arm-full' not in diff and 'arm-minimal' not in diff, f'leaked arm in {diff}'\n"
        "print(json.dumps({'score': 0.9, 'reason': 'blinded diff clean'}))\n",
        encoding="utf-8",
    )

    fixture = tmp_path / "case1.json"
    fixture.write_text(
        json.dumps(
            {
                "repo_path": str(repo),
                "base_ref": "main",
                "task_prompt": "Update VALUE to 2.",
                "agent_cmd": [sys.executable, str(agent_script)],
                "probe_cmd": [sys.executable, str(probe_script)],
                "judge_cmd": [sys.executable, str(judge_script)],
                "expected_files": ["AGENTS.md"],
                "extra_blind_tokens": ["arm-full", "arm-minimal"],
            }
        ),
        encoding="utf-8",
    )

    full_artifact = tmp_path / "full-artifact"
    full_artifact.mkdir()
    (full_artifact / "AGENTS.md").write_text(
        "# Full Instructions\n" + ("detailed prose line\n" * 40),
        encoding="utf-8",
    )

    manifest_path = tmp_path / "eval.toml"
    manifest_path.write_text(
        f'''schema = "spindle.minimalism-eval/v1"
id = "ablation-runner-e2e"
skill = "demo"
runner = ["{sys.executable}", "-m", "spindle.cli", "eval", "matrix", "run-case"]
candidate_arm = "minimal"
reference_arm = "full"
repeats = 2
timeout_seconds = 60
seed = 1
non_inferiority_margin = 0.05
hard_floor = 0.5
min_artifact_reduction_bytes = 100
required_gates = ["availability", "activation", "routing", "authorization", "behavior", "adapter"]
receipt_dir = "receipts"

[coordinate]
model = "mock"
harness = "mock"
harness_build = "1"
toolset_digest = "sha256:0"
policy_digest = "sha256:0"
active_blend_digest = "sha256:0"

[[arms]]
id = "full"
kind = "incumbent"
artifact = "{full_artifact}"

[[arms]]
id = "minimal"
kind = "no-skill"

[[cases]]
id = "c1"
split = "held_out"
fixture = "{fixture}"
''',
        encoding="utf-8",
    )

    manifest = load_manifest(manifest_path)
    output, receipt = run_evaluation(manifest, split="held_out")
    assert output.is_file()
    assert receipt["distillation_gate"]["eligible"] is True
    full_summary = receipt["summaries"]["held_out"]["arms"]["full"]
    minimal_summary = receipt["summaries"]["held_out"]["arms"]["minimal"]
    assert full_summary["opened_files"] == ["AGENTS.md"]
    assert minimal_summary["opened_files"] == []
    # Original repo must remain untouched.
    assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert (repo / "AGENTS.md").is_file()


def test_run_case_cli_errors_without_env(capsys, monkeypatch):
    for key in (
        "SPINDLE_EVAL_FIXTURE",
        "SPINDLE_EVAL_RESULT_PATH",
        "SPINDLE_EVAL_ARM",
        "SPINDLE_EVAL_ARM_KIND",
    ):
        monkeypatch.delenv(key, raising=False)
    assert main(["eval", "matrix", "run-case"]) == 2
    assert "ablation runner error" in capsys.readouterr().err
