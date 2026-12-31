"""Decide whether a cheaper route may stand in for the one in use.

A skill promotion asks "is the variant better?". A route substitution asks two
other questions: is the candidate no worse by more than a margin fixed in
advance, and is it cheaper per accepted task? This module answers them from
observations someone else collected. It runs no model and changes no routing.
"""

from __future__ import annotations

import json
import math
import random
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .evaluation import ONE_SIDED_95_Z, _paired_statistics
from .lifecycle import content_id, digest_path
from .minimalism import MinimalismError, _write_exact

PLAN_SCHEMA = "spindle.route-qualification/v1"
RECEIPT_SCHEMA = "spindle.route-qualification-receipt/v1"
SPLITS = frozenset({"development", "held_out"})
ARMS = ("candidate", "reference")
COORDINATE_FIELDS = ("route", "model", "harness", "harness_build")
MIN_HELD_OUT_CASES = 24
BOOTSTRAP_RESAMPLES = 10_000
_PLAN_KEYS = frozenset(
    {
        "schema",
        "id",
        "task_class",
        "repeats",
        "seed",
        "min_held_out_cases",
        "acceptance_margin",
        "false_accept_margin",
        "cost_basis",
        "min_cost_reduction",
        "valid_days",
        "candidate",
        "reference",
        "cases",
    }
)


class RouteQualificationError(ValueError):
    """Raised when a plan or an observation file cannot be read as evidence."""


@dataclass(frozen=True)
class Plan:
    path: Path
    id: str
    task_class: str
    repeats: int
    seed: int
    min_held_out_cases: int
    acceptance_margin: float
    false_accept_margin: float
    cost_basis: str
    min_cost_reduction: float
    valid_days: int
    candidate: dict[str, str]
    reference: dict[str, str]
    cases: dict[str, str]

    @property
    def held_out(self) -> list[str]:
        return sorted(case for case, split in self.cases.items() if split == "held_out")

    def to_dict(self) -> dict[str, Any]:
        cases = len(self.held_out)
        return {
            "schema": PLAN_SCHEMA,
            "id": self.id,
            "task_class": self.task_class,
            "repeats": self.repeats,
            "seed": self.seed,
            "min_held_out_cases": self.min_held_out_cases,
            "acceptance_margin": self.acceptance_margin,
            "false_accept_margin": self.false_accept_margin,
            "cost_basis": self.cost_basis,
            "min_cost_reduction": self.min_cost_reduction,
            "valid_days": self.valid_days,
            "candidate": self.candidate,
            "reference": self.reference,
            "cases": self.cases,
            "held_out_cases": cases,
            "smallest_provable_margin": zero_event_bound(cases),
            "cases_needed_for_margins": cases_needed(
                min(self.acceptance_margin, self.false_accept_margin)
            ),
        }


def zero_event_bound(cases: int) -> float:
    """Largest failure rate still consistent, at 95%, with none seen in ``cases``."""
    return 1.0 if cases < 1 else 1 - 0.05 ** (1 / cases)


def loss_rate_bound(losses: int, cases: int) -> float:
    """Exact (Clopper-Pearson) one-sided 95% upper bound on a loss rate."""
    if losses >= cases:
        return 1.0
    if not losses:
        return zero_event_bound(cases)
    low, high = losses / cases, 1.0
    for _ in range(50):
        rate = (low + high) / 2
        tail = sum(
            math.comb(cases, k) * rate**k * (1 - rate) ** (cases - k) for k in range(losses + 1)
        )
        low, high = (rate, high) if tail > 0.05 else (low, rate)
    return high


def cases_needed(margin: float) -> int:
    """Fewest cases for which a flawless result can prove ``margin``."""
    return 1 if margin >= 0.95 else math.ceil(math.log(0.05) / math.log(1 - margin))


