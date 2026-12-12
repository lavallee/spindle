# Spindle Examples

Runnable, keyless examples for trying Spindle's house/catalog selection, paired behavioral
evaluation, and package distribution fixtures without API keys or global machine edits.

## 1. 60-Second Keyless Starter House Walkthrough

Run in an isolated temporary `HOME` so your real harness configs are untouched:

```bash
W=$(mktemp -d)
mkdir -p "$W/home/.claude"
HOME="$W/home" spindle-select house init "$W/house"
HOME="$W/home" spindle-select house setup --harness claude
HOME="$W/home" spindle-select catalog sync
HOME="$W/home" spindle-select find "reproduce a flaky test before editing code"
HOME="$W/home" spindle-select use local/debug-systematically
rm -rf "$W"
```

For the full clean-machine keyless composition test (which also pins a public GitHub skill and
verifies `brief --json`, `report`, `usage`, `blend`, and `spindle-lab freshness`), run:

```bash
bash scripts/ci-composition.sh
```

## 2. Deterministic Paired Evaluation (`evaluation-sample/`)

Runs a local, deterministic paired evaluation (development + held-out split) and checks promotion
eligibility:

```bash
uv run --extra dev spindle eval run \
  --receipt /tmp/spindle-eval-sample.json \
  examples/evaluation-sample/eval.toml
```

Expected summary output:

```text
development: cases=1 errors=0 baseline=0.4 variant=0.8 delta=0.4 n=1
held_out: cases=1 errors=0 baseline=0.5 variant=0.75 delta=0.25 n=1
promotion: eligible (held-out-improvement)
```

## 3. Outcome UAT Evaluation (`outcome-uat/`)

See [`outcome-uat/README.md`](outcome-uat/README.md) for the held-out outcome evaluation suite.

## 4. Sample Package & Distribution Fixtures (`spindle-sample/`)

`spindle-sample/` contains an example skill package (`packages/sample-planning`), distribution
(`distributions/spindle-sample`), doctrine, peers, and profiles exercised by the test suite:

```bash
uv run --extra dev pytest tests/test_sample_example.py tests/test_examples_smoke.py
```
