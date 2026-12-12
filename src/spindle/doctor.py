"""Fast, read-only local diagnostics for ``spindle doctor``."""

from __future__ import annotations

import os
import platform
import sys
from pathlib import Path
from typing import Any

from . import __version__, catalog, house, paths

DOCTOR_SCHEMA = "spindle.doctor/v1"


def _check_runtime() -> dict[str, Any]:
    py_ver = platform.python_version()
    py_ok = sys.version_info >= (3, 11)
    home = paths.spindle_home()
    return {
        "name": "runtime",
        "status": "ok" if py_ok else "fail",
        "summary": f"spindle {__version__} on Python {py_ver}",
        "details": {
            "spindle_version": __version__,
            "python_version": py_ver,
            "python_executable": sys.executable,
            "spindle_home": str(home),
            "spindle_home_exists": home.is_dir(),
        },
        "issues": [] if py_ok else [f"Python >= 3.11 required (found {py_ver})"],
    }


def _check_harnesses() -> tuple[dict[str, Any], tuple[str, ...], tuple[str, ...]]:
    detected = house.detect_harnesses()
    installed_error: str | None = None
    try:
        installed = house.installed_harnesses()
    except house.HouseError as exc:
        installed = ()
        installed_error = str(exc)

    entries: dict[str, dict[str, Any]] = {}
    for name in house.HARNESSES:
        rules_path = house.rules_target(name)
        skills_path = house.skills_target(name)
        entries[name] = {
            "detected": name in detected,
            "configured": name in installed,
            "rules_path": str(rules_path),
            "rules_exists": rules_path.is_file(),
            "skills_dir": str(skills_path) if skills_path is not None else None,
            "rules_only": name in house.RULES_ONLY,
        }

    issues: list[str] = []
    if installed_error:
        status = "fail"
        summary = "install record is unreadable"
        issues.append(installed_error)
    elif detected or installed:
        status = "ok"
        names = ", ".join(detected) if detected else "none"
        summary = (
            f"{len(detected)} detected ({names}); "
            f"{len(installed)} configured"
        )
    else:
        status = "warn"
        summary = "no supported agent harnesses detected on this machine"
        issues.append(
            "expected one of: " + ", ".join(house.HARNESSES)
        )

    check = {
        "name": "harnesses",
        "status": status,
        "summary": summary,
        "details": {
            "detected": list(detected),
            "configured": list(installed),
            "harnesses": entries,
        },
        "issues": issues,
    }
    return check, detected, installed


def _house_configured() -> bool:
    if os.environ.get("SPINDLE_HOUSE_DIR"):
        return True
    return house.config_file().is_file()


def _check_house(
    detected: tuple[str, ...], installed: tuple[str, ...]
) -> tuple[dict[str, Any], house.House | None]:
    if not _house_configured():
        return (
            {
                "name": "house",
                "status": "warn",
                "summary": "no house configured",
                "details": {"configured": False},
                "issues": [
                    "run `spindle house init <dir>` and `spindle house setup` to sync house rules"
                ],
            },
            None,
        )

    try:
        root = house.house_dir()
        loaded = house.load(root)
    except house.HouseError as exc:
        return (
            {
                "name": "house",
                "status": "fail",
                "summary": "configured house is invalid or unreadable",
                "details": {"configured": True, "error": str(exc)},
                "issues": [str(exc)],
            },
            None,
        )

    targets = tuple(
        name for name in house.HARNESSES if name in installed or name in detected
    )
    try:
        report = house.machine_status(loaded, targets)
    except house.HouseError as exc:
        return (
            {
                "name": "house",
                "status": "fail",
                "summary": "could not inspect house status",
                "details": {
                    "configured": True,
                    "dir": str(loaded.root),
                    "version": loaded.version,
                    "error": str(exc),
                },
                "issues": [str(exc)],
            },
            loaded,
        )

    house_meta = report["house"]
    harness_reports = report["harnesses"]
    failures: list[str] = []
    warnings: list[str] = []
    current_count = 0

    for name in targets:
        info = harness_reports[name]
        rules_state = info["rules"]["state"]
        kernel_drift = [
            skill for skill, state in info["kernel"].items() if state != "current"
        ]
        dangling = info["dangling"]
        is_current = rules_state == "current" and not kernel_drift and not dangling
        if is_current:
            current_count += 1
            continue

        parts: list[str] = []
        if rules_state != "current":
            parts.append(f"rules {rules_state}")
        if kernel_drift:
            parts.append(f"kernel drift ({', '.join(sorted(kernel_drift))})")
        if dangling:
            parts.append(f"{len(dangling)} dead link(s)")
        message = f"{name}: " + "; ".join(parts)
        if name in installed:
            failures.append(message)
        else:
            warnings.append(f"{message} (detected, not yet set up)")

    if failures:
        status = "fail"
        summary = (
            f"v{house_meta['version']} {house_meta['digest']} — "
            f"{len(failures)} configured harness(es) out of sync"
        )
        issues = failures + warnings + ["run `spindle house setup` to reconcile"]
    elif warnings:
        status = "warn"
        summary = (
            f"v{house_meta['version']} {house_meta['digest']} — "
            f"{current_count}/{len(targets)} harnesses current"
        )
        issues = warnings + ["run `spindle house setup` to sync detected harnesses"]
    elif not targets:
        status = "ok"
        summary = (
            f"v{house_meta['version']} {house_meta['digest']} "
            "(no harnesses detected)"
        )
        issues = []
    else:
        status = "ok"
        summary = (
            f"v{house_meta['version']} {house_meta['digest']} "
            f"({current_count}/{len(targets)} harnesses current)"
        )
        issues = []

    return (
        {
            "name": "house",
            "status": status,
            "summary": summary,
            "details": {
                "configured": True,
                "house": house_meta,
                "harnesses": harness_reports,
            },
            "issues": issues,
        },
        loaded,
    )


