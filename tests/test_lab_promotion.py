"""Automated blend promotion: held-out gate, control-plane lease, regression rollback,
boundary house rules, revert, and the published promotion record."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from spindle import promotion, tools
from spindle.cli import main
from spindle.lifecycle import read_surface_lock, surface_id

from .test_contracts import assert_valid

RUNNER = '''
import json, os
from pathlib import Path
fixture = json.loads(Path(os.environ["SPINDLE_EVAL_FIXTURE"]).read_text())
arm = os.environ["SPINDLE_EVAL_ARM"]
score = fixture[arm]
if isinstance(score, list):
    score = score[int(os.environ["SPINDLE_EVAL_REPEAT"]) - 1]
Path(os.environ["SPINDLE_EVAL_RESULT_PATH"]).write_text(json.dumps({
    "score": score, "skill_invoked": arm == "variant",
    "evidence": {"grader": "fixture-literal"},
}))
'''


def _isolate(tmp_path, monkeypatch, *, house_rules: str | None = None):
    monkeypatch.setenv("SPINDLE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.delenv("SPINDLE_CTL", raising=False)
    monkeypatch.delenv("SPINDLE_HOUSE_DIR", raising=False)
    if house_rules is not None:
        house = tmp_path / "house"
        house.mkdir()
        (house / "RULES.md").write_text("# House\n\n- [W1] Keep moving.\n", "utf-8")
        (house / "house.toml").write_text(
            'schema = "spindle.house/v1"\nversion = "0.1.0"\n', "utf-8")
        (house / "rules.toml").write_text(house_rules, "utf-8")
        monkeypatch.setenv("SPINDLE_HOUSE_DIR", str(house))


def _eval(root: Path, name: str, skill_md: Path, cases: dict[str, tuple[str, float, float]],
          extra: tuple[str, ...] = ()) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "runner.py").write_text(RUNNER, "utf-8")
    lines = [
        "schema_version = 1", f'id = "{name}"', 'skill = "review"',
        f'skill_path = "{skill_md}"', f'runner = ["{sys.executable}", "runner.py"]',
        "timeout_seconds = 20", "seed = 7", "min_held_out_cases = 1",
        'receipt_dir = "receipts"', *extra, "",
    ]
    for case_id, (split, baseline, variant) in cases.items():
        fixture = root / f"{case_id}.json"
        fixture.write_text(json.dumps({"baseline": baseline, "variant": variant}), "utf-8")
        lines += ["[[cases]]", f'id = "{case_id}"', f'split = "{split}"',
                  f'fixture = "{fixture.name}"', ""]
    manifest = root / f"{name}.toml"
    manifest.write_text("\n".join(lines), "utf-8")
    return manifest


def _candidate(tmp_path: Path, *, held_variant: float = 0.9, regression: dict | None = None,
               house_rules: list[str] | None = None, eval_extra: tuple[str, ...] = (),
               held: tuple | None = None) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    (repo / ".git").mkdir(exist_ok=True)
    skill = tmp_path / "candidate" / "review"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: review\ndescription: Review migrations.\n---\n\nCheck rollback.\n", "utf-8")
    evaluation = _eval(tmp_path / "evals", "review-held", skill / "SKILL.md", {
        "dev-1": ("development", 0.5, 0.6),
        "held-1": held or ("held_out", 0.4, held_variant),
    }, eval_extra)
    extra = ""
    if regression is not None:
        reg = _eval(tmp_path / "regression", "review-regression", skill / "SKILL.md",
                    regression, eval_extra)
        extra += f'regression = "{reg}"\n'
    if house_rules is not None:
        extra += f"house_rules = {json.dumps(house_rules)}\n"
    path = tmp_path / "candidate.toml"
    path.write_text(
        'schema = "spindle.blend-candidate/v1"\n'
        'id = "review-blend"\n'
        'description = "Add a migration review skill"\n'
        f'skill = "{skill}"\n'
        'harness = "codex"\n'
        'task_type = "review"\n'
        f'repo = "{repo}"\n'
        f'eval = "{evaluation}"\n'
        'until = "2h"\n' + extra,
        "utf-8",
    )
    return path


def _record(capsys) -> dict:
    return json.loads(capsys.readouterr().out)


def test_promote_passes_leases_and_records_a_revertable_promotion(tmp_path, monkeypatch, capsys):
    _isolate(tmp_path, monkeypatch, house_rules=RULES)
    candidate = _candidate(tmp_path)
    assert main(["lab", "promote", str(candidate), "--json"]) == 0
    out = _record(capsys)
    record = out["record"]
    assert record["status"] == "promoted"
    assert record["evaluation"]["eligible"] is True
    assert record["evaluation"]["split"] == "held_out"
    assert record["control_plane"]["via"] == "lease"
    lease_id = record["control_plane"]["lease_id"]
    assert record["revert"] == f"spindle lab revert {record['promotion_id']}"
    assert record["revert_control_plane"].startswith(f"spindle release {lease_id} --repo ")
    assert record["regression"]["passed"] is True
    assert record["regression"]["surface"]["passed"] is True
    blend = record["candidate"]["blend"]
    assert blend["overlays"][-1]["name"] == "candidate:review-blend"
    assert blend["eval_gate"]["receipt_id"] == record["evaluation"]["receipt_id"]
    assert blend["digest"] != record["incumbent"]["blend_digest"]
    assert [event["event"] for event in record["history"]] == [
        "started", "evaluated", "promoted", "regression-check"]
    path = Path(out["record_path"])
    assert path.parent == tmp_path / "state" / "promotions"
    on_disk = json.loads(path.read_text())
    assert on_disk == record
    assert_valid("promotion-record", on_disk)
    lock = read_surface_lock(surface_id(tmp_path / "repo", "codex"))
    assert lock is not None and lease_id in lock.lease_ids

    assert main(["lab", "promotions", "--json"]) == 0
    assert [item["promotion_id"] for item in _record(capsys)] == [record["promotion_id"]]

    assert main(["lab", "revert", record["promotion_id"], "--reason", "second read",
                 "--actor", "bram", "--json"]) == 0
    reverted = _record(capsys)
    assert reverted["status"] == "reverted"
    assert reverted["rollback"]["actor"] == "bram"
    assert reverted["rollback"]["automatic"] is False
    assert reverted["rollback"]["exit_code"] == 0
    assert_valid("promotion-record", reverted)
    lock = read_surface_lock(surface_id(tmp_path / "repo", "codex"))
    assert lock is None or lease_id not in lock.lease_ids
    # a reverted promotion cannot be reverted twice
    assert main(["lab", "revert", record["promotion_id"], "--reason", "again"]) == 2


def test_ineligible_candidate_is_rejected_without_touching_the_surface(
        tmp_path, monkeypatch, capsys):
    _isolate(tmp_path, monkeypatch)
    candidate = _candidate(tmp_path, held_variant=0.2)
    assert main(["lab", "promote", str(candidate), "--json"]) == 1
    record = _record(capsys)["record"]
    assert record["status"] == "rejected"
    assert record["decision"]["action"] == "reject"
    assert "no-held-out-improvement" in record["decision"]["reasons"]
    assert record["control_plane"] is None and record["revert"] is None
    assert_valid("promotion-record", record)
    assert read_surface_lock(surface_id(tmp_path / "repo", "codex")) is None


def test_regression_after_promotion_rolls_back_automatically(tmp_path, monkeypatch, capsys):
    _isolate(tmp_path, monkeypatch)
    candidate = _candidate(tmp_path, regression={
        "other-task": ("development", 0.8, 0.3), "held-1": ("held_out", 0.4, 0.9)})
    assert main(["lab", "promote", str(candidate), "--json"]) == 4
    record = _record(capsys)["record"]
    assert record["status"] == "rolled-back"
    assert record["promoted_at"] is not None
    assert record["regression"]["passed"] is False
    assert any("development: variant below incumbent" in reason
               for reason in record["regression"]["reasons"])
    rollback = record["rollback"]
    assert rollback["automatic"] is True and rollback["exit_code"] == 0
    assert rollback["command"] == record["revert_control_plane"]
    assert [event["event"] for event in record["history"]][-2:] == [
        "regression-check", "rolled-back"]
    assert_valid("promotion-record", record)
    lease_id = record["control_plane"]["lease_id"]
    lock = read_surface_lock(surface_id(tmp_path / "repo", "codex"))
    assert lock is None or lease_id not in lock.lease_ids


def test_max_regression_tolerates_a_small_drop(tmp_path, monkeypatch, capsys):
    _isolate(tmp_path, monkeypatch)
    candidate = _candidate(tmp_path, regression={
        "other-task": ("development", 0.80, 0.78), "held-1": ("held_out", 0.4, 0.9)})
    with candidate.open("a", encoding="utf-8") as stream:
        stream.write("max_regression = 0.05\n")
    assert main(["lab", "promote", str(candidate), "--json"]) == 0
    assert _record(capsys)["record"]["status"] == "promoted"


LOWER_BOUND = ("repeats = 4", 'decision = "lower-bound"')
# Mean drop of 0.2 on development, but the per-repeat deltas swing +0.4/-0.8:
# not credibly worse, so a lower-bound regression check keeps the promotion.
NOISY_DROP = ("development", [0.2, 0.9, 0.2, 0.9], [0.6, 0.1, 0.6, 0.1])
# A steady drop of about 0.5: credibly worse under either rule.
STEADY_DROP = ("development", [0.8, 0.8, 0.8, 0.8], [0.3, 0.32, 0.28, 0.3])
CLEAR_HELD = ("held_out", [0.4, 0.4, 0.4, 0.4], [0.9, 0.88, 0.92, 0.9])


def test_lower_bound_promotion_keeps_a_noisy_regression(tmp_path, monkeypatch, capsys):
    _isolate(tmp_path, monkeypatch)
    candidate = _candidate(tmp_path, held=CLEAR_HELD, eval_extra=LOWER_BOUND, regression={
        "other-task": NOISY_DROP, "held-1": CLEAR_HELD})
    assert main(["lab", "promote", str(candidate), "--json"]) == 0
    record = _record(capsys)["record"]
    assert record["status"] == "promoted"
    assert record["decision"]["reasons"] == ["held-out-lower-bound-improvement"]
    assert record["evaluation"]["decision"] == "lower-bound"
    assert record["evaluation"]["paired_observations"] == 4
    assert record["evaluation"]["observed_lower_bound"] > 0.4
    assert "n=4, 95% lower bound +0.4" in record["evidence"]
    assert "decision lower-bound" in record["evidence"]
    assert record["regression"]["passed"] is True
    assert record["regression"]["decision"] == "lower-bound"
    development = record["regression"]["summaries"]["development"]
    assert development["delta"] == pytest.approx(-0.2)
    assert development["one_sided_95_upper_bound"] > 0
    assert_valid("promotion-record", record)
    assert main(["lab", "promotions"]) == 0
    assert "evidence: held-out delta +0.500 [n=4, 95% lower bound" in capsys.readouterr().out


def test_lower_bound_promotion_rolls_back_a_credible_regression(tmp_path, monkeypatch, capsys):
    _isolate(tmp_path, monkeypatch)
    candidate = _candidate(tmp_path, held=CLEAR_HELD, eval_extra=LOWER_BOUND, regression={
        "other-task": STEADY_DROP, "held-1": CLEAR_HELD})
    assert main(["lab", "promote", str(candidate), "--json"]) == 4
    record = _record(capsys)["record"]
    assert record["status"] == "rolled-back"
    assert any("development: variant credibly below incumbent" in reason
               and "95% upper bound" in reason
               for reason in record["regression"]["reasons"]), record["regression"]
    assert_valid("promotion-record", record)


def _summary(delta, upper=None, n=1):
    return {"runs": 2 * n, "errors": 0, "delta": delta, "paired_observations": n,
            "one_sided_95_upper_bound": upper}


@pytest.mark.parametrize("decision", [None, "mean"])
def test_regression_verdict_mean_rule_flags_any_mean_drop(decision):
    receipt = {"promotion": {"decision": decision} if decision else {},
               "summaries": {"development": _summary(-0.2, upper=0.1, n=4)}}
    verdict = promotion.regression_verdict(receipt, 0.05)
    assert verdict["passed"] is False
    assert verdict["reasons"] == ["development: variant below incumbent by 0.200"]


def test_regression_verdict_lower_bound_flags_only_a_credible_drop():
    noisy = {"promotion": {"decision": "lower-bound"},
             "summaries": {"development": _summary(-0.2, upper=0.1, n=4)}}
    assert promotion.regression_verdict(noisy, 0.05) == {"passed": True, "reasons": []}
    credible = {"promotion": {"decision": "lower-bound"},
                "summaries": {"development": _summary(-0.2, upper=-0.1, n=4)}}
    verdict = promotion.regression_verdict(credible, 0.05)
    assert verdict["passed"] is False
    assert verdict["reasons"] == [
        "development: variant credibly below incumbent (mean delta -0.200, "
        "95% upper bound -0.100 < -0.050, n=4)"]
    # within max_regression: the upper bound must clear -max_regression
    assert promotion.regression_verdict(credible, 0.15)["passed"] is True


def test_regression_verdict_lower_bound_without_a_bound_uses_the_mean_rule():
    receipt = {"promotion": {"decision": "lower-bound"},
               "summaries": {"development": _summary(-0.2, upper=None, n=1)}}
    verdict = promotion.regression_verdict(receipt, 0.05)
    assert verdict["passed"] is False
    assert "fewer than 2 pairs: mean rule" in verdict["reasons"][0]


RULES = '''schema = "spindle-house.rules/v1"
[[rule]]
id = "W1"
tag = "guidance"
owner = "driver"
[[rule]]
id = "T4"
tag = "boundary"
owner = "owner-person"
'''


def test_boundary_house_rule_is_held_for_its_named_approver(tmp_path, monkeypatch, capsys):
    _isolate(tmp_path, monkeypatch, house_rules=RULES)
    candidate = _candidate(tmp_path, house_rules=["W1", "T4"])
    assert main(["lab", "promote", str(candidate), "--json"]) == 3
    out = _record(capsys)
    record = out["record"]
    assert record["status"] == "held-for-approver"
    assert record["house_rules"]["boundary"] == [
        {"rule": "T4", "tag": "boundary", "approver": "owner-person"}]
    assert record["decision"]["approver"] == "owner-person"
    assert record["evaluation"] is None and record["control_plane"] is None
    assert record["incumbent"]["blend_digest"].startswith("sha256:")
    assert_valid("promotion-record", record)
    assert Path(out["record_path"]).is_file()
    assert read_surface_lock(surface_id(tmp_path / "repo", "codex")) is None


def test_guidance_rules_proceed_and_unknown_rules_are_held(tmp_path, monkeypatch, capsys):
    _isolate(tmp_path, monkeypatch, house_rules=RULES)
    tags = promotion.house_rule_tags(tmp_path / "house")
    assert promotion.boundary_findings(["W1"], tags) == []
    assert promotion.boundary_findings(["Z9"], tags)[0]["tag"] == "unknown"
    promotion.assert_ablatable(["W1"], tmp_path / "house")
    with pytest.raises(promotion.PromotionError, match="never ablated"):
        promotion.assert_ablatable(["T4"], tmp_path / "house")
    candidate = _candidate(tmp_path, house_rules=["W1"])
    assert main(["lab", "promote", str(candidate), "--dry-run", "--json"]) == 0
    record = _record(capsys)["record"]
    assert record["status"] == "dry-run" and record["house_rules"]["boundary"] == []
    assert not (tmp_path / "state" / "promotions").exists()


def test_eval_must_measure_the_candidate_bytes(tmp_path, monkeypatch, capsys):
    _isolate(tmp_path, monkeypatch)
    candidate = _candidate(tmp_path)
    other = tmp_path / "other" / "SKILL.md"
    other.parent.mkdir()
    other.write_text("---\nname: other\ndescription: x\n---\n", "utf-8")
    manifest = tmp_path / "evals" / "review-held.toml"
    text = manifest.read_text()
    manifest.write_text(text.replace(str(tmp_path / "candidate" / "review" / "SKILL.md"),
                                     str(other)))
    assert main(["lab", "promote", str(candidate)]) == 2
    assert "candidate's SKILL.md" in capsys.readouterr().err


def test_failed_control_plane_step_is_recorded(tmp_path, monkeypatch, capsys):
    _isolate(tmp_path, monkeypatch)
    candidate = _candidate(tmp_path)
    monkeypatch.setenv("SPINDLE_CTL", f"{sys.executable} -c 'import sys; sys.exit(9)'")
    assert main(["lab", "promote", str(candidate), "--json"]) == 5
    record = _record(capsys)["record"]
    assert record["status"] == "failed"
    assert record["control_plane"]["exit_code"] == 9
    assert record["revert"] is None
    assert_valid("promotion-record", record)


def test_candidate_validation(tmp_path):
    bad = tmp_path / "c.toml"
    bad.write_text('schema = "spindle.blend-candidate/v1"\nid = "x"\nsurprise = 1\n')
    with pytest.raises(promotion.PromotionError, match="unknown candidate key"):
        promotion.load_candidate(bad)
    bad.write_text('schema = "nope"\n')
    with pytest.raises(promotion.PromotionError, match="schema"):
        promotion.load_candidate(bad)


def test_spindle_lab_accepts_lab_subcommands_without_the_lab_word(capsys):
    with pytest.raises(SystemExit) as exc:
        tools.lab_main(["promote", "--help"])
    assert exc.value.code == 0
    assert "lab promote" in capsys.readouterr().out


def test_regression_verdict_names_a_case_clustered_bound():
    summary = dict(_summary(-0.2, upper=-0.1, n=18), standard_error_basis="case", clusters=6)
    receipt = {"promotion": {"decision": "lower-bound"}, "summaries": {"development": summary}}
    assert promotion.regression_verdict(receipt, 0.05)["reasons"] == [
        "development: variant credibly below incumbent (mean delta -0.200, "
        "95% upper bound -0.100 < -0.050, n=18, clustered by case over 6)"]
