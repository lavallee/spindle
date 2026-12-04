"""Published record formats: schemas are valid, producers conform, old records still read."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from spindle import catalog, contracts, house, judge, sourcing
from spindle.cli import main

from .test_evaluation import _manifest as _evaluation_manifest
from .test_house import estate  # noqa: F401  (fixture)

FIXTURES = Path(__file__).parent / "fixtures" / "contracts"
SCHEMA_DIR = Path(contracts.__file__).parent / "schemas"


def _registry() -> Registry:
    resources = [
        (schema["$id"], Resource.from_contents(schema))
        for schema in (contracts.load_schema(name) for name in contracts.SCHEMAS)
    ]
    return Registry().with_resources(resources)


def validator(name: str) -> Draft202012Validator:
    return Draft202012Validator(contracts.load_schema(name), registry=_registry(),
                                format_checker=Draft202012Validator.FORMAT_CHECKER)


def assert_valid(name: str, document) -> None:
    errors = sorted(validator(name).iter_errors(document), key=lambda e: list(e.path))
    assert not errors, [f"{list(e.path)}: {e.message}" for e in errors]


# ------------------------------------------------------------------ the schemas


def test_every_schema_file_is_listed_valid_and_self_identified():
    files = sorted(p.name for p in SCHEMA_DIR.glob("*.schema.json"))
    assert files == sorted(contracts.SCHEMAS.values())
    for name, filename in contracts.SCHEMAS.items():
        schema = contracts.load_schema(name)
        Draft202012Validator.check_schema(schema)
        assert schema["$id"].endswith("/" + filename)
        assert schema["title"].startswith("spindle.")


def test_schema_command_lists_and_prints(capsys):
    assert main(["schema"]) == 0
    listing = capsys.readouterr().out
    assert "spindle.selection/v1" in listing and "spindle.blend/v1" in listing
    assert main(["schema", "outcome"]) == 0
    assert json.loads(capsys.readouterr().out)["title"] == "spindle.outcome/v1"
    assert main(["schema", "nope"]) == 1


@pytest.mark.parametrize("case", json.loads((FIXTURES / "invalid.json").read_text()),
                         ids=lambda c: c["schema"])
def test_invalid_fixtures_are_rejected(case):
    assert list(validator(case["schema"]).iter_errors(case["document"]))


def test_judge_response_fixture_is_valid():
    assert_valid("judge-response", json.loads((FIXTURES / "judge-response.json").read_text()))


# ------------------------------------------- older records, current consumers


@pytest.mark.parametrize("name", ["selection-0.4.0-lexical.json", "selection-0.4.2-judged.json"])
def test_older_selection_records_still_validate(name):
    assert_valid("selection", json.loads((FIXTURES / name).read_text()))


def test_current_consumers_read_an_older_ledger(estate):  # noqa: F811
    """Records written by 0.4.x are joined, counted and reported on by today's code."""
    home = estate / "state"
    (home / "selections").mkdir(parents=True)
    for name in ("selection-0.4.0-lexical.json", "selection-0.4.2-judged.json"):
        shutil.copy(FIXTURES / name, home / "selections" / json.loads(
            (FIXTURES / name).read_text())["id"].__add__(".json"))
    shutil.copy(FIXTURES / "usage-0.4.2.jsonl", home / "usage.jsonl")

    for row in sourcing.read_events():
        if row["kind"] == "outcome":
            assert_valid("outcome", row)  # pre-0.6 rows carry no schema field

    old = sourcing.load_selection(job="job-1234")
    assert old["judge"] == "jev" and old["confidence"] == "judged"
    stats = sourcing.usage_summary()
    assert stats["up/bughunt"]["helped"] == 1 and stats["up/bughunt"]["loaded"] == 1

    event = sourcing.report(outcome="mixed", job="job-1234", loaded=["up/tdd"])
    assert event["selection"] == "sel_0a1b2c3d4e5f"
    written = sourcing.read_events()[-1]
    assert written["schema"] == sourcing.OUTCOME_SCHEMA
    assert_valid("outcome", written)


# --------------------------------------------------------- live producers


