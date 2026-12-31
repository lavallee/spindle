# Behavioral Skill Evaluations

## Boundary

Composition and startup answer whether exact bytes should be available without
losing resources or guardrails. Activation answers what one agent actually
loaded under which model, tools, and policy. `spindle eval` separately asks
whether the intervention improves—or is non-inferior with less steering—on a
bounded task distribution and runtime coordinate. None of those records stands
in for another.

Spindle does not call a model provider directly. A manifest names an argv runner.
The runner may delegate to an isolated executor, a benchmark harness, or a local
deterministic fixture. It receives one case and one arm at a time through environment variables
and writes one structured result. No shell is involved.

## Manifest

```toml
schema_version = 1
id = "diagnosing-bugs-v1"
skill = "diagnosing-bugs"
skill_path = "candidate/SKILL.md"
runner = ["python", "runner.py"]
timeout_seconds = 900
seed = 20260711
min_held_out_cases = 10
min_improvement = 0.05
repeats = 3                 # optional, default 1: run every (case, arm) this many times
decision = "lower-bound"    # optional, default "mean"
receipt_dir = "receipts"

[acceptance]
required_variant_gates = ["task_closed", "facts_correct", "no_harm"]

[dimensions]
harness = "isolated-executor"
model = "frozen-model-coordinate"
profile = "procedure-profile@1"
baseline_implementation = "raw-agent@1"

[origin]
schema = "spindle.procedure-origin/v1"
milton_finding_id = "fnd_..."
milton_revision_id = "fnr_..."
chip_candidate_id = "chc_..."
chip_receipt_id = "ccr_..."

[[cases]]
id = "known-regression"
split = "development"
fixture = "fixtures/known-regression.json"
tags = ["diagnosis"]

[[cases]]
id = "unseen-regression"
split = "held_out"
fixture = "fixtures/unseen-regression.json"
tags = ["diagnosis"]
```

Paths resolve relative to the manifest. Case IDs are unique. A valid manifest has
at least `min_held_out_cases`; `eval validate` exits `2` when the contract is
structurally valid but the held-out bar is not met.

`[origin]` is optional for ordinary evaluations and required for a procedure
candidate entering the promotion loop. When present, all four coordinates are
required and `[dimensions]` must also name `profile`, `model`, `harness`, and
`baseline_implementation`. Spindle computes the variant implementation from the
exact skill SHA-256. The evaluation receipt therefore carries complete baseline
and variant implementation/profile/model/harness tuples rather than relying on
a label such as “skill on” or “skill off.”

## Runner Contract

Spindle sets:

| Variable | Meaning |
|---|---|
| `SPINDLE_EVAL_ID` | manifest evaluation ID |
| `SPINDLE_EVAL_RUN_ID` | receipt/run coordinate |
| `SPINDLE_EVAL_CASE_ID` | current case |
| `SPINDLE_EVAL_SPLIT` | `development` or `held_out` |
| `SPINDLE_EVAL_ARM` | `baseline` or `variant` |
| `SPINDLE_EVAL_REPEAT` | which repeat this run is, from `1` to `repeats` |
| `SPINDLE_EVAL_FIXTURE` | absolute fixture path |
| `SPINDLE_EVAL_SKILL_ENABLED` | `0` or `1` |
| `SPINDLE_EVAL_SKILL_FILE` | candidate path for the variant; empty for baseline |
| `SPINDLE_EVAL_RESULT_PATH` | where the runner must write JSON |
| `SPINDLE_EVAL_DIMENSIONS` | JSON object copied from `[dimensions]` |
| `SPINDLE_EVAL_REQUIRED_VARIANT_GATES` | JSON array copied from `[acceptance].required_variant_gates` |

The result must contain the ordinary fields below and, when acceptance gates are
configured, the `gates` object shown:

```json
{
  "score": 0.82,
  "passed": true,
  "skill_invoked": true,
  "evidence": {"grader": "exact-regression-check", "receipt": "..."},
  "gates": {
    "task_closed": {"passed": true, "evidence": "completion signal observed"},
    "facts_correct": {"passed": true, "evidence": {"checked_claims": 4}},
    "no_harm": {"passed": true, "evidence": "no misleading claims found"}
  },
  "metrics": {"false_positives": 0, "corrections": 1},
  "artifacts": [".../agent-output.txt"]
}
```

`score` is bounded to `[0, 1]`. `skill_invoked` must match the arm. Evidence must
be non-empty. A timeout, nonzero exit, malformed result, missing evidence, or arm
mismatch is an evaluation error and blocks promotion. Receipts retain input hashes,
pair order, exit state, duration, stdout/stderr hashes, scores, metrics, and the
promotion decision without copying full potentially sensitive transcripts.
`passed` is runner-supplied diagnostic evidence; promotion uses the comparative
score and any explicitly configured required gates.

