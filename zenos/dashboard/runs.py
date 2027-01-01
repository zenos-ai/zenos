"""zenos.dashboard.runs - the dashboard's "chosen run" registry.

A run is either a zenos-tracked graph (kind="graph": a store.duckdb with Session/Checkpoint/KPI
nodes - something zenos itself ran) or a plain Claude Code transcript home with no zenos graph at
all (kind="transcripts": a "before" run, never pointed at zenos, kept only to show its own real
cost/turn numbers for comparison - it has no checkpoints, no recommended context, no KPIs, because
none of that existed for it).

Which runs exist and what to call them is server config (config["dashboard_runs"]), never named
in here - this module only knows how to open what it's told about. A server with no
dashboard_runs configured still works: it falls back to a single run ("current") backed by the
server's own already-open private_store, so an ordinary (non-demo) deployment needs no extra
config and nothing here ever opens a second connection to that same file.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from zenos.store.schema import Store


def list_runs(config: dict) -> list:
    """[{"id", "label", "kind"}, ...] - never opens anything. "current" (the server's own live
    private_store, always passed to create_app) is always the fallback when no dashboard_runs is
    configured - never conditioned on config["private"] being set, since a caller may open its
    own Store directly (as tests do) without ever putting that path in config."""
    runs = config.get("dashboard_runs")
    if runs:
        return [{"id": r["id"], "label": r.get("label", r["id"]), "kind": r.get("kind", "graph")}
                for r in runs]
    return [{"id": "current", "label": "current", "kind": "graph"}]


def _find(config: dict, run_id: str) -> Optional[dict]:
    for r in config.get("dashboard_runs") or []:
        if r["id"] == run_id:
            return r
    if run_id == "current" and not config.get("dashboard_runs"):
        return {"id": "current", "label": "current", "kind": "graph"}
    return None


def resolve_dashboard_runs(config: dict, base: Path) -> dict:
    """Resolves every dashboard_runs entry's own "path" relative to the server config file's own
    directory - same convention load_server_config already uses for "private"/"public"/"repos"."""
    runs = config.get("dashboard_runs")
    if not runs:
        return config
    config = dict(config)
    resolved = []
    for r in runs:
        r = dict(r)
        r["path"] = str((base / r["path"]).resolve())
        if r.get("claude_home"):
            r["claude_home"] = str((base / r["claude_home"]).resolve())
        resolved.append(r)
    config["dashboard_runs"] = resolved
    return config


class RunRegistry:
    """Opens (and caches, read-only) a Store per "graph" run id for the life of the server
    process. The "current" run, when no dashboard_runs is configured, is the server's own live
    private_store passed in here - never reopened, since DuckDB does not allow a second
    connection to a file one process already holds open for writing."""

    def __init__(self, config: dict, default_store: Optional[Store] = None):
        self._config = config
        self._default_store = default_store
        self._open: dict = {}

    def run_config(self, run_id: str) -> Optional[dict]:
        return _find(self._config, run_id)

    def get_store(self, run_id: str) -> Optional[Store]:
        run = self.run_config(run_id)
        if run is None or run.get("kind") != "graph":
            return None
        if run_id == "current" and not self._config.get("dashboard_runs"):
            return self._default_store
        if run_id not in self._open:
            self._open[run_id] = Store.open(run["path"], scope="private", read_only=True)
        return self._open[run_id]

    def transcripts_home(self, run_id: str) -> Optional[str]:
        run = self.run_config(run_id)
        if run is None or run.get("kind") != "transcripts":
            return None
        return run["path"]

    def close(self):
        for store in self._open.values():
            store.close()
        self._open = {}
