"""The model-profile layer: crutches tied to a model generation, and their retests.

A model profile (``spindle.model-profile/v1``, TOML) names a model generation and
the crutches a blend carries because of it: a skill, rule or instruction that
the generation needs and a later one may not. Each crutch has a retest: the
evaluation that shows whether it still helps, the model families whose new
releases should trigger a rerun, and a maximum age.

Profiles are read from ``<house>/model-profiles/*.toml`` (or the directory the
house names in ``[models] profiles``), then ``$SPINDLE_HOME/model-profiles/``.

New models come from a model catalog: a command the house names in
``[models] catalog`` (or ``SPINDLE_MODEL_CATALOG``) that prints a
``spindle.model-catalog/v1`` document, or a JSON file of that shape. Spindle
ships no catalog; without one, triggers and freshness report "no catalog" and
age-based freshness still works.

``spindle lab models check`` queues a rerun (``spindle.eval-rerun/v1`` in
``$SPINDLE_HOME/eval-queue/``) for each crutch whose newest receipt predates a
catalog model it watches. ``spindle lab retest run`` runs the queue with the
paired evaluation runner. ``spindle lab freshness`` flags profiles whose
evaluations are older than N days or older than the newest watched model, and
writes ``$SPINDLE_HOME/freshness/latest.json``. It reports; it never blocks.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import shlex
import subprocess
import tempfile
import tomllib
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import evaluation as evaluation_mod
from . import paths

PROFILE_SCHEMA = "spindle.model-profile/v1"
CATALOG_SCHEMA = "spindle.model-catalog/v1"
RERUN_SCHEMA = "spindle.eval-rerun/v1"
FRESHNESS_SCHEMA = "spindle.eval-freshness/v1"
CRUTCH_KINDS = ("skill", "rule", "instruction")
DEFAULT_MAX_AGE_DAYS = 30


class ProfileError(ValueError):
    """A model profile, catalog or rerun entry is invalid."""


@dataclass(frozen=True)
class Retest:
    eval_manifest: Path
    watch: tuple[str, ...]
    max_age_days: int


@dataclass(frozen=True)
class Crutch:
    id: str
    kind: str
    ref: str
    reason: str
    retest: Retest


@dataclass(frozen=True)
class ModelProfile:
    path: Path
    id: str
    generation: str
    models: tuple[str, ...]
    description: str
    crutches: tuple[Crutch, ...]
    digest: str
    raw: dict[str, Any] = field(default_factory=dict)

    def layer(self) -> dict[str, Any]:
        """The blend manifest's ``model_profile_layer``."""
        return {
            "id": self.id,
            "generation": self.generation,
            "models": list(self.models),
            "digest": self.digest,
            "crutches": [
                {
                    "id": crutch.id,
                    "kind": crutch.kind,
                    "ref": crutch.ref,
                    "retest": {
                        "eval": str(crutch.retest.eval_manifest),
                        "watch": list(crutch.retest.watch),
                        "max_age_days": crutch.retest.max_age_days,
                    },
                }
                for crutch in self.crutches
            ],
        }


def now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace(" ", "T")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _atomic_json(target: Path, document: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=target.parent, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(document, indent=2, sort_keys=True) + "\n")
        os.replace(temp, target)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


# -------------------------------------------------------------------- profiles


