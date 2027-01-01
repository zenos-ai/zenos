"""Fair comparison runs (Mo, 2026-12-28; NEXT_AGENT_TEST_PLAN.md).

Both arms of a comparison run the same agent on the same base; zenos with its hooks and tools is
the only difference. What else could carry knowledge from one agent to the next, or from one arm
to the other, is locked or checked:

- the agent's own configuration (memory, global instructions, plugins, skills): every agent gets a
  new, empty configuration folder, kept with the run for its transcripts;
- instruction files in the work folder (CLAUDE.md, AGENTS.md and the like): made read-only for the
  run, and compared before and after; any change voids the run;
- the test material (hidden tests, task lists): any agent tool call naming one of the forbidden
  paths voids the run.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Optional

# Files and folders that tell an agent how to work, for any of the common agents.
INSTRUCTION_FILES = {"CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", "GEMINI.md", ".cursorrules",
                     ".windsurfrules", ".mcp.json", "copilot-instructions.md"}
INSTRUCTION_DIRS = {".claude", ".codex", ".cursor", ".gemini", ".windsurf"}
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".ruff_cache", ".mypy_cache",
             ".pytest_cache", ".tox", "build", "dist", ".zenos"}


def _walk(root: Path):
    for here, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        inside = any(part in INSTRUCTION_DIRS for part in Path(here).relative_to(root).parts)
        for name in files:
            if inside or name in INSTRUCTION_FILES:
                yield Path(here) / name


def instruction_snapshot(root) -> dict:
    """{relative path: sha256} of every instruction file under root."""
    root = Path(root)
    return {str(f.relative_to(root)): hashlib.sha256(f.read_bytes()).hexdigest() for f in _walk(root)}


def compare(before: dict, after: dict) -> dict:
    return {"added": sorted(after.keys() - before.keys()), "removed": sorted(before.keys() - after.keys()),
            "changed": sorted(k for k in before.keys() & after.keys() if before[k] != after[k])}


def lock(root) -> list:
    """Makes the instruction files, and the instruction folders, read-only. Returns what to restore."""
    root = Path(root)
    targets = list(_walk(root))
    for here, dirs, _ in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        targets += [Path(here) / d for d in dirs if d in INSTRUCTION_DIRS]
    restore = []
    for path in sorted(set(targets), key=lambda p: len(p.parts), reverse=True):  # files before their folder
        mode = stat.S_IMODE(path.stat().st_mode)
        restore.append((str(path), mode))
        path.chmod(mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    return restore


def unlock(restore: list) -> None:
    for path, mode in reversed(restore):  # folders before their files
        try:
            os.chmod(path, mode)
        except OSError:
            pass


def config_dir(run_folder, index: int, session_id: Optional[str]) -> Path:
    """A new, empty configuration folder for one agent of the run."""
    folder = Path(run_folder) / "agents" / f"{index + 1}-{session_id or 'agent'}"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def transcripts(folder) -> list:
    return sorted(Path(folder).glob("projects/*/*.jsonl"))


def forbidden_uses(config_folders: list, forbid: list) -> list:
    """Tool calls of the agents that name a forbidden path: [{agent folder, tool, path}]."""
    found = []
    forbid = [str(Path(f).expanduser()) for f in forbid or []]
    if not forbid:
        return found
    for folder in config_folders:
        for transcript in transcripts(folder):
            for line in transcript.read_text(errors="replace").splitlines():
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                content = ((row.get("message") or {}).get("content")) if row.get("type") == "assistant" else None
                for block in content if isinstance(content, list) else []:
                    if not isinstance(block, dict) or block.get("type") != "tool_use":
                        continue
                    text = json.dumps(block.get("input") or {})
                    for path in forbid:
                        if path in text:
                            found.append({"agent": Path(folder).name, "tool": block.get("name"), "path": path})
    return found


def claude_args(arm: str, repo_dir) -> list:
    """The same base for every arm: no settings or tool servers of the machine or the folder; the
    zenos arm adds only zenos's own hooks and tool server, given explicitly."""
    args = ["--setting-sources", "", "--strict-mcp-config"]
    if arm != "bare":
        settings, mcp = Path(repo_dir) / ".claude" / "settings.json", Path(repo_dir) / ".mcp.json"
        args += ["--settings", str(settings), "--mcp-config", str(mcp)]
    return args


def missing_setup(arm: str, repo_dir) -> list:
    """What the zenos arm needs in its folder (written by `zenos init`)."""
    if arm == "bare":
        return []
    need = [Path(repo_dir) / ".claude" / "settings.json", Path(repo_dir) / ".mcp.json"]
    return [str(p) for p in need if not p.is_file()]
