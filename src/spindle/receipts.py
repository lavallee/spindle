"""Runtime receipts: join job records, house status and outcome reports.

``spindle receipts`` (the lab) answers two questions from records that already
exist, without adding hooks to any runtime:

1. Coverage. Per host and per harness, what share of jobs carried a task type,
   got a skills brief, and ran where the house rules were at the current digest.
2. Outcome. Success and failure rates by task type and by whether skills were
   offered, with job ids for drill-down and the ``spindle report`` verdicts that
   joined to those jobs.

Inputs, each read through its owner's published surface:

- a job runner's records (``spec.json`` origin fields, ``status``, and attempt
  accounting receipts), read by :mod:`spindle.receipts_jobs`, locally or on
  another host over ssh;
- ``spindle house status --json``, on this host, on each ssh host, or from a
  fleet inventory that collected it (``--fleet-json``);
- ``spindle.outcome/v1`` records in ``usage.jsonl`` (written by ``report``).

The output is ``spindle.receipts/v1`` (``spindle schema receipts``). It
observes and never blocks, paces or edits anything.
"""

from __future__ import annotations

import datetime as dt
import inspect
import json
import os
import re
import socket
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Iterable

from . import paths, receipts_jobs

SCHEMA = "spindle.receipts/v1"
# Runner backend -> the harness whose house rules the job ran under. Backends that
# are not agent harnesses (somm, noop, chip) load no house rules.
BACKEND_HARNESS = {
    "claude-cli": "claude", "claude-isolated": "claude", "codex": "codex",
    "opencode": "opencode", "pi": "pi", "omp": "omp", "hermes": "hermes",
}
BRIEFED = ("offered", "none-fit")
SETTLED = ("succeeded", "failed", "escalated")
TERMINAL = SETTLED + ("cancelled",)
REPORT_OUTCOMES = ("accepted", "rejected", "mixed", "unknown")
NO_TASK_TYPE = "(none)"


# --------------------------------------------------------------------- inputs


def parse_since(text: str, now: dt.datetime) -> dt.datetime:
    """``7d``, ``36h``, or an ISO date or datetime (UTC when naive)."""
    match = re.fullmatch(r"(\d+)([dh])", text.strip())
    if match:
        unit = "days" if match[2] == "d" else "hours"
        return now - dt.timedelta(**{unit: int(match[1])})
    when = dt.datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    return when if when.tzinfo else when.replace(tzinfo=dt.timezone.utc)


def _stamp(when: dt.datetime) -> str:
    return when.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%S")


def local_jobs_state() -> Path | None:
    configured = os.environ.get(receipts_jobs.ENV)
    path = Path(configured).expanduser() if configured else None
    return path if path is not None and path.is_dir() else None


def collect_ssh(host: str, since: dt.datetime, *, state_dir: str | None = None,
                timeout: int = 120, run=subprocess.run) -> dict:
    """Run the job-record reader on ``host`` over ssh (BatchMode; no prompts).
    Without ``state_dir`` the reader uses the host's $SPINDLE_JOBS_STATE."""
    source = inspect.getsource(receipts_jobs)
    try:
        done = run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host,
                    "python3", "-", state_dir or "default", _stamp(since)],
                   input=source, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"host": host, "jobs": [], "error": f"ssh: {type(exc).__name__}"}
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip().splitlines()[-1:] or ["no output"]
        return {"host": host, "jobs": [], "error": f"ssh exit {done.returncode}: {detail[0][:160]}"}
    try:
        report = json.loads(done.stdout)
    except ValueError:
        return {"host": host, "jobs": [], "error": "ssh: reader printed no JSON"}
    report["host"] = host  # the name we reached it by, not its own hostname
    return report


def house_status_local(run=subprocess.run) -> dict:
    """This host's ``spindle house status --json``, through the selector's
    public command (the lab does not import the house module)."""
    code = ("import sys\nfrom spindle.tools import select_main\n"
            "sys.exit(select_main(['house', 'status', '--json']))")
    try:
        done = run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"error": type(exc).__name__}
    if done.returncode != 0:
        return {"error": (done.stderr or done.stdout).strip()[:200] or "house status failed"}
    try:
        return json.loads(done.stdout)
    except ValueError:
        return {"error": "house status printed no JSON"}


