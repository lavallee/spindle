"""Three tools in one package: the selector, the control plane, and the lab.

They have different callers and cadences and share no state files (see
``docs/tools.md``), so each has its own command:

``spindle-select``
    The selector: the house, the catalog, per-task selection, outcomes, and the
    published records (house, catalog, find, brief, use, report, usage, schema,
    blend). It imports only the selector's modules, so a broken control-plane
    or lab module cannot stop ``brief``.
``spindle-ctl``
    The control plane for installed skills: custody, leases, adoption, startup,
    harness realization.
``spindle-lab``
    The evaluation lab: paired evaluation runs, promotion evidence, runtime
    receipts (coverage and outcome joined from job records), automated blend
    promotion with rollback (``spindle lab``), model profiles and retests.

``spindle`` keeps every command, for compatibility.

Harness mutation has one owner per surface. ``spindle house setup`` (the
selector) is the only writer of the house rules block in harness instruction
files and of the kernel skill links; it touches only entries its own install
record names. The control plane writes only the lease and adoption entries its
receipts name, and does not import the house module.
"""

from __future__ import annotations

import argparse
import sys

SELECTOR_COMMANDS = frozenset(
    {"house", "catalog", "find", "brief", "use", "report", "usage", "schema", "blend"}
)
LAB_COMMANDS = frozenset({"eval", "optimize", "chippability", "receipts", "lab"})
CONTROL_PLANE_COMMANDS = frozenset({
    # custody and source trust
    "inspect", "source", "vendor", "package", "dist", "skill", "capability",
    # lifecycle, leases, startup and harness realization
    "borrow", "try", "release", "job", "adopt", "disable", "enable", "deprecate",
    "retire", "rollback", "health", "update", "distill", "bootstrap", "launch",
    "hooks", "conflict", "inventory", "why", "diff", "doctor", "adapter", "policy",
    "harness", "realize", "migrate",
})


def select_main(argv: list[str] | None = None) -> int:
    from . import __version__, contracts, house_cli

    parser = argparse.ArgumentParser(
        prog="spindle-select",
        description="Spindle selector: the house, the catalog, and skills per task",
    )
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)
    house_cli.register(sub)
    contracts.register(sub)
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    return args.func(args)


def ctl_main(argv: list[str] | None = None) -> int:
    from . import cli

    return cli.main(argv, prog="spindle-ctl", only=CONTROL_PLANE_COMMANDS)


def lab_main(argv: list[str] | None = None) -> int:
    from . import cli, lab_cli

    args = list(sys.argv[1:] if argv is None else argv)
    # `spindle-lab promote ...` reads as `spindle lab promote ...`.
    if args[:1] and args[0] in lab_cli.SUBCOMMANDS:
        args.insert(0, "lab")
    return cli.main(args, prog="spindle-lab", only=LAB_COMMANDS)