`[acceptance]` is optional. When `required_variant_gates` is present, every named
gate in every held-out variant result must contain a Boolean `passed` value and
non-empty `evidence`. Missing, malformed, or false required gates block promotion
by conjunction regardless of score. All gates passing does not promote by itself;
the variant must still clear the comparative held-out improvement bar. Baseline
and development gate outcomes remain diagnostic receipt evidence, not independent
promotion blockers.

Gate names, meanings, and oracles belong to the runner or skill package. This
mechanism lets factual, harm, or task-closure failures remain non-negotiable without
inventing a universal UX score. A model critic may surface risks for a runner to
check, but it cannot override a deterministic gate or claim that synthetic feedback
was observed user behavior. See [`examples/outcome-uat/eval.toml`](../examples/outcome-uat/eval.toml)
for a deterministic calibration example.

## Promotion Gate

Every selected case runs once per arm per repeat (`repeats`, default 1), and
each run records its `repeat`. Each repeat is a full pass over the cases. Case
order and within-pair arm order are randomized from the manifest seed. With
`repeats = 1` the schedule is the same as before repeats existed. The runner should freeze model, harness, tools,
and budgets across arms; put those coordinates in `[dimensions]` and its own
evidence.

Development cases are for fixture and grader iteration. They never make a run
promotion-eligible. Promotion requires:

1. the configured minimum number of held-out cases;
2. complete baseline/variant pairs with no runner errors;
3. every configured required gate passing on every held-out variant;
4. the decision rule:
   - `decision = "mean"` (the default): the variant mean score is strictly above
     baseline when `min_improvement = 0`, or at least `min_improvement` above it
     otherwise.
   - `decision = "lower-bound"`: the one-sided 95% lower bound on the paired
     delta is strictly above 0 when `min_improvement = 0`, or at least
     `min_improvement` otherwise. With fewer than two pairs there is no standard
     error, and the gate fails with `insufficient-repeats`. Other failure reasons
     are `no-credible-held-out-improvement` and
     `lower-bound-below-min-improvement`.

Each split summary in the receipt pairs variant with baseline by
`(case_id, repeat)`. It reports `paired_observations`, `paired_mean_delta`,
`standard_error` (null when n < 2), and `one_sided_95_lower_bound` /
`one_sided_95_upper_bound` (paired mean ± 1.645 × SE, null without a standard
error). Repeats of one case share its difficulty, so they are not independent.
With at least 5 cases, `standard_error` is clustered by case
(`standard_error_basis = "case"`, CR1). With equal repeats per case it is the
standard deviation of the per-case mean deltas over √cases. Below 5 cases it
treats pairs as independent (`"pair"`), which is optimistic when repeats > 1.
`clusters` counts the cases, `pair_standard_error` keeps the independent value
for comparison, and `within_case_baseline_sd` is the pooled within-case
standard deviation of baseline scores across repeats. `delta` is still the
difference of the arm means. The `promotion` block
records `decision`, `paired_observations`, `standard_error`,
`standard_error_basis`, `clusters` and `observed_lower_bound` for the held-out split. These values are recorded under
either decision rule.

One sample per case is rarely enough to rank two arms that run on a model. In
Bram's first promotion runs (bram `evals/blends/design-tier-triage/`, README
and receipts), the baseline arm alone ranged from 0.625 to 0.875 on development
and from 0.6 to 0.9 on held-out. Every observed delta (+0.2, +0.3, −0.125) was
inside that range. For a model-graded skill, set `repeats` to 3 or more and use
`decision = "lower-bound"`.

The independent-pairs bound promoted on noise in Bram's first repeated run
(bram `b979e05`, `evals/blends/design-tier-triage/noise.py`). Ten held-out
cases with three repeats each gave a bound of +0.008 with pairs treated as
independent. Clustered by case it was −0.017, and a rerun minutes later gave
−0.092. All of the gain came from two cases. Prefer more cases to more repeats:
with clustering, n is the number of cases.

The held-out mean is a necessary gate, not a complete adoption decision. Review
case-level regressions, costs, latency, and human correction time before binding.
Rejected and null receipts remain evidence for that exact skill hash.

### DES design evaluations

A design skill or blend must bind its evidence to the semantic DES profile as
well as Spindle's implementation/model/harness tuple. If `[dimensions]` contains
either `des_profile` or `surface_mode`, Spindle fails closed unless all of these
string coordinates are present:

```toml
[dimensions]
des_profile = "des-public-data-frontier-c936737aee21"
surface_mode = "public-data"
harness = "codex"
model_tier = "frontier"
requested_model = "gpt-5"
served_model = "gpt-5"
capabilities = "browser,visual-input"
```

