# Automated blend promotion and model profiles

The lab promotes a blend without waiting for a person, and rolls it back without
waiting for one either. A person reads the record afterwards and can revert it
with one command. Rules tagged `boundary` in the house are the exception: a
candidate that touches one is held for that rule's named owner.

## A candidate blend

A candidate is the incumbent blend for one coordinate plus one candidate skill.
The coordinate is a harness, a model profile, a task type and a surface (a
repository). It is written as `spindle.blend-candidate/v1` TOML, and relative
paths resolve beside the file:

```toml
schema = "spindle.blend-candidate/v1"
id = "design-tier-triage"
description = "Add a tier triage skill to design work"
skill = "skills/tier-triage"          # a directory with SKILL.md
harness = "claude"                    # claude or codex
model_profile = "claude-5"            # optional
task_type = "design"                  # optional
repo = "/path/to/the/surface"
eval = "eval.toml"                    # held-out evaluation: baseline = incumbent, variant = candidate
regression = "regression.toml"        # optional post-promotion check (defaults to eval)
max_regression = 0.0                  # tolerated drop per split; set it from measured baseline noise
via = "lease"                         # lease (default) or adopt
until = "30d"                         # lease length
# trial_lease_id = "..."              # via = "adopt": a successful `spindle try`
house_rules = []                      # house rule ids this candidate changes or ablates
```

The evaluation's `skill_path` must be the candidate's `SKILL.md`, so that the
evidence is about the bytes being promoted.

## `spindle lab promote`

```bash
spindle lab promote candidate.toml            # or: spindle-lab promote candidate.toml
spindle lab promote candidate.toml --dry-run  # check the candidate and the house rules only
```

1. **House rules.** Each id in `house_rules` is looked up in the house's
   `rules.toml`. A `boundary` rule (security, spend, authority, publication),
   an untagged rule or an unknown id stops the promotion. The record is
   written with status `held-for-approver` and names the rule's owner as the
   approver. Only `guidance` rules can be promoted or ablated automatically.
   `promotion.assert_ablatable()` applies the same test to ablation arms.
2. **Held-out evaluation.** The paired runner (`spindle eval run`) runs the
   held-out split. An ineligible receipt is recorded as `rejected`, with the
   receipt's reasons, and the surface is left alone. The eval manifest's
   `decision` sets the gate: `"mean"` (the default) compares the held-out mean
   delta with `min_improvement`. `"lower-bound"` (with `repeats` ≥ 2) requires
   the one-sided 95% lower bound on the paired delta to clear it. See
   [skill-evaluations.md](skill-evaluations.md#promotion-gate).
3. **Promotion through the control plane.** The lab runs the control plane's
   own command line and keeps none of its state. By default this is
   `spindle borrow <skill> --until <until>`, a time-bounded lease on the
   surface. With `via = "adopt"` it is `spindle adopt <trial lease>
   --evaluation-claim <receipt>`.
4. **Regression check.** The lab runs `spindle bootstrap --check` on the
   surface (the promoted lease must be active, and observed state must match
   desired state). It then runs the regression evaluation on every split. A
   regression is any split where the promoted variant scores below the
   incumbent by more than `max_regression`, any runner error, or a failed
   required gate. When the regression receipt's decision is `"lower-bound"`,
   a split counts as a regression only when the variant is credibly worse:
   the one-sided 95% upper bound on its paired delta is below
   `-max_regression`. The reason text gives the mean, the bound and n. A
   split with fewer than two pairs has no bound and falls back to the mean
   rule; the reason says so. On a regression, the lab runs the recorded
   revert command and records the rollback.

### Noise, repeats and `max_regression`

With one sample per case, the mean rule decides on noise whenever the arms vary
from run to run. Bram's first real candidate (bram
`evals/blends/design-tier-triage/README.md`, with its receipts and promotion
records) showed this. Across runs, the unchanged baseline arm ranged from
0.625 to 0.875 on development and from 0.6 to 0.9 on held-out. The two
promotions (+0.2 and +0.3) and the automatic rollback (development −0.125)
were all inside that range.

For a model-graded candidate:

- set `repeats = 3` or more and `decision = "lower-bound"` in both the eval and
  the regression manifests;
- under the lower-bound decision the bound already carries the noise, and the
  standard error is clustered by case once a split has 5 or more cases. With
  `max_regression = 0`, a split rolls back only when the variant is credibly
  worse.
