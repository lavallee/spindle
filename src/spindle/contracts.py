"""Published record formats, and the blend manifest.

Spindle's records cross process and language boundaries: job runtimes, context
builders and evaluators read them without importing Spindle. Each format has a
JSON Schema in ``spindle/schemas/`` (shipped in the wheel, and printed by
``spindle schema``), fixtures under ``tests/fixtures/contracts/``, and a test
that validates what Spindle actually writes. Consumers must ignore fields they
do not know; a breaking change gets a new ``/vN``.

``spindle blend`` prints the ``spindle.blend/v1`` manifest for this machine: the
house rules and kernel, the catalog pins, the harness, the model profile, the
task type and a repository overlay, plus the evaluation that admitted it. Its
``digest`` is stable across hosts that load the same thing, so a job receipt can
carry it.
"""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from importlib import resources
from pathlib import Path
from typing import Any

from . import house as house_mod
from .lifecycle import LifecycleError, digest_path

BLEND_SCHEMA = "spindle.blend/v1"
SCHEMAS = {
    "selection": "selection.v1.schema.json",
    "outcome": "outcome.v1.schema.json",
    "brief": "brief.v1.schema.json",
    "blend": "blend.v1.schema.json",
    "evaluation-receipt": "evaluation-receipt.v2.schema.json",
    "judge-request": "judge-request.v1.schema.json",
    "judge-response": "judge-response.v1.schema.json",
    "receipts": "receipts.v1.schema.json",
    "promotion-record": "promotion-record.v1.schema.json",
    "model-profile": "model-profile.v1.schema.json",
    "model-catalog": "model-catalog.v1.schema.json",
    "eval-rerun": "eval-rerun.v1.schema.json",
    "eval-freshness": "eval-freshness.v1.schema.json",
}


def schema_text(name: str) -> str:
    try:
        filename = SCHEMAS[name]
    except KeyError:
        raise house_mod.HouseError(
            f"unknown schema {name!r} (known: {', '.join(sorted(SCHEMAS))})"
        ) from None
    return resources.files("spindle").joinpath("schemas", filename).read_text("utf-8")


def load_schema(name: str) -> dict[str, Any]:
    return json.loads(schema_text(name))


def _sha256(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def blend_manifest(
    house: house_mod.House,
    *,
    harness: str,
    model_profile: str | None = None,
    task_type: str | None = None,
    repo: Path | None = None,
    eval_receipt: dict[str, Any] | None = None,
    catalog_index: dict[str, Any] | None = None,
    model_profile_layer: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The ``spindle.blend/v1`` manifest for one environment.

    ``model_profile_layer`` is the resolved model profile (its generation and
    crutches, each with a retest). It is added only when a profile file exists
    for ``model_profile``, so blends without one keep their digest.
    """
    kernel_paths = house_mod.resolve_skills(house, house.kernel)
    kernel = []
    for name in house.kernel:
        path = kernel_paths.get(name)
        try:
            digest = digest_path(path) if path is not None else None
        except (LifecycleError, OSError):
            digest = None
        kernel.append({"name": name, "digest": digest})
    catalog = [
        {"slug": source["slug"], "commit": source.get("commit")}
        for source in sorted((catalog_index or {}).get("sources", []),
                             key=lambda source: source["slug"])
    ]
    overlays: list[dict[str, Any]] = []
    if repo is not None:
        lock = house_mod.read_repo_lock(repo)
        overlay: dict[str, Any] = {"kind": "repo", "name": repo.resolve().name}
        if lock:
            overlay.update(
                patterns=list(lock.get("patterns") or []),
                locked_version=lock.get("house_version"),
                skills=dict(lock.get("skills") or {}),
            )
        overlays.append(overlay)
    gate = None
    if eval_receipt is not None:
        promotion = eval_receipt.get("promotion") or {}
        gate = {
            "evaluation_id": str(eval_receipt.get("evaluation_id")),
            "receipt_id": str(eval_receipt.get("receipt_id")),
            "eligible": promotion.get("eligible") is True,
            "observed_delta": promotion.get("observed_delta"),
        }
    body = {
        "schema": BLEND_SCHEMA,
        "house": {
            "version": house.version,
            "rules_digest": _sha256(house.rules_text()),
            "kernel": kernel,
        },
        "catalog": catalog,
        "harness": harness,
        "model_profile": model_profile,
        "task_type": task_type,
        "overlays": overlays,
        "eval_gate": gate,
    }
    if model_profile_layer is not None:
        body["model_profile_layer"] = model_profile_layer
    digest = _sha256(json.dumps(body, sort_keys=True, separators=(",", ":")))
    return {
        **body,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "digest": digest,
    }


# ------------------------------------------------------------------------- cli


def cmd_schema(args) -> int:
    if not args.name:
        for name, filename in sorted(SCHEMAS.items()):
            title = load_schema(name).get("title", "")
            print(f"{name:<20} {title:<32} {filename}")
        return 0
    try:
        print(schema_text(args.name), end="")
    except house_mod.HouseError as exc:
        print(f"spindle: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_blend(args) -> int:
    from . import catalog as catalog_mod
    from . import evaluation as evaluation_mod

    try:
        house = house_mod.load()
        try:
            index = catalog_mod.load_index()
        except house_mod.HouseError:
            index = None
        receipt = (
            evaluation_mod.load_receipt(args.eval_receipt) if args.eval_receipt else None
        )
        layer = None
        if args.model_profile:
            from . import modelprofile as profile_mod

            try:
                profile = profile_mod.find_profile(args.model_profile)
            except profile_mod.ProfileError:
                profile = None
            layer = profile.layer() if profile is not None else None
        manifest = blend_manifest(
            house, harness=args.harness, model_profile=args.model_profile,
            task_type=args.task_type, repo=Path(args.repo) if args.repo else None,
            eval_receipt=receipt, catalog_index=index, model_profile_layer=layer,
        )
    except (house_mod.HouseError, evaluation_mod.EvaluationError, OSError) as exc:
        print(f"spindle: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(manifest, indent=2, sort_keys=True))
    else:
        print(f"{manifest['digest']}  harness={args.harness} "
              f"model_profile={args.model_profile or '-'} task_type={args.task_type or '-'}")
        print(f"  house v{house.version}, {len(manifest['house']['kernel'])} kernel skills, "
              f"{len(manifest['catalog'])} catalog sources")
    return 0


def register(sub) -> None:
    sp = sub.add_parser("schema", help="list or print Spindle's published record schemas")
    sp.add_argument("name", nargs="?", help="schema to print (omit to list)")
    sp.set_defaults(func=cmd_schema)

    sp = sub.add_parser("blend", help="print this machine's blend manifest (spindle.blend/v1)")
    sp.add_argument("--harness", required=True, help="claude, codex, pi, ...")
    sp.add_argument("--model-profile", help="the model profile the blend is for")
    sp.add_argument("--task-type", help="the task type the blend is for")
    sp.add_argument("--repo", help="add the repository's overlay (its house lock)")
    sp.add_argument("--here", action="store_const", const=".", dest="repo")
    sp.add_argument("--eval-receipt", metavar="PATH",
                    help="the spindle.evaluation-receipt/v2 that admitted this blend")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_blend)
