#!/usr/bin/env bash
# Runtime receipts contract: the installed `spindle-lab receipts` reads a fixed
# job-runner state, house status and usage ledger with a scrubbed environment, and its
# output validates against the published spindle.receipts/v1 schema and matches
# the known coverage and outcome numbers.
#
#   scripts/ci-receipts.sh            # after `uv sync --extra dev`
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
F="$ROOT/tests/fixtures/receipts"
W=$(mktemp -d "${TMPDIR:-/tmp}/spindle-receipts.XXXXXX")
trap 'rm -rf "$W"' EXIT
mkdir -p "$W/home"
BIN="$ROOT/.venv/bin"

env -i HOME="$W/home" PATH="$BIN:/usr/bin:/bin" LANG=C.UTF-8 \
  "$BIN/spindle-lab" receipts --jobs-state "$F/runner" --house-status "$F/house-status.json" \
  --usage "$F/usage.jsonl" --since 2026-11-01 --json > "$W/receipts.json"
"$BIN/spindle" schema receipts > "$W/schema.json"

"$BIN/python" - "$W/receipts.json" "$W/schema.json" <<'PY'
import json, sys
from jsonschema import Draft202012Validator
report, schema = (json.load(open(p)) for p in sys.argv[1:3])
errors = [f"{list(e.path)}: {e.message}" for e in Draft202012Validator(schema).iter_errors(report)]
assert not errors, errors
host = report["coverage"]["by_host"][0]
assert (host["jobs"], host["task_type"], host["brief"], host["skills_offered"],
        host["house_current"]) == (3, 2, 2, 1, 3), host
review = next(r for r in report["outcomes"]["by_task_type"] if r["task_type"] == "review")
assert (review["success_rate"], review["reports"]["accepted"], review["reports"]["rejected"],
        review["job_ids"]["failed"]) == (0.5, 1, 1, ["20261204T110000_bbbbbb"]), review
assert not report["gaps"], report["gaps"]
print(f"receipts contract: pass ({host['jobs']} jobs, schema {report['schema']})")
PY
