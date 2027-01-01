"""zenos: one reasoning graph for multi-agent work."""
from __future__ import annotations


def _version() -> str:
    try:
        from importlib.metadata import version
        return version("zenos")
    except Exception:  # running from a checkout that was never installed
        return "0+unknown"


__version__ = _version()
