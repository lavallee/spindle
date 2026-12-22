"""Route substitution: non-inferior quality plus a real cost saving."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from spindle import route_qualification as rq
from spindle.cli import main

COORDINATES = {
    "candidate": {
        "route": "opencode:cheap",
        "model": "cheap-1",
        "harness": "opencode",
        "harness_build": "2.2.5",
    },
    "reference": {
        "route": "claude-cli:strong",
        "model": "strong-1",
        "harness": "claude-cli",
        "harness_build": "9.9",
    },
}


def _plan(tmp_path: Path, *, cases: int = 60, **overrides) -> Path:
    fields = {
        "id": "coding-routine-cheap",
        "task_class": "coding-routine",
        "repeats": 1,
        "acceptance_margin": 0.10,
        "false_accept_margin": 0.10,
        "cost_basis": "cash_usd",
        "min_cost_reduction": 0.2,
        **overrides,
    }
    lines = [f'schema = "{rq.PLAN_SCHEMA}"']
    lines += [f"{key} = {json.dumps(value)}" for key, value in fields.items() if value is not None]
    for arm, coordinate in COORDINATES.items():
        lines.append(f"[{arm}]")
        lines += [f'{key} = "{value}"' for key, value in coordinate.items()]
    for index in range(cases):
        lines += ["[[cases]]", f'id = "c{index:03}"', 'split = "held_out"']
    path = tmp_path / "plan.toml"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _row(case: int, arm: str, *, repeat: int = 1, **overrides) -> dict:
    cost = 0.01 if arm == "candidate" else 0.10
    return {
        "case_id": f"c{case:03}",
        "repeat": repeat,
        "arm": arm,
        "accepted": True,
        "gate_passed": True,
        "costs": {"cash_usd": cost + case * 0.0001, "notional_usd": None, "quota": {}},
        "coordinate": COORDINATES[arm],
        "observed_at": "2026-12-20T12:00:00+00:00",
        "evidence": f"job-{case}-{arm}-{repeat}",
        **overrides,
    }


def _rows(cases: int = 60, *, repeats: int = 1) -> list[dict]:
    return [
        _row(case, arm, repeat=repeat)
        for case in range(cases)
        for repeat in range(1, repeats + 1)
        for arm in rq.ARMS
    ]


def _write(tmp_path: Path, rows: list[dict]) -> Path:
    path = tmp_path / "observations.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def _decide(tmp_path: Path, rows: list[dict], **plan) -> dict:
    loaded = rq.load_plan(_plan(tmp_path, **plan))
    return rq.decide(loaded, rq.load_observations(_write(tmp_path, rows), loaded))


def test_equal_quality_and_lower_cost_qualifies(tmp_path):
    decision = _decide(tmp_path, _rows())
    assert decision["qualified"], decision["reasons"]
    assert decision["cost"]["one_sided_95_upper_bound"] < 0.8
    assert decision["expires_at"] == "2026-12-27T12:00:00+00:00"


def test_flawless_small_cohort_does_not_prove_a_tight_margin(tmp_path):
    # Every pair ties, so the plain normal bound is exactly 0 and proves anything.
    decision = _decide(tmp_path, _rows(24), cases=24)
    assert decision["acceptance"]["unadjusted"]["one_sided_95_lower_bound"] == 0
    assert decision["acceptance"]["one_sided_95_lower_bound"] == pytest.approx(-0.1173, abs=1e-4)
    assert not decision["qualified"]
    assert "acceptance-not-non-inferior" in decision["reasons"]


def test_repeats_do_not_count_as_extra_cases(tmp_path):
    once = _decide(tmp_path, _rows(24), cases=24)
    thrice = _decide(tmp_path, _rows(24, repeats=3), cases=24, repeats=3)
    key = "one_sided_95_lower_bound"
    assert once["acceptance"][key] == thrice["acceptance"][key]


def test_false_accepts_block_even_when_acceptance_holds(tmp_path):
    rows = _rows()
    # Equal acceptance, but only the candidate's failures slip past the gate.
    for row in rows:
        if row["case_id"] in {"c000", "c001", "c002", "c003", "c004"}:
            row["accepted"] = False
            row["gate_passed"] = row["arm"] == "candidate"
    decision = _decide(tmp_path, rows)
    assert decision["acceptance"]["non_inferior"]
    assert decision["reasons"] == ["false-accepts-not-non-inferior"]
    assert decision["arms"]["candidate"]["false_accepts"] == 5


def test_unknown_gate_outcome_blocks_only_when_it_could_hide_a_false_accept(tmp_path):
    rows = _rows()
    rows[0]["gate_passed"] = None
    assert _decide(tmp_path, rows)["qualified"]
    rows[0]["accepted"] = False
    assert _decide(tmp_path, rows)["reasons"] == ["gate-outcome-unknown"]


def test_unknown_cost_is_not_zero(tmp_path):
    rows = _rows()
    rows[0]["costs"]["cash_usd"] = None
    decision = _decide(tmp_path, rows)
    assert decision["reasons"] == ["cost-unknown"]
    assert decision["arms"]["candidate"]["costs"]["cash_usd"]["per_accepted"] is None


def test_zero_cash_on_both_arms_is_not_a_saving(tmp_path):
    rows = _rows()
    for row in rows:
        row["costs"]["cash_usd"] = 0
    assert _decide(tmp_path, rows)["reasons"] == ["cost-not-comparable"]


def test_cost_saving_must_clear_the_declared_reduction(tmp_path):
    rows = _rows()
    for row in rows:
        row["costs"]["cash_usd"] = 0.09 if row["arm"] == "candidate" else 0.10
    assert _decide(tmp_path, rows)["reasons"] == ["cost-not-superior"]
    assert _decide(tmp_path, rows, min_cost_reduction=0.05)["qualified"]


def test_unavailable_route_counts_as_not_accepted(tmp_path):
    rows = _rows()
    for row in rows:
        if row["arm"] == "candidate" and row["case_id"] < "c006":
            row.update(accepted=False, gate_passed=False, unavailable=True)
    decision = _decide(tmp_path, rows)
    assert "acceptance-not-non-inferior" in decision["reasons"]
    assert decision["arms"]["candidate"]["unavailable"] == 6


def test_missing_pair_and_drifted_coordinate_block(tmp_path):
    rows = _rows()
    rows[1]["coordinate"] = {**COORDINATES["reference"], "harness_build": "10.0"}
    decision = _decide(tmp_path, rows[:-1])
    assert decision["reasons"] == ["incomplete-held-out-pairs", "coordinate-mismatch"]
    assert decision["complete_cases"] == 59


def test_no_complete_pairs_is_a_refusal_not_a_crash(tmp_path):
    decision = _decide(tmp_path, [_row(0, "candidate")])
    assert not decision["qualified"]
    assert "cost-not-comparable" in decision["reasons"]


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"acceptance_margin": None}, "acceptance_margin is required"),
        ({"false_accept_margin": 0}, "false_accept_margin is required"),
        ({"min_held_out_cases": 6}, "at least 24"),
        ({"cost_basis": "dollars"}, "cost_basis must be"),
        ({"margin": 0.1}, "unknown plan keys: margin"),
    ],
)
def test_plan_rejects_undeclared_or_weakened_rules(tmp_path, overrides, message):
    with pytest.raises(rq.RouteQualificationError, match=message):
        rq.load_plan(_plan(tmp_path, **overrides))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"case_id": "other"}, "not in the plan"),
        ({"accepted": 1}, "accepted must be"),
        ({"unavailable": True}, "unavailable must be"),
        ({"evidence": ""}, "evidence must name"),
        ({"observed_at": "2026-12-20T12:00:00"}, "UTC offset"),
        ({"costs": {"cash_usd": -1}}, "non-negative or null"),
        ({"costs": {"usd": 1}}, "costs may hold"),
    ],
)
def test_observation_errors_name_the_line(tmp_path, change, message):
    plan = rq.load_plan(_plan(tmp_path))
    path = _write(tmp_path, [_row(0, "candidate"), _row(0, "reference", **change)])
    with pytest.raises(rq.RouteQualificationError, match=f"line 2: .*{message}"):
        rq.load_observations(path, plan)


def test_duplicate_observation_is_rejected(tmp_path):
    plan = rq.load_plan(_plan(tmp_path))
    path = _write(tmp_path, [_row(0, "candidate"), _row(0, "candidate")])
    with pytest.raises(rq.RouteQualificationError, match="duplicate observation"):
        rq.load_observations(path, plan)


def _false_qualification_rate(cases: int, margin: float) -> float:
    """Exact chance of passing a route whose true loss rate equals the margin."""
    return sum(
        math.comb(cases, losses) * margin**losses * (1 - margin) ** (cases - losses)
        for losses in range(cases + 1)
        if rq.paired_lower_bound([-1.0] * losses + [0.0] * (cases - losses)) >= -margin
    )


@pytest.mark.parametrize(
    ("cases", "margin"), [(24, 0.15), (30, 0.10), (60, 0.10), (60, 0.05), (300, 0.02)]
)
def test_a_route_exactly_margin_worse_passes_at_most_one_time_in_twenty(cases, margin):
    assert 0 < _false_qualification_rate(cases, margin) <= 0.05


def test_cases_needed_matches_the_zero_event_bound():
    assert rq.cases_needed(0.01) == 299
    assert rq.zero_event_bound(299) <= 0.01 < rq.zero_event_bound(298)


def test_cli_validates_decides_and_keeps_the_receipt(tmp_path, capsys):
    plan = _plan(tmp_path)
    assert main(["eval", "route", "validate", str(plan)]) == 0
    assert json.loads(capsys.readouterr().out)["cases_needed_for_margins"] == 29
    observations = _write(tmp_path, _rows())
    receipt = tmp_path / "receipt.json"
    command = ["eval", "route", "decide", str(plan), str(observations)]
    assert main([*command, "--receipt", str(receipt)]) == 0
    assert "route: qualified" in capsys.readouterr().out
    saved = json.loads(receipt.read_text(encoding="utf-8"))
    assert saved["schema"] == rq.RECEIPT_SCHEMA
    assert saved["observations_digest"].startswith("sha256:")
    # An existing receipt is evidence and is never overwritten.
    assert main([*command, "--receipt", str(receipt)]) == 1
    assert "different content" in capsys.readouterr().err
