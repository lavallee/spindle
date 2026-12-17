"""Spindle — evidence-bearing lifecycle and control plane for agent skills.

Spindle's primary interface is its CLI (``spindle``, ``spindle-select``,
``spindle-ctl``, ``spindle-lab``) and versioned JSON Schemas (``spindle schema``).
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version as _pkg_version

try:
    __version__ = _pkg_version("spindle-skills")
except PackageNotFoundError:
    __version__ = "0.12.2"

__all__ = ["__version__"]
