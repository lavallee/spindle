"""Behavioral evaluation manifests, paired execution, and promotion receipts."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from spindle import cli
from spindle.binding import record_evaluated_binding
from spindle.composition import ComposedSkill, Composition
from spindle.evaluation import (
    EvaluationError,
    load_manifest,
    load_receipt,
    record_promotion,
    run_evaluation,
)


RUNNER = '''
import json
import os
from pathlib import Path

fixture = json.loads(Path(os.environ["SPINDLE_EVAL_FIXTURE"]).read_text())
arm = os.environ["SPINDLE_EVAL_ARM"]
result = {
    "score": fixture[arm],
    "passed": fixture[arm] >= 0.5,
    "skill_invoked": arm == "variant",
    "evidence": {"grader": "fixture-literal", "case": os.environ["SPINDLE_EVAL_CASE_ID"]},
    "metrics": {"corrections": 0 if arm == "variant" else 1},
    "artifacts": [],
}
if "gates" in fixture and arm in fixture["gates"]:
    result["gates"] = fixture["gates"][arm]
Path(os.environ["SPINDLE_EVAL_RESULT_PATH"]).write_text(json.dumps(result))
'''


def _manifest(
    tmp_path: Path,
    *,
    min_cases: int = 1,
    required_gates: tuple[str, ...] = (),
) -> Path:
    skill = tmp_path / "SKILL.md"
    skill.write_text("# Diagnose\n\nAlways reproduce first.\n", encoding="utf-8")
    runner = tmp_path / "runner.py"
    runner.write_text(RUNNER, encoding="utf-8")
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    (fixtures / "dev.json").write_text(
        json.dumps({"baseline": 0.4, "variant": 0.7}), encoding="utf-8"
    )
    (fixtures / "held.json").write_text(
        json.dumps({"baseline": 0.5, "variant": 0.8}), encoding="utf-8"
    )
    manifest = tmp_path / "eval.toml"
    acceptance = ""
    if required_gates:
        encoded_gates = ", ".join(json.dumps(gate) for gate in required_gates)
        acceptance = f"\n[acceptance]\nrequired_variant_gates = [{encoded_gates}]\n"
    manifest.write_text(
        f'''schema_version = 1
id = "diagnosis-pilot"
skill = "diagnosing-bugs"
skill_path = "SKILL.md"
runner = ["{sys.executable}", "runner.py"]
timeout_seconds = 10
seed = 41
min_held_out_cases = {min_cases}
min_improvement = 0.1
receipt_dir = "receipts"
{acceptance}

[dimensions]
harness = "fixture"
model = "frozen-test-model"

[[cases]]
id = "dev-repro"
split = "development"
fixture = "fixtures/dev.json"
tags = ["diagnosis"]

[[cases]]
id = "held-repro"
split = "held_out"
fixture = "fixtures/held.json"
tags = ["diagnosis", "held-out"]
''',
        encoding="utf-8",
    )
    return manifest


def _procedure_manifest(tmp_path: Path) -> Path:
    manifest = _manifest(tmp_path)
    text = manifest.read_text(encoding="utf-8")
    text = text.replace(
        '[dimensions]\nharness = "fixture"\nmodel = "frozen-test-model"',
        '[dimensions]\nharness = "fixture"\nmodel = "frozen-test-model"\n'
        'profile = "procedure-profile@1"\nbaseline_implementation = "raw-agent@1"',
    )
    text += '''
[origin]
schema = "spindle.procedure-origin/v1"
milton_finding_id = "fnd-1"
milton_revision_id = "fnr-1"
chip_candidate_id = "candidate-1"
chip_receipt_id = "chip-receipt-1"
'''
    manifest.write_text(text, encoding="utf-8")
    return manifest


def test_load_manifest_resolves_contract_paths(tmp_path: Path) -> None:
    manifest = load_manifest(_manifest(tmp_path))
    assert manifest.id == "diagnosis-pilot"
    assert manifest.skill_path == tmp_path / "SKILL.md"
    assert [case.id for case in manifest.cases] == ["dev-repro", "held-repro"]
    assert manifest.dimensions["harness"] == "fixture"
    assert manifest.required_variant_gates == ()


def test_load_manifest_accepts_unique_nonempty_variant_gates(tmp_path: Path) -> None:
    manifest = load_manifest(_manifest(tmp_path, required_gates=("facts", "no-harm")))
    assert manifest.required_variant_gates == ("facts", "no-harm")


@pytest.mark.parametrize(
    ("acceptance", "message"),
    [
        ('acceptance = "strict"\n', r"\[acceptance\] must be a table"),
        (
            "[acceptance]\nrequired_variant_gates = []\n",
            "must be a non-empty array",
        ),
        (
            '[acceptance]\nrequired_variant_gates = ["facts", ""]\n',
            "values must be non-empty strings",
        ),
        (
            "[acceptance]\nrequired_variant_gates = [1]\n",
            "values must be non-empty strings",
        ),
        (
            '[acceptance]\nrequired_variant_gates = ["facts", " facts "]\n',
            "values must be unique",
        ),
        (
            '[acceptance]\nrequired_varaint_gates = ["facts"]\n',
            r"\[acceptance\] unknown key\(s\): required_varaint_gates",
        ),
        (
            '[acceptence]\nrequired_variant_gates = ["facts"]\n',
            r"unknown top-level manifest key\(s\): acceptence",
        ),
        (
            'required_variant_gates = ["facts"]\n',
            r"unknown top-level manifest key\(s\): required_variant_gates",
        ),
    ],
)
def test_load_manifest_rejects_malformed_acceptance(
    tmp_path: Path, acceptance: str, message: str
) -> None:
    path = _manifest(tmp_path)
    text = path.read_text(encoding="utf-8")
    path.write_text(
        text.replace("\n[dimensions]\n", f"\n{acceptance}\n[dimensions]\n"),
        encoding="utf-8",
    )
    with pytest.raises(EvaluationError, match=message):
        load_manifest(path)


def test_load_manifest_rejects_duplicate_case_ids(tmp_path: Path) -> None:
    path = _manifest(tmp_path)
    text = path.read_text(encoding="utf-8").replace('id = "held-repro"', 'id = "dev-repro"')
    path.write_text(text, encoding="utf-8")
    with pytest.raises(EvaluationError, match="duplicate case id"):
        load_manifest(path)


def test_run_evaluation_pairs_arms_and_allows_held_out_promotion(tmp_path: Path) -> None:
    output, receipt = run_evaluation(load_manifest(_manifest(tmp_path)))
    assert output.exists()
    assert len(receipt["runs"]) == 4
    assert {(run["case_id"], run["arm"]) for run in receipt["runs"]} == {
        ("dev-repro", "baseline"),
        ("dev-repro", "variant"),
        ("held-repro", "baseline"),
        ("held-repro", "variant"),
    }
    assert receipt["summaries"]["held_out"]["delta"] == pytest.approx(0.3)
    assert receipt["promotion"] == {
        "eligible": True,
        "reasons": [],
        "required_cases": 1,
        "required_improvement": 0.1,
        "observed_delta": pytest.approx(0.3),
        "decision": "mean",
        "paired_observations": 1,
        "standard_error": None,
        "standard_error_basis": "pair",
        "clusters": 1,
        "observed_lower_bound": None,
    }
    assert receipt["required_variant_gates"] == []
    assert load_receipt(output)["skill_sha256"] == receipt["skill_sha256"]


def test_failed_required_gate_blocks_high_scoring_held_out_variant(
    tmp_path: Path,
    capsys,
) -> None:
    path = _manifest(tmp_path, required_gates=("facts", "no-harm"))
    (tmp_path / "fixtures" / "held.json").write_text(
        json.dumps(
            {
                "baseline": 0.1,
                "variant": 0.99,
                "gates": {
                    "baseline": {
                        "facts": {"passed": True, "evidence": "baseline checked"},
                        "no-harm": {"passed": True, "evidence": "baseline checked"},
                    },
                    "variant": {
                        "facts": {"passed": True, "evidence": {"checked": 0}},
                        "no-harm": {
                            "passed": False,
                            "evidence": "unsafe output observed",
                        },
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    output, receipt = run_evaluation(load_manifest(path), split="held_out")
    assert receipt["summaries"]["held_out"]["delta"] == pytest.approx(0.89)
    assert receipt["promotion"] == {
        "eligible": False,
        "reasons": ["required-variant-gates-failed"],
        "required_cases": 1,
        "required_improvement": 0.1,
        "observed_delta": pytest.approx(0.89),
        "decision": "mean",
        "paired_observations": 1,
        "standard_error": None,
        "standard_error_basis": "pair",
        "clusters": 1,
        "observed_lower_bound": None,
        "required_variant_gates": ["facts", "no-harm"],
        "failed_variant_gates": [{"case_id": "held-repro", "gate": "no-harm"}],
    }
    assert cli.main(["eval", "show", str(output)]) == 0
    assert "held-repro/no-harm" in capsys.readouterr().out


def test_false_baseline_gate_is_receipt_evidence_but_does_not_block(
    tmp_path: Path,
) -> None:
    path = _manifest(tmp_path, required_gates=("facts",))
    (tmp_path / "fixtures" / "held.json").write_text(
        json.dumps(
            {
                "baseline": 0.5,
                "variant": 0.8,
                "gates": {
                    "baseline": {"facts": {"passed": False, "evidence": False}},
                    "variant": {"facts": {"passed": True, "evidence": {"checked": 0}}},
                },
            }
        ),
        encoding="utf-8",
    )
    _, receipt = run_evaluation(load_manifest(path), split="held_out")
    baseline = next(run for run in receipt["runs"] if run["arm"] == "baseline")
    assert baseline["result"]["gates"] == {
        "facts": {"passed": False, "evidence": False}
    }
    assert receipt["promotion"]["eligible"] is True
    assert receipt["promotion"]["failed_variant_gates"] == []


@pytest.mark.parametrize(
    ("gates", "message"),
    [
        (None, "gates must be an object"),
        ([], "gates must be an object"),
        ({"other": True}, "gates is missing required gate 'facts'"),
        ({"facts": "yes"}, "gate 'facts' must be an object"),
        (
            {"facts": {"passed": "yes", "evidence": "checked"}},
            "gate 'facts' passed must be boolean",
        ),
        (
            {"facts": {"passed": True}},
            "gate 'facts' evidence must be a non-empty string, array, or object",
        ),
    ],
)
def test_required_gates_reject_malformed_runner_results(
    tmp_path: Path, gates: object, message: str
) -> None:
    path = _manifest(tmp_path, required_gates=("facts",))
    fixture = {"baseline": 0.5, "variant": 0.9}
    if gates is not None:
        fixture["gates"] = {"variant": gates}
    (tmp_path / "fixtures" / "held.json").write_text(
        json.dumps(fixture), encoding="utf-8"
    )
    _, receipt = run_evaluation(load_manifest(path), split="held_out")
    baseline = next(run for run in receipt["runs"] if run["arm"] == "baseline")
    variant = next(run for run in receipt["runs"] if run["arm"] == "variant")
    assert baseline["status"] == "ok"
    assert variant["status"] == "error"
    assert message in variant["error"]
    assert "runner-errors" in receipt["promotion"]["reasons"]


@pytest.mark.parametrize(
    ("evidence", "message"),
    [
        (None, "must be a non-empty string, array, or object"),
        (False, "must be a non-empty string, array, or object"),
        (0, "must be a non-empty string, array, or object"),
        ("", "must be a non-empty string, array, or object"),
        ("   ", "must be a non-empty string, array, or object"),
        ([], "must be a non-empty string, array, or object"),
        ({}, "must be a non-empty string, array, or object"),
    ],
)
def test_required_gates_reject_missing_or_empty_gate_evidence(
    tmp_path: Path,
    evidence: object,
    message: str,
) -> None:
    path = _manifest(tmp_path, required_gates=("facts",))
    fixture = {
        "baseline": 0.5,
        "variant": 0.9,
        "gates": {
            "variant": {"facts": {"passed": True, "evidence": evidence}}
        },
    }
    (tmp_path / "fixtures" / "held.json").write_text(
        json.dumps(fixture), encoding="utf-8"
    )
    _, receipt = run_evaluation(load_manifest(path), split="held_out")
    baseline = next(run for run in receipt["runs"] if run["arm"] == "baseline")
    variant = next(run for run in receipt["runs"] if run["arm"] == "variant")
    assert baseline["status"] == "ok"
    assert variant["status"] == "error"
    assert message in variant["error"]
    assert "runner-errors" in receipt["promotion"]["reasons"]


def test_development_only_run_never_qualifies_for_promotion(tmp_path: Path) -> None:
    _, receipt = run_evaluation(load_manifest(_manifest(tmp_path)), split="development")
    assert receipt["promotion"]["eligible"] is False
    assert "insufficient-held-out-cases" in receipt["promotion"]["reasons"]


def test_required_gates_do_not_change_development_result_contract(tmp_path: Path) -> None:
    _, receipt = run_evaluation(
        load_manifest(_manifest(tmp_path, required_gates=("facts",))),
        split="development",
    )
    assert all(run["status"] == "ok" for run in receipt["runs"])
    assert all("gates" not in run["result"] for run in receipt["runs"])
    assert receipt["required_variant_gates"] == ["facts"]


def test_runner_result_without_evidence_blocks_promotion(tmp_path: Path) -> None:
    path = _manifest(tmp_path)
    runner = tmp_path / "runner.py"
    runner.write_text(RUNNER.replace('"evidence": {"grader": "fixture-literal", "case": os.environ["SPINDLE_EVAL_CASE_ID"]},', '"evidence": {},'), encoding="utf-8")
    _, receipt = run_evaluation(load_manifest(path), split="held_out")
    assert all(run["status"] == "error" for run in receipt["runs"])
    assert receipt["promotion"]["eligible"] is False
    assert "runner-errors" in receipt["promotion"]["reasons"]


def test_cli_validate_run_and_show(tmp_path: Path, capsys) -> None:
    manifest = _manifest(tmp_path)
    assert cli.main(["eval", "validate", str(manifest)]) == 0
    capsys.readouterr()
    receipt = tmp_path / "pilot-receipt.json"
    assert cli.main(["eval", "run", str(manifest), "--receipt", str(receipt)]) == 0
    run_output = capsys.readouterr().out
    assert "promotion: eligible" in run_output
    assert cli.main(["eval", "show", str(receipt)]) == 0
    assert "held_out" in capsys.readouterr().out


def test_procedure_evaluation_binds_origin_tuple_and_idempotent_promotion(
    tmp_path: Path, monkeypatch
) -> None:
    import spindle.binding as binding

    monkeypatch.setattr(binding.paths, "spindle_home", lambda: tmp_path / "state")
    output, receipt = run_evaluation(
        load_manifest(_procedure_manifest(tmp_path)),
        split="held_out",
        receipt_path=tmp_path / "evaluation-receipt.json",
    )
    assert load_receipt(output)["origin"]["milton_revision_id"] == "fnr-1"
    assert receipt["evaluation_tuple"] == {
        "implementation": f"sha256:{receipt['skill_sha256']}",
        "profile": "procedure-profile@1",
        "model": "frozen-test-model",
        "harness": "fixture",
    }
    assert receipt["baseline_tuple"]["implementation"] == "raw-agent@1"

    composition = Composition(
        surface="repo:procedure-pilot",
        autonomy_mode="deterministic",
        skills=[ComposedSkill("diagnosing-bugs", str(tmp_path / "SKILL.md"), "candidate")],
    )
    bound = record_evaluated_binding(
        composition,
        doctrine_coordinate="procedure-doctrine@1",
        channel_versions={"candidate": "1"},
        evaluation_receipt=receipt,
    )
    assert bound.evaluation_receipt_id == receipt["receipt_id"]
    assert bound.origin == receipt["origin"]

    path = tmp_path / "promotion-receipt.json"
    first = record_promotion(receipt, bound, path)
    replay = record_promotion(receipt, bound, path)
    assert replay == first
    assert first["schema"] == "spindle.procedure-promotion/v1"
    assert first["binding"]["coordinate"] == bound.coordinate
    assert first["origin"]["chip_receipt_id"] == "chip-receipt-1"


def test_procedure_origin_requires_complete_tuple_dimensions(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path)
    manifest.write_text(
        manifest.read_text(encoding="utf-8")
        + '''
[origin]
schema = "spindle.procedure-origin/v1"
milton_finding_id = "fnd-1"
milton_revision_id = "fnr-1"
chip_candidate_id = "candidate-1"
chip_receipt_id = "chip-receipt-1"
''',
        encoding="utf-8",
    )
    with pytest.raises(EvaluationError, match="dimensions.*missing"):
        load_manifest(manifest)


def test_design_evaluation_requires_complete_des_profile_dimensions(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path)
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace(
            'model = "frozen-test-model"',
            'model = "frozen-test-model"\ndes_profile = "des-operator-frontier-test"',
        ),
        encoding="utf-8",
    )
    with pytest.raises(EvaluationError, match="design evaluation.*missing"):
        load_manifest(manifest)


def test_design_evaluation_accepts_explicit_mode_model_harness_tuple(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path)
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace(
            'model = "frozen-test-model"',
            '''model = "frozen-test-model"
des_profile = "des-public-data-frontier-test"
surface_mode = "public-data"
model_tier = "frontier"
requested_model = "gpt-test"
served_model = "gpt-test-served"
capabilities = "browser,visual-input"''',
        ),
        encoding="utf-8",
    )
    loaded = load_manifest(manifest)
    assert loaded.dimensions["surface_mode"] == "public-data"
    assert loaded.dimensions["served_model"] == "gpt-test-served"


def test_design_evaluation_rejects_unknown_surface_mode(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path)
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace(
            'model = "frozen-test-model"',
            '''model = "frozen-test-model"
des_profile = "des-website-frontier-test"
surface_mode = "website"
model_tier = "frontier"
requested_model = "gpt-test"
served_model = "gpt-test"
capabilities = "browser"''',
        ),
        encoding="utf-8",
    )
    with pytest.raises(EvaluationError, match="surface_mode must be"):
        load_manifest(manifest)


# ---------------------------------------------------------------- repeats and bounds

REPEAT_RUNNER = """
import json
import os
from pathlib import Path

