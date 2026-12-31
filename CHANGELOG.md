# Changelog

All notable changes to Spindle will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

- Added `spindle eval route validate|decide`: judges from recorded observations
  whether a cheaper route is non-inferior on acceptance and false accepts and
  costs less per accepted task. A small, flawless cohort cannot prove a tight
  margin, and unknown costs block. See `docs/skill-evaluations.md`.

## [0.12.2] - 2026-12-17

- Let houses set a bounded deadline for optional query expansion, preserving the existing default and lexical fallback.

## [0.12.1] - 2026-12-17

- Use `spindle-skills` as the PyPI distribution name; keep the `spindle` import, all four CLI entry points, and the existing marketplace identity.
- Read the runtime version from the renamed distribution metadata.

## [0.12.0] - 2026-12-16

- Added fast, read-only local diagnostics (`spindle doctor [--json] [--startup]`,
  schema `spindle.doctor/v1`) checking runtime/Python version, detected harnesses,
  house-rules digest sync, and catalog index availability, plus a top-level core
  workflow matrix in `README.md`.
- Added `-V`/`--version` flags to all four CLI entrypoints (`spindle`,
  `spindle-select`, `spindle-ctl`, `spindle-lab`), derived `spindle.__version__`
  from `importlib.metadata` with explicit `__all__`, refreshed `docs/llms.txt`
  and root `llms.txt`, added `examples/README.md` with CI smoke tests, and added
  an OIDC Trusted Publisher workflow template (`.github/workflows/publish.yml`).
- Added similarity-ranked `"did you mean"` suggestions to `spindle use`
  (`src/spindle/catalog.py`) when a catalog ref or skill name is misspelled.
- Made `InventoryDigestCache.record()` degrade gracefully on read-only
  filesystems (`OSError`) without poisoning in-memory digests on disk collision,
  and isolated `tests/test_leases.py` (`SPINDLE_HOME`) and
  `tests/test_e2e_active_dist.py` (`tmp_path_factory`) for hermetic test runs.
- Added `scripts/check_version_sync.py` (with automated tests) guarding version
  parity across `pyproject.toml`, `spindle.__version__`, plugin manifests,
  `README.md`, `llms.txt`, and `docs/llms.txt`, and fixed unused import lint in
  `src/spindle/doctor.py`.
- Redesigned the documentation brochure site (`docs/index.html`) on the Admiralty
  OSS design system with an interactive CLI preview, 7-harness matrix, interactive
  skill-routing and token-budget explorer (`docs/explorer.html`), and answer-first
  comparison page (`docs/vs-skills-sh.html`); upgraded vendored `artoo-kit` from
  `0.1.0` to `0.8.1`, moved GTM to post-verify `scripts/inject_analytics.py`, and
  brought `artoo doctor .` to `1/1 artifacts clean`.

## [0.11.0] - 2026-12-06