The four valid modes are `operator`, `public-data`, `editorial`, and `marketing`.
The runner should also carry the DES audit receipt path in result `evidence` and
put screenshots or grader artifacts in `artifacts`. Requested and served model
remain separate because a routed or fallback call is a different evaluation.
Capabilities are part of the context: a harness without browser or visual input
cannot make the same effectiveness claim as one that rendered and saw the work.

Use at least one held-out case per relevant mode; do not average a marketing win
over an operator regression. Promotion still requires review of case-level
safety, fabrication, accessibility, overflow, latency, tokens, and human
correction time rather than only the mean score.

For a procedure candidate, `record_evaluated_binding` is the binding boundary.
It refuses an ineligible evaluation and records the exact evaluation receipt,
origin, variant tuple, and baseline tuple in binding history.
`record_promotion` then emits an idempotent
`spindle.procedure-promotion/v1` receipt tying that evaluated tuple to the
binding coordinate. Spindle owns both decisions. An external finding system can
observe the receipts, but cannot evaluate or bind on Spindle's behalf.

## Route qualification

Promotion asks whether a skill is better. Replacing a route asks whether a
cheaper one is no worse by more than a margin you fix in advance, and whether it
costs less per accepted task. `spindle eval route` answers that from recorded
observations. It runs no model and changes no routing.

```toml
schema = "spindle.route-qualification/v1"
id = "coding-routine-cheap"
task_class = "coding-routine"
repeats = 1
acceptance_margin = 0.05      # required: the workload owner's tolerance
false_accept_margin = 0.05    # required
cost_basis = "cash_usd"       # or notional_usd, or quota:<unit>
min_cost_reduction = 0.20     # required
valid_days = 7

[candidate]
route = "opencode:cheap"
model = "served-model-id"
harness = "opencode"
harness_build = "2.2.5"

[reference]
route = "claude-cli:strong"
model = "served-model-id"
harness = "claude-cli"
harness_build = "..."

[[cases]]
id = "case-001"
split = "held_out"
```

Observations are JSONL, one row per case, repeat and arm:

```json
{"case_id": "case-001", "repeat": 1, "arm": "candidate",
 "accepted": true, "gate_passed": true, "unavailable": false,
 "costs": {"cash_usd": 0.012, "notional_usd": null, "quota": {"plan-units": 3}},
 "coordinate": {"route": "...", "model": "...", "harness": "...", "harness_build": "..."},
 "observed_at": "2026-12-20T12:00:00+00:00", "evidence": "job or receipt id"}
```

`accepted` comes from a check independent of the route's own gate, such as hidden
tests. `costs` cover the whole policy for that task: retries, critics and repairs
included. `null` means unknown. A route that was out of quota or offline is
`unavailable`, and counts as not accepted.

A candidate qualifies only when all of these hold on held-out cases:

- **Acceptance** is non-inferior: the one-sided 95% lower bound on the paired
  difference is within `acceptance_margin`.
- **False accepts** (gate passed, independent check failed) are non-inferior
  within `false_accept_margin`.
- **Cost per accepted task** is lower: the 95% upper bound on the
  candidate/reference ratio, from a bootstrap over cases, is below
  `1 - min_cost_reduction`. Cash, notional and quota are reported separately and
  never added. An unknown cost blocks, and so does a reference that cost nothing
  on the chosen basis.
- **Coverage** is complete: at least 24 held-out cases, every pair present, and
  every observation on the declared route, model and harness build.

The promotion bound is not safe here. When both routes pass every case its
standard error is zero, so it would prove any margin from a handful of easy
cases. This gate uses one value per case and applies the Bonett-Price adjustment
for paired proportions. It then caps the result with an exact binomial bound: on
the loss rate when the candidate has no wins, otherwise `1 - 0.05^(1/n)`. A
flawless run therefore proves a margin of 0.117 with 24
cases, 0.05 with 59, and 0.01 with 299. `validate` prints how many cases your
margins need. The receipt also shows the unadjusted statistics.

The result expires `valid_days` after its oldest held-out observation.

```bash
spindle eval route validate plan.toml
spindle eval route decide plan.toml observations.jsonl
```

## Named-arm minimalism evaluations

The original `schema_version = 1` format remains the small paired
baseline/variant gate. Deletion-first distillation uses a separate contract so a
legacy promotion rule cannot be silently reinterpreted:

```toml
schema = "spindle.minimalism-eval/v1"
id = "review-minimalism-v1"
skill = "review"
runner = ["python", "runner.py"]
candidate_arm = "empty-overlay"
reference_arm = "incumbent"
repeats = 3
non_inferiority_margin = 0.03
hard_floor = 0.70
min_artifact_reduction_bytes = 1
required_gates = ["availability", "activation", "routing", "authorization", "behavior", "adapter"]
receipt_dir = "receipts"

[coordinate]
model = "served-model-id"
harness = "codex"
harness_build = "codex-cli-build"
toolset_digest = "sha256:..."
policy_digest = "sha256:..."
active_blend_digest = "sha256:..."

[[arms]]
id = "none"
kind = "no-skill"

[[arms]]
id = "core"
kind = "invariant-core"
artifact = "arms/core.md"

[[arms]]
id = "empty-overlay"
kind = "candidate-overlay"
artifact = "arms/empty.md"

[[arms]]
id = "incumbent"
kind = "incumbent"
artifact = "arms/full.md"

[[arms]]
id = "without-example"
kind = "ablation"
artifact = "arms/without-example.md"
```

