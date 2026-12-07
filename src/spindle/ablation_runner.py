"""Reusable isolated-worktree ablation runner for `spindle eval matrix run`.

Reads the standard `SPINDLE_EVAL_*` environment contract written by
`spindle.minimalism._run_one()`, executes an agent command in an isolated
temporary git worktree at `base_ref`, audits opened files in the transcript,
blinds the resulting diff (`minimalism.blind_diff`), runs deterministic probe
checks and an optional blinded judge command, and writes `result.json` with
all six gates, score, evidence, metrics, and `opened_files`.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from . import minimalism


class RunnerError(RuntimeError):
    """Raised when an ablation runner invocation is misconfigured or fails."""


def _as_argv(value: Any, name: str) -> list[str]:
    if isinstance(value, str) and value.strip():
        return shlex.split(value)
    if isinstance(value, list) and value and all(isinstance(v, str) and v for v in value):
        return list(value)
    raise RunnerError(f"fixture field {name!r} must be a non-empty command string or argv list")


def _apply_arm_overlay(worktree: Path, arm_kind: str, artifact: Path | None) -> list[str]:
    """Apply an arm's artifact overlay into *worktree* (or strip for `no-skill`)."""
    applied: list[str] = []
    if arm_kind == "no-skill":
        for rel in ("AGENTS.md", "CLAUDE.md", "SOUL.md", "RULES.md", ".cursorrules"):
            target = worktree / rel
            if target.is_file() or target.is_symlink():
                target.unlink()
                applied.append(f"removed:{rel}")
        for rel_dir in (".agents/skills", ".claude/skills", ".cursor/rules"):
            target_dir = worktree / rel_dir
            if target_dir.exists():
                shutil.rmtree(target_dir)
                applied.append(f"removed:{rel_dir}")
        return applied
    if artifact is None or not artifact.exists():
        return applied
    if artifact.is_file():
        dest = worktree / artifact.name
        shutil.copy2(artifact, dest)
        applied.append(f"copied:{artifact.name}")
    elif artifact.is_dir():
        for src in sorted(artifact.rglob("*")):
            if src.is_symlink() or not src.is_file():
                continue
            rel = src.relative_to(artifact)
            dest = worktree / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
            applied.append(f"copied:{rel.as_posix()}")
    return applied


