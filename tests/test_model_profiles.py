"""The model-profile layer: profiles in the blend, catalog triggers, rerun queue, freshness."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from spindle import modelprofile
from spindle.cli import main

from .test_contracts import assert_valid
from .test_lab_promotion import RUNNER


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("SPINDLE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.delenv("SPINDLE_MODEL_CATALOG", raising=False)
    house = tmp_path / "house"
    (house / "model-profiles").mkdir(parents=True)
    (house / "RULES.md").write_text("# House\n\n- [W1] Keep moving.\n", "utf-8")
    (house / "house.toml").write_text(
        'schema = "spindle.house/v1"\nversion = "0.1.0"\n'
        '[models]\ncatalog = "bin/catalog"\n', "utf-8")
    monkeypatch.setenv("SPINDLE_HOUSE_DIR", str(house))

    evals = tmp_path / "evals"
    evals.mkdir()
    (evals / "SKILL.md").write_text("---\nname: triage\ndescription: x\n---\nTriage.\n")
    (evals / "runner.py").write_text(RUNNER, "utf-8")
    (evals / "held.json").write_text(json.dumps({"baseline": 0.2, "variant": 0.6}))
    (evals / "eval.toml").write_text(
        "schema_version = 1\nid = \"triage-crutch\"\nskill = \"triage\"\n"
        "skill_path = \"SKILL.md\"\n"
        f"runner = [\"{sys.executable}\", \"runner.py\"]\n"
        "timeout_seconds = 20\nreceipt_dir = \"receipts\"\n"
        "[[cases]]\nid = \"held\"\nsplit = \"held_out\"\nfixture = \"held.json\"\n",
        "utf-8")
    (house / "model-profiles" / "frontier-5.toml").write_text(
        'schema = "spindle.model-profile/v1"\n'
        'id = "frontier-5"\n'
        'generation = "frontier-5"\n'
        'models = ["acme/frontier-5*"]\n'
        'description = "Crutches the 5 generation needs"\n'
        "[[crutches]]\n"
        'id = "tier-triage"\nkind = "skill"\nref = "triage"\n'
        'reason = "The 5 generation over-builds small changes."\n'
        "[crutches.retest]\n"
        f'eval = "{evals / "eval.toml"}"\n'
        'watch = ["acme/frontier-*"]\nmax_age_days = 14\n',
        "utf-8")
    return tmp_path


def _catalog(path: Path, models: list[tuple[str, datetime]]) -> Path:
    document = {
        "schema": "spindle.model-catalog/v1",
        "observed_at": _iso(datetime.now(UTC)),
        "models": [{"id": model_id, "first_seen": _iso(seen), "source": "test"}
                   for model_id, seen in models],
    }
    assert_valid("model-catalog", document)
    path.write_text(json.dumps(document), "utf-8")
    return path


def test_profile_loads_and_joins_the_blend_manifest(lab, capsys):
    profiles, notes = modelprofile.load_profiles()
    assert notes == [] and [profile.id for profile in profiles] == ["frontier-5"]
    layer = profiles[0].layer()
    assert layer["crutches"][0]["retest"]["max_age_days"] == 14
    assert main(["blend", "--harness", "claude", "--model-profile", "frontier-5",
                 "--json"]) == 0
    blend = json.loads(capsys.readouterr().out)
    assert blend["model_profile_layer"]["id"] == "frontier-5"
    assert_valid("blend", blend)
    # no profile file: no layer, so the digest of existing blends is unchanged
    assert main(["blend", "--harness", "claude", "--model-profile", "other", "--json"]) == 0
    assert "model_profile_layer" not in json.loads(capsys.readouterr().out)
    assert main(["lab", "profiles", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["profiles"][0]["generation"] == "frontier-5"


def test_profile_validation(tmp_path):
    bad = tmp_path / "p.toml"
    bad.write_text('schema = "spindle.model-profile/v1"\nid = "x"\ngeneration = "g"\n')
    with pytest.raises(modelprofile.ProfileError, match="at least one crutch"):
        modelprofile.load_profile(bad)
    bad.write_text('schema = "spindle.model-profile/v1"\nid = "x"\ngeneration = "g"\n'
                   '[[crutches]]\nid = "c"\n')
    with pytest.raises(modelprofile.ProfileError, match="retest"):
        modelprofile.load_profile(bad)


def test_new_model_queues_a_rerun_once_and_retest_runs_it(lab, capsys):
    old = datetime.now(UTC) - timedelta(days=40)
    catalog = _catalog(lab / "catalog.json", [("acme/frontier-5", old)])
    # first check: never evaluated, so the watched model is newer than any eval
    assert main(["lab", "models", "check", "--catalog", str(catalog), "--json"]) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["first_check"] is True and first["new_models"] == []
    assert len(first["queued"]) == 1
    entry = first["queued"][0]
    assert entry["trigger"]["kind"] == "model-newer-than-eval"
    assert_valid("eval-rerun", entry)
    # idempotent
    assert main(["lab", "models", "check", "--catalog", str(catalog), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["queued"] == []

    assert main(["lab", "retest", "run", "--json"]) == 0
    done = json.loads(capsys.readouterr().out)
    assert done[0]["status"] == "done" and done[0]["result"]["eligible"] is True
    assert_valid("eval-rerun", done[0])

    # a new model after that evaluation is a new-model trigger
    newer = datetime.now(UTC) + timedelta(seconds=5)
    _catalog(catalog, [("acme/frontier-5", old), ("acme/frontier-6", newer),
                       ("other/model", newer)])
    assert main(["lab", "models", "check", "--catalog", str(catalog), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["new_models"] == ["acme/frontier-6", "other/model"]
    assert [item["trigger"]["model"] for item in report["queued"]] == ["acme/frontier-6"]
    assert report["queued"][0]["trigger"]["kind"] == "new-model"


def test_freshness_flags_age_and_newer_models_and_never_blocks(lab, capsys):
    catalog = _catalog(lab / "catalog.json",
                       [("acme/frontier-5", datetime.now(UTC) - timedelta(days=40))])
    assert main(["lab", "freshness", "--catalog", str(catalog), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["rows"][0]["flags"] == ["never-evaluated"] and report["stale"] == 1
    assert main(["lab", "freshness", "--catalog", str(catalog)]) == 0
    assert "(never evaluated; newest model acme/frontier-5)" in capsys.readouterr().out
    assert_valid("eval-freshness", report)

    # evaluate now: fresh
    assert main(["eval", "run", str(lab / "evals" / "eval.toml")]) == 0
    capsys.readouterr()
    assert main(["lab", "freshness", "--catalog", str(catalog), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["rows"][0]["fresh"] is True

    # a 20-day-old evaluation, and a model newer than it
    receipt = next((lab / "evals" / "receipts").glob("*.json"))
    data = json.loads(receipt.read_text())
    data["created_at"] = (datetime.now(UTC) - timedelta(days=20)).isoformat()
    receipt.write_text(json.dumps(data))
    _catalog(catalog, [("acme/frontier-6", datetime.now(UTC) - timedelta(days=2))])
    assert main(["lab", "freshness", "--catalog", str(catalog), "--write", "--strict",
                 "--json"]) == 2
    report = json.loads(capsys.readouterr().out)
    row = report["rows"][0]
    assert row["flags"] == ["older-than-14d", "older-than-newest-model"]
    assert row["newest_model"] == "acme/frontier-6"
    written = json.loads((lab / "state" / "freshness" / "latest.json").read_text())
    assert written["stale"] == 1
    assert_valid("eval-freshness", written)

    # `spindle eval matrix freshness` with no receipt sweeps the profiles, non-blocking
    assert main(["eval", "matrix", "freshness", "--max-age-days", "30"]) == 0
    out = capsys.readouterr().out
    assert "frontier-5/tier-triage" in out
    assert main(["eval", "matrix", "freshness", str(receipt)]) == 1
    capsys.readouterr()
    # --max-age-days 0 means "anything already evaluated is stale", not "use the default"
    assert main(["lab", "freshness", "--catalog", str(catalog), "--max-age-days", "0",
                 "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["rows"][0]["flags"][0] == "older-than-0d"


def test_catalog_command_from_the_house_and_failures_degrade(lab, monkeypatch):
    script = lab / "house" / "bin" / "catalog"
    script.parent.mkdir()
    script.write_text(
        f"#!{sys.executable}\nimport json\nprint(json.dumps({{'schema': "
        "'spindle.model-catalog/v1', 'models': [{'id': 'acme/frontier-5', "
        "'first_seen': '2026-01-01T00:00:00Z'}]}))\n")
    script.chmod(0o755)
    catalog, note = modelprofile.load_catalog()
    assert catalog["models"][0]["id"] == "acme/frontier-5"
    assert "house [models] catalog" in note
    script.write_text("#!/bin/sh\nexit 3\n")
    catalog, note = modelprofile.load_catalog()
    assert catalog is None and "exited 3" in note
    monkeypatch.setenv("SPINDLE_HOUSE_DIR", str(lab / "nowhere"))
    assert modelprofile.load_catalog() == (None, "no model catalog configured")