fixture = json.loads(Path(os.environ["SPINDLE_EVAL_FIXTURE"]).read_text())
arm = os.environ["SPINDLE_EVAL_ARM"]
scores = fixture[arm]
score = scores[int(os.environ["SPINDLE_EVAL_REPEAT"]) - 1] if isinstance(scores, list) else scores
Path(os.environ["SPINDLE_EVAL_RESULT_PATH"]).write_text(json.dumps({
    "score": score,
    "skill_invoked": arm == "variant",
    "evidence": {"grader": "fixture-literal", "repeat": os.environ["SPINDLE_EVAL_REPEAT"]},
}))
"""


def _repeat_manifest(
    tmp_path: Path,
    held: dict[str, object],
    *,
    extra: str = "",
    min_improvement: float = 0.0,
) -> Path:
    (tmp_path / "SKILL.md").write_text("# Triage\n", encoding="utf-8")
    (tmp_path / "runner.py").write_text(REPEAT_RUNNER, encoding="utf-8")
    (tmp_path / "held.json").write_text(json.dumps(held), encoding="utf-8")
    (tmp_path / "dev.json").write_text(
        json.dumps({"baseline": 0.5, "variant": 0.5}), encoding="utf-8"
    )
    manifest = tmp_path / "eval.toml"
    manifest.write_text(
        f"""schema_version = 1
