# Three tools in one package

Spindle is three tools that share a repository and a release, not one program.
They have different callers, run at different times, and keep separate state.

| Tool | Command | Caller and cadence | State it writes |
| --- | --- | --- | --- |
| Selector | `spindle-select` | a person or job runtime, before and after each task | `house.toml` pointer, `catalog/`, `selections/`, `usage.jsonl`, the house install record |
| Control plane | `spindle-ctl` | a host operator or a dispatcher, at session or job start | lease, adoption, startup and realization receipts, `surface-locks/`, `ownership/` |
| Lab | `spindle-lab` | whoever promotes a skill or blend | evaluation receipts, `chippability.jsonl` |

`spindle` still offers every command. `spindle-select` imports only the
selector's modules, so a broken control-plane or lab module cannot stop
`brief`; `tests/test_tools.py` pins that, and that every command has exactly
one owner. They join through the [published records](contracts.md), never
through each other's state.

Install one or all; they are the same package:

```bash
uv tool install "git+https://github.com/lavallee/spindle@vX.Y.Z"   # all four commands
```

## Who mutates a harness

One owner per surface:

- **The selector's `spindle house setup`** is the only writer of the house
  rules block in each harness's instruction file and of the kernel skill links.
  It touches only entries its own install record names, a dangling link, or an
  older Spindle render; anything else is reported as a conflict, never replaced.
- **The control plane** writes only the lease and adoption entries its own
  receipts name, and does not import the house module.

A skill that should always be on goes in the house kernel. A skill a job needs
temporarily is leased by the control plane. One name is never both.

## Failure policy per seam

| Seam | Policy |
| --- | --- |
| Optional judgment (judge, expander) | Degrade: next judge, then lexical, with a note. Never fails `find` or `brief`. |
| Records (selection, outcome) | Durable before success: written whole (write, then rename, or a single append) before the command exits 0. A runtime whose `report` call fails keeps its own pending record and retries; Spindle's `report` is safe to repeat: an identical outcome for the same selection or job is recorded once. Spindle no longer delivers anything to remote services; the work-routing sinks were archived. |
| Custody and promotion evidence | Block: an unpinned catalog ref, an unreadable or mismatched evaluation receipt, or an ineligible promotion stops the operation with an error. Nothing degrades to "promote anyway". |
