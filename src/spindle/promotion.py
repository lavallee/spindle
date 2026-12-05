"""Automated blend promotion with an automatic rollback (the lab).

A candidate blend is the incumbent blend for one coordinate (harness, model
profile, task type, surface) plus one candidate skill. ``spindle lab promote``:

1. refuses any candidate that changes or ablates a house rule tagged
   ``boundary`` in the house's ``rules.toml``. Those keep a named approver; the
   record says who, and nothing is promoted;
2. runs the candidate's held-out evaluation with the existing paired runner
   (baseline = the incumbent blend, variant = the incumbent plus the candidate);
3. on an eligible receipt, promotes through the control plane's own commands:
   a time-bounded lease (``spindle borrow``) by default, or an adoption of a
   successful trial (``spindle adopt``);
4. runs a post-promotion regression check: the control plane's startup check
   on the surface, then a rerun of the regression evaluation. On failure it
   runs the recorded revert command and records the rollback.

Every step is written to one ``spindle.promotion-record/v1`` file in
``$SPINDLE_HOME/promotions/<promotion_id>.json`` before the command moves on,
with the exact revert command. A person reads these after the fact; nothing
waits on them. The lab calls the control plane only through its command line
and keeps no control-plane state of its own.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import evaluation as evaluation_mod
from . import paths
from .lifecycle import LifecycleError, digest_path

CANDIDATE_SCHEMA = "spindle.blend-candidate/v1"
RECORD_SCHEMA = "spindle.promotion-record/v1"
VIA = ("lease", "adopt")
HARNESSES = ("claude", "codex")
TERMINAL = frozenset({"rejected", "held-for-approver", "rolled-back", "reverted", "failed"})

_CANDIDATE_KEYS = {
    "schema", "id", "description", "skill", "harness", "model_profile", "task_type",
    "repo", "house_rules", "eval", "regression", "via", "until", "trial_lease_id",
    "max_regression", "approver",
}


class PromotionError(ValueError):
    """The candidate, its evidence, or a control-plane step is invalid."""


@dataclass(frozen=True)
class Candidate:
    path: Path
    id: str
    skill_dir: Path
    harness: str
    repo: Path
    eval_manifest: Path
    regression_manifest: Path
    description: str = ""
    model_profile: str | None = None
    task_type: str | None = None
    house_rules: tuple[str, ...] = ()
    via: str = "lease"
    until: str = "30d"
    trial_lease_id: str | None = None
    max_regression: float = 0.0
    approver: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def skill(self) -> str:
        return self.skill_dir.name


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def promotions_dir() -> Path:
    return paths.spindle_home() / "promotions"


def _sha256_file(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _text(raw: dict[str, Any], key: str, *, required: bool = True) -> str | None:
    value = raw.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip():
        raise PromotionError(f"{key} must be a non-empty string")
    return value.strip()


def load_candidate(path: str | Path) -> Candidate:
    """Read a ``spindle.blend-candidate/v1`` TOML file; paths resolve beside it."""
    source = Path(path).expanduser().resolve()
    try:
        raw = tomllib.loads(source.read_text(encoding="utf-8"))
    except OSError as exc:
        raise PromotionError(f"cannot read candidate: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise PromotionError(f"invalid candidate TOML: {exc}") from exc
    if raw.get("schema") != CANDIDATE_SCHEMA:
        raise PromotionError(f"candidate must declare schema = {CANDIDATE_SCHEMA!r}")
    unknown = sorted(set(raw) - _CANDIDATE_KEYS)
    if unknown:
        raise PromotionError("unknown candidate key(s): " + ", ".join(unknown))
    root = source.parent

    def resolve(value: str) -> Path:
        candidate = Path(value).expanduser()
        return (candidate if candidate.is_absolute() else root / candidate).resolve()

    skill_dir = resolve(_text(raw, "skill"))
    if skill_dir.name == "SKILL.md":
        skill_dir = skill_dir.parent
    if not (skill_dir / "SKILL.md").is_file():
        raise PromotionError(f"candidate skill has no SKILL.md: {skill_dir}")
    harness = _text(raw, "harness")
    if harness not in HARNESSES:
        raise PromotionError(f"harness must be one of {', '.join(HARNESSES)}")
    repo = resolve(_text(raw, "repo"))
    if not repo.is_dir():
        raise PromotionError(f"repo is not a directory: {repo}")
    eval_manifest = resolve(_text(raw, "eval"))
    regression_value = _text(raw, "regression", required=False)
    regression = resolve(regression_value) if regression_value else eval_manifest
    for label, manifest in (("eval", eval_manifest), ("regression", regression)):
        if not manifest.is_file():
            raise PromotionError(f"{label} manifest is missing: {manifest}")
    via = raw.get("via", "lease")
    if via not in VIA:
        raise PromotionError(f"via must be one of {', '.join(VIA)}")
    trial = _text(raw, "trial_lease_id", required=False)
    if via == "adopt" and not trial:
        raise PromotionError("via = 'adopt' needs trial_lease_id (a successful `spindle try`)")
    rules = raw.get("house_rules", [])
    if not isinstance(rules, list) or not all(isinstance(item, str) for item in rules):
        raise PromotionError("house_rules must be an array of rule ids")
    max_regression = raw.get("max_regression", 0.0)
    if isinstance(max_regression, bool) or not isinstance(max_regression, (int, float)) \
            or max_regression < 0:
        raise PromotionError("max_regression must be a non-negative number")
    return Candidate(
        path=source,
        id=_text(raw, "id"),
        description=str(raw.get("description", "")),
        skill_dir=skill_dir,
        harness=harness,
        model_profile=_text(raw, "model_profile", required=False),
        task_type=_text(raw, "task_type", required=False),
        repo=repo,
        house_rules=tuple(rule.strip() for rule in rules),
        eval_manifest=eval_manifest,
        regression_manifest=regression,
        via=via,
        until=str(raw.get("until", "30d")),
        trial_lease_id=trial,
        max_regression=float(max_regression),
        approver=_text(raw, "approver", required=False),
        raw=raw,
    )


# ------------------------------------------------------------- house boundary


def house_rule_tags(house_root: Path | None) -> dict[str, dict[str, str]]:
    """Map rule id to ``{tag, owner}`` from the house's ``rules.toml``, if present."""
    if house_root is None:
        return {}
    meta = house_root / "rules.toml"
    if not meta.is_file():
        return {}
    try:
        raw = tomllib.loads(meta.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise PromotionError(f"cannot read house rule tags: {exc}") from exc
    tags: dict[str, dict[str, str]] = {}
    for entry in raw.get("rule") or []:
        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
            tags[entry["id"]] = {
                "tag": str(entry.get("tag", "")),
                "owner": str(entry.get("owner", "")),
            }
    return tags


def boundary_findings(
    rule_ids: tuple[str, ...] | list[str], tags: dict[str, dict[str, str]]
) -> list[dict[str, str]]:
    """Rules a candidate touches that must keep a named approver.

    A rule tagged ``boundary`` (security, spend, authority, publication) is never
    promoted or ablated automatically. A rule id the house does not know is
    treated the same way: an unknown tag cannot be shown to be guidance.
    """
    findings = []
    for rule_id in rule_ids:
        entry = tags.get(rule_id)
        if entry is None:
            findings.append({"rule": rule_id, "tag": "unknown", "approver": "house owner"})
        elif entry["tag"] != "guidance":
            findings.append({
                "rule": rule_id, "tag": entry["tag"] or "untagged",
                "approver": entry["owner"] or "house owner",
            })
    return findings


def assert_ablatable(rule_ids, house_root: Path | None) -> None:
    """Raise unless every rule id is a known ``guidance`` rule (for ablation arms)."""
    findings = boundary_findings(tuple(rule_ids), house_rule_tags(house_root))
    if findings:
        names = ", ".join(f"{item['rule']} ({item['tag']})" for item in findings)
        raise PromotionError(f"boundary or unknown house rules are never ablated: {names}")


# ------------------------------------------------------------------ the blends


def _blend_digest(body: dict[str, Any]) -> str:
    material = {key: value for key, value in body.items() if key not in {"created_at", "digest"}}
    text = json.dumps(material, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def incumbent_blend(candidate: Candidate) -> tuple[dict[str, Any] | None, Path | None, str | None]:
    """The blend this coordinate loads today, the house root, and a note on failure."""
    from . import contracts
    from . import house as house_mod

    try:
        house = house_mod.load()
    except house_mod.HouseError as exc:
        return None, None, f"no house: {exc}"
    try:
        from . import catalog as catalog_mod

        index = catalog_mod.load_index()
    except Exception:  # the catalog is optional for a blend
        index = None
    from . import modelprofile as profile_mod

    try:
        profile = profile_mod.find_profile(candidate.model_profile)
    except profile_mod.ProfileError:
        profile = None
    blend = contracts.blend_manifest(
        house,
        model_profile_layer=profile.layer() if profile is not None else None,
        harness=candidate.harness,
        model_profile=candidate.model_profile,
        task_type=candidate.task_type,
        repo=candidate.repo,
        catalog_index=index,
    )
    return blend, house.root, None


def candidate_blend(
    incumbent: dict[str, Any],
    candidate: Candidate,
    skill_digest: str,
    receipt: dict[str, Any] | None,
) -> dict[str, Any]:
    """The incumbent plus the candidate skill as an overlay, with its eval gate."""
    body: dict[str, Any] = dict(incumbent or {})
    body.pop("created_at", None)
    body.pop("digest", None)
    body["overlays"] = list(body.get("overlays") or []) + [{
        "kind": "project",
        "name": f"candidate:{candidate.id}",
        "skills": {candidate.skill: skill_digest},
    }]
    if receipt is not None:
        promotion = receipt.get("promotion") or {}
        body["eval_gate"] = {
            "evaluation_id": str(receipt.get("evaluation_id")),
            "receipt_id": str(receipt.get("receipt_id")),
            "eligible": promotion.get("eligible") is True,
            "observed_delta": promotion.get("observed_delta"),
        }
    digest = _blend_digest(body)
    return {**body, "created_at": now_iso(), "digest": digest}


# --------------------------------------------------------------- the record


def write_record(record: dict[str, Any], root: Path | None = None) -> Path:
    """Write the record whole (temp file, then rename)."""
    target_dir = root or promotions_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{record['promotion_id']}.json"
    handle, temp = tempfile.mkstemp(dir=target_dir, prefix=".promotion-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(record, indent=2, sort_keys=True) + "\n")
        os.replace(temp, target)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
    return target


def load_record(promotion_id: str, root: Path | None = None) -> tuple[Path, dict[str, Any]]:
    target = (root or promotions_dir()) / f"{promotion_id}.json"
    try:
        record = json.loads(target.read_text(encoding="utf-8"))
    except OSError as exc:
        raise PromotionError(f"no promotion record {promotion_id}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise PromotionError(f"promotion record {promotion_id} is not JSON: {exc}") from exc
    if record.get("schema") != RECORD_SCHEMA:
        raise PromotionError(f"{target} is not a {RECORD_SCHEMA} record")
    return target, record


def list_records(root: Path | None = None) -> list[dict[str, Any]]:
    directory = root or promotions_dir()
    records = []
    for target in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        try:
            record = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(record, dict) and record.get("schema") == RECORD_SCHEMA:
            records.append(record)
    return sorted(records, key=lambda item: str(item.get("recorded_at", "")))


def _event(record: dict[str, Any], event: str, detail: str = "") -> None:
    record.setdefault("history", []).append({"at": now_iso(), "event": event, "detail": detail})


# --------------------------------------------------------------- control plane


def ctl_prefix() -> list[str]:
    """How the lab runs the control plane: ``SPINDLE_CTL`` or this interpreter."""
    configured = os.environ.get("SPINDLE_CTL")
    if configured:
        return shlex.split(configured)
    return [sys.executable, "-m", "spindle.cli"]


def _run_ctl(args: list[str], timeout: int = 300) -> dict[str, Any]:
    command = ctl_prefix() + args
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                              check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"command": ["spindle", *args], "exit_code": None, "error": str(exc),
                "payload": None, "stderr_tail": ""}
    payload = None
    try:
        payload = json.loads(done.stdout) if done.stdout.strip() else None
    except json.JSONDecodeError:
        payload = None
    return {
        "command": ["spindle", *args],
        "exit_code": done.returncode,
        "payload": payload,
        "stderr_tail": (done.stderr or "")[-800:],
    }


def _shell(args: list[str]) -> str:
    return shlex.join(args)


def promote_via_control_plane(candidate: Candidate, receipt: dict[str, Any]) -> dict[str, Any]:
    """Run the control plane's own promotion; return its step and revert command."""
    surface = ["--repo", str(candidate.repo), "--harness", candidate.harness]
    if candidate.via == "lease":
        args = ["borrow", str(candidate.skill_dir), "--until", candidate.until, *surface,
                "--json"]
        step = _run_ctl(args)
        payload = step.get("payload") or {}
        lease = payload.get("lease") or {}
        lease_id = lease.get("lease_id")
        ok = step["exit_code"] == 0 and payload.get("action") == "borrowed" and lease_id
        revert = ["spindle", "release", str(lease_id), *surface] if lease_id else None
        return {
            "via": "lease",
            "ok": bool(ok),
            "command": _shell(step["command"]),
            "exit_code": step["exit_code"],
            "lease_id": lease_id,
            "expires_at": lease.get("expires_at"),
            "activation_receipt_id": payload.get("activation_receipt_id"),
            "stderr_tail": step["stderr_tail"],
            "revert_argv": revert,
        }
    args = ["adopt", str(candidate.trial_lease_id), "--repo", str(candidate.repo),
            "--reason", f"spindle lab promote {candidate.id}: held-out eval passed",
            "--evaluation-claim", str(receipt.get("receipt_id")), "--json"]
    step = _run_ctl(args)
    payload = step.get("payload") or {}
    adoption = payload.get("adoption") or {}
    ok = step["exit_code"] == 0 and payload.get("action") in {"adopted", "updated"}
    reason = f"revert promotion of {candidate.id}"
    if adoption.get("previous_adoption_id"):
        revert = ["spindle", "rollback", candidate.skill, *surface, "--reason", reason]
    else:
        revert = ["spindle", "retire", candidate.skill, *surface, "--reason", reason]
    return {
        "via": "adopt",
        "ok": bool(ok),
        "command": _shell(step["command"]),
        "exit_code": step["exit_code"],
        "adoption_id": adoption.get("adoption_id"),
        "previous_adoption_id": adoption.get("previous_adoption_id"),
        "stderr_tail": step["stderr_tail"],
        "revert_argv": revert if ok else None,
    }


def surface_check(candidate: Candidate, control: dict[str, Any]) -> dict[str, Any]:
    """The control plane's startup check: is the promoted skill what the surface loads?"""
    step = _run_ctl(["bootstrap", "--harness", candidate.harness, "--repo",
                     str(candidate.repo), "--check", "--json"])
    receipt = (step.get("payload") or {}).get("receipt") or {}
    active = ((receipt.get("lease_status") or {}).get("active")) or []
    problems = []
    if step["exit_code"] != 0:
        problems.append(f"startup check exited {step['exit_code']}")
    if control.get("lease_id") and control["lease_id"] not in active:
        problems.append("promoted lease is not active on the surface")
    expected = receipt.get("expected_inventory_id")
    observed = receipt.get("observed_inventory_id")
    if expected and observed and expected != observed:
        problems.append("observed inventory differs from desired state")
    return {"passed": not problems, "problems": problems,
            "command": _shell(step["command"]), "exit_code": step["exit_code"]}


def run_revert(argv: list[str]) -> dict[str, Any]:
    if not argv or argv[0] != "spindle":
        return {"exit_code": None, "error": "no revert command recorded"}
    step = _run_ctl([*argv[1:], "--json"])
    return {"command": _shell(argv), "exit_code": step["exit_code"],
            "stderr_tail": step["stderr_tail"], "at": now_iso()}


# ------------------------------------------------------------------ evaluation


def _run_eval(manifest_path: Path, split: str) -> tuple[Path, dict[str, Any]]:
    try:
        manifest = evaluation_mod.load_manifest(manifest_path)
        return evaluation_mod.run_evaluation(manifest, split=split)
    except evaluation_mod.EvaluationError as exc:
        raise PromotionError(f"evaluation error ({manifest_path}): {exc}") from exc


def regression_verdict(receipt: dict[str, Any], max_regression: float) -> dict[str, Any]:
    """A regression is any split where the promoted variant scores below the
    incumbent by more than ``max_regression``, any runner error, or a failed
    required gate.

    Under a ``lower-bound`` decision a split regresses only when the variant is
    credibly worse: the one-sided 95% upper bound on its paired delta is below
    ``-max_regression``. A split with no standard error (fewer than two pairs)
    falls back to the mean rule and says so. Mean-decision receipts keep the
    mean rule. The bound is clustered by case when the split has enough cases
    (see ``evaluation._paired_statistics``); the reason names the basis.
    """
    reasons = []
    decision = (receipt.get("promotion") or {}).get("decision") or "mean"
    for name, summary in sorted((receipt.get("summaries") or {}).items()):
        if not summary.get("runs"):
            continue
        if summary.get("errors"):
            reasons.append(f"{name}: {summary['errors']} runner error(s)")
        delta = summary.get("delta")
        upper = summary.get("one_sided_95_upper_bound")
        if delta is None:
            reasons.append(f"{name}: incomplete pairs")
        elif decision == "lower-bound" and upper is not None:
            if upper < -max_regression:
                reasons.append(
                    f"{name}: variant credibly below incumbent (mean delta {delta:+.3f}, "
                    f"95% upper bound {upper:+.3f} < {-max_regression:+.3f}, "
                    f"n={summary.get('paired_observations')}"
                    f"{_basis_text(summary)})")
        elif delta < -max_regression:
            suffix = (" (lower-bound decision, but fewer than 2 pairs: mean rule)"
                      if decision == "lower-bound" else "")
            reasons.append(f"{name}: variant below incumbent by {-delta:.3f}{suffix}")
    failed = (receipt.get("promotion") or {}).get("failed_variant_gates") or []
    if failed:
        reasons.append(f"{len(failed)} required gate failure(s)")
    return {"passed": not reasons, "reasons": reasons}


def _basis_text(summary: dict[str, Any]) -> str:
    if summary.get("standard_error_basis") == "case":
        return f", clustered by case over {summary.get('clusters')}"
    return ""


def _evidence_line(receipt: dict[str, Any]) -> str:
    summary = (receipt.get("summaries") or {}).get("held_out") or {}
    promotion = receipt.get("promotion") or {}
    delta = promotion.get("observed_delta")
    delta_text = f"{delta:+.3f}" if isinstance(delta, (int, float)) else "n/a"
    means = summary.get("mean_score") or {}
    pairs = summary.get("paired_observations")
    bound = summary.get("one_sided_95_lower_bound")
    detail = [] if pairs is None else [f"n={pairs}"]
    if isinstance(bound, (int, float)):
        detail.append(f"95% lower bound {bound:+.3f}")
        if summary.get("standard_error_basis") == "case":
            detail.append(f"clustered by case over {summary.get('clusters')}")
    if promotion.get("decision"):
        detail.append(f"decision {promotion['decision']}")
    detail_text = f" [{', '.join(detail)}]" if detail else ""
    return (f"held-out delta {delta_text}{detail_text} over {summary.get('cases', 0)} case(s) "
            f"(incumbent {means.get('baseline')}, candidate {means.get('variant')}); "
            f"receipt {receipt.get('receipt_id')}")


# -------------------------------------------------------------------- promote


def new_promotion_id(candidate: Candidate) -> str:
    return f"{candidate.id}-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')}"


def promote(
    candidate: Candidate,
    *,
    dry_run: bool = False,
    regression_manifest: Path | None = None,
    records_root: Path | None = None,
    actor: str | None = None,
) -> tuple[Path | None, dict[str, Any], int]:
    """Run the whole promotion. Returns (record path, record, exit code).

    Exit codes: 0 promoted and held; 1 rejected by its evaluation; 3 held for a
    named approver (boundary rule); 4 promoted, regressed and rolled back;
    5 a control-plane step failed (a rollback that failed also lands here).
    """
    skill_md = candidate.skill_dir / "SKILL.md"
    try:
        skill_digest = digest_path(candidate.skill_dir)
    except (LifecycleError, OSError) as exc:
        raise PromotionError(f"cannot digest candidate skill: {exc}") from exc
    try:
        eval_manifest = evaluation_mod.load_manifest(candidate.eval_manifest)
    except evaluation_mod.EvaluationError as exc:
        raise PromotionError(f"invalid eval manifest: {exc}") from exc
    if eval_manifest.skill_path.resolve() != skill_md.resolve():
        raise PromotionError(
            "the eval's skill_path must be the candidate's SKILL.md, so the evidence "
            f"is about these bytes (eval: {eval_manifest.skill_path}, candidate: {skill_md})"
        )
    regression_path = (regression_manifest or candidate.regression_manifest).resolve()

    incumbent, house_root, house_note = incumbent_blend(candidate)
    tags = house_rule_tags(house_root)
    boundary = boundary_findings(candidate.house_rules, tags)
    surface = {"repo": str(candidate.repo), "harness": candidate.harness}
    record: dict[str, Any] = {
        "schema": RECORD_SCHEMA,
        "promotion_id": new_promotion_id(candidate),
        "recorded_at": now_iso(),
        "promoted_at": None,
        "status": "evaluating",
        "actor": actor or "spindle lab promote (automated, decision D3)",
        "coordinate": {
            "harness": candidate.harness,
            "model_profile": candidate.model_profile,
            "task_type": candidate.task_type,
            "surface": surface,
        },
        "candidate": {
            "id": candidate.id,
            "description": candidate.description,
            "manifest": str(candidate.path),
            "manifest_sha256": _sha256_file(candidate.path),
            "skill": candidate.skill,
            "skill_path": str(candidate.skill_dir),
            "skill_digest": skill_digest,
            "blend_digest": None,
            "blend": None,
        },
        "incumbent": {
            "blend_digest": (incumbent or {}).get("digest"),
            "blend": incumbent,
            "note": house_note,
        },
        "house_rules": {
            "touched": list(candidate.house_rules),
            "boundary": boundary,
            "approver": candidate.approver,
        },
        "evaluation": None,
        "decision": None,
        "control_plane": None,
        "regression": None,
        "rollback": None,
        "revert": None,
        "revert_control_plane": None,
        "blend": None,
        "evidence": None,
        "history": [],
    }
    _event(record, "started", f"candidate {candidate.id} at {candidate.path}")

    if boundary:
        approvers = sorted({item["approver"] for item in boundary})
        record["status"] = "held-for-approver"
        record["decision"] = {
            "action": "hold",
            "reasons": [f"{item['rule']} is {item['tag']}" for item in boundary],
            "approver": ", ".join(approvers),
            "decided_at": now_iso(),
        }
        record["evidence"] = ("boundary house rule(s) " + ", ".join(
            item["rule"] for item in boundary) + f": needs {', '.join(approvers)}")
        _event(record, "held", record["evidence"])
        path = None if dry_run else write_record(record, records_root)
        return path, record, 3

    if dry_run:
        record["status"] = "dry-run"
        record["decision"] = {"action": "would-evaluate", "reasons": [],
                              "decided_at": now_iso()}
        return None, record, 0

    path = write_record(record, records_root)
    receipt_path, receipt = _run_eval(candidate.eval_manifest, "held_out")
    promotion = receipt.get("promotion") or {}
    record["evaluation"] = {
        "evaluation_id": receipt.get("evaluation_id"),
        "receipt_id": receipt.get("receipt_id"),
        "receipt_path": str(receipt_path),
        "split": "held_out",
        "eligible": promotion.get("eligible") is True,
        "reasons": list(promotion.get("reasons") or []),
        "observed_delta": promotion.get("observed_delta"),
        "decision": promotion.get("decision"),
        "observed_lower_bound": promotion.get("observed_lower_bound"),
        "paired_observations": promotion.get("paired_observations"),
        "skill_sha256": receipt.get("skill_sha256"),
    }
    # Without a house there is no incumbent blend to extend; the record still
    # names the coordinate and the candidate skill's digest.
    blend = candidate_blend(incumbent, candidate, skill_digest, receipt) if incumbent else None
    record["candidate"]["blend"] = blend
    record["candidate"]["blend_digest"] = blend["digest"] if blend else None
    record["evidence"] = _evidence_line(receipt)
    label = "/".join(str(part or "-") for part in (
        candidate.harness, candidate.model_profile, candidate.task_type))
    record["blend"] = f"{candidate.id} ({label}) " + (
        blend["digest"][:19] if blend else skill_digest[:19])
    _event(record, "evaluated", record["evidence"])

    if not record["evaluation"]["eligible"]:
        record["status"] = "rejected"
        record["decision"] = {"action": "reject", "reasons": record["evaluation"]["reasons"],
                              "decided_at": now_iso()}
        _event(record, "rejected", ", ".join(record["evaluation"]["reasons"]))
        write_record(record, records_root)
        return path, record, 1

    record["decision"] = {"action": "promote", "reasons": [
        "held-out-lower-bound-improvement" if promotion.get("decision") == "lower-bound"
        else "held-out-improvement"],
                          "decided_at": now_iso()}
    record["status"] = "promoting"
    write_record(record, records_root)
    control = promote_via_control_plane(candidate, receipt)
    revert_argv = control.pop("revert_argv")
    record["control_plane"] = control
    if not control["ok"]:
        record["status"] = "failed"
        _event(record, "promotion-failed",
               f"{control['command']} exited {control['exit_code']}: {control['stderr_tail']}")
        write_record(record, records_root)
        return path, record, 5
    record["promoted_at"] = now_iso()
    record["status"] = "promoted"
    record["revert"] = f"spindle lab revert {record['promotion_id']}"
    record["revert_control_plane"] = _shell(revert_argv) if revert_argv else None
    _event(record, "promoted", control["command"])
    write_record(record, records_root)

    record["regression"] = _regression(candidate, control, regression_path)
    _event(record, "regression-check",
           "passed" if record["regression"]["passed"]
           else "; ".join(record["regression"]["reasons"]))
    if record["regression"]["passed"]:
        write_record(record, records_root)
        return path, record, 0

    outcome = run_revert(revert_argv or [])
    record["rollback"] = {
        "at": outcome.get("at", now_iso()),
        "automatic": True,
        "reason": "; ".join(record["regression"]["reasons"]),
        "command": outcome.get("command"),
        "exit_code": outcome.get("exit_code"),
        "stderr_tail": outcome.get("stderr_tail", outcome.get("error", "")),
    }
    rolled = outcome.get("exit_code") == 0
    record["status"] = "rolled-back" if rolled else "failed"
    _event(record, "rolled-back" if rolled else "rollback-failed",
           f"{outcome.get('command')} exited {outcome.get('exit_code')}")
    write_record(record, records_root)
    return path, record, 4 if rolled else 5


def _regression(candidate: Candidate, control: dict[str, Any], manifest: Path) -> dict[str, Any]:
    check = surface_check(candidate, control)
    result: dict[str, Any] = {"checked_at": now_iso(), "surface": check,
                              "manifest": str(manifest)}
    reasons = [f"surface: {problem}" for problem in check["problems"]]
    try:
        receipt_path, receipt = _run_eval(manifest, "all")
    except PromotionError as exc:
        reasons.append(str(exc))
        result.update(passed=False, reasons=reasons, receipt_id=None, receipt_path=None)
        return result
    verdict = regression_verdict(receipt, candidate.max_regression)
    reasons.extend(verdict["reasons"])
    result.update(
        passed=not reasons,
        reasons=reasons,
        receipt_id=receipt.get("receipt_id"),
        receipt_path=str(receipt_path),
        max_regression=candidate.max_regression,
        decision=(receipt.get("promotion") or {}).get("decision") or "mean",
        summaries={name: {"cases": item.get("cases"), "delta": item.get("delta"),
                          "paired_observations": item.get("paired_observations"),
                          "one_sided_95_lower_bound": item.get("one_sided_95_lower_bound"),
                          "one_sided_95_upper_bound": item.get("one_sided_95_upper_bound")}
                   for name, item in (receipt.get("summaries") or {}).items()},
    )
    return result


def revert(promotion_id: str, *, reason: str, actor: str | None = None,
           records_root: Path | None = None) -> tuple[dict[str, Any], int]:
    """Undo a promotion with its recorded control-plane command; record who and why."""
    _, record = load_record(promotion_id, records_root)
    if record.get("status") != "promoted":
        raise PromotionError(
            f"only a promoted record can be reverted (status: {record.get('status')})")
    argv = shlex.split(record.get("revert_control_plane") or "")
    outcome = run_revert(argv)
    ok = outcome.get("exit_code") == 0
    record["rollback"] = {
        "at": outcome.get("at", now_iso()),
        "automatic": False,
        "actor": actor or os.environ.get("USER", "user"),
        "reason": reason,
        "command": outcome.get("command"),
        "exit_code": outcome.get("exit_code"),
        "stderr_tail": outcome.get("stderr_tail", outcome.get("error", "")),
    }
    if ok:
        record["status"] = "reverted"
    _event(record, "reverted" if ok else "revert-failed",
           f"{outcome.get('command')} exited {outcome.get('exit_code')}: {reason}")
    write_record(record, records_root)
    return record, 0 if ok else 5