- under the mean rule, set `max_regression` from measured baseline noise rather
  than leaving it at 0. Each regression receipt's split summary records
  `within_case_baseline_sd`, the incumbent's run-to-run spread per case. The
  spread of a split mean over k cases is about that value divided by √k.

Existing manifests keep the mean rule until they opt in.

Exit codes: 0 promoted and held; 1 rejected; 2 invalid input; 3 held for an
approver; 4 promoted, then rolled back; 5 a control-plane step or a rollback
failed.

## The promotion record

Each run writes one `spindle.promotion-record/v1` file to
`$SPINDLE_HOME/promotions/<promotion_id>.json` (`spindle schema
promotion-record`). It is written before each step moves on, so an
interrupted run still leaves a record. It holds:

- the candidate and incumbent blend digests, with both manifests;
- the coordinate;
- the evaluation receipt's id and path;
- the decision and its reasons;
- the control-plane command and its lease or adoption;
- the regression check;
- any rollback;
- a history of events.

`revert` is the exact command that undoes the promotion. It is
`spindle lab revert <promotion_id> --reason ...`, which runs
`revert_control_plane` (for example `spindle release <lease> --repo ...
--harness ...`) and records who reverted it and why. The actor is `--actor`
when given, otherwise `$USER`. Agents on a shared account should pass `--actor`.

```bash
spindle lab promotions [--since 7] [--json]
spindle lab revert <promotion_id> --reason "second read: too noisy"
```

The `promoted_at`, `blend`, `evidence` and `revert` fields are flat strings, so
that a digest can render a record without knowing the rest of its shape.
`evidence` reads, for example, `held-out delta +0.200 [n=12, 95% lower bound
+0.050, decision lower-bound] over 4 case(s) ...`. The bound appears only when
the receipt has one. `spindle lab promotions` prints it under each record.

## Model profiles

A model profile (`spindle.model-profile/v1`) names a model generation and the
crutches a blend carries because of it. A crutch is a skill, rule or
instruction the generation needs and a later one may not. Each crutch has a
retest:

```toml
schema = "spindle.model-profile/v1"
id = "claude-5"
generation = "claude-5"
models = ["anthropic/claude-*-5*"]

[[crutches]]
id = "tier-triage"
kind = "skill"                 # skill, rule or instruction
ref = "tier-triage"
reason = "Over-builds small changes into full design reviews."
[crutches.retest]
eval = "eval.toml"             # the evaluation that shows whether it still helps
watch = ["anthropic/claude-*"] # new models matching these trigger a rerun
max_age_days = 30
```

Spindle reads profiles from `<house>/model-profiles/*.toml` (or from the
directory named by `[models] profiles` in `house.toml`), then from
`$SPINDLE_HOME/model-profiles/`. When a profile exists for `--model-profile`,
`spindle blend` adds it as `model_profile_layer`. Blends without a profile keep
their digest.

## Retest triggers and freshness

New models come from a model catalog. This is a command named by
`[models] catalog` in `house.toml`, or by `SPINDLE_MODEL_CATALOG` (a command or
a `.json` file), that prints `spindle.model-catalog/v1`. Spindle ships no
catalog. Without one, the triggers report "no model catalog configured", and
freshness still checks age.

```bash
spindle lab models check        # queue reruns: $SPINDLE_HOME/eval-queue/*.json
spindle lab retest run          # run the queue with the paired runner
spindle lab freshness --write   # also: spindle eval matrix freshness (no receipt)
```

`models check` queues one `spindle.eval-rerun/v1` per crutch whose newest
receipt is older than the newest catalog model it watches. A crutch that has
never been evaluated is queued too. Queuing is idempotent per evaluation and
model.

`freshness` flags a crutch's evaluation in any of these cases:
- it never ran;
- it is older than `max_age_days`, or than `--max-age-days N` when given;
- it is older than the newest model it watches.

`freshness --write` writes `spindle.eval-freshness/v1` to
`$SPINDLE_HOME/freshness/latest.json` for a digest to read. It reports and
exits 0. Pass `--strict` to exit 2 when anything is stale.

A user timer can run all three, for example daily:

```ini
# ~/.config/systemd/user/spindle-eval-freshness.service
[Service]
Type=oneshot
ExecStart=%h/.local/bin/spindle lab models check
ExecStart=%h/.local/bin/spindle lab retest run
ExecStart=%h/.local/bin/spindle lab freshness --write
```
