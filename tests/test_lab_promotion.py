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
Path(os.environ["SPINDLE_EVAL_RESULT_PATH"]).write_text(json.dumps({
    "score": fixture[arm], "skill_invoked": arm == "variant",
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


def _eval(root: Path, name: str, skill_md: Path, cases: dict[str, tuple[str, float, float]]
          ) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "runner.py").write_text(RUNNER, "utf-8")
    lines = [
        "schema_version = 1", f'id = "{name}"', 'skill = "review"',
        f'skill_path = "{skill_md}"', f'runner = ["{sys.executable}", "runner.py"]',
        "timeout_seconds = 20", "seed = 7", "min_held_out_cases = 1",
        'receipt_dir = "receipts"', "",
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
               house_rules: list[str] | None = None) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    (repo / ".git").mkdir(exist_ok=True)
    skill = tmp_path / "candidate" / "review"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: review\ndescription: Review migrations.\n---\n\nCheck rollback.\n", "utf-8")
    evaluation = _eval(tmp_path / "evals", "review-held", skill / "SKILL.md", {
        "dev-1": ("development", 0.5, 0.6), "held-1": ("held_out", 0.4, held_variant),
    })
    extra = ""
    if regression is not None:
        reg = _eval(tmp_path / "regression", "review-regression", skill / "SKILL.md",
                    regression)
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
                 "--json"]) == 0
    reverted = _record(capsys)
    assert reverted["status"] == "reverted"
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
