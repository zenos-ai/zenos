"""zenos.store.zns_rebuild - `zenos rebuild`: .zns -> a fresh DuckDB store + embeddings.
Standalone, not a server client - this is the disaster-recovery path (the DuckDB file is gone
or was never created), so there is nothing else holding it open to conflict with. Run it only
while no zenos server is pointed at --private; start (or restart) the server afterwards.

    python -m zenos.store.zns_rebuild --zns .zns --private var/company.duckdb
"""
from __future__ import annotations


def main():
    import argparse

    from zenos.store.schema import Store
    from zenos.store.zns import rebuild_zns

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--zns", required=True, help="The .zns folder to rebuild from.")
    ap.add_argument("--private", required=True, help="Path for the fresh private DuckDB store "
                    "(created if it doesn't exist; existing ids there are replaced, not doubled).")
    ap.add_argument("--no-embeddings", action="store_true", help="Skip recomputing embeddings "
                    "(faster - only useful when you don't need ranking to work afterwards).")
    args = ap.parse_args()

    with Store.open(args.private, scope="private") as store:
        result = rebuild_zns(args.zns, store, recompute_embeddings=not args.no_embeddings)

    print(f"Rebuilt {args.private}: {result['nodes']} node(s), {result['edges']} edge(s).")
    if result["deleted_excluded"]:
        print(f"Excluded {result['deleted_excluded']} deleted id(s).")
    for dup in result["duplicates"]:
        print(f"  duplicate id {dup['id']!r}: kept updated_at={dup['kept_updated_at']}, "
              f"discarded {dup['discarded']} older version(s)")


if __name__ == "__main__":
    main()