def load_plan(path: str | Path) -> Plan:
    plan_path = Path(path).resolve()
    try:
        raw = tomllib.loads(plan_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise RouteQualificationError(f"cannot read route plan: {exc}") from exc
    if raw.get("schema") != PLAN_SCHEMA:
        raise RouteQualificationError(f"schema must be {PLAN_SCHEMA}")
    unknown = sorted(set(raw) - _PLAN_KEYS)
    if unknown:
        raise RouteQualificationError("unknown plan keys: " + ", ".join(unknown))
    basis = _text(raw, "cost_basis")
    if basis not in {"cash_usd", "notional_usd"} and not (
        basis.startswith("quota:") and basis != "quota:"
    ):
        raise RouteQualificationError(
            "cost_basis must be cash_usd, notional_usd, or quota:<unit>"
        )
    candidate = _coordinate(raw, "candidate")
    reference = _coordinate(raw, "reference")
    if candidate == reference:
        raise RouteQualificationError("candidate and reference must differ")
    cases_raw = raw.get("cases")
    if not isinstance(cases_raw, list) or not cases_raw:
        raise RouteQualificationError("at least one [[cases]] entry is required")
    cases: dict[str, str] = {}
    for item in cases_raw:
        if not isinstance(item, dict):
            raise RouteQualificationError("each [[cases]] entry must be a table")
        identity, split = _text(item, "id"), _text(item, "split")
        if identity in cases:
            raise RouteQualificationError(f"duplicate case id: {identity}")
        if split not in SPLITS:
            raise RouteQualificationError(f"case {identity}: unsupported split {split!r}")
        cases[identity] = split
    return Plan(
        path=plan_path,
        id=_text(raw, "id"),
        task_class=_text(raw, "task_class"),
        repeats=_integer(raw, "repeats", 1, minimum=1),
        seed=_integer(raw, "seed", 0, minimum=0),
        min_held_out_cases=_integer(
            raw, "min_held_out_cases", MIN_HELD_OUT_CASES, minimum=MIN_HELD_OUT_CASES
        ),
        # No defaults: how much worse is tolerable is the workload owner's call.
        acceptance_margin=_fraction(raw, "acceptance_margin"),
        false_accept_margin=_fraction(raw, "false_accept_margin"),
        cost_basis=basis,
        min_cost_reduction=_fraction(raw, "min_cost_reduction", allow_zero=True),
        valid_days=_integer(raw, "valid_days", 7, minimum=1),
        candidate=candidate,
        reference=reference,
        cases=cases,
    )


def load_observations(path: str | Path, plan: Plan) -> list[dict[str, Any]]:
    """Read JSONL: one row per case, repeat and arm, covering the whole policy.

    A row's cost includes every retry, critic and repair the policy spent on the
    task. ``null`` means unknown and is never read as zero.
    """
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise RouteQualificationError(f"cannot read observations: {exc}") from exc
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, int, str]] = set()
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RouteQualificationError(f"line {number}: invalid JSON: {exc}") from exc
        if not isinstance(raw, dict):
            raise RouteQualificationError(f"line {number}: must be an object")
        row = _observation(raw, number, plan)
        key = (row["case_id"], row["repeat"], row["arm"])
        if key in seen:
            raise RouteQualificationError(f"line {number}: duplicate observation {key}")
        seen.add(key)
        rows.append(row)
    if not rows:
        raise RouteQualificationError("observation file is empty")
    return rows


def _observation(raw: dict[str, Any], number: int, plan: Plan) -> dict[str, Any]:
    where = f"line {number}"
    case_id, arm = raw.get("case_id"), raw.get("arm")
    if not isinstance(case_id, str) or case_id not in plan.cases:
        raise RouteQualificationError(f"{where}: case_id is not in the plan: {case_id!r}")
    if arm not in ARMS:
        raise RouteQualificationError(f"{where}: arm must be candidate or reference")
    repeat = raw.get("repeat", 1)
    if (
        isinstance(repeat, bool)
        or not isinstance(repeat, int)
        or not 1 <= repeat <= plan.repeats
    ):
        raise RouteQualificationError(f"{where}: repeat must be in 1..{plan.repeats}")
    accepted = raw.get("accepted")
    if not isinstance(accepted, bool):
        raise RouteQualificationError(f"{where}: accepted must be true or false")
    gate = raw.get("gate_passed")
    if gate is not None and not isinstance(gate, bool):
        raise RouteQualificationError(f"{where}: gate_passed must be true, false or null")
    unavailable = raw.get("unavailable", False)
    if not isinstance(unavailable, bool) or (unavailable and accepted):
        raise RouteQualificationError(
            f"{where}: unavailable must be a boolean, and cannot be true for an accepted task"
        )
    evidence = raw.get("evidence")
    if not isinstance(evidence, str) or not evidence.strip():
        raise RouteQualificationError(f"{where}: evidence must name the job or receipt")
    try:
        observed_at = datetime.fromisoformat(raw["observed_at"])
    except (KeyError, TypeError, ValueError) as exc:
        raise RouteQualificationError(f"{where}: observed_at must be ISO 8601") from exc
    if observed_at.tzinfo is None:
        raise RouteQualificationError(f"{where}: observed_at needs a UTC offset")
    return {
        "case_id": case_id,
        "split": plan.cases[case_id],
        "repeat": repeat,
        "arm": arm,
        "accepted": accepted,
        "gate_passed": gate,
        "unavailable": unavailable,
        "costs": _costs(raw.get("costs"), where),
        "coordinate": _coordinate(raw, "coordinate", where=f"{where}: "),
        "observed_at": observed_at,
        "evidence": evidence,
    }


