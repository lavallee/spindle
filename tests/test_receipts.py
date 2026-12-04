"""Runtime receipts: the join of job-runner records, house status and outcome reports."""

from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

import pytest

from spindle import receipts, receipts_jobs, tools

from .test_contracts import assert_valid

NOW = dt.datetime(2026, 12, 4, 23, 0, tzinfo=dt.timezone.utc)
DIGEST = "sha256:9ddcd1e7e68746e7"


def _job(root: Path, job_id: str, *, backend="claude-cli", status="succeeded",
         task_type=None, skills=None, composition=None, cost=None, basis="unavailable"):
    job = root / "jobs" / job_id
    (job / "receipts").mkdir(parents=True)
    origin = {}
    if task_type is not None:
        origin["task_type"] = {"classifier": "rules", "labels": [task_type], "rule": "hint",
                               "confidence": 0.9, "timed_out": False, "version": 1}
    if composition is not None:
        origin["composition"] = {"seam": "bb", "skills": composition, "version": 1,
                                 "preamble": {"variant": "none", "version": 1, "sha256": None}}
    if skills is not None:
        origin["skills"] = {"selection": skills[0], "house_version": skills[1],
                            "offered": [{"ref": "up/a"}] * skills[2]}
    stamp = f"{job_id[0:4]}-{job_id[4:6]}-{job_id[6:8]}T{job_id[9:11]}:{job_id[11:13]}:00Z"
    spec = {"id": job_id, "created_at": stamp, "backend": backend, "intent": "harness",
            "submitter": "bb", "origin": origin, "prompt": "SECRET PROMPT TEXT"}
    (job / "spec.json").write_text(json.dumps(spec))
    (job / "prompt.txt").write_text("SECRET PROMPT TEXT")
    (job / "status").write_text(status)
    (job / "receipts" / "attempt-0-finished.json").write_text(json.dumps(
        {"accounting": {"cost_usd": cost, "cost_basis": basis}}))
    return job


@pytest.fixture
def runner(tmp_path):
    root = tmp_path / "runner"
    _job(root, "20261120T100000_old000")  # before the window
    _job(root, "20261204T100000_aaaaaa", task_type="review", composition="offered",
         skills=("sel_1", "0.2.0", 2), cost=1.5, basis="harness_reported")
    _job(root, "20261204T110000_bbbbbb", task_type="review", composition="none-fit",
         skills=("sel_2", "0.1.14", 0), status="failed")
    _job(root, "20261204T120000_cccccc", backend="codex", task_type="unknown",
         composition="unavailable", status="escalated")
    _job(root, "20261204T130000_dddddd", backend="codex")  # not composed
    _job(root, "20261204T140000_eeeeee", backend="somm", status="cancelled")
    _job(root, "20261204T150000_ffffff", backend="opencode", task_type="feature",
         composition="offered", skills=("sel_6", "0.2.0", 1), status="running")
    return root


def _house(state="current", digest=DIGEST, harnesses=("claude", "codex")):
    return {"house": {"version": "0.2.0", "digest": DIGEST},
            "harnesses": {h: {"rules": {"installed_digest": digest, "state": state}}
                          for h in harnesses}}


def _outcomes():
    return [
        {"kind": "outcome", "ts": "2026-12-04T10:30:00Z", "job": "20261204T100000_aaaaaa",
         "selection": "sel_1", "outcome": "accepted"},
        {"kind": "outcome", "ts": "2026-12-04T11:30:00Z", "job": None,
         "selection": "sel_2", "outcome": "rejected"},
        {"kind": "outcome", "ts": "2026-12-04T12:30:00Z", "job": "elsewhere",
         "selection": None, "outcome": "accepted"},
    ]


def _build(runner, host_house=None, house=None, outcomes=None):
    since = NOW - dt.timedelta(days=7)
    source = receipts_jobs.collect(runner, receipts._stamp(since))
    source["host"] = "lisbon"
    house = house or _house()
    return receipts.build(
        sources=[source], house=house,
        host_house={"lisbon": house} if host_house is None else host_house,
        house_sources={"lisbon": "live"}, outcomes=_outcomes() if outcomes is None else outcomes,
        since=since, now=NOW)


def _row(rows, **key):
    return next(r for r in rows if all(r[k] == v for k, v in key.items()))


def test_collector_reads_origin_status_and_cost_but_never_the_prompt(runner):
    report = receipts_jobs.collect(runner, "20261204T000000")
    assert [j["id"] for j in report["jobs"]][0] == "20261204T100000_aaaaaa"
    assert "SECRET" not in json.dumps(report)
    first = report["jobs"][0]
    assert first["task_type"]["labels"] == ["review"]
    assert first["composition"]["skills"] == "offered"
    assert first["skills"] == {"selection": "sel_1", "house_version": "0.2.0", "offered": 2}
    assert first["cost_usd"] == 1.5 and first["cost_basis"] == ["harness_reported"]


def test_collector_runs_standalone_from_stdin_as_over_ssh(runner):
    source = Path(receipts_jobs.__file__).read_text(encoding="utf-8")
    done = subprocess.run([sys.executable, "-I", "-", str(runner), "20261204T120000"],
                          input=source, capture_output=True, text=True, check=True)
    ids = [j["id"] for j in json.loads(done.stdout)["jobs"]]
    assert ids == ["20261204T120000_cccccc", "20261204T130000_dddddd",
                   "20261204T140000_eeeeee", "20261204T150000_ffffff"]


def test_missing_state_is_a_reported_error_not_a_crash(tmp_path):
    report = receipts_jobs.collect(tmp_path / "nope")
    assert report["jobs"] == [] and "no jobs directory" in report["error"]