def house_status_ssh(host: str, *, run=subprocess.run) -> dict:
    try:
        done = run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host,
                    'PATH="$HOME/.local/bin:$PATH" spindle house status --json'],
                   capture_output=True, text=True, timeout=90)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"error": f"ssh: {type(exc).__name__}"}
    if done.returncode != 0:
        return {"error": (done.stderr or done.stdout).strip()[-160:] or "house status failed"}
    try:
        return json.loads(done.stdout)
    except ValueError:
        return {"error": "house status printed no JSON"}


def fleet_house(path: Path | None) -> tuple[dict[str, dict], str | None]:
    """House status per host from a fleet inventory, and when it was taken.

    Shape: ``{"observed_at": epoch-or-ISO, "hosts": {HOST: {"account":
    {"skills": {"house": {"state": "ok", "data": <house status>}}}}}}``."""
    if path is None or not path.is_file():
        return {}, None
    try:
        fleet = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, None
    stamp = fleet.get("observed_at")
    observed = (dt.datetime.fromtimestamp(stamp, dt.timezone.utc).isoformat(timespec="seconds")
                if isinstance(stamp, (int, float)) else stamp)
    hosts: dict[str, dict] = {}
    for host, body in (fleet.get("hosts") or {}).items():
        house = (((body or {}).get("account") or {}).get("skills") or {}).get("house") or {}
        if house.get("state") == "ok" and isinstance(house.get("data"), dict):
            hosts[host] = house["data"]
    return hosts, observed


def default_fleet_path() -> Path | None:
    configured = os.environ.get("SPINDLE_FLEET_JSON")
    path = Path(configured).expanduser() if configured else None
    return path if path is not None and path.is_file() else None


def outcome_events(path: Path) -> list[dict]:
    """``spindle.outcome/v1`` records from a usage ledger."""
    if not path.is_file():
        return []
    events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("kind") == "outcome":
            events.append(event)
    return events


# ----------------------------------------------------------------------- join