def _check_catalog(loaded_house: house.House | None) -> dict[str, Any]:
    idx_path = catalog.index_file()
    declared_sources: list[str] = []
    sources_error: str | None = None
    if loaded_house is not None:
        try:
            declared_sources = [src.slug for src in catalog.load_sources(loaded_house)]
        except house.HouseError as exc:
            sources_error = str(exc)

    if sources_error:
        return {
            "name": "catalog",
            "status": "fail",
            "summary": "catalog.toml is invalid",
            "details": {
                "index_path": str(idx_path),
                "index_exists": idx_path.is_file(),
                "error": sources_error,
            },
            "issues": [sources_error],
        }

    if not idx_path.is_file():
        if declared_sources:
            return {
                "name": "catalog",
                "status": "fail",
                "summary": (
                    f"catalog index missing ({len(declared_sources)} source(s) declared)"
                ),
                "details": {
                    "index_path": str(idx_path),
                    "index_exists": False,
                    "declared_sources": declared_sources,
                },
                "issues": ["run `spindle catalog sync` to build the local index"],
            }
        return {
            "name": "catalog",
            "status": "warn",
            "summary": "catalog index not synced yet",
            "details": {
                "index_path": str(idx_path),
                "index_exists": False,
                "declared_sources": declared_sources,
            },
            "issues": ["run `spindle catalog sync` once sources are configured"],
        }

    try:
        index = catalog.load_index()
    except house.HouseError as exc:
        return {
            "name": "catalog",
            "status": "fail",
            "summary": "catalog index is unreadable",
            "details": {
                "index_path": str(idx_path),
                "index_exists": True,
                "error": str(exc),
            },
            "issues": [str(exc), "run `spindle catalog sync` to rebuild the index"],
        }

    skills = index.get("skills") or []
    sources = index.get("sources") or []
    source_errors = [
        f"{src.get('slug', '?')}: {src['error']}"
        for src in sources
        if isinstance(src, dict) and src.get("error")
    ]
    synced_at = index.get("synced_at")
    status = "warn" if source_errors else "ok"
    summary = f"{len(skills)} skill(s) indexed from {len(sources)} source(s)"
    if synced_at:
        summary += f" (synced {synced_at})"

    return {
        "name": "catalog",
        "status": status,
        "summary": summary,
        "details": {
            "index_path": str(idx_path),
            "index_exists": True,
            "skill_count": len(skills),
            "source_count": len(sources),
            "synced_at": synced_at,
            "house_version": index.get("house_version"),
            "declared_sources": declared_sources,
            "source_errors": source_errors,
        },
        "issues": source_errors,
    }


def run_diagnostics() -> dict[str, Any]:
    """Run fast, read-only local health checks across runtime, harnesses, house, and catalog."""
    runtime_check = _check_runtime()
    harnesses_check, detected, installed = _check_harnesses()
    house_check, loaded_house = _check_house(detected, installed)
    catalog_check = _check_catalog(loaded_house)

    checks = [runtime_check, harnesses_check, house_check, catalog_check]
    statuses = {c["status"] for c in checks}
    if "fail" in statuses:
        overall = "fail"
    elif "warn" in statuses:
        overall = "warn"
    else:
        overall = "ok"

    return {
        "schema": DOCTOR_SCHEMA,
        "ok": overall != "fail",
        "status": overall,
        "environment": runtime_check["details"],
        "checks": checks,
    }


def format_report(report: dict[str, Any]) -> str:
    """Render a concise human-readable diagnostic summary."""
    env = report["environment"]
    lines = [
        f"spindle {env['spindle_version']} "
        f"(python {env['python_version']}, home {env['spindle_home']})",
        "",
    ]
    for check in report["checks"]:
        badge = f"[{check['status']}]"
        lines.append(f"  {badge:<6} {check['name']:<10} {check['summary']}")
        for issue in check.get("issues") or ():
            lines.append(f"           - {issue}")
    lines.append("")
    lines.append(f"status: {report['status'].upper()}")
    return "\n".join(lines)