def test_coverage_by_host_and_harness(runner):
    report = _build(runner)
    host = _row(report["coverage"]["by_host"], host="lisbon")
    # six jobs in the window: four carry a task type, three classified
    assert host["jobs"] == 6 and host["task_type"] == 4 and host["task_type_classified"] == 3
    assert host["brief"] == 3 and host["skills_offered"] == 2
    # somm loads no house rules; opencode has no house harness here
    assert host["house_applicable"] == 5 and host["house_current"] == 4
    assert host["share"]["house_current"] == 0.8
    assert host["brief_house_versions"] == {"0.2.0": 2, "0.1.14": 1}
    claude = _row(report["coverage"]["by_harness"], harness="claude")
    assert claude["jobs"] == 2 and claude["share"]["brief"] == 1.0
    assert _row(report["coverage"]["by_harness"], harness="(none)")["share"]["house_current"] is None


def test_house_state_follows_the_hosts_installed_digest(runner):
    stale = _house(state="stale", digest="sha256:old")
    report = _build(runner, host_house={"lisbon": stale})
    assert _row(report["coverage"]["by_host"], host="lisbon")["house_current"] == 0
    unknown = _build(runner, host_house={"lisbon": {"error": "unreachable"}})
    row = _row(unknown["coverage"]["by_host"], host="lisbon")
    assert row["house_unknown"] == 5 and row["share"]["house_current"] is None
    assert any("house status unavailable" in gap for gap in unknown["gaps"])


def test_outcome_by_task_type_and_skills_with_reports_and_ids(runner):
    report = _build(runner)
    review = _row(report["outcomes"]["by_task_type"], task_type="review")
    assert (review["succeeded"], review["failed"], review["settled"]) == (1, 1, 2)
    assert review["success_rate"] == 0.5 and review["failure_rate"] == 0.5
    # one report joined by job id, one by selection id only
    assert review["reports"] == {"accepted": 1, "rejected": 1, "mixed": 0, "unknown": 0}
    assert review["job_ids"]["failed"] == ["20261204T110000_bbbbbb"]
    assert review["cost_usd"] == 1.5
    offered = _row(report["outcomes"]["by_skills"], skills="offered")
    assert offered["jobs"] == 2 and offered["active"] == 1 and offered["success_rate"] == 1.0
    none = _row(report["outcomes"]["by_task_type"], task_type="(none)")
    assert none["cancelled"] == 1 and none["settled"] == 1
    assert _row(report["outcomes"]["by_skills"], skills="not-composed")["jobs"] == 2
    assert _row(report["outcomes"]["by_task_type_and_skills"],
                task_type="unknown", skills="unavailable")["escalated"] == 1
    assert report["totals"]["outcome_reports_joined"] == 2
    assert any("1 of 3 outcome report(s)" in gap for gap in report["gaps"])
    assert any("house v0.1.14" in gap for gap in report["gaps"])


def test_report_validates_against_the_published_schema(runner):
    assert_valid("receipts", _build(runner))
    assert_valid("receipts", _build(runner, outcomes=[], house={"error": "no house"}))


def test_cli_is_a_lab_command_and_prints_valid_json(runner, tmp_path, capsys):
    assert "receipts" in tools.LAB_COMMANDS
    house = tmp_path / "house.json"
    house.write_text(json.dumps(_house()))
    usage = tmp_path / "usage.jsonl"
    usage.write_text("\n".join(json.dumps(e) for e in _outcomes()) + "\nnot json\n")
    argv = ["receipts", "--jobs-state", str(runner), "--house-status", str(house),
            "--usage", str(usage), "--since", "2026-11-01", "--fleet-json", str(tmp_path / "x")]
    assert tools.lab_main(argv + ["--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert_valid("receipts", report)
    assert report["totals"]["jobs"] == 7
    assert tools.lab_main(argv) == 0
    text = capsys.readouterr().out
    assert "coverage (share of jobs)" in text and "failed: 20261204T110000_bbbbbb" in text


def test_cli_rejects_a_bad_window(capsys):
    assert tools.lab_main(["receipts", "--since", "last tuesday"]) == 2


def test_ssh_hosts_use_live_status_then_the_fleet_inventory(runner, tmp_path):
    payload = receipts_jobs.collect(runner, "20261204T000000")
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        if "python3" in argv:
            assert kwargs["input"].startswith('"""Read a job runner')
            return subprocess.CompletedProcess(argv, 0, json.dumps(payload), "")
        return subprocess.CompletedProcess(argv, 255, "", "ssh: connect refused")

    source = receipts.collect_ssh("oslo", NOW - dt.timedelta(days=1), state_dir="/x",
                                  run=fake_run)
    assert source["host"] == "oslo" and len(source["jobs"]) == 6
    assert calls[0][-3:] == ["-", "/x", receipts._stamp(NOW - dt.timedelta(days=1))]
    assert "error" in receipts.house_status_ssh("oslo", run=fake_run)

    fleet = tmp_path / "fleet.json"
    fleet.write_text(json.dumps({"observed_at": 1796425231, "hosts": {
        "oslo": {"account": {"skills": {"house": {"state": "ok", "data": _house()}}}},
        "kyoto": {}}}))
    hosts, observed = receipts.fleet_house(fleet)
    assert set(hosts) == {"oslo"} and observed.startswith("2026-")


def test_parse_since():
    assert receipts.parse_since("7d", NOW) == NOW - dt.timedelta(days=7)
    assert receipts.parse_since("36h", NOW) == NOW - dt.timedelta(hours=36)
    assert receipts.parse_since("2026-12-01", NOW).tzinfo is not None
