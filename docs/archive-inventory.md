# Archive inventory: the composition stack and work routing

Stage 1 of the open-core split (decision D9.1). This records, for each module named as stale, who imports it and which
CLI subcommands reach it, as of `origin/main` at `cd1b5a9`. What was removed is
listed in [archived.md](archived.md).

Classes:

- **(a)** reachable only from other stale code or from its own CLI subcommand.
  Removed.
- **(b)** reached by a live path: `brief`, `find`, `use`, `report`, `usage`,
  `house`, or the lifecycle commands (`try`, `borrow`, `adopt`, `job`,
  `health`, `update`, maintenance, `harness`, and the rest). Kept.
- **(c)** unsure. None ended up here.
- **kept (bindings)**: not reached by a live path, but kept because it writes,
  or is needed to write, `~/.spindle/bindings/<surface>.json`.

## How this was checked

- An AST scan of every `import` and `from … import` in `src/spindle/` and
  `tests/`, relative and absolute, including function-local imports.
- The transitive import closure of every non-stale module except `cli.py`.
  Only eight reach stale code, all through `doctrine` or `channels`:
  `advance`, `liaison` (binder, binding, channels, doctrine); `render`,
  `profiles`, `optimize` (channels, doctrine); `composition`, `materialize`,
  `operator` (doctrine). `house_cli`, `catalog`, `house`, `sourcing`,
  `lifecycle`, `skills`, `leases`, `maintenance`, `custody` and the rest of the
  live set reach none of the ten.
- An AST walk of `cli.py` for each function that touches a stale module, mapped
  to its `set_defaults(func=…)` subcommand.
- Outside the repository, on the maintainer's machine: installed scripts,
  user systemd units and timers (the only Spindle timer runs
  `spindle house update`), and the sibling repositories that use Spindle. No
  script, timer or code imports or runs a removed command; a few design notes
  mention `ingest` and `scout` in prose. That machine has no `~/.spindle/fleet`,
  `tasks.jsonl`, `gates.jsonl` or `acquisitions.jsonl`, so none of the removed
  sinks had written state there.

## Table

| Module | Importers in `src/` | Importers in `tests/` | CLI subcommands that reach it | Class | Outcome |
| --- | --- | --- | --- | --- | --- |
| `binder` | `advance` (top level), `liaison` (local import in `answer`), `cli` | `test_binder`, `test_migration` | `bind`, `unbind`, `advance run`, `liaison request` | kept (bindings) | Kept. `bind` calls `binding.record_binding`, which writes the bindings files. |
| `binding` | `binder` | `test_binding`, `test_binder`, `test_advance`, `test_evaluation`, `test_liaison`, `test_migration` | through `binder`: `bind`, `advance run`, `liaison request` | kept (bindings) | Kept. **Writes `~/.spindle/bindings/<surface>.json`** (`record_binding`, `record_evaluated_binding`). |
| `channels` | `binder`, `render`, `advance`, `liaison` (local), `cli` | `test_channels`, `test_binder`, `test_render`, `test_advance`, `test_chip_field`, `test_tier`, `test_model_axis`, `test_migration` | `bind`, `advance run`, `liaison request`; `optimize` and profile loading through `render` | kept (bindings) | Kept. `binder` needs `Surface`, `select_layers` and `fs_provider` to produce a binding. |
| `doctrine` | `composition`, `binder`, `cli` | `test_doctrine`, `test_composition`, `test_binder`, `test_advance`, `test_liaison`, `test_migration` | `doctrine show`, `doctrine validate`, `bind`, `advance run`, `liaison request`; and at import time every lifecycle command through `materialize` → `composition`, and `harness setup/status/context/remove` through `operator` → `composition` | (b) | Kept. See below. |
| `broker` | `cli` | `test_broker` | `broker`, `acquisitions` | (a) | **Removed.** |
| `gates` | `cli` | `test_gates` | `gate file`, `gate from-result` | (a) | **Removed.** |
| `ingest` | `cli` | `test_ingest`, `test_cli_project_rewrite` | `ingest` | (a) | **Removed.** |
| `scout` | `cli` | `test_scout`, `test_active` (one test) | `scout` | (a) | **Removed.** |
| `scout_results` | `cli` | `test_scout` | `scout --apply-results` | (a) | **Removed.** |
| `fleet` | `cli` | `test_fleet` | `fleet status`, `fleet sync` | (a) | **Removed.** |

There is no `bind.py`; "bind" in the brief is the `spindle bind` command, served
by `binder` and `binding`.

## The bindings files

A downstream consumer outside this repository reads
`${SPINDLE_HOME:-~/.spindle}/bindings/<repo-dirname>.json` directly: the last
element of the JSON array is the current binding, and its `skills` list is
what that consumer reports as bound to the repo. It falls back to listing
`<repo>/.claude/skills/`.

The only writer is `binding.record_binding` (and `record_evaluated_binding`),
called from `binder.bind`, reached from `spindle bind`, `spindle advance run`
and `spindle liaison request`. So `binding`, `binder`, and the two modules
`binder` cannot run without (`channels`, `doctrine`) all stay. On the
maintainer's machine the newest bindings file is from 2026-08-17: the reader is
live, the writer has not run since.

**Flag for the owner.** Retiring the composition stack later means first giving
that consumer another source for "skills bound to this repo" (the house
selection, or the `.claude/skills/` fallback it already has), then retiring the
bindings files. That is a decision across two repositories and is not made
here.

## Why the kept modules were not untangled

- **`doctrine`** is reached at import time by every lifecycle command:
  `materialize` imports `composition`, and `composition` imports `Doctrine` for
  `lint`. A small extraction is possible (`composition` only needs the type),
  but `doctrine` would still have to stay for `binder`, so it would remove
  nothing. Left for the stage that retires `binder`.
- **`channels`** supplies `Surface`, the type `render` uses for its render
  function, and `render` serves `optimize` and the model profiles as well as
  `bind`. Same reasoning: it cannot leave while `binder` stays.

## Left behind, now unused

- `roster.live_providers` was called only by `spindle broker`. `roster list`
  still uses the module.
- `peers.touch` was called only by `spindle scout --apply-results`; its tests
  remain. `peers` and `verdict candidates` still work over existing files.

Both are small and harmless. They are noted here for the next stage rather than
removed, to keep this change to the named modules.