def _run_subprocess(
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: int,
    stdin_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        input=stdin_text,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _make_gates(
    *,
    agent_ok: bool,
    probe_ok: bool,
    judge_ok: bool | None,
    leak_count: int,
    agent_detail: str,
    probe_detail: str,
) -> dict[str, dict[str, str | None]]:
    behavior_ok = agent_ok and probe_ok and (judge_ok is not False)
    return {
        "availability": {"status": "pass", "evidence": "isolated worktree created"},
        "activation": {
            "status": "pass" if agent_ok else "fail",
            "evidence": agent_detail,
        },
        "routing": {
            "status": "pass" if leak_count == 0 else "fail",
            "evidence": (
                "no unexpected transcript reads"
                if leak_count == 0
                else f"{leak_count} unexpected transcript read(s)"
            ),
        },
        "authorization": {"status": "pass", "evidence": "ran inside isolated temporary worktree"},
        "behavior": {
            "status": "pass" if behavior_ok else "fail",
            "evidence": probe_detail,
        },
        "adapter": {"status": "pass", "evidence": "ablation_runner v1 contract"},
    }


def run_case(
    *,
    fixture_path: Path,
    result_path: Path,
    arm_id: str,
    arm_kind: str,
    artifact_path: Path | None = None,
    case_id: str = "case",
    split: str = "held_out",
    repeat: int = 1,
) -> dict[str, Any]:
    """Execute one isolated-worktree ablation case and write `result_path`."""
    try:
        fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RunnerError(f"cannot read fixture {fixture_path}: {exc}") from exc
    if not isinstance(fixture, dict):
        raise RunnerError("fixture must be a JSON object")

    repo_raw = fixture.get("repo_path")
    if not isinstance(repo_raw, str) or not repo_raw.strip():
        raise RunnerError("fixture requires 'repo_path'")
    repo = Path(repo_raw)
    if not repo.is_absolute():
        repo = (fixture_path.parent / repo).resolve()
    base_ref = str(fixture.get("base_ref") or "HEAD")
    task_prompt = str(fixture.get("task_prompt") or "")
    agent_argv = _as_argv(fixture.get("agent_cmd"), "agent_cmd")
    probe_argv = _as_argv(fixture.get("probe_cmd"), "probe_cmd")
    judge_argv = (
        _as_argv(fixture.get("judge_cmd"), "judge_cmd") if fixture.get("judge_cmd") else None
    )
    timeout_s = int(fixture.get("timeout_seconds") or 300)
    expected_files = [str(p) for p in (fixture.get("expected_files") or ())]
    offered_files = [str(p) for p in (fixture.get("offered_files") or ())]
    extra_tokens = [
        str(t)
        for t in (fixture.get("extra_blind_tokens") or ())
        if isinstance(t, str) and t
    ] + [arm_id, arm_kind]

    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="spindle-ablation-wt-") as temp_root:
        worktree = Path(temp_root) / "worktree"
        added = _git(repo, "worktree", "add", "--detach", str(worktree), base_ref)
        if added.returncode != 0:
            raise RunnerError(f"git worktree add failed: {added.stderr.strip()}")
        try:
            applied = _apply_arm_overlay(worktree, arm_kind, artifact_path)
            transcript_path = Path(temp_root) / "transcript.log"
            agent_env = {
                **os.environ,
                "SPINDLE_ABLATION_WORKTREE": str(worktree),
                "SPINDLE_ABLATION_PROMPT": task_prompt,
                "SPINDLE_ABLATION_TRANSCRIPT": str(transcript_path),
                "SPINDLE_ABLATION_CASE_ID": case_id,
                "SPINDLE_ABLATION_SPLIT": split,
                "SPINDLE_ABLATION_REPEAT": str(repeat),
            }
            agent_proc = _run_subprocess(
                agent_argv,
                cwd=worktree,
                env=agent_env,
                timeout=timeout_s,
                stdin_text=task_prompt or None,
            )
            transcript_text = (
                transcript_path.read_text(encoding="utf-8", errors="replace")
                if transcript_path.is_file()
                else ""
            ) + "\n" + (agent_proc.stdout or "") + "\n" + (agent_proc.stderr or "")
            read_audit = minimalism.audit_transcript_reads(
                transcript_text,
                expected_files=expected_files,
                offered_files=offered_files,
            )

            diff_proc = _git(worktree, "diff", "--no-color")
            blinded = minimalism.blind_diff(
                diff_proc.stdout or "",
                extra_tokens=extra_tokens,
            )

            probe_proc = _run_subprocess(
                probe_argv,
                cwd=worktree,
                env={**os.environ, "SPINDLE_ABLATION_WORKTREE": str(worktree)},
                timeout=timeout_s,
            )
            probe_ok = probe_proc.returncode == 0
            agent_ok = agent_proc.returncode == 0

            judge_score: float | None = None
            judge_ok: bool | None = None
            judge_detail: str | None = None
            if judge_argv is not None:
                judge_input = json.dumps(
                    {
                        "blinded_diff": blinded["blinded_text"],
                        "blinded_digest": blinded["blinded_digest"],
                        "probe_exit_code": probe_proc.returncode,
                        "probe_stdout": (probe_proc.stdout or "")[:8000],
                    },
                    sort_keys=True,
                )
                judge_proc = _run_subprocess(
                    judge_argv,
                    cwd=Path(temp_root),
                    env={**os.environ},
                    timeout=timeout_s,
                    stdin_text=judge_input,
                )
                judge_ok = judge_proc.returncode == 0
                if judge_ok:
                    try:
                        parsed = json.loads(judge_proc.stdout)
                        raw_score = float(parsed["score"])
                        judge_score = max(0.0, min(1.0, raw_score))
                        judge_detail = str(parsed.get("reason") or "judge scored")
                    except (ValueError, KeyError, TypeError) as exc:
                        judge_ok = False
                        judge_detail = f"invalid judge JSON: {exc}"
                else:
                    judge_detail = f"judge exit {judge_proc.returncode}"

            if judge_score is not None:
                score = judge_score if probe_ok else min(judge_score, 0.5)
            else:
                score = 1.0 if (agent_ok and probe_ok) else 0.0

            gates = _make_gates(
                agent_ok=agent_ok,
                probe_ok=probe_ok,
                judge_ok=judge_ok,
                leak_count=len(read_audit["unexpected_reads"]),
                agent_detail=f"agent exit {agent_proc.returncode}",
                probe_detail=f"probe exit {probe_proc.returncode}",
            )
            payload: dict[str, Any] = {
                "score": score,
                "gates": gates,
                "evidence": {
                    "overlay_applied": applied,
                    "blinded_digest": blinded["blinded_digest"],
                    "redactions": blinded["redactions"],
                    "transcript_audit_id": read_audit["audit_id"],
                    "unopened_expected": read_audit["unopened_expected"],
                    "unopened_offered": read_audit["unopened_offered"],
                    "unexpected_reads": read_audit["unexpected_reads"],
                    "judge_detail": judge_detail,
                },
                "metrics": {
                    "duration_ms": int((time.monotonic() - started) * 1000),
                    "diff_bytes": len(diff_proc.stdout or ""),
                    "opened_file_count": len(read_audit["opened_files"]),
                    "unexpected_read_count": len(read_audit["unexpected_reads"]),
                },
                "opened_files": read_audit["opened_files"],
            }
            result_path.parent.mkdir(parents=True, exist_ok=True)
            result_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            return payload
        finally:
            _git(repo, "worktree", "remove", "--force", str(worktree))


def run_from_env() -> dict[str, Any]:
    """Entry point invoked by `spindle eval matrix run` via `SPINDLE_EVAL_*` env vars."""
    fixture_raw = os.environ.get("SPINDLE_EVAL_FIXTURE", "").strip()
    result_raw = os.environ.get("SPINDLE_EVAL_RESULT_PATH", "").strip()
    arm_id = os.environ.get("SPINDLE_EVAL_ARM", "").strip()
    arm_kind = os.environ.get("SPINDLE_EVAL_ARM_KIND", "").strip()
    if not (fixture_raw and result_raw and arm_id and arm_kind):
        raise RunnerError(
            "missing required SPINDLE_EVAL_{FIXTURE,RESULT_PATH,ARM,ARM_KIND} environment variables"
        )
    artifact_raw = os.environ.get("SPINDLE_EVAL_ARTIFACT", "").strip()
    return run_case(
        fixture_path=Path(fixture_raw),
        result_path=Path(result_raw),
        arm_id=arm_id,
        arm_kind=arm_kind,
        artifact_path=Path(artifact_raw) if artifact_raw else None,
        case_id=os.environ.get("SPINDLE_EVAL_CASE_ID", "case"),
        split=os.environ.get("SPINDLE_EVAL_SPLIT", "held_out"),
        repeat=int(os.environ.get("SPINDLE_EVAL_REPEAT", "1")),
    )
