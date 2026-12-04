# Archived modules

These modules left the open core in stage 1 of the open-core split (decision
D9.1). Each existed, unchanged since the commit in the "last changed" column,
up to and including **`cd1b5a97f85c13fd203ce29f3af80becae9438b0`**
(`cd1b5a9`), the parent of the removal. Restore from there into a private
repository if an owner wants one back. The restore commit is tagged
`archive/open-core-stage1`, and a private copy (a git bundle of that tag plus
the module files) is kept with the maintainer's private Spindle archive.
[archive-inventory.md](archive-inventory.md) has the analysis that put them
here.

| Module | Last changed | CLI subcommands removed | Tests removed | What it did |
| --- | --- | --- | --- | --- |
| `src/spindle/broker.py` | `c755305` (2026-07-05) | `broker`, `acquisitions` | `tests/test_broker.py` | Ranked roster candidates against a liaison what-request and logged acquisitions to `$SPINDLE_HOME/acquisitions.jsonl`. |
| `src/spindle/gates.py` | `c755305` (2026-07-05) | `gate file`, `gate from-result` | `tests/test_gates.py` | Filed doctrine decision gates to `SPINDLE_GATE_QUEUE` or `$SPINDLE_HOME/gates.jsonl`. |
| `src/spindle/ingest.py` | `c755305` (2026-07-05) | `ingest` | `tests/test_ingest.py`, `tests/test_cli_project_rewrite.py` | Topo-sorted an itemized-plan `.todos.jsonl` into a task queue (`SPINDLE_TASK_QUEUE`, or `SPINDLE_TASK_URL`). |
| `src/spindle/scout.py` | `c755305` (2026-07-05) | `scout` | `tests/test_scout.py`, one test in `tests/test_active.py` | Emitted one runner command per peer for a scout pass (`SPINDLE_SCOUT_COMMAND`). |
| `src/spindle/scout_results.py` | `a95c2b3` (2026-07-31) | `scout --apply-results` | `tests/test_scout.py` | Parsed a scout result and wrote candidate verdicts into `verdicts/_candidates/`. |
| `src/spindle/fleet.py` | `c755305` (2026-07-05) | `fleet status`, `fleet sync` | `tests/test_fleet.py` | Synced per-machine event logs through a shared git repo (`SPINDLE_FLEET_REPO`). |

Also removed with them, because nothing else used them:

- `paths.fleet_repo`, `paths.task_queue_file`, `paths.gate_queue_file`, and the
  environment variables they read (`SPINDLE_FLEET_REPO`, `SPINDLE_TASK_QUEUE`,
  `SPINDLE_GATE_QUEUE`).
- The CLI handlers `cmd_broker`, `cmd_acquisitions`, `cmd_gate_file`,
  `cmd_gate_from_result`, `cmd_ingest`, `_derive_project`, `cmd_scout`,
  `cmd_fleet_status`, `cmd_fleet_sync`.

To restore one:

```bash
git show cd1b5a9:src/spindle/scout.py > scout.py
git show cd1b5a9:tests/test_scout.py > test_scout.py
# and the handler and parser block from cd1b5a9:src/spindle/cli.py
```

`tests/test_archived_modules.py` fails if one of these files returns to the open
core, if anything left imports one, or if the CLI offers one of the removed
subcommands again.

## Kept on purpose

`binder`, `binding`, `channels` and `doctrine` were also named as stale and are
still here. `binding` writes `~/.spindle/bindings/<surface>.json`, which a
downstream consumer reads directly; `doctrine` is imported by the lifecycle
commands through `composition`. See [archive-inventory.md](archive-inventory.md).