def _share(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def skills_state(job: dict) -> str:
    composition = job.get("composition") or {}
    if composition.get("skills"):
        return str(composition["skills"])
    skills = job.get("skills")
    if skills is not None:  # a brief recorded outside composition v1 (bridge seam)
        return "offered" if skills.get("offered") else "none-fit"
    return "not-composed"


def task_type_label(job: dict) -> str:
    labels = (job.get("task_type") or {}).get("labels") or []
    if not job.get("task_type"):
        return NO_TASK_TYPE
    return str(labels[0]) if labels else "unknown"


def house_state(job: dict, host_house: dict | None, reference: str | None) -> str:
    harness = BACKEND_HARNESS.get(str(job.get("backend")))
    if harness is None:
        return "n/a"
    if not host_house or "error" in host_house or not reference:
        return "unknown"
    rules = ((host_house.get("harnesses") or {}).get(harness) or {}).get("rules") or {}
    if not rules:
        return "not-installed"
    if rules.get("installed_digest") == reference and rules.get("state") == "current":
        return "current"
    return str(rules.get("state") or "stale")


def _coverage_row(key: dict, jobs: list[dict]) -> dict:
    n = len(jobs)
    recorded = sum(1 for j in jobs if j["task_type_label"] != NO_TASK_TYPE)
    classified = sum(1 for j in jobs if j["task_type_label"] not in (NO_TASK_TYPE, "unknown"))
    briefed = sum(1 for j in jobs if j["skills_state"] in BRIEFED)
    offered = sum(1 for j in jobs if j["skills_state"] == "offered")
    applicable = [j for j in jobs if j["house"] != "n/a"]
    current = sum(1 for j in applicable if j["house"] == "current")
    unknown = sum(1 for j in applicable if j["house"] == "unknown")
    return {
        **key,
        "jobs": n,
        "task_type": recorded,
        "task_type_classified": classified,
        "brief": briefed,
        "skills_offered": offered,
        "house_applicable": len(applicable),
        "house_current": current,
        "house_unknown": unknown,
        "share": {
            "task_type": _share(recorded, n),
            "task_type_classified": _share(classified, n),
            "brief": _share(briefed, n),
            "skills_offered": _share(offered, n),
            "house_current": _share(current, len(applicable) - unknown),
        },
        "brief_house_versions": dict(Counter(
            j["brief_house_version"] for j in jobs if j["brief_house_version"])),
    }


def _outcome_row(key: dict, jobs: list[dict]) -> dict:
    statuses = Counter(j.get("status") or "unknown" for j in jobs)
    settled = sum(statuses[s] for s in SETTLED)
    ids: dict[str, list[str]] = {}
    for job in jobs:
        ids.setdefault(job.get("status") or "unknown", []).append(job["id"])
    reports = Counter()
    for job in jobs:
        for verdict in job["reports"]:
            reports[verdict] += 1
    costs = [j["cost_usd"] for j in jobs if isinstance(j.get("cost_usd"), (int, float))]
    return {
        **key,
        "jobs": len(jobs),
        "succeeded": statuses["succeeded"],
        "failed": statuses["failed"],
        "escalated": statuses["escalated"],
        "cancelled": statuses["cancelled"],
        "active": sum(c for s, c in statuses.items() if s not in TERMINAL),
        "settled": settled,
        "success_rate": _share(statuses["succeeded"], settled),
        "failure_rate": _share(statuses["failed"] + statuses["escalated"], settled),
        "reports": {o: reports[o] for o in REPORT_OUTCOMES},
        "cost_usd": round(sum(costs), 6) if costs else None,
        "job_ids": {status: sorted(found) for status, found in sorted(ids.items())},
    }


def _group(jobs: Iterable[dict], *fields: str) -> list[tuple[dict, list[dict]]]:
    buckets: dict[tuple, list[dict]] = {}
    for job in jobs:
        buckets.setdefault(tuple(job[f] for f in fields), []).append(job)
    return [(dict(zip(fields, key)), found) for key, found in sorted(buckets.items(),
            key=lambda kv: (-len(kv[1]), [str(v) for v in kv[0]]))]


def build(*, sources: list[dict], house: dict, host_house: dict[str, dict],
          house_sources: dict[str, str], outcomes: list[dict], since: dt.datetime,
          now: dt.datetime) -> dict:
    """The ``spindle.receipts/v1`` document. Pure: every input is passed in."""
    reference = (house.get("house") or {}).get("digest") if "error" not in house else None
    reference_version = (house.get("house") or {}).get("version") if reference else None
    by_job: dict[str, list[str]] = {}
    by_selection: dict[str, list[str]] = {}
    for event in outcomes:
        verdict = str(event.get("outcome") or "unknown")
        if event.get("job"):
            by_job.setdefault(str(event["job"]), []).append(verdict)
        elif event.get("selection"):
            by_selection.setdefault(str(event["selection"]), []).append(verdict)

    cutoff = since.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    jobs: list[dict] = []
    joined_reports = 0
    for source in sources:
        host = source["host"]
        for row in source.get("jobs") or []:
            created = str(row.get("created_at") or "")
            if created and created < cutoff:
                continue
            selection = (row.get("skills") or {}).get("selection")
            reports = list(by_job.get(row["id"], []))
            if selection and not reports:
                reports = list(by_selection.get(str(selection), []))
            joined_reports += len(reports)
            jobs.append({
                **row,
                "host": host,
                "harness": BACKEND_HARNESS.get(str(row.get("backend"))) or "(none)",
                "task_type_label": task_type_label(row),
                "skills_state": skills_state(row),
                "house": house_state(row, host_house.get(host), reference),
                "brief_house_version": (row.get("skills") or {}).get("house_version"),
                "reports": reports,
            })

    gaps: list[str] = []
    for source in sources:
        if source.get("error"):
            gaps.append(f"{source['host']}: jobs not read ({source['error']})")
    if "error" in house:
        gaps.append(f"reference house status unavailable ({house['error']}); "
                    "house coverage is unknown")
    for host in sorted({j["host"] for j in jobs}):
        hj = [j for j in jobs if j["host"] == host]
        if not any(j.get("composition") for j in hj):
            gaps.append(f"{host}: {len(hj)} job(s) in the window, none carries "
                        "origin.composition (composition v1 not running there)")
        status = host_house.get(host)
        if status is None or "error" in status:
            why = (status or {}).get("error", "no house status from ssh or the fleet inventory")
            gaps.append(f"{host}: house status unavailable ({str(why)[:120]})")
    stale_briefs = Counter(j["brief_house_version"] for j in jobs
                           if j["brief_house_version"] and reference_version
                           and j["brief_house_version"] != reference_version)
    for version, count in sorted(stale_briefs.items()):
        gaps.append(f"{count} brief(s) recorded house v{version} while the house is "
                    f"v{reference_version}: the catalog index predates the house "
                    "(run `spindle catalog sync`)")
    total_reports = len(outcomes)
    in_window = [e for e in outcomes if str(e.get("ts") or "") >= cutoff]
    job_ids = {j["id"] for j in jobs}
    selections = {str(s) for j in jobs if (s := (j.get("skills") or {}).get("selection"))}
    unjoined = sum(1 for e in in_window
                   if not (e.get("job") and str(e["job"]) in job_ids)
                   and not (e.get("selection") and str(e["selection"]) in selections))
    if unjoined:
        gaps.append(f"{unjoined} of {len(in_window)} outcome report(s) in the window "
                    "joined to no job read here (another host's job, or no job id)")

    return {
        "schema": SCHEMA,
        "observed_at": now.astimezone(dt.timezone.utc).isoformat(timespec="seconds"),
        "window": {"since": since.astimezone(dt.timezone.utc).isoformat(timespec="seconds"),
                   "until": now.astimezone(dt.timezone.utc).isoformat(timespec="seconds")},
        "house": {"version": reference_version, "digest": reference,
                  "error": house.get("error")},
        "sources": [
            {"host": s["host"], "state_dir": s.get("state_dir"),
             "jobs": len(s.get("jobs") or []), "error": s.get("error"),
             "house_source": house_sources.get(s["host"])}
            for s in sources
        ],
        "totals": {
            "jobs": len(jobs),
            "outcome_reports": total_reports,
            "outcome_reports_in_window": len(in_window),
            "outcome_reports_joined": joined_reports,
        },
        "coverage": {
            "by_host": [_coverage_row(k, g) for k, g in _group(jobs, "host")],
            "by_harness": [_coverage_row(k, g) for k, g in _group(jobs, "harness")],
            "by_host_harness": [_coverage_row(k, g)
                                for k, g in _group(jobs, "host", "harness")],
        },
        "outcomes": {
            "by_task_type": [_outcome_row({"task_type": k["task_type_label"]}, g)
                             for k, g in _group(jobs, "task_type_label")],
            "by_skills": [_outcome_row({"skills": k["skills_state"]}, g)
                          for k, g in _group(jobs, "skills_state")],
            "by_task_type_and_skills": [
                _outcome_row({"task_type": k["task_type_label"], "skills": k["skills_state"]}, g)
                for k, g in _group(jobs, "task_type_label", "skills_state")],
        },
        "gaps": gaps,
    }


# ----------------------------------------------------------------------- text


def _pct(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:.0f}%"


def render(report: dict, *, ids: int = 5) -> str:
    house = report["house"]
    out = [f"receipts {report['window']['since']} .. {report['window']['until']}",
           f"house v{house['version']} {house['digest']}" if house["digest"]
           else f"house: unavailable ({house['error']})"]
    for source in report["sources"]:
        state = f"error: {source['error']}" if source["error"] else f"{source['jobs']} jobs"
        out.append(f"  source {source['host']}: {state}; house from "
                   f"{source['house_source'] or 'nowhere'}")
    out += ["", "coverage (share of jobs)",
            f"  {'host/harness':<22} {'jobs':>5} {'type':>5} {'class':>5} "
            f"{'brief':>5} {'offer':>5} {'house':>5}"]
    for section, keys in (("by_host", ("host",)), ("by_harness", ("harness",)),
                          ("by_host_harness", ("host", "harness"))):
        for row in report["coverage"][section]:
            name = "/".join(str(row[k]) for k in keys)
            share = row["share"]
            out.append(f"  {name:<22} {row['jobs']:>5} {_pct(share['task_type']):>5} "
                       f"{_pct(share['task_type_classified']):>5} {_pct(share['brief']):>5} "
                       f"{_pct(share['skills_offered']):>5} {_pct(share['house_current']):>5}")
        out.append("")
    for section, label in (("by_task_type", "task type"), ("by_skills", "skills")):
        out.append(f"outcome by {label}")
        out.append(f"  {label:<22} {'jobs':>5} {'ok':>4} {'fail':>4} {'esc':>4} "
                   f"{'canc':>4} {'act':>4} {'success':>7}  reports a/r/m/u")
        for row in report["outcomes"][section]:
            name = row["task_type"] if section == "by_task_type" else row["skills"]
            r = row["reports"]
            out.append(f"  {name:<22} {row['jobs']:>5} {row['succeeded']:>4} "
                       f"{row['failed']:>4} {row['escalated']:>4} {row['cancelled']:>4} "
                       f"{row['active']:>4} {_pct(row['success_rate']):>7}  "
                       f"{r['accepted']}/{r['rejected']}/{r['mixed']}/{r['unknown']}")
            if ids:
                for status in ("failed", "escalated"):
                    found = row["job_ids"].get(status) or []
                    if found:
                        more = f" +{len(found) - ids}" if len(found) > ids else ""
                        out.append(f"      {status}: {' '.join(found[-ids:])}{more}")
        out.append("")
    totals = report["totals"]
    out.append(f"outcome reports: {totals['outcome_reports_joined']} joined to jobs; "
               f"{totals['outcome_reports_in_window']} in the window, "
               f"{totals['outcome_reports']} on record")
    if report["gaps"]:
        out += ["", "gaps"] + [f"  - {gap}" for gap in report["gaps"]]
    return "\n".join(out)


# ------------------------------------------------------------------------ cli


def cmd_receipts(args) -> int:
    now = dt.datetime.now(dt.timezone.utc)
    try:
        since = parse_since(args.since, now)
    except ValueError:
        print(f"spindle: --since: expected 7d, 36h or an ISO date, got {args.since!r}",
              file=sys.stderr)
        return 2
    here = socket.gethostname().split(".")[0]
    sources: list[dict] = []
    states = [Path(p).expanduser() for p in args.jobs_state or []]
    if not states and not args.no_local:
        found = local_jobs_state()
        if found is not None:
            states.append(found)
    for state in states:
        report = receipts_jobs.collect(state, _stamp(since))
        report["host"], report["local"] = here, True
        sources.append(report)
    ssh_hosts = []
    for spec in args.host or []:
        host, _, state_dir = spec.partition("=")
        ssh_hosts.append(host)
        sources.append(collect_ssh(host, since, state_dir=state_dir or None))
    if not sources:
        print("spindle: no job records; pass --jobs-state DIR (or set "
              "$SPINDLE_JOBS_STATE) or --host HOST=DIR",
              file=sys.stderr)
        return 1

    if args.house_status:
        house = json.loads(Path(args.house_status).read_text(encoding="utf-8"))
    else:
        house = house_status_local()
    fleet_path = Path(args.fleet_json) if args.fleet_json else default_fleet_path()
    fleet, fleet_at = fleet_house(fleet_path)
    host_house: dict[str, dict] = {}
    house_sources: dict[str, str] = {}
    for source in sources:
        host = source["host"]
        if host in host_house:
            continue
        if source.get("local"):
            host_house[host], house_sources[host] = house, "spindle house status (live)"
            continue
        live = house_status_ssh(host)
        if "error" not in live:
            host_house[host], house_sources[host] = live, "spindle house status over ssh"
        elif host in fleet:
            host_house[host] = fleet[host]
            house_sources[host] = f"fleet inventory at {fleet_at}"
        else:
            host_house[host] = live
    usage = Path(args.usage).expanduser() if args.usage else paths.spindle_home() / "usage.jsonl"
    report = build(sources=sources, house=house, host_house=host_house,
                   house_sources=house_sources, outcomes=outcome_events(usage),
                   since=since, now=now)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(render(report, ids=args.ids))
    return 0


def register(sub) -> None:
    sp = sub.add_parser(
        "receipts",
        help="coverage and outcome by task type and skills, joined from job "
             "records, house status and outcome reports (read-only)")
    sp.add_argument("--since", default="7d",
                    help="window start: 7d, 36h, or an ISO date (default 7d)")
    sp.add_argument("--jobs-state", action="append", metavar="DIR",
                    help="a job runner's state directory on this host, holding "
                         "jobs/<id>/ (default $SPINDLE_JOBS_STATE); repeatable")
    sp.add_argument("--no-local", action="store_true",
                    help="do not read this host's job records")
    sp.add_argument("--host", action="append", metavar="HOST[=DIR]",
                    help="also read job records (in DIR, default the host's "
                         "$SPINDLE_JOBS_STATE) "
                         "and house status on HOST over ssh; repeatable")
    sp.add_argument("--house-status", metavar="FILE",
                    help="reference `spindle house status --json` (default: run it here)")
    sp.add_argument("--fleet-json", metavar="FILE",
                    help="fleet inventory with each host's house status, for hosts "
                         "not reached over ssh (default $SPINDLE_FLEET_JSON)")
    sp.add_argument("--usage", metavar="FILE",
                    help="usage ledger with outcome reports (default $SPINDLE_HOME/usage.jsonl)")
    sp.add_argument("--ids", type=int, default=5,
                    help="failed or escalated job ids to list per row in text output")
    sp.add_argument("--json", action="store_true", help="print spindle.receipts/v1")
    sp.set_defaults(func=cmd_receipts)