def _costs(raw: Any, where: str) -> dict[str, float | None]:
    if not isinstance(raw, dict):
        raise RouteQualificationError(f"{where}: costs must be an object")
    quota = raw.get("quota", {})
    if not isinstance(quota, dict) or set(raw) - {"cash_usd", "notional_usd", "quota"}:
        raise RouteQualificationError(
            f"{where}: costs may hold cash_usd, notional_usd and a quota object"
        )
    flat = {
        "cash_usd": raw.get("cash_usd"),
        "notional_usd": raw.get("notional_usd"),
        **{f"quota:{unit}": value for unit, value in quota.items()},
    }
    for name, value in flat.items():
        if value is not None and (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
        ):
            raise RouteQualificationError(f"{where}: {name} must be non-negative or null")
    return flat


def paired_lower_bound(deltas: list[float]) -> float | None:
    """One-sided 95% lower bound on a mean of per-case deltas in [-1, 1].

    The plain normal bound fails on the result we most expect: when both routes
    pass every case, its standard error is zero and it proves any margin. The
    Bonett-Price adjustment for paired proportions adds one win and one loss
    before computing the bound. That is still too generous when the candidate
    has losses and no wins, so the result is capped by an exact bound on the
    loss rate: a mean delta cannot be worse than every loss costing a full point.
    With wins present the cap is the zero-event bound.

    One value per case, so repeats of a case never count as extra cases.
    """
    if not deltas:
        return None
    adjusted = [*deltas, 1.0, -1.0]
    count = len(adjusted)
    mean = sum(adjusted) / count
    variance = max(0.0, sum(value * value for value in adjusted) / count - mean * mean)
    adjusted_bound = mean - ONE_SIDED_95_Z * math.sqrt(variance / count)
    losses = 0 if any(value > 0 for value in deltas) else sum(value < 0 for value in deltas)
    return max(-1.0, min(adjusted_bound, -loss_rate_bound(losses, len(deltas))))


