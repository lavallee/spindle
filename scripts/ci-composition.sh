#!/usr/bin/env bash
# Clean-machine, keyless composition test (D9 acceptance).
#
# A stranger's path with open pieces only: a fresh venv and an empty HOME, no
# estate environment and no keys. Install Spindle from this checkout, create a
# house, add Yoinker (a public skill) to the catalog at a pinned commit, select
# skills for a task, read one, and record the outcome.
#
#   scripts/ci-composition.sh            # needs uv and network access to GitHub
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
YOINKER="github:lavallee/yoinker@c02d6921ada8cab29ed45dc175733ab8ae24d598"
W=$(mktemp -d "${TMPDIR:-/tmp}/spindle-composition.XXXXXX")
trap 'rm -rf "$W"' EXIT
mkdir -p "$W/home/.claude"

uv venv -q --python "${PYTHON_VERSION:-3.12}" "$W/venv"
uv pip install -q --python "$W/venv/bin/python" "$ROOT"

# Everything below runs with a scrubbed environment: no SPINDLE_*, no keys, no
# Somm on PATH, nothing from the developer's HOME.
run() {
  env -i HOME="$W/home" PATH="$W/venv/bin:/usr/bin:/bin" LANG=C.UTF-8 "$@"
}
py() { run "$W/venv/bin/python" -c "$1"; }
step() { printf '%s\n' "-- $*"; }

step "house init (starter house)"
run spindle-select house init "$W/house" >/dev/null
step "house setup --harness claude"
run spindle-select house setup --harness claude >/dev/null
grep -q "spindle:house:begin" "$W/home/.claude/CLAUDE.md"

step "catalog: add Yoinker pinned, sync"
cat >> "$W/house/catalog.toml" <<TOML

[[source]]
slug = "yoinker"
ref = "$YOINKER"
include = ["skills/*"]
TOML
run spindle-select catalog sync >/dev/null

step "brief --json (keyless: lexical)"
TASK="Should we adopt this external tool? Assess the open-source library before taking it on"
run spindle-select brief --json "$TASK" > "$W/brief.json"
SEL=$(py "
import json
b = json.load(open('$W/brief.json'))
r = b['record']
assert b['schema'] == 'spindle.brief/v1' and r['schema'] == 'spindle.selection/v1', b.keys()
assert r['confidence'] == 'lexical' and r['judge'] == 'none', (r['judge'], r['judge_note'])
assert r['judge_note'] == 'no judge configured', r['judge_note']
assert b['prompt_block'].startswith('## Skills on demand'), b['prompt_block'][:60]
print(b['selection'])")

step "find --json ranks the Yoinker skill"
run spindle-select find --json --job ci-1 "$TASK" > "$W/find.json"
py "
import json
s = json.load(open('$W/find.json'))
refs = [c['ref'] for c in s['candidates']]
assert 'yoinker/yoinker' in refs[:3], refs"

step "use, report, usage"
SKILL=$(run spindle-select use yoinker/yoinker --job ci-1)
test -f "$SKILL"
run spindle-select report --selection "$SEL" --job ci-1 --outcome accepted \
  --loaded yoinker/yoinker --helped yoinker/yoinker --task-type research --json > "$W/outcome.json"
run spindle-select report --selection "$SEL" --job ci-1 --outcome accepted \
  --loaded yoinker/yoinker --helped yoinker/yoinker --task-type research --json >/dev/null
run spindle-select usage --json > "$W/usage.json"
py "
import json
o = json.load(open('$W/outcome.json'))
assert o['schema'] == 'spindle.outcome/v1' and o['task_type'] == 'research', o
u = json.load(open('$W/usage.json'))['yoinker/yoinker']
assert u['helped'] == 1 and u['loaded'] >= 1, u"

step "blend manifest"
run spindle-select blend --harness claude --json > "$W/blend.json"
py "
import json
b = json.load(open('$W/blend.json'))
assert b['schema'] == 'spindle.blend/v1' and b['digest'].startswith('sha256:')
assert any(c['slug'] == 'yoinker' for c in b['catalog'])"

step "lab freshness (keyless, no model catalog: reports, never blocks)"
run spindle-lab freshness --write --json > "$W/freshness.json"
py "
import json
f = json.load(open('$W/freshness.json'))
assert f['schema'] == 'spindle.eval-freshness/v1' and f['catalog'] == 'no model catalog configured', f"

echo "composition: pass"
