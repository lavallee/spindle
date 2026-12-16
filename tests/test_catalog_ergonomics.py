"""Ergonomics tests for catalog lookup and `spindle use` typo suggestions."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from spindle import catalog
from spindle.cli import main
from spindle.house import HouseError


def _sample_index() -> dict:
    return {
        "schema": catalog.CATALOG_INDEX_SCHEMA,
        "sources": [],
        "skills": [
            {
                "ref": "home/bughunt",
                "source": "home",
                "name": "bughunt",
                "description": "Hunt bugs.",
                "path": "/tmp/unused/bughunt",
                "digest": "sha256:" + "0" * 64,
                "requires_install": False,
            },
            {
                "ref": "home/review-eng",
                "source": "home",
                "name": "review-eng",
                "description": "Engineering review.",
                "path": "/tmp/unused/review-eng",
                "digest": "sha256:" + "1" * 64,
                "requires_install": False,
            },
            {
                "ref": "local/orient",
                "source": "local",
                "name": "orient",
                "description": "Orient work.",
                "path": "/tmp/unused/orient",
                "digest": "sha256:" + "2" * 64,
                "requires_install": False,
            },
            {
                "ref": "other/bughunt",
                "source": "other",
                "name": "bughunt",
                "description": "Alternate bughunt.",
                "path": "/tmp/unused/other-bughunt",
                "digest": "sha256:" + "3" * 64,
                "requires_install": False,
            },
        ],
    }


def test_find_entry_suggests_close_matches_for_bare_name_typo():
    index = _sample_index()
    with pytest.raises(HouseError) as exc_info:
        catalog.find_entry(index, "bughnt")
    message = str(exc_info.value)
    assert message == (
        "no catalog skill named 'bughnt'; did you mean: "
        "home/bughunt, other/bughunt? (try `spindle find`)"
    )


def test_find_entry_suggests_close_matches_for_full_ref_typo():
    index = _sample_index()
    with pytest.raises(HouseError) as exc_info:
        catalog.find_entry(index, "home/revew-eng")
    message = str(exc_info.value)
    assert message == (
        "no catalog skill named 'home/revew-eng'; did you mean: "
        "home/review-eng? (try `spindle find`)"
    )


def test_find_entry_deduplicates_and_caps_suggestions():
    index = {
        "schema": catalog.CATALOG_INDEX_SCHEMA,
        "sources": [],
        "skills": [
            {"ref": "z/alpha", "source": "z", "name": "alpha"},
            {"ref": "a/alpha", "source": "a", "name": "alpha"},
            {"ref": "m/alpha", "source": "m", "name": "alpha"},
            {"ref": "b/alpha", "source": "b", "name": "alpha"},
        ],
    }
    with pytest.raises(HouseError) as exc_info:
        catalog.find_entry(index, "alph")
    message = str(exc_info.value)
    assert message == (
        "no catalog skill named 'alph'; did you mean: "
        "a/alpha, b/alpha, m/alpha? (try `spindle find`)"
    )


def test_find_entry_ranks_higher_similarity_ahead_of_alphabetical_matches():
    index = {
        "schema": catalog.CATALOG_INDEX_SCHEMA,
        "sources": [],
        "skills": [
            {"ref": "a/review-en", "source": "a", "name": "review-en"},
            {"ref": "b/review-e1", "source": "b", "name": "review-e1"},
            {"ref": "c/review-e2", "source": "c", "name": "review-e2"},
            {"ref": "z/review-eng", "source": "z", "name": "review-eng"},
        ],
    }
    with pytest.raises(HouseError) as exc_info:
        catalog.find_entry(index, "revew-eng")
    message = str(exc_info.value)
    assert message == (
        "no catalog skill named 'revew-eng'; did you mean: "
        "z/review-eng, a/review-en, b/review-e1? (try `spindle find`)"
    )


def test_find_entry_keeps_fallback_message_when_no_close_match():
    index = _sample_index()
    with pytest.raises(HouseError) as exc_info:
        catalog.find_entry(index, "completely-unrelated-xyz")
    assert str(exc_info.value) == (
        "no catalog skill named 'completely-unrelated-xyz'; try `spindle find`"
    )


def _write_index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spindle_home = tmp_path / "spindle-home"
    monkeypatch.setenv("SPINDLE_HOME", str(spindle_home))
    index_path = spindle_home / "catalog" / "index.json"
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text(json.dumps(_sample_index()), encoding="utf-8")


def test_cli_use_reports_suggestions_for_bare_and_full_ref_typos(
    tmp_path, monkeypatch, capsys
):
    _write_index(tmp_path, monkeypatch)

    rc_bare = main(["use", "orint"])
    err_bare = capsys.readouterr().err
    assert rc_bare != 0
    assert "did you mean: local/orient?" in err_bare
    assert "(try `spindle find`)" in err_bare

    rc_full = main(["use", "home/bughnt"])
    err_full = capsys.readouterr().err
    assert rc_full != 0
    assert "did you mean: home/bughunt" in err_full


def test_cli_use_fallback_without_suggestions_exits_nonzero(
    tmp_path, monkeypatch, capsys
):
    _write_index(tmp_path, monkeypatch)

    rc = main(["use", "totally-unknown-xyz"])
    err = capsys.readouterr().err
    assert rc != 0
    assert "no catalog skill named 'totally-unknown-xyz'; try `spindle find`" in err
    assert "did you mean" not in err