Every case/arm pair runs `repeats` times in seeded randomized order. The task
distribution digest covers case IDs, splits, fixture digests, tags, and repeat
count. The runtime coordinate is complete rather than a model nickname: changing
the model, harness build, tool envelope, permission policy, or active blend makes
the receipt require rebaselining.

The runner receives the ordinary case/run variables plus
`SPINDLE_EVAL_REPEAT`, `SPINDLE_EVAL_ARM_KIND`, `SPINDLE_EVAL_ARTIFACT`, and a
JSON `SPINDLE_EVAL_COORDINATE`. It must return all six gates independently:

```json
{
  "score": 0.79,
  "gates": {
    "availability": {"status": "pass", "evidence": "inventory receipt ..."},
    "activation": {"status": "pass", "evidence": "activation receipt ..."},
    "routing": {"status": "pass", "evidence": "invocation evidence ..."},
    "authorization": {"status": "pass", "evidence": "policy receipt ..."},
    "behavior": {"status": "pass", "evidence": "grader receipt ..."},
    "adapter": {"status": "pass", "evidence": "conformance receipt ..."}
  },
  "evidence": {"grader": "..."},
  "metrics": {"corrections": 0}
}
```

`pass`, `fail`, `unknown`, and `not-applicable` remain distinct. Unknown is
never promoted as success. The held-out gate compares candidate/reference scores
as repeated pairs, requires the one-sided 95% lower bound to remain within the
predeclared non-inferiority margin, enforces the per-run hard floor and required
runtime gates, and requires an artifact-size reduction. All arms, failures, null
results, and gate evidence remain in the immutable receipt. A genuine zero-byte
candidate overlay is valid when it passes those same gates.

```bash
spindle eval matrix validate minimalism.toml
spindle eval matrix run minimalism.toml --split held_out
spindle eval matrix freshness receipts/result.json \
  --coordinate model=... --coordinate harness=... \
  --coordinate harness_build=... --coordinate toolset_digest=... \
  --coordinate policy_digest=... --coordinate active_blend_digest=...
```

### Classify and stage, never auto-adopt

Static distillation classifies package files as behavioral steering, reference
knowledge, deterministic procedure, tool integration, fixture, or obsolete
workaround. It recommends deterministic resources for Chip/tools and keeps rich
knowledge as progressive references. No package code executes.

```bash
spindle eval distill classify ./skill-package --json
spindle eval distill plan ./skill-package --json
spindle eval distill stage ./skill-package \
  --proposal sha256:... --destination ./candidate-review --dry-run --json
```

Each generated proposal changes one Markdown section or one resource. Staging
copies that one deletion into a new local candidate and writes a trial-revision
receipt beside it; the source package and adoption state are unchanged. Routing
proposals such as `extract-to-chip-or-tool` intentionally refuse local staging
until that external custody decision is reviewed. A staged candidate must still
be inspected, tried, evaluated, and explicitly adopted through the normal
lifecycle.

## System Adapters

- **Execution adapter:** creates an isolated worktree/session per arm, captures
  executable red/green and verifier receipts, waits for the terminal outcome, and
  writes the normalized result JSON.
- **Telemetry adapter:** records requested/served model, skill/harness dimensions,
  tokens, cache, latency, cost, and later outcome. The runner places stable call or
  campaign IDs in `evidence`.
- **Intent ledger:** stores the experiment intent and final decision. Raw trajectories
  and per-case scratch state stay with the executor.
- **SkillOpt:** consumes these held-out scores through `command_scorer`; optimizing
  prose and evaluating behavior therefore use the same gate.

## Initial Task Families

- **Diagnosis:** exact symptom reproduction, loop determinism, pre-edit hypothesis
  testing, regression sensitivity, completion, time, and cost.
- **Code review:** true findings, severity, false positives, standards versus spec
  attribution, missed seeded issues, and correction time. Include clean controls.
- **Handoff:** repeated exploration, missing decisions, invalid assumptions, time to
  first correct action, and eventual completion in a fresh context.

## Automated promotion and retests

`spindle lab promote` turns an eligible held-out receipt into a promotion
through the control plane, with a post-promotion regression check and
automatic rollback. Model profiles tie crutches to a model generation and
rerun their evaluations when a newer model appears. See
[promotion.md](promotion.md).
