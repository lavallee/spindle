"""Read a job runner's records into compact rows for ``spindle receipts``.

Standard library only, and runnable on its own so the same reader can run on
another host: ``ssh HOST python3 - [STATE_DIR] [SINCE] < receipts_jobs.py``
prints one JSON document. The job record layout it reads, per job directory
under ``STATE_DIR/jobs``:

- ``spec.json``: id, created_at, backend, intent, submitter, and the composition
  fields the runner records under ``origin`` (``task_type``, ``composition``,
  ``skills``: the brief's ``spindle.selection/v1`` summary);
- ``status``: the job's current status (else ``receipts/job-outcome.json``
  ``outcome.status``);
- ``receipts/attempt-*-finished.json``: each attempt's ``accounting.cost_usd``
  and ``cost_basis``.

It never reads prompts or attempt output. Job directories are named
``YYYYMMDDTHHMMSS_xxxxxx``, so ``SINCE`` filters by name before any file is
opened.
"""

from __future__ import annotations

import json
import os
import socket
import sys
from pathlib import Path

ENV = "SPINDLE_JOBS_STATE"


def _json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _pick(record, keys):
    if not isinstance(record, dict):
        return None
    return {key: record[key] for key in keys if key in record}


def job_row(job_dir: Path) -> dict | None:
    spec = _json(job_dir / "spec.json")
    if not isinstance(spec, dict):
        return None
    origin = spec.get("origin") if isinstance(spec.get("origin"), dict) else {}
    try:
        status = (job_dir / "status").read_text(encoding="utf-8").strip() or None
    except OSError:
        status = None
    if status is None:
        outcome = _json(job_dir / "receipts" / "job-outcome.json") or {}
        status = (outcome.get("outcome") or {}).get("status")
    cost, bases = None, set()
    receipts = job_dir / "receipts"
    for path in sorted(receipts.glob("attempt-*-finished.json")) if receipts.is_dir() else []:
        accounting = (_json(path) or {}).get("accounting") or {}
        if accounting.get("cost_basis"):
            bases.add(str(accounting["cost_basis"]))
        value = accounting.get("cost_usd")
        if isinstance(value, (int, float)):
            cost = (cost or 0.0) + float(value)
    skills = origin.get("skills") if isinstance(origin.get("skills"), dict) else None
    row = {
        "id": str(spec.get("id") or job_dir.name),
        "created_at": spec.get("created_at"),
        "backend": spec.get("backend"),
        "intent": spec.get("intent"),
        "submitter": spec.get("submitter"),
        "status": status,
        "task_type": _pick(origin.get("task_type"),
                           ("labels", "rule", "classifier", "confidence", "timed_out")),
        "composition": _pick(origin.get("composition"), ("seam", "skills", "version")),
        "skills": None,
        "cost_usd": cost,
        "cost_basis": sorted(bases),
    }
    if skills is not None:
        row["skills"] = {
            "selection": skills.get("selection"),
            "house_version": skills.get("house_version"),
            "offered": len(skills.get("offered") or []),
        }
    return row


def collect(state_dir: str | os.PathLike, since: str = "") -> dict:
    """Rows for every job whose directory name sorts at or after ``since``
    (a ``YYYYMMDDTHHMMSS`` prefix; empty means all)."""
    root = Path(os.path.expanduser(str(state_dir)))
    jobs_dir = root / "jobs"
    report = {"host": socket.gethostname().split(".")[0], "state_dir": str(root),
              "jobs": []}
    if not jobs_dir.is_dir():
        report["error"] = f"no jobs directory at {jobs_dir}"
        return report
    for name in sorted(os.listdir(jobs_dir)):
        if since and name < since:
            continue
        row = job_row(jobs_dir / name)
        if row is not None:
            report["jobs"].append(row)
    return report


def main(argv: list[str]) -> int:
    given = argv[0] if argv and argv[0] != "default" else ""
    state = given or os.environ.get(ENV)
    if not state:
        json.dump({"host": socket.gethostname().split(".")[0], "jobs": [],
                   "error": f"no job state directory given and ${ENV} is unset"}, sys.stdout)
        sys.stdout.write("\n")
        return 0
    since = argv[1] if len(argv) > 1 else ""
    json.dump(collect(state, since), sys.stdout, separators=(",", ":"))
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
