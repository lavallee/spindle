"""``spindle lab``: blend promotion, promotion records, model profiles and retests.

    spindle lab promote CANDIDATE.toml [--dry-run] [--regression MANIFEST] [--json]
    spindle lab promotions [--since DAYS] [--json]
    spindle lab revert PROMOTION_ID --reason TEXT [--actor NAME] [--json]
    spindle lab profiles [--json]
    spindle lab models check [--catalog FILE] [--dry-run] [--json]
    spindle lab retest run [--limit N] [--json]
    spindle lab freshness [--max-age-days N] [--write] [--strict] [--json]

``spindle-lab`` accepts the same subcommands without the ``lab`` word.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import modelprofile as profile_mod
from . import promotion as promotion_mod

SUBCOMMANDS = frozenset(
    {"promote", "promotions", "revert", "profiles", "models", "retest", "freshness"}
)


def _print(payload, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))


def cmd_promote(args) -> int:
    try:
        candidate = promotion_mod.load_candidate(args.candidate)
        path, record, code = promotion_mod.promote(
            candidate,
            dry_run=args.dry_run,
            regression_manifest=Path(args.regression).resolve() if args.regression else None,
        )
    except promotion_mod.PromotionError as exc:
        print(f"promotion blocked: {exc}", file=sys.stderr)
        return 2
    if args.json:
        _print({"record_path": str(path) if path else None, "record": record}, True)
        return code
    print(f"promotion: {record['status']}  ({record['promotion_id']})")
    if record.get("evidence"):
        print(f"  evidence: {record['evidence']}")
    decision = record.get("decision") or {}
    for reason in decision.get("reasons") or []:
        print(f"  - {reason}")
    if decision.get("approver"):
        print(f"  approver: {decision['approver']}")
    control = record.get("control_plane") or {}
    if control:
        print(f"  control plane: {control.get('command')} -> exit {control.get('exit_code')}")
    regression = record.get("regression") or {}
    if regression:
        print(f"  regression: {'passed' if regression.get('passed') else 'FAILED'}")
        for reason in regression.get("reasons") or []:
            print(f"    - {reason}")
    rollback = record.get("rollback") or {}
    if rollback:
        print(f"  rolled back: {rollback.get('command')} -> exit {rollback.get('exit_code')}")
    if record.get("revert") and record.get("status") == "promoted":
        print(f"  revert: {record['revert']}")
        print(f"          ({record.get('revert_control_plane')})")
    if path:
        print(f"record: {path}")
    return code


def cmd_promotions(args) -> int:
    records = promotion_mod.list_records()
    if args.since is not None:
        cutoff = datetime.now(UTC) - timedelta(days=args.since)
        records = [record for record in records
                   if (profile_mod.parse_time(record.get("recorded_at")) or cutoff) >= cutoff]
    if args.json:
        _print(records, True)
        return 0
    if not records:
        print("no promotion records")
    for record in records:
        print(f"{record.get('recorded_at')}  {record.get('status'):<17} "
              f"{record.get('promotion_id')}")
        if record.get("evidence"):
            print(f"    evidence: {record['evidence']}")
        if record.get("status") == "promoted":
            print(f"    revert: {record.get('revert')}")
    return 0


def cmd_revert(args) -> int:
    try:
        record, code = promotion_mod.revert(args.promotion_id, reason=args.reason,
                                             actor=args.actor)
    except promotion_mod.PromotionError as exc:
        print(f"revert blocked: {exc}", file=sys.stderr)
        return 2
    if args.json:
        _print(record, True)
    else:
        rollback = record.get("rollback") or {}
        print(f"revert: {record.get('status')}  {rollback.get('command')} -> "
              f"exit {rollback.get('exit_code')}")
    return code


def cmd_profiles(args) -> int:
    profiles, notes = profile_mod.load_profiles()
    payload = {
        "dirs": [str(directory) for directory in profile_mod.profile_dirs()],
        "profiles": [{"path": str(profile.path), **profile.layer()} for profile in profiles],
        "notes": notes,
    }
    if args.json:
        _print(payload, True)
        return 0
    for profile in profiles:
        print(f"{profile.id}  generation={profile.generation}  {profile.path}")
        for crutch in profile.crutches:
            print(f"  {crutch.kind:<11} {crutch.id}  retest={crutch.retest.eval_manifest} "
                  f"watch={','.join(crutch.retest.watch)} max_age={crutch.retest.max_age_days}d")
    if not profiles:
        print("no model profiles in " + ", ".join(payload["dirs"]))
    for note in notes:
        print(f"note: {note}", file=sys.stderr)
    return 0


def _catalog(args):
    source = Path(args.catalog).resolve() if getattr(args, "catalog", None) else None
    return profile_mod.load_catalog(source)


def cmd_models_check(args) -> int:
    catalog, note = _catalog(args)
    report = profile_mod.check_models(catalog=catalog, catalog_note=note, dry_run=args.dry_run)
    if args.json:
        _print(report, True)
        return 0
    print(f"models: {note}; {report['catalog_models']} model(s) in the catalog")
    if report["first_check"]:
        print("  first check on this machine: recorded the catalog as seen")
    for model_id in report["new_models"]:
        print(f"  new: {model_id}")
    for entry in report["queued"]:
        trigger = entry["trigger"]
        print(f"  queued {entry['rerun_id']}: {entry['profile']}/{entry['crutch']} "
              f"({trigger['kind']}: {trigger['model']}, first seen {trigger['first_seen']})")
    if not report["queued"]:
        print("  no reruns queued")
    for line in report["notes"]:
        print(f"note: {line}", file=sys.stderr)
    return 0


def cmd_retest_run(args) -> int:
    done = profile_mod.run_queue(limit=args.limit)
    if args.json:
        _print(done, True)
        return 0
    if not done:
        print("retest: nothing queued")
    for entry in done:
        result = entry.get("result") or {}
        print(f"{entry['rerun_id']}: {entry['status']} {entry['profile']}/{entry['crutch']} "
              f"delta={result.get('observed_delta')} receipt={entry.get('receipt_path')}")
    return 0 if all(entry["status"] == "done" for entry in done) else 1


def run_freshness(max_age_days: int | None, *, write: bool, strict: bool, as_json: bool,
                  catalog_file: str | None = None) -> int:
    source = Path(catalog_file).resolve() if catalog_file else None
    catalog, note = profile_mod.load_catalog(source)
    report = profile_mod.freshness(max_age_days=max_age_days, catalog=catalog,
                                   catalog_note=note)
    if write:
        report["written_to"] = str(profile_mod.write_freshness(report))
    if as_json:
        _print(report, True)
    else:
        print(f"freshness: {report['stale']} of {len(report['rows'])} crutch eval(s) need a "
              f"rerun; {note}")
        for row in report["rows"]:
            state = "fresh" if row["fresh"] else ", ".join(row["flags"])
            age = f"evaluated {row['age_days']}d ago" if row["age_days"] is not None \
                else "never evaluated"
            print(f"  {row['profile']}/{row['crutch']}: {state} ({age}; "
                  f"newest model {row['newest_model'] or '-'})"
                  + (f" rerun queued {row['rerun_queued']}" if row["rerun_queued"] else ""))
        for line in report["notes"]:
            print(f"  note: {line}")
        if write:
            print(f"wrote {report['written_to']}")
    return 2 if strict and report["stale"] else 0


def cmd_freshness(args) -> int:
    return run_freshness(args.max_age_days, write=args.write, strict=args.strict,
                         as_json=args.json, catalog_file=args.catalog)


def register(sub) -> None:
    lab = sub.add_parser(
        "lab", help="promote blends with automatic rollback; model profiles and retests"
    )
    labs = lab.add_subparsers(dest="lab_cmd", required=True)

    sp = labs.add_parser(
        "promote",
        help="evaluate a candidate blend on held-out cases, promote on pass, "
             "roll back on regression",
    )
    sp.add_argument("candidate", help="spindle.blend-candidate/v1 TOML file")
    sp.add_argument("--regression", metavar="MANIFEST",
                    help="override the candidate's post-promotion regression eval")
    sp.add_argument("--dry-run", action="store_true",
                    help="check the candidate and the boundary rules; evaluate nothing")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_promote)

    sp = labs.add_parser("promotions", help="list promotion records")
    sp.add_argument("--since", type=int, metavar="DAYS")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_promotions)

    sp = labs.add_parser("revert", help="undo a promotion with its recorded command")
    sp.add_argument("promotion_id")
    sp.add_argument("--reason", required=True)
    sp.add_argument("--actor", help="who is reverting (defaults to $USER)")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_revert)

    sp = labs.add_parser("profiles", help="list model profiles and their crutches")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_profiles)

    sp = labs.add_parser("models", help="watch the model catalog for new models")
    models = sp.add_subparsers(dest="models_cmd", required=True)
    check = models.add_parser("check", help="queue eval reruns for crutches a new model "
                                            "may no longer need")
    check.add_argument("--catalog", metavar="FILE", help="a spindle.model-catalog/v1 JSON file")
    check.add_argument("--dry-run", action="store_true")
    check.add_argument("--json", action="store_true")
    check.set_defaults(func=cmd_models_check)

    sp = labs.add_parser("retest", help="run queued eval reruns")
    retest = sp.add_subparsers(dest="retest_cmd", required=True)
    run = retest.add_parser("run", help="run every queued rerun with the paired runner")
    run.add_argument("--limit", type=int)
    run.add_argument("--json", action="store_true")
    run.set_defaults(func=cmd_retest_run)

    sp = labs.add_parser(
        "freshness",
        help="flag model-profile evals older than N days or than the newest model "
             "(reports; never blocks)",
    )
    sp.add_argument("--max-age-days", type=int,
                    help="override every crutch's max_age_days")
    sp.add_argument("--catalog", metavar="FILE", help="a spindle.model-catalog/v1 JSON file")
    sp.add_argument("--write", action="store_true",
                    help="write $SPINDLE_HOME/freshness/latest.json for the digest")
    sp.add_argument("--strict", action="store_true", help="exit 2 when anything is stale")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_freshness)