def load_profile(path: str | Path) -> ModelProfile:
    source = Path(path).expanduser().resolve()
    try:
        text = source.read_text(encoding="utf-8")
        raw = tomllib.loads(text)
    except OSError as exc:
        raise ProfileError(f"cannot read model profile: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ProfileError(f"{source}: invalid TOML: {exc}") from exc
    if raw.get("schema") != PROFILE_SCHEMA:
        raise ProfileError(f"{source}: schema must be {PROFILE_SCHEMA!r}")
    for key in ("id", "generation"):
        if not isinstance(raw.get(key), str) or not raw[key].strip():
            raise ProfileError(f"{source}: {key} must be a non-empty string")
    models = raw.get("models", [])
    if not isinstance(models, list) or not all(isinstance(item, str) for item in models):
        raise ProfileError(f"{source}: models must be an array of model id patterns")
    crutches = []
    seen: set[str] = set()
    for index, item in enumerate(raw.get("crutches") or [], start=1):
        if not isinstance(item, dict):
            raise ProfileError(f"{source}: crutches[{index}] must be a table")
        crutch_id = item.get("id")
        if not isinstance(crutch_id, str) or not crutch_id:
            raise ProfileError(f"{source}: crutches[{index}].id is required")
        if crutch_id in seen:
            raise ProfileError(f"{source}: duplicate crutch id {crutch_id}")
        seen.add(crutch_id)
        kind = item.get("kind", "skill")
        if kind not in CRUTCH_KINDS:
            raise ProfileError(f"{source}: crutch {crutch_id}: kind must be one of "
                               + ", ".join(CRUTCH_KINDS))
        retest = item.get("retest")
        if not isinstance(retest, dict):
            raise ProfileError(f"{source}: crutch {crutch_id} needs a [crutches.retest] table")
        eval_value = retest.get("eval")
        if not isinstance(eval_value, str) or not eval_value:
            raise ProfileError(f"{source}: crutch {crutch_id}: retest.eval is required")
        eval_path = Path(eval_value).expanduser()
        if not eval_path.is_absolute():
            eval_path = (source.parent / eval_path).resolve()
        watch = retest.get("watch", list(models))
        if not isinstance(watch, list) or not watch or not all(
                isinstance(entry, str) and entry for entry in watch):
            raise ProfileError(f"{source}: crutch {crutch_id}: retest.watch must list "
                               "model id patterns (it defaults to the profile's models)")
        age = retest.get("max_age_days", DEFAULT_MAX_AGE_DAYS)
        if isinstance(age, bool) or not isinstance(age, int) or age <= 0:
            raise ProfileError(f"{source}: crutch {crutch_id}: max_age_days must be positive")
        crutches.append(Crutch(
            id=crutch_id, kind=kind, ref=str(item.get("ref", "")),
            reason=str(item.get("reason", "")),
            retest=Retest(eval_path, tuple(watch), age),
        ))
    if not crutches:
        raise ProfileError(f"{source}: a model profile names at least one crutch")
    return ModelProfile(
        path=source, id=raw["id"].strip(), generation=raw["generation"].strip(),
        models=tuple(models), description=str(raw.get("description", "")),
        crutches=tuple(crutches),
        digest="sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest(),
        raw=raw,
    )


def _house_models_table() -> tuple[Path | None, dict[str, Any]]:
    from . import house as house_mod

    try:
        root = house_mod.house_dir()
        raw = tomllib.loads((root / "house.toml").read_text(encoding="utf-8"))
    except (house_mod.HouseError, OSError, tomllib.TOMLDecodeError):
        return None, {}
    table = raw.get("models")
    return root, table if isinstance(table, dict) else {}


def profile_dirs() -> list[Path]:
    house_root, table = _house_models_table()
    dirs = []
    if house_root is not None:
        dirs.append(house_root / str(table.get("profiles", "model-profiles")))
    dirs.append(paths.spindle_home() / "model-profiles")
    return dirs


def load_profiles(dirs: list[Path] | None = None) -> tuple[list[ModelProfile], list[str]]:
    """Every readable profile, and a note per unreadable one (never fatal)."""
    profiles: dict[str, ModelProfile] = {}
    notes: list[str] = []
    for directory in dirs if dirs is not None else profile_dirs():
        for path in sorted(directory.glob("*.toml")) if directory.is_dir() else []:
            try:
                profile = load_profile(path)
            except ProfileError as exc:
                notes.append(str(exc))
                continue
            if profile.id in profiles:
                notes.append(f"{path}: profile {profile.id} already loaded from "
                             f"{profiles[profile.id].path}; ignored")
                continue
            profiles[profile.id] = profile
    return sorted(profiles.values(), key=lambda item: item.id), notes


def find_profile(profile_id: str | None) -> ModelProfile | None:
    if not profile_id:
        return None
    profiles, _ = load_profiles()
    return next((profile for profile in profiles if profile.id == profile_id), None)


# --------------------------------------------------------------------- catalog


def catalog_source() -> tuple[list[str] | Path | None, str]:
    """The configured catalog: a command (argv) or a JSON file, and where it came from."""
    configured = os.environ.get("SPINDLE_MODEL_CATALOG")
    if configured:
        candidate = Path(configured).expanduser()
        if candidate.suffix == ".json" and candidate.is_file():
            return candidate, "SPINDLE_MODEL_CATALOG"
        return shlex.split(configured), "SPINDLE_MODEL_CATALOG"
    house_root, table = _house_models_table()
    command = table.get("catalog")
    if house_root is not None and isinstance(command, str) and command:
        return [str((house_root / command).resolve())], "house [models] catalog"
    return None, "none configured"


def load_catalog(source: list[str] | Path | None = None, *, timeout: int = 60
                 ) -> tuple[dict[str, Any] | None, str]:
    """Read the model catalog; on any failure return (None, note). Never raises."""
    origin = "argument"
    if source is None:
        source, origin = catalog_source()
    if source is None:
        return None, "no model catalog configured"
    try:
        if isinstance(source, Path):
            text = source.read_text(encoding="utf-8")
        else:
            done = subprocess.run(source, capture_output=True, text=True, timeout=timeout,
                                  check=False)
            if done.returncode != 0:
                return None, (f"catalog command ({origin}) exited {done.returncode}: "
                              f"{(done.stderr or '').strip()[-300:]}")
            text = done.stdout
        document = json.loads(text)
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
        return None, f"catalog ({origin}) unreadable: {exc}"
    if not isinstance(document, dict) or document.get("schema") != CATALOG_SCHEMA:
        return None, f"catalog ({origin}) is not {CATALOG_SCHEMA}"
    models = document.get("models")
    if not isinstance(models, list):
        return None, f"catalog ({origin}) has no models array"
    return document, f"catalog from {origin}"


def watched_models(catalog: dict[str, Any] | None, patterns: tuple[str, ...]
                   ) -> list[dict[str, Any]]:
    """Catalog models matching any pattern, newest first (by first_seen)."""
    if not catalog:
        return []
    matched = []
    for model in catalog.get("models") or []:
        if not isinstance(model, dict) or not isinstance(model.get("id"), str):
            continue
        if any(fnmatch.fnmatchcase(model["id"], pattern) for pattern in patterns):
            seen = parse_time(model.get("first_seen"))
            if seen is not None:
                matched.append({**model, "_first_seen": seen})
    return sorted(matched, key=lambda item: item["_first_seen"], reverse=True)


# -------------------------------------------------------------------- receipts


def latest_receipt(manifest_path: Path) -> tuple[dict[str, Any] | None, Path | None, str | None]:
    """The newest receipt for an evaluation manifest, from its receipt_dir."""
    try:
        manifest = evaluation_mod.load_manifest(manifest_path)
    except evaluation_mod.EvaluationError as exc:
        return None, None, f"eval manifest unreadable: {exc}"
    directory = manifest.receipt_dir
    best: tuple[datetime, dict[str, Any], Path] | None = None
    for path in sorted(directory.glob("*.json")) if directory and directory.is_dir() else []:
        try:
            receipt = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(receipt, dict) or receipt.get("evaluation_id") != manifest.id:
            continue
        created = parse_time(receipt.get("created_at"))
        if created is not None and (best is None or created > best[0]):
            best = (created, receipt, path)
    if best is None:
        return None, None, None
    return best[1], best[2], None


# ---------------------------------------------------------------------- queue


def queue_dir() -> Path:
    return paths.spindle_home() / "eval-queue"


def _rerun_id(manifest: Path, trigger_key: str) -> str:
    digest = hashlib.sha256(f"{manifest}\n{trigger_key}".encode()).hexdigest()[:20]
    return f"rerun-{digest}"


def queued(root: Path | None = None) -> list[dict[str, Any]]:
    directory = root or queue_dir()
    entries = []
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(entry, dict) and entry.get("schema") == RERUN_SCHEMA:
            entries.append(entry)
    return sorted(entries, key=lambda item: str(item.get("queued_at", "")))


def check_models(*, catalog: dict[str, Any] | None, catalog_note: str,
                 profiles: list[ModelProfile] | None = None,
                 dry_run: bool = False) -> dict[str, Any]:
    """Queue a rerun for each crutch whose newest receipt predates a watched model.

    Also records which catalog models this machine has seen, so the report can
    name the models that are new since the last check. Idempotent: one queue
    entry per (eval manifest, triggering model).
    """
    if profiles is None:
        profiles, notes = load_profiles()
    else:
        notes = []
    state_path = paths.spindle_home() / "models" / "seen.json"
    try:
        seen_state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        seen_state = {}
    seen_ids = set(seen_state.get("ids") or [])
    catalog_ids = sorted({model["id"] for model in (catalog or {}).get("models") or []
                          if isinstance(model, dict) and isinstance(model.get("id"), str)})
    new_models = [model_id for model_id in catalog_ids if model_id not in seen_ids] \
        if seen_ids else []
    queued_now: list[dict[str, Any]] = []
    existing = {entry["rerun_id"]: entry for entry in queued()}
    for profile in profiles:
        for crutch in profile.crutches:
            newest = watched_models(catalog, crutch.retest.watch)
            if not newest:
                continue
            receipt, _, problem = latest_receipt(crutch.retest.eval_manifest)
            evaluated = parse_time((receipt or {}).get("created_at"))
            model = newest[0]
            if evaluated is not None and model["_first_seen"] <= evaluated:
                continue
            rerun_id = _rerun_id(crutch.retest.eval_manifest, model["id"])
            if rerun_id in existing:
                continue
            entry = {
                "schema": RERUN_SCHEMA,
                "rerun_id": rerun_id,
                "queued_at": iso(now()),
                "status": "queued",
                "profile": profile.id,
                "generation": profile.generation,
                "crutch": crutch.id,
                "eval_manifest": str(crutch.retest.eval_manifest),
                "trigger": {
                    "kind": "new-model" if model["id"] in new_models else "model-newer-than-eval",
                    "model": model["id"],
                    "first_seen": iso(model["_first_seen"]),
                    "source": model.get("source"),
                    "last_evaluated_at": iso(evaluated) if evaluated else None,
                    "note": problem,
                },
                "command": f"spindle eval run {shlex.quote(str(crutch.retest.eval_manifest))}",
                "receipt_path": None,
                "receipt_id": None,
                "finished_at": None,
                "result": None,
            }
            queued_now.append(entry)
            if not dry_run:
                _atomic_json(queue_dir() / f"{rerun_id}.json", entry)
    if catalog is not None and not dry_run:
        _atomic_json(state_path, {"ids": catalog_ids, "checked_at": iso(now()),
                                  "observed_at": catalog.get("observed_at")})
    return {
        "checked_at": iso(now()),
        "catalog": catalog_note,
        "catalog_models": len(catalog_ids),
        "new_models": new_models,
        "first_check": not seen_ids and catalog is not None,
        "queued": queued_now,
        "notes": notes,
    }


def run_queue(*, limit: int | None = None) -> list[dict[str, Any]]:
    """Run queued reruns with the paired runner; mark each done or failed."""
    done = []
    for entry in queued():
        if entry.get("status") != "queued":
            continue
        if limit is not None and len(done) >= limit:
            break
        entry["started_at"] = iso(now())
        try:
            manifest = evaluation_mod.load_manifest(entry["eval_manifest"])
            receipt_path, receipt = evaluation_mod.run_evaluation(manifest, split="all")
            promotion = receipt.get("promotion") or {}
            entry.update(
                status="done",
                receipt_path=str(receipt_path),
                receipt_id=receipt.get("receipt_id"),
                result={"eligible": promotion.get("eligible") is True,
                        "observed_delta": promotion.get("observed_delta"),
                        "reasons": promotion.get("reasons") or []},
            )
        except evaluation_mod.EvaluationError as exc:
            entry.update(status="failed", result={"error": str(exc)})
        entry["finished_at"] = iso(now())
        _atomic_json(queue_dir() / f"{entry['rerun_id']}.json", entry)
        done.append(entry)
    return done


# ------------------------------------------------------------------ freshness


def freshness(*, max_age_days: int | None = None, catalog: dict[str, Any] | None,
              catalog_note: str, profiles: list[ModelProfile] | None = None,
              notes: list[str] | None = None) -> dict[str, Any]:
    """Flag each crutch's evaluation that is too old or predates a newer model."""
    if profiles is None:
        profiles, notes = load_profiles()
    moment = now()
    pending = {entry.get("eval_manifest"): entry for entry in queued()
               if entry.get("status") == "queued"}
    rows = []
    for profile in profiles:
        for crutch in profile.crutches:
            limit = crutch.retest.max_age_days if max_age_days is None else max_age_days
            receipt, receipt_path, problem = latest_receipt(crutch.retest.eval_manifest)
            evaluated = parse_time((receipt or {}).get("created_at"))
            newest = watched_models(catalog, crutch.retest.watch)
            flags = []
            if problem:
                flags.append("eval-unreadable")
            if evaluated is None:
                flags.append("never-evaluated")
            else:
                if moment - evaluated > timedelta(days=limit) or limit == 0:
                    flags.append(f"older-than-{limit}d")
                if newest and newest[0]["_first_seen"] > evaluated:
                    flags.append("older-than-newest-model")
            entry = pending.get(str(crutch.retest.eval_manifest))
            rows.append({
                "profile": profile.id,
                "generation": profile.generation,
                "crutch": crutch.id,
                "eval": str(crutch.retest.eval_manifest),
                "last_evaluated_at": iso(evaluated) if evaluated else None,
                "age_days": round((moment - evaluated).total_seconds() / 86400, 1)
                if evaluated else None,
                "max_age_days": limit,
                "receipt_id": (receipt or {}).get("receipt_id"),
                "receipt_path": str(receipt_path) if receipt_path else None,
                "newest_model": newest[0]["id"] if newest else None,
                "newest_model_first_seen": iso(newest[0]["_first_seen"]) if newest else None,
                "flags": flags,
                "fresh": not flags,
                "rerun_queued": entry["rerun_id"] if entry else None,
                "note": problem,
            })
    return {
        "schema": FRESHNESS_SCHEMA,
        "checked_at": iso(moment),
        "max_age_days": max_age_days,
        "catalog": catalog_note,
        "profiles": len(profiles),
        "stale": sum(1 for row in rows if not row["fresh"]),
        "rows": rows,
        "notes": list(notes or []),
    }


def freshness_path() -> Path:
    return paths.spindle_home() / "freshness" / "latest.json"


def write_freshness(report: dict[str, Any]) -> Path:
    target = freshness_path()
    _atomic_json(target, report)
    return target
