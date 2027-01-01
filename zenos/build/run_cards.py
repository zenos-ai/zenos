"""CLI: the real, paid Haiku card run for a company's private store, with a hard dollar stop.

    python -m zenos.build.run_cards --private var/benchmark_run.duckdb --sources examples/<company>/sources

Submits code-file cards first (smaller, cheaper), checks the real spend against --hard-stop,
then submits document cards only if there's still budget. Every request is logged to
<private>.haiku_calls.jsonl before it's sent and again with its real usage after it returns.
Requires ANTHROPIC_API_KEY in the environment (or a .env file in the cwd). --dry-run prints the
pre-send estimate and stops before anything is submitted.
"""
from __future__ import annotations

import argparse
import json
import os
from contextlib import nullcontext
from pathlib import Path
from typing import Optional

from zenos.build.haiku_cards import (
    SYSTEM_DOCS, SYSTEM_FILES, build_requests, docs_prompt, files_prompt, collect_results, estimate_requests, submit_batch,
    wait_for_batch,
)
from zenos.build.outline_text import OUTLINE_CAP, file_outline
from zenos.store.schema import Store


def _load_dotenv(path=".env"):
    """Minimal .env loader (KEY=VALUE per line, "#" comments) - no new dependency for one key."""
    if not os.path.isfile(path):
        return
    for line in open(path):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


def code_items(store, repos: dict) -> list:
    """[(id, outline_text), ...] for file-level CodeEntity nodes with no card yet. repos:
    {repo_name: repo_root} - the outline is rebuilt from the real source file (Phase 13's own
    outline() format: module docstring + classes/functions with first docstring line), matching
    exactly what zenos.build.cost_estimate used for the pre-send estimate."""
    rows = store.con.execute(
        "SELECT id, title, body FROM nodes WHERE type = 'CodeEntity' AND card IS NULL "
        "AND json_extract_string(body, '$.kind') = 'module'"
    ).fetchall()
    out = []
    for id_, title, body_s in rows:
        body = json.loads(body_s) if body_s else {}
        repo, rel = body.get("repo"), body.get("file")
        root = repos.get(repo)
        if not root:
            continue
        source = (Path(root) / rel).read_text(errors="replace")
        text = file_outline(source, rel)[:OUTLINE_CAP]
        out.append((id_, text))
    return out


def document_items(store, repo: Optional[str] = None) -> list:
    """repo, if given, limits to that one repo's own Document nodes (zenos.connect.server's own
    per-repo /repos/<name>/cards route uses this - run_cards.py's own whole-company CLI run
    leaves it unset, same as always)."""
    if repo:
        rows = store.con.execute(
            "SELECT id, body FROM nodes WHERE type = 'Document' AND card IS NULL "
            "AND json_extract_string(body, '$.repo') = ?", [repo],
        ).fetchall()
    else:
        rows = store.con.execute(
            "SELECT id, body FROM nodes WHERE type = 'Document' AND card IS NULL"
        ).fetchall()
    out = []
    for id_, body_s in rows:
        body = json.loads(body_s) if body_s else {}
        text = body.get("text", "")[:OUTLINE_CAP]
        out.append((id_, text))
    return out


def run_part(client, store, items, system, kind, log_path, spent_so_far, hard_stop, dry_run=False, lock=None) -> dict:
    if not items:
        return {"items": 0, "real_cost": 0.0}
    requests = build_requests(items, system, kind)
    pre_estimate = estimate_requests(requests)
    print(f"[{kind}] {pre_estimate['requests']} requests, {len(items)} items, "
          f"pre-send estimate ${pre_estimate['cost']:.4f}")
    if spent_so_far + pre_estimate["cost"] > hard_stop:
        print(f"[{kind}] SKIPPED: ${spent_so_far:.4f} spent + ${pre_estimate['cost']:.4f} "
              f"estimate would exceed the ${hard_stop} hard stop")
        return {"items": 0, "real_cost": 0.0, "skipped": True}
    if dry_run:
        print(f"[{kind}] --dry-run: not submitted")
        return {"items": 0, "real_cost": 0.0, "dry_run": True}

    batch_id = submit_batch(client, requests, log_path)
    print(f"[{kind}] submitted batch {batch_id}, waiting...")
    wait_for_batch(client, batch_id)

    requests_by_id = {r["custom_id"]: r for r in requests}
    result = collect_results(client, batch_id, requests_by_id, log_path)
    with lock or nullcontext():
        store.update_cards((item_id, json.dumps(card)) for item_id, card in result["cards"].items())
    print(f"[{kind}] real cost ${result['real_cost']:.4f}  "
          f"({result['n_parsed']} cards, {result['n_failed']} failed/missing)")
    return {"items": len(items), "real_cost": result["real_cost"], "detail": result}


def _read_sources(path) -> dict:
    """A sources file: "repo_name  local_path  pinned_commit" per line, "#" comments allowed -
    the same format examples/<company>/sources uses. Returns {repo_name: local_path}."""
    repos = {}
    for line in open(path):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        repos[parts[0]] = parts[1]
    return repos


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--private", required=True)
    ap.add_argument("--sources", required=True, help="a sources file (repo_name local_path pinned_commit per line)")
    ap.add_argument("--hard-stop", type=float, default=0.50)
    ap.add_argument("--log", default=None, help="default: <private>.haiku_calls.jsonl")
    ap.add_argument("--dry-run", action="store_true", help="print the pre-send estimate, submit nothing")
    args = ap.parse_args()
    log_path = args.log or f"{args.private}.haiku_calls.jsonl"
    repos = _read_sources(args.sources)

    client = None
    if not args.dry_run:
        _load_dotenv()
        import anthropic
        client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from the environment

    spent = 0.0
    with Store.open(args.private, scope="private") as store:
        code = run_part(client, store, code_items(store, repos), files_prompt(store), "codefiles",
                         log_path, spent, args.hard_stop, dry_run=args.dry_run)
        spent += code["real_cost"]

        docs = run_part(client, store, document_items(store), docs_prompt(store), "docsections",
                         log_path, spent, args.hard_stop, dry_run=args.dry_run)
        spent += docs["real_cost"]

    print()
    print(f"TOTAL real cost: ${spent:.4f}  (hard stop was ${args.hard_stop})")


if __name__ == "__main__":
    main()
