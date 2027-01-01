"""Backups of a server's store: the public graph server (RELEASE_PLAN.md, R3) and a company's
private server (R4).

The server makes them itself (it is the one process with the store open): every
ZENOS_BACKUP_EVERY_HOURS hours (default 24) when ZENOS_BACKUP_DIR is set, and on request with
the administrator's token (public: POST /admin/backup; company: POST /api/team/backup). Each backup is a folder backup-<UTC time> holding the whole
store, accounts and key hashes included; the newest ZENOS_BACKUP_KEEP (default 14) are kept.

Restore into a new store file, with the server stopped, then point the server at it:

    python -m zenos.store.backup restore --from /backups/backup-20270101-030000 --store /data/restored.duckdb
    python -m zenos.store.backup restore --private --from ... --store ...   (a company server's store)
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import shutil
import sys
import threading
from pathlib import Path

PREFIX = "backup-"


def backup(store, root, keep: int = 14) -> Path:
    """The whole store into root/backup-<UTC time>; older backups beyond `keep` are removed.
    The caller holds the store lock."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
    target, n = root / f"{PREFIX}{stamp}", 1
    while target.exists():  # a second backup in the same second
        n += 1
        target = root / f"{PREFIX}{stamp}-{n}"
    partial = root / f".partial-{stamp}"
    shutil.rmtree(partial, ignore_errors=True)
    store.con.execute(f"EXPORT DATABASE '{partial.as_posix()}' (FORMAT PARQUET)")
    partial.rename(target)  # a folder named backup-* is always complete
    for old in sorted(p for p in root.iterdir() if p.is_dir() and p.name.startswith(PREFIX))[:-max(1, keep)]:
        shutil.rmtree(old, ignore_errors=True)
    return target


def restore(source, store_path, scope: str = "public") -> dict:
    """A new store file from a backup folder; refuses to overwrite an existing file."""
    import duckdb

    from zenos.store.schema import Store

    source, store_path = Path(source), Path(store_path)
    if not (source / "schema.sql").exists():
        raise ValueError(f"{source} is not a backup folder")
    if store_path.exists():
        raise ValueError(f"{store_path} exists: restore into a new file")
    con = duckdb.connect(str(store_path))
    try:
        con.execute(f"IMPORT DATABASE '{source.as_posix()}'")
    finally:
        con.close()
    tables = ("nodes", "edges", "api_keys", "accounts") if scope == "public" else ("nodes", "edges", "members")
    with Store.open(str(store_path), scope=scope) as store:  # brings the schema up to date
        counts = {t: store.con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tables}
    return counts


def start_schedule(store, lock, logger=None):
    """Backs up every ZENOS_BACKUP_EVERY_HOURS hours while the server runs (needs ZENOS_BACKUP_DIR)."""
    root = os.environ.get("ZENOS_BACKUP_DIR")
    if not root:
        return None
    every = float(os.environ.get("ZENOS_BACKUP_EVERY_HOURS", "24")) * 3600
    keep = int(os.environ.get("ZENOS_BACKUP_KEEP", "14"))
    stop = threading.Event()

    def loop():
        while not stop.wait(every):
            try:
                with lock:
                    path = backup(store, root, keep)
                if logger:
                    logger.info(f'{{"event": "backup", "path": "{path.name}"}}')
            except Exception as exc:  # the next round tries again
                if logger:
                    logger.error(f'{{"event": "backup_failed", "error": "{type(exc).__name__}"}}')

    threading.Thread(target=loop, daemon=True, name="zenos-backup").start()
    return stop


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    r = sub.add_parser("restore", help="make a new store file from a backup folder")
    r.add_argument("--from", dest="source", required=True)
    r.add_argument("--store", required=True, help="a new file; the server must not be running on it")
    r.add_argument("--private", action="store_true", help="a company (private) server's store")
    args = ap.parse_args(argv)
    try:
        counts = restore(args.source, args.store, "private" if args.private else "public")
    except ValueError as exc:
        print(f"zenos backup: {exc}", file=sys.stderr)
        sys.exit(1)
    print(f"Restored {args.store}: " + ", ".join(f"{n} {t}" for t, n in counts.items()))


if __name__ == "__main__":
    main()