- Added reusable isolated-worktree ablation runner (`spindle.ablation_runner`
  and `spindle eval matrix run-case`, #40) wiring `SPINDLE_EVAL_*` coordinates
  to isolated temporary git worktrees, arm overlays (including `no-skill`
  stripping), transcript file-read auditing (`audit_transcript_reads`), blinded
  diff redaction (`blind_diff`), deterministic probe checks, and optional
  blinded judge scoring.

## [0.10.0] - 2026-12-06

- Added `opencode` (`~/.config/opencode/AGENTS.md`, override `OPENCODE_CONFIG_DIR`)
  and `antigravity` (`~/.gemini/GEMINI.md`, override `GEMINI_HOME`) as rules-only
  `spindle house` targets (#37), giving both harnesses managed `RULES.md` blocks
  and drift tracking without duplicating `~/.agents/skills` links.

## [0.9.0] - 2026-12-06

- `spindle.minimalism._distillation_gate()` now clusters standard errors by
  case (CR1) when 5 or more cases are present (`standard_error_basis = "case"`),
  matching `evaluation.py` (#32) and recording `clusters` and
  `pair_standard_error`.
- Added repo-wide unstructured prose inventory (`spindle eval distill inventory <repo> [--json]`,
  schema `spindle.repo-inventory/v1`), sorting agent-facing files by byte size
  into `stale-artifact`, `mechanically-enforceable`, `restates-code`, and
  `irreducible-judgment`.
- Added deterministic blinded diff/artifact sanitizer
  (`spindle eval distill blind-diff <path|-> [--token ...] [--json]`, schema
  `spindle.blinded-artifact/v1`) stripping SHAs, refs, metadata headers, and
  caller-supplied tokens before judging.
- Added transcript file-read / leak audit
  (`spindle eval distill audit-reads <transcript|-> [--expected ...] [--offered ...] [--json]`,
  schema `spindle.transcript-read-audit/v1`) and optional `opened_files`
  aggregation in `minimalism.run_evaluation()` receipts.

## [0.8.3] - 2026-12-04

- Evaluation split summaries cluster the standard error by case when a split
  has 5 or more cases (`standard_error_basis = "case"`, CR1). Repeats of one
  case are correlated, so the pairs-as-independent bound was optimistic. On
  Bram's design-tier-triage receipt it gave +0.008 where the clustered bound
  is −0.017. The lower-bound promotion gate and the lower-bound regression
  check both use the clustered bound. With one repeat per case the value is
  unchanged. Below 5 cases the pair standard error is still used.
- Summaries also record `clusters`, `pair_standard_error` (the independent
  value) and `within_case_baseline_sd` (pooled within-case SD of baseline
  scores across repeats). The `promotion` block records
  `standard_error_basis` and `clusters`. The default `max_regression` is
  unchanged.

## [0.8.2] - 2026-12-04

- Eval manifests take an optional `repeats` (default 1). Every (case, arm) runs
  that many times, each run records its `repeat`, and the runner gets
  `SPINDLE_EVAL_REPEAT`. A manifest without `repeats` runs the same schedule
  as before.
- Each split summary in an evaluation receipt now carries paired statistics.
  Variant and baseline are paired by (case, repeat), and the summary reports
  `paired_observations`, `paired_mean_delta`, `standard_error` (null when
  n < 2) and `one_sided_95_lower_bound` / `one_sided_95_upper_bound` (mean ±
  1.645 × SE). `delta` is unchanged.
- Opt-in decision rule: `decision = "lower-bound"` in an eval manifest.
  - The held-out gate passes only when the lower bound clears
    `min_improvement` (strictly above 0 when it is 0).
  - With fewer than two pairs the gate fails with `insufficient-repeats`.
  - The `promotion` block records `decision`, `paired_observations`,
    `standard_error` and `observed_lower_bound`.
  - The default stays `"mean"`, today's rule.
- `spindle lab promote`: under a lower-bound receipt, the regression check
  rolls back a split only when its upper bound is below `-max_regression`,
  that is, when the variant is credibly worse. The reason text gives the
  bound. Mean receipts keep the mean rule.
- The promotion record's `evidence` line shows n, the mean delta and the lower
  bound. `spindle eval run` / `eval show` print n and the bounds, and
  `spindle lab promotions` prints each record's evidence.
- Docs: set `max_regression` from measured baseline noise. Motivating
  evidence: Bram's design-tier-triage receipts (bram
  `evals/blends/design-tier-triage/`). There, the baseline arm alone ranged
  0.625–0.875 on development and 0.6–0.9 on held-out, which covered every
  observed delta.

## [0.8.1] - 2026-12-04

- `spindle lab freshness --max-age-days 0` now flags every evaluated crutch;
  0 was treated as "use each crutch's default". A never-evaluated crutch reads
  "never evaluated" rather than "evaluated never ago".

## [0.8.0] - 2026-12-04

- `spindle lab promote CANDIDATE.toml` (also `spindle-lab promote`): automated
  blend promotion (decision D3). It runs the candidate's held-out evaluation
  with the paired runner, promotes on pass through the control plane's own
  `borrow` (lease) or `adopt`, then runs a post-promotion regression check:
  the surface's startup check plus a regression evaluation. On failure it
  rolls back automatically with the recorded command. Candidates that touch a
  house rule tagged `boundary` (or untagged, or unknown) in `rules.toml` are
  held for that rule's named owner. Every run writes
  `$SPINDLE_HOME/promotions/<id>.json` (`spindle.promotion-record/v1`) with the
  candidate and incumbent blends, the eval receipt, the decision, the
  rollback and an exact revert command. Related commands:
  `spindle lab promotions` and `spindle lab revert ID --reason ...`.
- Model profiles (`spindle.model-profile/v1`): crutches tied to a model
  generation, each with a retest (eval, watched model patterns, max age).
  `spindle blend --model-profile` adds the profile as `model_profile_layer`
  when one exists.
- Retest triggers: `spindle lab models check` reads the house's model catalog
  command (`[models] catalog`, `spindle.model-catalog/v1`). It queues
  `spindle.eval-rerun/v1` reruns for crutches whose newest receipt predates a
  watched model. `spindle lab retest run` runs them.
- `spindle lab freshness [--max-age-days N] [--write]`, and `spindle eval matrix
  freshness` with no receipt, flag profile evals that are older than N days or
  than the newest watched model. With `--write` the result goes to
  `$SPINDLE_HOME/freshness/latest.json` (`spindle.eval-freshness/v1`). This
  check reports; it never blocks.
- See `docs/promotion.md`.

## [0.7.0] - 2026-12-04

- `spindle receipts` (`spindle-lab receipts`): runtime receipts as a join, not
  new hooks. It reads a job runner's records (`origin.task_type`,
  `origin.composition`, `origin.skills`, status and attempt accounting) with
  `--jobs-state DIR` and, with `--host HOST=DIR`, on other hosts over ssh; each
  host's `spindle house status` (live, over ssh, or from `--fleet-json`); and
  the `spindle.outcome/v1` reports in `usage.jsonl`. It prints coverage per
  host and per harness (share of jobs with a task type, with a brief, with
  skills offered, and on a harness whose house rules are at the current digest)
  and outcome (success and failure rates, `report` verdicts, cost, job ids) by
  task type and by skills state, plus the gaps it could not observe. The output
  schema is `spindle.receipts/v1` (`spindle schema receipts`); CI runs
  `scripts/ci-receipts.sh` against fixed fixtures. Read-only: it never blocks or
  paces anything.

## [0.6.0] - 2026-12-04

Upgrading: if you used the built-in hosted judge, install a judge command for
it (`spindle-judge-<name>` in your house's `bin/` or on `PATH`) and name it with
`[sourcing] judge`; until then selections are lexical. `spindle find --judge
none` and the default behave as before for keyless users.

- `spindle house init PATH` on a new or empty path writes a starter house
  (house.toml, RULES.md, an empty kernel, and a catalog with one local example
  skill) and registers it; `--new` starts one in a non-empty directory. Nothing
  is overwritten.
- `scripts/ci-composition.sh`, run in CI: a fresh venv and empty HOME with no
  keys install Spindle, create a house, add a public skill at a pinned commit,
  brief, find, use, report and print the blend.

- The selector, control plane and lab are separately runnable:
  `spindle-select`, `spindle-ctl` and `spindle-lab` each offer only their own
  commands (`spindle` keeps all of them). The selector no longer imports the
  installed-package and legacy modules (`trust.static_risk_findings` is now
  public; `intent` loads package lookups lazily). See `docs/tools.md` for the
  single owner of harness mutation and the failure policy per seam.
- `spindle report` is idempotent for a selection or job: an identical retried
  outcome is recorded once.

- Published JSON Schemas for Spindle's records in `src/spindle/schemas/`
  (selection, brief, outcome, blend, evaluation receipt, judge request and
  response), printed by `spindle schema`. `tests/test_contracts.py` validates
  what Spindle writes, invalid fixtures, and 0.4.x-era records against today's
  consumers. See `docs/contracts.md`.
- `spindle report --task-type T [--task-type-rule R]` records the task type a
  runtime classified the work as, as structured `task_type` / `task_type_rule`
  fields on the outcome record.
- `spindle brief --json` carries `schema: spindle.brief/v1` and `record`, the
  full `spindle.selection/v1` record, beside the delivered `skills`.
- Outcome rows carry `schema: spindle.outcome/v1`.
- New `spindle blend --harness H --json`: the `spindle.blend/v1` manifest for
  this machine (house rules and kernel digests, catalog pins, harness, model
  profile, task type, repository overlay, eval gate) with a host-stable digest.
- Selection files are written atomically; a torn file reads as missing.

- **Breaking:** the judge is a contract, not a vendor call. Public Spindle no
  longer calls any hosted judge or reads its key (`TYPESAFE_API_KEY`,
  `SPINDLE_JEV_KEY_FILE` and `jev_key_file` are gone). The default is lexical;
  `somm` is a built-in model judge through Somm; any other name runs
  `spindle-judge-<name>` from the house's `bin/` or `PATH`, speaking
  `spindle.judge-request/v1` / `spindle.judge-response/v1` on stdin/stdout.
  Configure with `--judge`, `SPINDLE_JUDGE`, `judge` in `~/.spindle/house.toml`
  or `[sourcing] judge` in the house; a list is a fallback chain. A selection's
  `judge` and `judge_policy` name whichever judge answered.

## [0.5.0] - 2026-12-04

- **Breaking:** archived the work-routing commands (`gate`, `ingest`, `scout`,
  `fleet`) and the `broker`/`acquisitions` facade; see `docs/archived.md`
  (restore tag `archive/open-core-stage1`).
- `spindle house setup` adds Pi (`~/.pi/agent/AGENTS.md`, honoring
  `PI_CODING_AGENT_DIR`) and oh-my-pi (`~/.omp/agent/AGENTS.md`). Both get the
  rules block only, because their skill discovery already reads
  `~/.agents/skills` or `~/.claude/skills`; linking the kernel again would list
  each skill twice. Both were verified on Pi 1.6.0 and omp 18.4.9 with a canary
  instruction.
- `spindle house status --json` reports the house digest, each block's
  installed digest, and the hand-written text around the block (bytes, digest,
  and `changed_since_setup`). Setup records that text's digest; status reports
  it and never edits it. Installs that predate this report `null` until the next
  setup.

- Rewrote the documentation around the house, the catalog, and per-task skill
  selection: new House and Catalog pages, a reworked overview, rationale,
  guide recipes, and README. `scripts/build_docs.py` writes the shared nav and
  page links and generates `docs/bundle.md` from the pages; a test keeps them
  current. Tables and inline code no longer force sideways scrolling on phones.

## [0.4.2] - 2026-10-15

- Catalog refs use the skill's directory name when its frontmatter `name` is a
  display name such as `Poteto Mode`, so every ref can be passed to `spindle use`.
- Quoted frontmatter values are unescaped, so a description reads
  `Use for "x"` rather than `Use for \"x\"`.

## [0.4.1] - 2026-10-12

- `spindle brief --json` returns `read_roots`, the directories holding every
  catalog skill, for runtimes that restrict what an agent may read.

- `spindle house setup --here` reports vendored skills that the repository's
  ignore rules exclude, and exits non-zero.

## [0.4.0] - 2026-10-12

- Added the house: one versioned directory holding the rules every harness
  loads, a small kernel of always-installed skills, and named project patterns.
  `spindle house init|setup|status|rules|patterns` installs it per machine for
  Claude Code, Codex, and Hermes, and `spindle house setup --here --pattern`
  vendors a pattern's rules and skills into a repository.
- Added the catalog: `spindle catalog sync|list|update` indexes skills from
  commit-pinned Git sources and local directories without installing or running
  anything, and reports what a newer upstream commit would change before the
  pin moves.
- Added on-demand sourcing: `spindle find` ranks catalog skills for a task,
  `spindle use` hands one over as a path or text, `spindle report` records the
  outcome, and `spindle usage` shows per-skill results, which feed back into
  ranking. `spindle brief` gives a job runner the prompt section and the record
  for a commission in one call. An optional Jev judge turns the lexical
  shortlist into a selection. See `docs/house-and-sourcing.md`.

- Added an optional search expander for `spindle find` and `spindle brief`: a
  house-named command (`[sourcing] expand`) rewrites the task into short search
  phrases, and the per-phrase rankings are fused by reciprocal rank.

- Added `spindle house update`: fast-forward the house checkout, reinstall for
  the harnesses already set up, and rebuild the catalog index.
- `spindle brief --inline` embeds at most two skills and only those the judge
  scored 0.7 or higher.

## [0.3.0] - 2026-10-12

- Added conjunctive outcome gates for paired evaluations: an optional
  `[acceptance].required_variant_gates` list requires every held-out variant
  result to report each named gate as `{passed, evidence}`, and one missing,
  malformed, or false gate blocks promotion regardless of mean score. The CLI
  and receipt report the exact failed case/gate coordinates.
- Evaluation manifests now reject unknown top-level and `[acceptance]` keys
  instead of ignoring them.
- Added the `examples/outcome-uat` skill and frozen-receipt calibration: 16
  held-out cases across nine deterministic gates, including missing-data,
  wrong-grain, hidden-mobile-field, and evidence-state controls.
- Added job-scoped leases for external dispatchers: `spindle job
  grant|release|status --for-job <id>` leases an explicit skill set to one
  dispatched job over the standing surface binding, records the job id on each
  lease receipt (optional `job_id` on `spindle.lease/v1`; absent-field identity
  preserved for existing receipts), releases idempotently by job id, and leans
  on TTL plus startup reconciliation when a job dies without releasing. See
  `docs/job-scoped-leases.md` for the dispatcher bridge contract.
- Added `spindle harness setup|status|context|remove` and a minimal bundled
  operator skill for driving the lifecycle as `$spindle` in Codex or `/spindle`
  in Claude Code, with exact ownership, stable hooks, nested-harness routing,
  dry-run removal, and separate operator/configuration/heartbeat state.
- Binding and unbinding now preserve all non-binding lifecycle projections,
  including operator, lease, and adoption custody.

## [0.2.0] - 2026-07-31

- Added ownership-safe effective inventory, startup bootstrap, stable native
  Claude/Codex hooks, exact conflict decisions, and startup receipts.
- Added read-only intent inspection, pinned-source preflight, disposable trials,
  expiring borrow leases, and explicit lease-to-adoption promotion.
- Added update-as-trial, health, rollback, disable/deprecate/retire, tuple-bound
  minimalism evaluation, and bounded distillation staging.
- Added build-specific adapter conformance and certification, organization
  policy, deterministic state export/import, cache GC, migration audit, and
  immutable-receipt crash recovery.
- Reworked the README and documentation site around the implemented lifecycle,
  including a lifecycle overview, current operational guide, named-arm
  evaluation, and machine-readable documentation.

- Procedure evaluations can preserve exact Milton/Chip origin and explicit
  baseline/variant implementation-profile-model-harness tuples.
- Eligible evaluations can enter `record_evaluated_binding`; idempotent
  `spindle.procedure-promotion/v1` receipts bind evaluation custody to the
  resulting surface coordinate.

### Added

- `spindle chippability <package-or-skill-dir>` — a static, LLM-free scorer that
  flags skills hiding a chip-shaped behaviour (a refusing gate over durable
  cross-run state). Prints a compact table (or `--json`), appends a per-skill
  record to `$SPINDLE_HOME/chippability.jsonl`, and with `--emit-candidates`
  writes chip candidates in the public `candidates.jsonl` convention. Spindle
  imports no chip tooling and requires no chip host — it names strings and emits
  files, degrading gracefully when no chip side exists.
- Advisory `chip:` alias on composed skills (channel `[chips]` map or SKILL.md
  `chip:` frontmatter), mirroring the `tier` routing hint. It travels through
  resolve/render/materialize untouched; `spindle bind` emits a non-fatal
  advisory when a chip-annotated skill shows no guardrail line.
- Optional `chippable` / `chip_alias` keys on verdicts, surfaced by
  `spindle verdict list|show` (open dict, no enum enforcement).
- `spindle eval validate|run|show` for deterministic paired behavioral skill
  evaluations, held-out promotion gates, and durable evidence receipts.
- Public evaluation contract documentation and an offline sample runner.
- Documentation site under `docs/` (an [artoo](https://github.com/lavallee/artoo)
  artifact): rationale, how-it-works, evaluation, and guide pages, plus an
  `llms.txt` index and a single-file `bundle.md` for agents. Served by GitHub
  Pages from `/docs`.

## [0.1.0] - 2026-07-05

### Added

- Public Spindle project identity and `spindle` package/CLI.
- Pluggable package and distribution metadata under `[tool.spindle.package]` and
  `[tool.spindle.distribution]`.
- Public `examples/spindle-sample` distribution with one sample planning package,
  four skills, profiles, channels, doctrine, roster, scout, and verdict fixtures.
- Local reference task and decision-gate sinks using `$SPINDLE_HOME` JSONL queues.
- Environment-controlled private-layer skill alias seam via
  `SPINDLE_LEGACY_ALIAS_FROM` and `SPINDLE_LEGACY_ALIAS_TO`.

### Changed

- Project state now defaults to `~/.spindle` and uses `SPINDLE_*` environment
  variables.
- The public CLI and docs describe generic task, gate, scout, and distribution
  workflows rather than any private installation.

### Removed

- Private distribution content and private tooling assumptions from the public
  base repository.