def decide(plan: Plan, observations: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Qualify the candidate only if quality, false accepts and cost all hold."""
    rows = [row for row in observations if row["split"] == "held_out"]
    index = {(row["case_id"], row["repeat"], row["arm"]): row for row in rows}
    expected = [
        (case, repeat, arm)
        for case in plan.held_out
        for repeat in range(1, plan.repeats + 1)
        for arm in ARMS
    ]
    missing = [key for key in expected if key not in index]
    declared = {"candidate": plan.candidate, "reference": plan.reference}
    drifted = [row for row in rows if row["coordinate"] != declared[row["arm"]]]
    reasons: list[str] = []
    if len(plan.held_out) < plan.min_held_out_cases:
        reasons.append("insufficient-held-out-cases")
    if missing:
        reasons.append("incomplete-held-out-pairs")
    if drifted:
        reasons.append("coordinate-mismatch")

    # Estimate only over cases both arms finished, so a gap in one arm cannot
    # flatter the other. Any gap already blocks qualification above.
    incomplete = {case for case, _repeat, _arm in missing}
    complete = [case for case in plan.held_out if case not in incomplete]
    by_case = {
        case: {
            arm: [index[case, repeat, arm] for repeat in range(1, plan.repeats + 1)]
            for arm in ARMS
        }
        for case in complete
    }
    paired = [row for arms in by_case.values() for arm in ARMS for row in arms[arm]]

    acceptance = _endpoint(
        by_case, lambda row: float(row["accepted"]), plan.acceptance_margin
    )
    if not acceptance["non_inferior"]:
        reasons.append("acceptance-not-non-inferior")

    # A task whose gate result is unknown cannot be ruled out as a false accept,
    # unless the independent check accepted it.
    ungated = sum(row["gate_passed"] is None and not row["accepted"] for row in paired)
    if ungated:
        reasons.append("gate-outcome-unknown")
        false_accept: dict[str, Any] = {
            "margin": plan.false_accept_margin,
            "non_inferior": False,
            "one_sided_95_lower_bound": None,
        }
    else:
        # Negated, so that "higher is better" holds for both endpoints.
        false_accept = _endpoint(by_case, lambda row: -_false_accept(row), plan.false_accept_margin)
        if not false_accept["non_inferior"]:
            reasons.append("false-accepts-not-non-inferior")
    false_accept["unknown_gate_outcomes"] = ungated

    cost, cost_reasons = _cost_decision(plan, by_case)
    reasons.extend(cost_reasons)
    observed = [row["observed_at"] for row in rows]
    expires = min(observed) + timedelta(days=plan.valid_days) if observed else None
    return {
        "qualified": not reasons,
        "reasons": reasons,
        "held_out_cases": len(plan.held_out),
        "complete_cases": len(complete),
        "missing_observations": len(missing),
        "mismatched_observations": len(drifted),
        "smallest_provable_margin": zero_event_bound(len(complete)),
        "acceptance": acceptance,
        "false_accept": false_accept,
        "cost": cost,
        "arms": {arm: _arm_summary([row for row in paired if row["arm"] == arm]) for arm in ARMS},
        "expires_at": expires.astimezone(UTC).isoformat() if expires else None,
    }


def _false_accept(row: dict[str, Any]) -> float:
    return float(bool(row["gate_passed"]) and not row["accepted"])


def _endpoint(by_case: dict[str, Any], score: Any, margin: float) -> dict[str, Any]:
    deltas = [
        sum(score(row) for row in arms["candidate"]) / len(arms["candidate"])
        - sum(score(row) for row in arms["reference"]) / len(arms["reference"])
        for arms in by_case.values()
    ]
    bound = paired_lower_bound(deltas)
    # The promotion gate's own statistics, kept beside the bound that decides.
    unadjusted = _paired_statistics(
        {
            "status": "ok",
            "case_id": case,
            "repeat": row["repeat"],
            "arm": "variant" if arm == "candidate" else "baseline",
            "result": {"score": score(row)},
        }
        for case, arms in by_case.items()
        for arm in ARMS
        for row in arms[arm]
    )
    return {
        "mean_delta": sum(deltas) / len(deltas) if deltas else None,
        "one_sided_95_lower_bound": bound,
        "margin": margin,
        "non_inferior": bound is not None and bound >= -margin,
        "wins": sum(delta > 0 for delta in deltas),
        "ties": sum(delta == 0 for delta in deltas),
        "losses": sum(delta < 0 for delta in deltas),
        "unadjusted": {
            key: unadjusted[key]
            for key in ("standard_error", "standard_error_basis", "one_sided_95_lower_bound")
        },
    }


def _arm_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    accepted = sum(row["accepted"] for row in rows)
    costs: dict[str, Any] = {}
    for basis in sorted({name for row in rows for name in row["costs"]}):
        values = [row["costs"].get(basis) for row in rows]
        unknown = sum(value is None for value in values)
        total = None if unknown else sum(values)
        costs[basis] = {
            "total": total,
            "unknown": unknown,
            "per_accepted": total / accepted if total is not None and accepted else None,
        }
    return {
        "tasks": len(rows),
        "accepted": accepted,
        "unavailable": sum(row["unavailable"] for row in rows),
        "false_accepts": sum(int(_false_accept(row)) for row in rows),
        "costs": costs,
    }


def _cost_decision(plan: Plan, by_case: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    result: dict[str, Any] = {
        "basis": plan.cost_basis,
        "required_ratio": 1 - plan.min_cost_reduction,
        "ratio": None,
        "one_sided_95_upper_bound": None,
        "resamples": BOOTSTRAP_RESAMPLES,
        "superior": False,
    }
    cells: list[tuple[float, int, float, int]] = []
    for arms in by_case.values():
        cell: list[float] = []
        for arm in ARMS:
            values = [row["costs"].get(plan.cost_basis) for row in arms[arm]]
            if any(value is None for value in values):
                return result, ["cost-unknown"]
            cell += [sum(values), sum(row["accepted"] for row in arms[arm])]
        cells.append(tuple(cell))  # type: ignore[arg-type]
    ratio = _cost_ratio(cells)
    if ratio is None:
        # Nothing accepted, or a reference that cost nothing on this basis.
        return result, ["cost-not-comparable"]
    rng = random.Random(plan.seed)
    draws = sorted(
        math.inf if value is None else value
        for value in (
            _cost_ratio(rng.choices(cells, k=len(cells))) for _ in range(BOOTSTRAP_RESAMPLES)
        )
    )
    upper = draws[math.ceil(0.95 * BOOTSTRAP_RESAMPLES) - 1]
    # Strict, so a zero required reduction still has to show a real saving.
    superior = upper < result["required_ratio"]
    result.update(
        ratio=ratio,
        one_sided_95_upper_bound=upper if math.isfinite(upper) else None,
        superior=superior,
    )
    return result, [] if superior else ["cost-not-superior"]


def _cost_ratio(cells: list[tuple[float, int, float, int]]) -> float | None:
    """Candidate over reference, each as total cost per accepted task."""
    candidate_cost, candidate_accepted, reference_cost, reference_accepted = (
        sum(column) for column in zip(*cells, strict=True)
    ) if cells else (0, 0, 0, 0)
    if not candidate_accepted or not reference_accepted or not reference_cost:
        return None
    return (candidate_cost / candidate_accepted) / (reference_cost / reference_accepted)


def qualify(
    plan: Plan, observations_path: str | Path, *, receipt_path: str | Path | None = None
) -> tuple[Path, dict[str, Any]]:
    observations = load_observations(observations_path, plan)
    body = {
        "schema": RECEIPT_SCHEMA,
        "decided_at": datetime.now(tz=UTC).isoformat(),
        "plan": plan.to_dict(),
        "plan_digest": digest_path(plan.path),
        "observations_digest": digest_path(Path(observations_path).resolve()),
        "decision": decide(plan, observations),
    }
    receipt = {"receipt_id": content_id(body), **body}
    output = (
        Path(receipt_path).resolve()
        if receipt_path
        else plan.path.parent / "receipts" / f"{plan.id}-{receipt['receipt_id'][7:19]}.json"
    )
    try:
        _write_exact(output, receipt)
    except (MinimalismError, OSError) as exc:
        raise RouteQualificationError(f"cannot write receipt: {exc}") from exc
    return output, receipt


def _text(raw: dict[str, Any], key: str, where: str = "") -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise RouteQualificationError(f"{where}{key} must be a non-empty string")
    return value


def _integer(raw: dict[str, Any], key: str, default: int, *, minimum: int) -> int:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise RouteQualificationError(f"{key} must be an integer of at least {minimum}")
    return value


def _fraction(raw: dict[str, Any], key: str, *, allow_zero: bool = False) -> float:
    value = raw.get(key)
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not (0 <= value < 1)
        or (value == 0 and not allow_zero)
    ):
        low = "0 or more" if allow_zero else "above 0"
        raise RouteQualificationError(f"{key} is required and must be {low} and below 1")
    return float(value)


def _coordinate(raw: dict[str, Any], key: str, where: str = "") -> dict[str, str]:
    value = raw.get(key)
    if not isinstance(value, dict) or set(value) != set(COORDINATE_FIELDS):
        raise RouteQualificationError(
            f"{where}{key} must hold exactly: " + ", ".join(COORDINATE_FIELDS)
        )
    return {name: _text(value, name, f"{where}{key}.") for name in COORDINATE_FIELDS}
