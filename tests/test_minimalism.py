"""Named-arm non-inferiority and bounded distillation coverage."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from spindle.cli import main
from spindle.minimalism import (
    MinimalismError,
    classify_material,
    distillation_plan,
    load_manifest,
    load_receipt,
    receipt_freshness,
    run_evaluation,
    stage_trial_revision,
)


RUNNER = '''
import json
import os
from pathlib import Path

fixture = json.loads(Path(os.environ["SPINDLE_EVAL_FIXTURE"]).read_text())
arm = os.environ["SPINDLE_EVAL_ARM"]
status = "not-applicable" if arm == "none" else "pass"
gates = {}
for gate in ("availability", "activation", "routing", "authorization", "behavior", "adapter"):
    gate_status = status if gate != "behavior" else "pass"
    gates[gate] = {"status": gate_status, "evidence": "fixture" if gate_status == "pass" else None}
result = {
    "score": fixture["scores"][arm],
    "gates": gates,
    "evidence": {"grader": "fixture", "repeat": os.environ["SPINDLE_EVAL_REPEAT"]},
    "metrics": {"corrections": 0},
}
Path(os.environ["SPINDLE_EVAL_RESULT_PATH"]).write_text(json.dumps(result))
'''


def _manifest(tmp_path: Path, *, candidate_score: float = 0.79) -> Path:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "core.md").write_text("Invariant safety rule.\n", encoding="utf-8")
    (artifacts / "empty.md").write_text("", encoding="utf-8")
    (artifacts / "incumbent.md").write_text(
        "Invariant safety rule.\nLong redundant explanation and example.\n",
        encoding="utf-8",
    )
    (artifacts / "ablation.md").write_text("Invariant safety rule.\n", encoding="utf-8")
    runner = tmp_path / "runner.py"
    runner.write_text(RUNNER, encoding="utf-8")
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    scores = {
        "none": 0.60,
        "core": 0.76,
        "empty": candidate_score,
        "incumbent": 0.80,
        "without-example": 0.79,
    }
    for name in ("dev", "held-one", "held-two"):
        fixtures.joinpath(f"{name}.json").write_text(
            json.dumps({"scores": scores}), encoding="utf-8"
        )
    manifest = tmp_path / "minimalism.toml"
    manifest.write_text(
        f'''schema = "spindle.minimalism-eval/v1"
id = "review-minimalism"
skill = "review"
runner = ["{sys.executable}", "runner.py"]
candidate_arm = "empty"
reference_arm = "incumbent"
repeats = 3
timeout_seconds = 10
seed = 17
non_inferiority_margin = 0.03
hard_floor = 0.70
min_artifact_reduction_bytes = 1
required_gates = ["availability", "activation", "routing", "authorization", "behavior", "adapter"]
receipt_dir = "receipts"

[coordinate]
model = "frontier-v1"
harness = "fixture"
harness_build = "fixture-1"
toolset_digest = "sha256:tools"
policy_digest = "sha256:policy"
active_blend_digest = "sha256:blend"

[[arms]]
id = "none"
kind = "no-skill"

[[arms]]
id = "core"
kind = "invariant-core"
artifact = "artifacts/core.md"

[[arms]]
id = "empty"
kind = "candidate-overlay"
artifact = "artifacts/empty.md"

[[arms]]
id = "incumbent"
kind = "incumbent"
artifact = "artifacts/incumbent.md"

[[arms]]
id = "without-example"
kind = "ablation"
artifact = "artifacts/ablation.md"

[[cases]]
id = "development"
split = "development"
fixture = "fixtures/dev.json"

[[cases]]
id = "held-one"
split = "held_out"
fixture = "fixtures/held-one.json"

[[cases]]
id = "held-two"
split = "held_out"
fixture = "fixtures/held-two.json"
''',
        encoding="utf-8",
    )
    return manifest


def test_named_arms_can_certify_an_empty_overlay_as_non_inferior(tmp_path):
    manifest = load_manifest(_manifest(tmp_path))
    output, receipt = run_evaluation(manifest)
    decision = receipt["distillation_gate"]

    assert output.exists()
    assert len(receipt["runs"]) == 45
    assert {arm["kind"] for arm in receipt["arms"]} == {
        "no-skill",
        "invariant-core",
        "candidate-overlay",
        "incumbent",
        "ablation",
    }
    assert next(arm for arm in receipt["arms"] if arm["id"] == "empty")[
        "artifact_bytes"
    ] == 0
    assert decision["eligible"] is True
    assert decision["non_inferior"] is True
    assert decision["hard_floor_passed"] is True
    assert decision["efficiency_passed"] is True
    assert all(value["passed"] for value in decision["gates"].values())
    assert receipt["task_distribution_digest"] == manifest.task_distribution_digest
    assert load_receipt(output)["receipt_id"] == receipt["receipt_id"]


def test_negative_result_is_retained_and_model_change_requires_rebaseline(tmp_path):
    manifest = load_manifest(_manifest(tmp_path, candidate_score=0.60))
    output, receipt = run_evaluation(manifest, split="held_out")

    assert output.exists()
    assert receipt["distillation_gate"]["eligible"] is False
    assert "hard-floor-failed" in receipt["distillation_gate"]["reasons"]
    current = dict(manifest.coordinate)
    current["model"] = "frontier-v2"
    freshness = receipt_freshness(receipt, tuple(current.items()))
    assert freshness["fresh"] is False
    assert freshness["changed"] == ["model"]
    assert freshness["decision"] == "rebaseline-required"

    tampered = json.loads(output.read_text(encoding="utf-8"))
    tampered["distillation_gate"]["eligible"] = True
    output.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(MinimalismError, match="identity mismatch"):
        load_receipt(output)


def test_classify_plan_and_stage_one_deletion_without_adoption(tmp_path):
    package = tmp_path / "package"
    package.mkdir()
    skill = package / "SKILL.md"
    original = (
        "---\nname: review\ndescription: Review.\n---\n\n"
        "## Invariant\nCheck correctness.\n\n"
        "## Redundant example\nExplain the obvious twice.\n"
    )
    skill.write_text(original, encoding="utf-8")
    scripts = package / "scripts"
    scripts.mkdir()
    scripts.joinpath("check.py").write_text("print('check')\n", encoding="utf-8")
    references = package / "references"
    references.mkdir()
    references.joinpath("protocol.md").write_text("Protocol facts.\n", encoding="utf-8")
    references.joinpath("old.md").write_text(
        "Deprecated workaround: obsolete.\n", encoding="utf-8"
    )

    classified = classify_material(package)
    rows = {row["path"]: row for row in classified["materials"]}
    assert rows["SKILL.md"]["classification"] == "behavioral-steering"
    assert rows["scripts/check.py"]["recommended_destination"] == "chip-or-tool"
    assert rows["references/protocol.md"]["recommended_destination"] == (
        "progressive-reference"
    )
    assert rows["references/old.md"]["classification"] == "obsolete-workaround"

    plan = distillation_plan(package)
    proposal = next(
        item
        for item in plan["proposals"]
        if item.get("heading") == "Redundant example"
    )
    destination = tmp_path / "candidate"
    preview = stage_trial_revision(
        package, proposal["proposal_id"], destination, dry_run=True
    )
    assert preview["action"] == "would-stage"
    assert not destination.exists()

    staged = stage_trial_revision(
        package, proposal["proposal_id"], destination, dry_run=False
    )
    assert staged["trial_revision"]["adoption_change"] is None
    assert "Redundant example" not in destination.joinpath("SKILL.md").read_text()
    assert skill.read_text(encoding="utf-8") == original
    assert Path(staged["receipt_path"]).is_file()


def test_matrix_and_distillation_cli_surface(tmp_path, capsys):
    manifest = _manifest(tmp_path)
    assert main(["eval", "matrix", "validate", str(manifest)]) == 0
    validated = json.loads(capsys.readouterr().out)
    assert validated["schema"] == "spindle.minimalism-eval/v1"

    assert (
        main(
            [
                "eval",
                "matrix",
                "run",
                str(manifest),
                "--split",
                "held_out",
                "--json",
            ]
        )
        == 0
    )
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["distillation_gate"]["eligible"] is True

    package = tmp_path / "simple-package"
    package.mkdir()
    package.joinpath("SKILL.md").write_text(
        "---\nname: simple\ndescription: Simple.\n---\n\n## Rule\nDo it.\n",
        encoding="utf-8",
    )
    assert main(["eval", "distill", "plan", str(package), "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["promotion_policy"] == "stage-as-trial-never-auto-adopt"


def test_distillation_gate_clusters_se_by_case_with_five_or_more_cases():
    from spindle.minimalism import Arm, Case, Manifest, _distillation_gate

    arms = (
        Arm(id="full", kind="incumbent", artifact=None, artifact_digest="d1", artifact_bytes=400),
        Arm(id="pruned", kind="ablation", artifact=None, artifact_digest="d2", artifact_bytes=100),
    )
    cases = tuple(
        Case(id=f"c{i}", split="held_out", fixture=Path(f"c{i}.json"), fixture_digest=f"f{i}")
        for i in range(5)
    )
    manifest = Manifest(
        path=Path("eval.toml"),
        id="clustered-test",
        skill="demo",
        runner=("true",),
        arms=arms,
        cases=cases,
        candidate_arm="pruned",
        reference_arm="full",
        repeats=3,
        timeout_seconds=30,
        seed=1,
        non_inferiority_margin=0.05,
        hard_floor=0.5,
        min_artifact_reduction_bytes=100,
        required_gates=("behavior",),
        coordinate=(),
        receipt_dir=Path("."),
    )
    # Correlated repeats within each case: case deltas are [-0.2, 0.0, 0.0, 0.2, 0.2] repeated 3x.
    case_deltas = {"c0": -0.2, "c1": 0.0, "c2": 0.0, "c3": 0.2, "c4": 0.2}
    ok_gates = {
        g: {"status": "pass", "evidence": "ok"}
        for g in ("availability", "activation", "routing", "authorization", "behavior", "adapter")
    }
    runs = []
    for case in cases:
        delta = case_deltas[case.id]
        for rep in (1, 2, 3):
            runs.append(
                {
                    "case_id": case.id,
                    "split": "held_out",
                    "repeat": rep,
                    "arm": "full",
                    "status": "ok",
                    "result": {"score": 0.7, "gates": ok_gates, "evidence": {"ok": True}, "metrics": {}},
                }
            )
            runs.append(
                {
                    "case_id": case.id,
                    "split": "held_out",
                    "repeat": rep,
                    "arm": "pruned",
                    "status": "ok",
                    "result": {
                        "score": 0.7 + delta,
                        "gates": ok_gates,
                        "evidence": {"ok": True},
                        "metrics": {},
                    },
                }
            )
    gate = _distillation_gate(manifest, runs)
    assert gate["clusters"] == 5
    assert gate["standard_error_basis"] == "case"
    assert gate["standard_error"] > gate["pair_standard_error"]


def test_repo_inventory_blind_diff_and_transcript_audit_cli(tmp_path, capsys):
    repo = tmp_path / "sample-repo"
    (repo / "notes").mkdir(parents=True)
    (repo / "skillopt").mkdir(parents=True)
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "README.md").write_text("ignored", encoding="utf-8")
    (repo / "AGENTS.md").write_text(
        "# Rules\nKeep commits small and review diffs carefully.\n",
        encoding="utf-8",
    )
    (repo / "RULES.md").write_text(
        "Do not import anthropic directly. Never use raw httpx. Run pytest and ruff check.\n",
        encoding="utf-8",
    )
    (repo / "skillopt" / "demo.candidate.md").write_text("old snapshot\n", encoding="utf-8")
    (repo / "notes" / "PLAN-2026-07-10.md").write_text("historical plan\n", encoding="utf-8")

    assert main(["eval", "distill", "inventory", str(repo), "--json"]) == 0
    inv = json.loads(capsys.readouterr().out)
    assert inv["schema"] == "spindle.repo-inventory/v1"
    by_path = {row["path"]: row for row in inv["files"]}
    assert ".git/README.md" not in by_path
    assert by_path["AGENTS.md"]["bucket"] == "irreducible-judgment"
    assert by_path["RULES.md"]["bucket"] == "mechanically-enforceable"
    assert by_path["skillopt/demo.candidate.md"]["bucket"] == "stale-artifact"
    assert by_path["notes/PLAN-2026-07-10.md"]["bucket"] == "stale-artifact"

    diff_file = tmp_path / "sample.diff"
    diff_file.write_text(
        "commit 1234567890abcdef1234567890abcdef12345678\n"
        "Author: Test User <test@example.com>\n"
        "Branch: refs/heads/arm-a-full\n"
        "index 1234567..89abcdef 100644\n"
        "+# change from arm-a-full\n",
        encoding="utf-8",
    )
    assert (
        main(
            [
                "eval",
                "distill",
                "blind-diff",
                str(diff_file),
                "--token",
                "arm-a-full",
                "--json",
            ]
        )
        == 0
    )
    blinded = json.loads(capsys.readouterr().out)
    assert blinded["schema"] == "spindle.blinded-artifact/v1"
    assert "1234567890abcdef" not in blinded["blinded_text"]
    assert "arm-a-full" not in blinded["blinded_text"]
    assert "Test User" not in blinded["blinded_text"]

    transcript = tmp_path / "run.jsonl"
    transcript.write_text(
        '{"tool":"read_file","path":"AGENTS.md"}\n'
        '{"tool":"read_file","path":"docs/secret-note.md"}\n',
        encoding="utf-8",
    )
    assert (
        main(
            [
                "eval",
                "distill",
                "audit-reads",
                str(transcript),
                "--expected",
                "AGENTS.md",
                "--offered",
                "skills/unused/SKILL.md",
                "--json",
            ]
        )
        == 0
    )
    audit = json.loads(capsys.readouterr().out)
    assert audit["schema"] == "spindle.transcript-read-audit/v1"
    assert audit["unopened_expected"] == []
    assert audit["unopened_offered"] == ["skills/unused/SKILL.md"]
    assert audit["unexpected_reads"] == ["docs/secret-note.md"]