def test_find_select_and_report_write_valid_records(estate, capsys):  # noqa: F811
    index = catalog.sync(house.load())
    lexical = sourcing.select(index, "diagnose a flaky failing test")
    assert_valid("selection", lexical)
    judged = sourcing.select(
        index, "diagnose a flaky failing test",
        provider=lambda request: {"judge": "t", "scores": {
            c["id"]: 0.8 for c in request["candidates"]}},
    )
    assert_valid("selection", judged)
    saved = json.loads((estate / "state" / "selections" / f"{judged['id']}.json").read_text())
    assert_valid("selection", saved)

    assert main(["report", "--outcome", "accepted", "--selection", judged["id"],
                 "--json"]) == 0
    assert_valid("outcome", json.loads(capsys.readouterr().out))


@pytest.mark.parametrize("extra", [[], ["--inline", "--unjudged", "shortlist", "--rules"],
                                   ["--unjudged", "none"]])
def test_brief_json_carries_a_valid_selection_record(estate, capsys, extra):  # noqa: F811
    assert main(["catalog", "sync"]) == 0
    capsys.readouterr()
    assert main(["brief", "--judge", "none", "--json", *extra, "diagnose a flaky test"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert_valid("brief", payload)
    assert_valid("selection", payload["record"])
    assert payload["record"]["id"] == payload["selection"] == payload["skills"]["selection"]


def test_judge_request_is_valid():
    candidates = [{"ref": "up/a", "name": "a", "description": "x" * 2000}]
    assert_valid("judge-request", judge.build_request("t" * 9000, candidates, {"name": "r"}))


def test_blend_manifest_is_valid_and_its_digest_is_stable(estate, capsys):  # noqa: F811
    index = catalog.sync(house.load())
    first = contracts.blend_manifest(house.load(), harness="claude", model_profile="opus",
                                     task_type="design", catalog_index=index)
    assert_valid("blend", first)
    again = contracts.blend_manifest(house.load(), harness="claude", model_profile="opus",
                                     task_type="design", catalog_index=index)
    assert again["digest"] == first["digest"]
    other = contracts.blend_manifest(house.load(), harness="codex", catalog_index=index)
    assert other["digest"] != first["digest"]
    assert [k["name"] for k in first["house"]["kernel"]] == ["orient", "review-eng"]

    assert main(["blend", "--harness", "claude", "--json"]) == 0
    assert_valid("blend", json.loads(capsys.readouterr().out))


def test_evaluation_receipt_is_valid_and_gates_a_blend(estate, tmp_path):  # noqa: F811
    from spindle.evaluation import load_manifest, run_evaluation

    _, receipt = run_evaluation(load_manifest(_evaluation_manifest(tmp_path)))
    assert_valid("evaluation-receipt", receipt)
    blend = contracts.blend_manifest(house.load(), harness="claude", eval_receipt=receipt)
    assert_valid("blend", blend)
    assert blend["eval_gate"]["receipt_id"] == receipt["receipt_id"]
    assert blend["eval_gate"]["eligible"] is receipt["promotion"]["eligible"]


def test_selection_files_are_written_whole_and_torn_ones_are_ignored(estate):  # noqa: F811
    index = catalog.sync(house.load())
    selection = sourcing.select(index, "diagnose a flaky failing test", job="j-torn")
    directory = estate / "state" / "selections"
    assert [p.name for p in directory.iterdir()] == [f"{selection['id']}.json"]
    (directory / f"{selection['id']}.json").write_text("", "utf-8")
    assert sourcing.load_selection(job="j-torn") is None


def test_report_records_a_structured_task_type(estate, capsys):  # noqa: F811
    assert main(["report", "--outcome", "accepted", "--job", "j-tt", "--loaded", "up/a", "--task-type", "design",
                 "--task-type-rule", "path:docs/", "--json"]) == 0
    event = json.loads(capsys.readouterr().out)
    assert (event["task_type"], event["task_type_rule"]) == ("design", "path:docs/")
    assert_valid("outcome", event)
    assert main(["report", "--outcome", "accepted", "--job", "j-tt2", "--loaded", "up/a", "--json"]) == 0
    assert "task_type" not in json.loads(capsys.readouterr().out)
