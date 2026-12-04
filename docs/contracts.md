# Published records

Spindle's records cross process and language boundaries. Job runners, context
builders, evaluators and judges read or write them without importing Spindle.
Each format has a JSON Schema (draft 2020-12) in
[`src/spindle/schemas/`](../src/spindle/schemas/), shipped in the package and
printed by `spindle schema <name>`.

| Record | Schema | Written by | Read by |
| --- | --- | --- | --- |
| `spindle.selection/v1` | `selection` | `find`, `brief` (as `record`), `$SPINDLE_HOME/selections/<id>.json` | runtimes, `report`, evaluators |
| `spindle.brief/v1` | `brief` | `brief --json` | job runners, context builders |
| `spindle.outcome/v1` | `outcome` | `report`, appended to `usage.jsonl` | the usage prior, the lab |
| `spindle.blend/v1` | `blend` | `blend --json` | job receipts (the blend digest), the lab, promotion |
| `spindle.evaluation-receipt/v2` | `evaluation-receipt` | `eval run` | promotion, blend eval gates |
| `spindle.judge-request/v1` | `judge-request` | Spindle, to a judge command's stdin | judge commands |
| `spindle.judge-response/v1` | `judge-response` | a judge command's stdout | Spindle |
| `spindle.receipts/v1` | `receipts` | `spindle-lab receipts --json` | digests, promotion review, observability |
| `spindle.promotion-record/v1` | `promotion-record` | `lab promote`, `lab revert`; `$SPINDLE_HOME/promotions/<id>.json` | digests, observability |
| `spindle.model-profile/v1` | `model-profile` | a person (TOML in `<house>/model-profiles/`) | `blend` (as `model_profile_layer`), `lab models check`, `lab freshness` |
| `spindle.model-catalog/v1` | `model-catalog` | the house's `[models] catalog` command | `lab models check`, `lab freshness` |
| `spindle.eval-rerun/v1` | `eval-rerun` | `lab models check`, `lab retest run`; `$SPINDLE_HOME/eval-queue/` | `lab freshness`, observability |
| `spindle.eval-freshness/v1` | `eval-freshness` | `lab freshness --json`, `--write` to `$SPINDLE_HOME/freshness/latest.json` | digests |

Rules for producers and consumers:

- Consumers ignore fields they do not know. Producers only add fields within a
  version; anything that removes, renames or changes the meaning of a field gets
  a new `/vN`.
- Read through the public commands (`spindle brief --json`, `spindle find
  --json`, `spindle blend --json`) rather than Spindle's state directories,
  whose layout is not a contract. The exceptions are the lab's report
  locations, which are a contract: `promotions/*.json` and
  `freshness/latest.json` under `$SPINDLE_HOME`, read by digests that may run
  without Spindle installed.
- `tests/test_contracts.py` validates every schema, what Spindle writes, a set
  of invalid fixtures, and records written by older releases
  (`tests/fixtures/contracts/`) against today's consumers.

## Failure policy, per seam

See also [tools.md](tools.md) for the policy by tool.

| Seam | On failure |
| --- | --- |
| Judge (optional judgment) | Next judge in the chain, then the lexical shortlist, with a `judge_note`. Never fails `find` or `brief`. |
| Search expander | No expansion, with an `expand_note`. |
| Selection and outcome records | Written whole (write, then rename) before the command reports success; a torn file from an older release reads as missing. |
| Evaluation receipt (promotion evidence) | An invalid or ineligible receipt blocks promotion; nothing degrades to "promote anyway". |
| Automated promotion | A boundary-tagged, untagged or unknown house rule holds the candidate for its named approver. A failed post-promotion regression check runs the recorded revert. A failed control-plane step or rollback is recorded as `failed`, with the exit code. |
| Model catalog | Missing or failing: no triggers fire, and freshness still checks age, with a note. |

## The blend manifest

`spindle blend --harness claude [--model-profile P] [--task-type T] [--repo
PATH] [--eval-receipt PATH] --json` prints what one environment loads: the house
version, a digest of its rules, the kernel skills and their digests, the catalog
pins, the harness, the model profile, the task type, the repository overlay
(its house lock), and the evaluation that admitted it. `digest` covers all of
that and nothing time-dependent, so two hosts that load the same thing report
the same digest. A job runner can record it on each attempt.