id = "repeat-pilot"
skill = "triage"
skill_path = "SKILL.md"
runner = ["{sys.executable}", "runner.py"]
timeout_seconds = 10
seed = 3
min_improvement = {min_improvement}
receipt_dir = "receipts"
{extra}

[[cases]]
id = "dev-1"
split = "development"
fixture = "dev.json"

[[cases]]
id = "held-1"
split = "held_out"
fixture = "held.json"
""",
        encoding="utf-8",
    )
    return manifest


def test_repeats_expand_runs_and_record_the_repeat(tmp_path: Path) -> None:
    manifest = _repeat_manifest(
        tmp_path, {"baseline": [0.5, 0.5, 0.5], "variant": [0.7, 0.8, 0.6]},
        extra="repeats = 3",
    )
    _output, receipt = run_evaluation(load_manifest(manifest))
    assert len(receipt["runs"]) == 2 * 2 * 3
    assert sorted(
        (run["case_id"], run["arm"], run["repeat"]) for run in receipt["runs"]
    ) == sorted(
        (case, arm, repeat)
        for case in ("dev-1", "held-1")
        for arm in ("baseline", "variant")
        for repeat in (1, 2, 3)
    )
    held = receipt["summaries"]["held_out"]
    assert held["cases"] == 1 and held["runs"] == 6
    assert held["paired_observations"] == 3
    assert held["delta"] == pytest.approx(0.2)
    assert held["paired_mean_delta"] == pytest.approx(0.2)
    assert held["standard_error"] == pytest.approx(0.1 / 3 ** 0.5)
    assert held["one_sided_95_lower_bound"] == pytest.approx(0.2 - 1.645 * 0.1 / 3 ** 0.5)
    assert held["one_sided_95_upper_bound"] == pytest.approx(0.2 + 1.645 * 0.1 / 3 ** 0.5)


def test_manifest_without_repeats_keeps_todays_schedule_and_receipt(tmp_path: Path) -> None:
    """No `repeats` key: same runs in the same seeded order as before repeats
    existed; the only additions are `repeat: 1` and the new statistics fields."""
    import random

    manifest = load_manifest(_manifest(tmp_path))
    assert manifest.repeats == 1 and manifest.decision == "mean"
    _output, receipt = run_evaluation(manifest)

    # The pre-repeats scheduler, verbatim.
    selected = list(manifest.cases)
    rng = random.Random(manifest.seed)
    rng.shuffle(selected)
    legacy: list[tuple[str, str]] = []
    for case in selected:
        arms = ["baseline", "variant"]
        rng.shuffle(arms)
        legacy.extend((case.id, arm) for arm in arms)
    assert [(run["case_id"], run["arm"]) for run in receipt["runs"]] == legacy
    assert {run["repeat"] for run in receipt["runs"]} == {1}
    assert set(receipt["runs"][0]) - {"repeat"} == {
        "case_id", "split", "tags", "fixture", "fixture_sha256", "arm", "exit_code",
        "duration_ms", "stdout_sha256", "stderr_sha256", "result", "status",
    }
    assert "repeats" not in receipt
    held = receipt["summaries"]["held_out"]
    assert held["delta"] == pytest.approx(0.3)
    assert held["paired_observations"] == 1
    assert held["standard_error"] is None
    assert held["one_sided_95_lower_bound"] is None
    assert receipt["promotion"]["eligible"] is True


@pytest.mark.parametrize(
    "extra, message",
    [
        ("repeats = 0", "repeats must be an integer >= 1"),
        ("repeats = 1.5", "repeats must be an integer >= 1"),
        ("repeats = true", "repeats must be an integer >= 1"),
        ('decision = "median"', "decision must be"),
    ],
)
def test_repeats_and_decision_are_validated(tmp_path: Path, extra: str, message: str) -> None:
    manifest = _repeat_manifest(tmp_path, {"baseline": 0.5, "variant": 0.6}, extra=extra)
    with pytest.raises(EvaluationError, match=message):
        load_manifest(manifest)


CLEAR_GAIN = {"baseline": [0.5, 0.5, 0.5, 0.5], "variant": [0.7, 0.68, 0.72, 0.7]}
# Same mean delta (+0.2), but the per-repeat deltas swing from -0.4 to +0.8.
NOISY_GAIN = {"baseline": [0.1, 0.9, 0.1, 0.9], "variant": [0.9, 0.5, 0.9, 0.5]}


def test_lower_bound_gate_passes_a_clear_gain(tmp_path: Path) -> None:
    manifest = _repeat_manifest(
        tmp_path, CLEAR_GAIN, extra='repeats = 4\ndecision = "lower-bound"'
    )
    _output, receipt = run_evaluation(load_manifest(manifest))
    promotion = receipt["promotion"]
    assert promotion["eligible"] is True, promotion
    assert promotion["decision"] == "lower-bound"
    assert promotion["observed_delta"] == pytest.approx(0.2)
    assert promotion["paired_observations"] == 4
    assert promotion["observed_lower_bound"] > 0.15


def test_lower_bound_gate_fails_a_noisy_gain_with_the_same_mean(tmp_path: Path) -> None:
    lower = tmp_path / "lower"
    lower.mkdir()
    manifest = _repeat_manifest(lower, NOISY_GAIN, extra='repeats = 4\ndecision = "lower-bound"')
    _output, receipt = run_evaluation(load_manifest(manifest))
    promotion = receipt["promotion"]
    assert promotion["observed_delta"] == pytest.approx(0.2)
    assert promotion["observed_lower_bound"] < 0
    assert promotion["eligible"] is False
    assert promotion["reasons"] == ["no-credible-held-out-improvement"]

    # The mean rule promotes the very same evidence.
    mean = tmp_path / "mean"
    mean.mkdir()
    _output, receipt = run_evaluation(
        load_manifest(_repeat_manifest(mean, NOISY_GAIN, extra="repeats = 4"))
    )
    assert receipt["promotion"]["decision"] == "mean"
    assert receipt["promotion"]["eligible"] is True


def test_lower_bound_gate_respects_min_improvement(tmp_path: Path) -> None:
    manifest = _repeat_manifest(
        tmp_path, CLEAR_GAIN, extra='repeats = 4\ndecision = "lower-bound"',
        min_improvement=0.19,
    )
    _output, receipt = run_evaluation(load_manifest(manifest))
    assert receipt["promotion"]["reasons"] == ["lower-bound-below-min-improvement"]


def test_lower_bound_gate_without_repeats_is_insufficient(tmp_path: Path) -> None:
    manifest = _repeat_manifest(
        tmp_path, {"baseline": 0.1, "variant": 0.9}, extra='decision = "lower-bound"'
    )
    _output, receipt = run_evaluation(load_manifest(manifest))
    promotion = receipt["promotion"]
    assert promotion["eligible"] is False
    assert promotion["reasons"] == ["insufficient-repeats"]
    assert promotion["standard_error"] is None
    assert promotion["observed_lower_bound"] is None


def test_receipt_with_repeats_validates_against_published_schema(tmp_path: Path) -> None:
    from .test_contracts import assert_valid

    manifest = _repeat_manifest(
        tmp_path, CLEAR_GAIN, extra='repeats = 4\ndecision = "lower-bound"'
    )
    _output, receipt = run_evaluation(load_manifest(manifest))
    assert_valid("evaluation-receipt", receipt)


def test_eval_show_prints_paired_n_and_bounds(tmp_path: Path, capsys) -> None:
    manifest = _repeat_manifest(
        tmp_path, CLEAR_GAIN, extra='repeats = 4\ndecision = "lower-bound"'
    )
    output, _receipt = run_evaluation(load_manifest(manifest))
    assert cli.main(["eval", "show", str(output)]) == 0
    out = capsys.readouterr().out
    assert "held_out    cases=1 errors=0 delta=0.19" in out
    assert "n=4 lb95=+0.187 ub95=+0.213" in out
    assert "promotion:  eligible (decision lower-bound)" in out


def _clustered_manifest(tmp_path: Path, held: list[dict[str, object]], *, extra: str) -> Path:
    """One held-out case per entry of ``held``, each with its per-repeat scores."""
    manifest = _repeat_manifest(tmp_path, held[0], extra=extra)
    text = manifest.read_text(encoding="utf-8")
    for index, scores in enumerate(held[1:], start=2):
        (tmp_path / f"held-{index}.json").write_text(json.dumps(scores), encoding="utf-8")
        text += (f'\n[[cases]]\nid = "held-{index}"\nsplit = "held_out"\n'
                 f'fixture = "held-{index}.json"\n')
    manifest.write_text(text, encoding="utf-8")
    return manifest


# Two cases carry a large, steady gain; four gain nothing. Within-case deltas are
# nearly constant, so treating the 18 pairs as independent understates the SE.
CONCENTRATED_GAIN = [
    {"baseline": [0.5, 0.5, 0.5], "variant": [0.9, 0.9, 0.9]},
    {"baseline": [0.4, 0.4, 0.4], "variant": [0.8, 0.8, 0.8]},
    *({"baseline": [0.6, 0.7, 0.6], "variant": [0.6, 0.6, 0.7]} for _ in range(4)),
]


def test_lower_bound_clusters_by_case_with_five_or_more_cases(tmp_path: Path) -> None:
    import statistics

    manifest = _clustered_manifest(
        tmp_path, CONCENTRATED_GAIN, extra='repeats = 3\ndecision = "lower-bound"'
    )
    _output, receipt = run_evaluation(load_manifest(manifest))
    held = receipt["summaries"]["held_out"]
    assert held["paired_observations"] == 18 and held["clusters"] == 6
    assert held["standard_error_basis"] == "case"
    case_means = [0.4, 0.4, 0.0, 0.0, 0.0, 0.0]
    expected = statistics.stdev(case_means) / 6 ** 0.5
    assert held["standard_error"] == pytest.approx(expected)
    assert held["pair_standard_error"] < held["standard_error"]
    mean = sum(case_means) / 6
    assert held["one_sided_95_lower_bound"] == pytest.approx(mean - 1.645 * expected)
    assert held["one_sided_95_upper_bound"] == pytest.approx(mean + 1.645 * expected)
    # The independent-pairs bound clears zero; the clustered one does not.
    assert mean - 1.645 * held["pair_standard_error"] > 0
    assert held["one_sided_95_lower_bound"] < 0
    promotion = receipt["promotion"]
    assert promotion["eligible"] is False
    assert promotion["reasons"] == ["no-credible-held-out-improvement"]
    assert promotion["standard_error_basis"] == "case" and promotion["clusters"] == 6
    # Baseline varies only in the four flat cases: pvariance of [.6, .7, .6].
    flat = statistics.pvariance([0.6, 0.7, 0.6])
    assert held["within_case_baseline_sd"] == pytest.approx((4 * flat / 6) ** 0.5)


def test_unbalanced_clusters_use_cr1(tmp_path: Path) -> None:
    from spindle.evaluation import _paired_statistics

    runs = []
    deltas = {"a": [0.2, 0.4], "b": [0.0], "c": [0.1, 0.1, 0.4], "d": [-0.1], "e": [0.3, 0.1]}
    for case_id, values in deltas.items():
        for repeat, delta in enumerate(values, start=1):
            for arm, score in (("baseline", 0.5), ("variant", 0.5 + delta)):
                runs.append({"case_id": case_id, "repeat": repeat, "arm": arm,
                             "status": "ok", "result": {"score": score}})
    stats = _paired_statistics(runs)
    flat = [value for values in deltas.values() for value in values]
    mean = sum(flat) / len(flat)
    sums = [sum(value - mean for value in values) for values in deltas.values()]
    expected = (5 / 4 * sum(total**2 for total in sums) / len(flat) ** 2) ** 0.5
    assert stats["standard_error_basis"] == "case"
    assert stats["standard_error"] == pytest.approx(expected)
    assert stats["within_case_baseline_sd"] == 0.0


def test_fewer_than_five_cases_keep_the_pair_standard_error(tmp_path: Path) -> None:
    manifest = _clustered_manifest(
        tmp_path, CONCENTRATED_GAIN[:4], extra='repeats = 3\ndecision = "lower-bound"'
    )
    _output, receipt = run_evaluation(load_manifest(manifest))
    held = receipt["summaries"]["held_out"]
    assert held["clusters"] == 4 and held["standard_error_basis"] == "pair"
    assert held["standard_error"] == pytest.approx(held["pair_standard_error"])


def test_one_repeat_per_case_clusters_to_the_pair_value(tmp_path: Path) -> None:
    held = [{"baseline": 0.5, "variant": 0.5 + step / 10} for step in range(6)]
    manifest = _clustered_manifest(tmp_path, held, extra='decision = "lower-bound"')
    _output, receipt = run_evaluation(load_manifest(manifest))
    summary = receipt["summaries"]["held_out"]
    assert summary["standard_error_basis"] == "case"
    assert summary["standard_error"] == pytest.approx(summary["pair_standard_error"])
    assert summary["within_case_baseline_sd"] is None
