"""Verify version agreement across package metadata, plugins, docs, and llms.txt parity."""

from __future__ import annotations

import difflib
import json
import re
import sys
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

_INSTALL_TAG_RE = re.compile(
    r"spindle@v([0-9]+\.[0-9]+\.[0-9]+(?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?)"
)
_LLMS_HEADING_RE = re.compile(r"^# Spindle \(v([^)]+)\)", re.MULTILINE)
_INIT_FALLBACK_RE = re.compile(r'__version__\s*=\s*"([^"]+)"')
_ROOT_DOCS_REF_RE = re.compile(r"\[docs/([^\]]+)\]\(docs/\1\)")
_ROOT_EXAMPLES_REF_RE = re.compile(r"\[(examples/[^\]]+)\]\(\1\)")

_BUNDLE_ROOT = "[docs/bundle.md](docs/bundle.md) (or <https://lavallee.github.io/spindle/bundle.md>)"
_BUNDLE_SITE = "[bundle.md](bundle.md)"
_SITE_PREFIX = "https://lavallee.github.io/spindle/"
_GITHUB_BLOB_PREFIX = "https://github.com/lavallee/spindle/blob/main/"


def normalize_root_llms(text: str) -> str:
    """Normalize root ``llms.txt`` link prefixes to match ``docs/llms.txt``."""
    normalized = text.replace(_BUNDLE_ROOT, _BUNDLE_SITE)
    normalized = normalized.replace(f"]({_SITE_PREFIX}", "](")
    normalized = _ROOT_DOCS_REF_RE.sub(
        rf"[\1]({_GITHUB_BLOB_PREFIX}docs/\1)",
        normalized,
    )
    normalized = _ROOT_EXAMPLES_REF_RE.sub(
        rf"[\1]({_GITHUB_BLOB_PREFIX}\1)",
        normalized,
    )
    return normalized


def _check_json_version(path: Path, rel: str, expected: str, errors: list[str]) -> None:
    if not path.is_file():
        errors.append(f"{rel}: file missing")
        return
    data = json.loads(path.read_text(encoding="utf-8"))
    actual = data.get("version")
    if actual != expected:
        errors.append(f"{rel}: version {actual!r} != {expected!r}")


def _check_install_tags(path: Path, rel: str, expected: str, errors: list[str]) -> None:
    if not path.is_file():
        errors.append(f"{rel}: file missing")
        return
    text = path.read_text(encoding="utf-8")
    matches = _INSTALL_TAG_RE.findall(text)
    if not matches:
        errors.append(f"{rel}: no spindle@v<version> install tag found")
        return
    mismatched = sorted({m for m in matches if m != expected})
    if mismatched:
        errors.append(f"{rel}: install tag version(s) {mismatched} != {expected!r}")


def _check_llms_file(path: Path, rel: str, expected: str, errors: list[str]) -> str | None:
    if not path.is_file():
        errors.append(f"{rel}: file missing")
        return None
    text = path.read_text(encoding="utf-8")
    heading = _LLMS_HEADING_RE.search(text)
    if not heading:
        errors.append(f"{rel}: missing '# Spindle (v<version>)' heading")
    elif heading.group(1) != expected:
        errors.append(f"{rel}: heading version {heading.group(1)!r} != {expected!r}")
    _check_install_tags(path, rel, expected, errors)
    return text


def check_version_sync(
    root: Path = REPO_ROOT,
    *,
    package_version: str | None = None,
) -> list[str]:
    """Return a list of version or llms.txt parity drift errors (empty when clean)."""
    errors: list[str] = []
    pyproject_path = root / "pyproject.toml"
    if not pyproject_path.is_file():
        return ["pyproject.toml: file missing"]

    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    expected = pyproject.get("project", {}).get("version")
    if not isinstance(expected, str) or not expected:
        return ["pyproject.toml: missing [project].version"]

    # Runtime package version check
    runtime_version = package_version
    if runtime_version is None and root.resolve() == REPO_ROOT.resolve():
        import spindle

        runtime_version = spindle.__version__
    if runtime_version is not None and runtime_version != expected:
        errors.append(f"spindle.__version__: {runtime_version!r} != {expected!r}")

    # Fallback literal in src/spindle/__init__.py
    init_path = root / "src" / "spindle" / "__init__.py"
    if init_path.is_file():
        init_text = init_path.read_text(encoding="utf-8")
        match = _INIT_FALLBACK_RE.search(init_text)
        if not match:
            errors.append("src/spindle/__init__.py: missing fallback __version__ literal")
        elif match.group(1) != expected:
            errors.append(
                f"src/spindle/__init__.py: fallback {match.group(1)!r} != {expected!r}"
            )

    # Plugin manifests
    _check_json_version(
        root / ".claude-plugin" / "plugin.json",
        ".claude-plugin/plugin.json",
        expected,
        errors,
    )
    _check_json_version(
        root / ".codex-plugin" / "plugin.json",
        ".codex-plugin/plugin.json",
        expected,
        errors,
    )

    # README install tag
    _check_install_tags(root / "README.md", "README.md", expected, errors)

    # llms.txt and docs/llms.txt version + parity
    root_llms = _check_llms_file(root / "llms.txt", "llms.txt", expected, errors)
    docs_llms = _check_llms_file(
        root / "docs" / "llms.txt", "docs/llms.txt", expected, errors
    )
    if root_llms is not None and docs_llms is not None:
        normalized_root = normalize_root_llms(root_llms)
        if normalized_root != docs_llms:
            diff = "".join(
                difflib.unified_diff(
                    normalized_root.splitlines(keepends=True),
                    docs_llms.splitlines(keepends=True),
                    fromfile="llms.txt (normalized)",
                    tofile="docs/llms.txt",
                    n=1,
                )
            )
            errors.append(f"llms.txt <-> docs/llms.txt parity drift:\n{diff.rstrip()}")

    return errors


def main(argv: list[str] | None = None) -> int:
    root = Path(argv[0]).resolve() if argv else REPO_ROOT
    errors = check_version_sync(root)
    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    ver = pyproject["project"]["version"]
    print(f"OK: version {ver} and llms.txt parity in sync across {root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
