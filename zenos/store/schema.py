"""zenos.store.schema - the M1 node/edge schema (PLAN.md section 2).

One DuckDB file per company, plus one public file. Every node and edge row uses the same columns
regardless of type. No PRIMARY KEY is declared (as in graph_state.py: duckdb's eager constraint
checks make repeated bulk inserts slow) - uniqueness of node ids is the importer's job.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Iterable, Optional

import duckdb

NODE_COLUMNS = [
    "id", "part", "type", "title", "body", "card", "embedding",
    "weight", "importance", "source", "created_at", "updated_at", "valid_until", "visibility",
]
EDGE_COLUMNS = ["src", "dst", "type", "score", "why", "source", "confidence", "created_at", "updated_at"]

# duckdb==1.5.6 is pinned in pyproject.toml for both Python 3.10 and 3.13 (duckdb>2.0 dropped
# 3.10 support, and its newer default storage format can't be opened by 1.5.6). The compatibility
# pragma is kept as a second line of defense - it makes the intent explicit in the file itself and
# keeps every file we write openable by 1.5.6 even if the installed duckdb version ever drifts.
_DUCKDB_CONFIG = {"storage_compatibility_version": "v1.5.6"}

PARTS = {"public", "private"}

# Node and edge types from PLAN.md section 2. Not enforced as a hard constraint (private graphs
# built elsewhere, e.g. graph_state.py, carry their own relation names) - documentation plus a
# sanity check importers can use.
NODE_TYPES = {
    "Knowledge", "CodeEntity", "Document", "Task", "PR", "AgentRun", "Path",
    "Patent", "Skill", "KPI", "Objective", "Rule", "Checkpoint", "Agent", "Session",
    "Pattern",  # a pushed, generic pattern (M4-reverse: private breakpoint -> public graph)
    "Sketchpad", "Proposal", "ProposalRevision", "Discussion",
    "Finding",  # a note on the team's shared board (zenos.work.board; work layer, never Knowledge)
}
EDGE_TYPES = {
    "similar", "covers", "follows", "changed", "tests", "cochange", "test_pattern",
    "applies_to", "imported_from", "contains", "parent",
    "analogy",  # reserved since the original schema design for the patent-analogy feature
               # (never built into zenos itself - only prototyped in the bundle's own
               # innov_engine.py); first real use is C1's own facet review (Mo, 2026-12-16):
               # a "same_mechanism" pair that ALSO shares no area tags at all (mechanism
               # transfers across a genuinely different domain) - the interesting case.
               # score/why carry the same real cosine as the same_mechanism edge alongside it.
    "contributes_to",  # C1 forward-compat for C4's own missions (Mo, 2026-12-13): a Pattern's
                       # own edge to a future Mission node - unused until C4 builds missions
                       # themselves, added now so that step needs no schema migration later.
    "related",  # C1 (Mo, 2026-12-15, final calibration): two accepted Pattern nodes whose
                # content-only embedding scores in [RELATED_SIMILARITY_FLOOR,
                # NEAR_DUPLICATE_SIMILARITY) with the same outcome - same category/workflow
                # shape, never proposed as a merge, never queued for review. score/why carry
                # the cosine and the real shared-areas/approach-shape reason.
    "same_mechanism",  # C1 facet review (Mo, 2026-12-16): two accepted Pattern nodes whose own
                       # "mechanism" facet embedding scores >= MECHANISM_SIMILARITY (0.60,
                       # zenos.public.server) - never a merge by itself (that needs task_type +
                       # mechanism + domain all close, plus admin review), just a "these look
                       # similar" suggestion. score/why carry the real cosine.
    "noted", "about",  # session -noted-> Finding -about-> file (zenos.work.board)
    "proposes", "discusses",  # private sketchpad links; only approved generic Patterns become public
}

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS nodes(
        id VARCHAR, part VARCHAR, type VARCHAR, title VARCHAR, body VARCHAR,
        card VARCHAR, embedding FLOAT[], weight DOUBLE, importance DOUBLE,
        source VARCHAR, created_at TIMESTAMP, valid_until TIMESTAMP, visibility VARCHAR
    )""",
    """CREATE TABLE IF NOT EXISTS edges(
        src VARCHAR, dst VARCHAR, type VARCHAR, score DOUBLE, why VARCHAR,
        source VARCHAR, confidence DOUBLE, created_at TIMESTAMP
    )""",
    "CREATE TABLE IF NOT EXISTS store_meta(key VARCHAR, value VARCHAR)",
    # M10's audit trail: append-only, never updated or deleted. Not graph nodes - a KPI/skill/
    # rule addition, a slice import or a checkpoint save is an *event* the server did, not a
    # fact about the company the graph itself should carry.
    """CREATE TABLE IF NOT EXISTS audit_log(
        created_at TIMESTAMP, actor VARCHAR, action VARCHAR, target VARCHAR, details VARCHAR
    )""",
    # zenos.public's own registration (Mo, 2026-12-06): only ever a hash, never the raw key -
    # the public service couldn't leak a key it never stored. Lives in the same file as the
    # public store (one small service, one file), same as audit_log lives with the private one.
    """CREATE TABLE IF NOT EXISTS api_keys(
        username VARCHAR, key_hash VARCHAR, created_at TIMESTAMP
    )""",
    # Sign-in with GitHub or Google (RELEASE_PLAN.md, R3): which provider account owns which
    # username, as a one-way hash of the provider's own account id - no e-mail, no name.
    """CREATE TABLE IF NOT EXISTS accounts(
        provider VARCHAR, subject_hash VARCHAR, username VARCHAR, created_at TIMESTAMP
    )""",
    # A company server's team members (RELEASE_PLAN.md, R4): a name and a hash of its key.
    """CREATE TABLE IF NOT EXISTS members(
        name VARCHAR, key_hash VARCHAR, created_at TIMESTAMP
    )""",
]

# Additive, idempotent (M1: "migrations"). M3 (S2) needs two extra node columns for clustering.
# updated_at (Mo, 2026-12-06, for .zns): when a duplicate id survives a git union-merge of two
# .zns branches, zenos rebuild keeps whichever row has the newer updated_at - insert_nodes/
# insert_edges stamp it with now() when a caller doesn't set it themselves (zenos.store.zns's own
# rebuild sets it explicitly, to the value each row already carried in the file, never "now").
MIGRATIONS = [
    "ALTER TABLE nodes ADD COLUMN IF NOT EXISTS cluster_id VARCHAR",
    "ALTER TABLE nodes ADD COLUMN IF NOT EXISTS cluster_label VARCHAR",
    "ALTER TABLE nodes ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP",
    "ALTER TABLE edges ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP",
    # a company member's role: "manager" sets the company's KPIs (Mo, 2027-01-01); else a member
    "ALTER TABLE members ADD COLUMN IF NOT EXISTS role VARCHAR",
]


class StoreError(Exception):
    pass


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


class Store:
    """A connection to one node/edge DuckDB file, scoped to 'public' or 'private'.

    The public file is shared and may only ever hold part='public' rows - a private company file
    holds its own private nodes plus imported public slices (M4). Scope is recorded in store_meta
    on first creation and checked against on every later open, so a public file can never silently
    start accepting private writes.
    """

    def __init__(self, con: duckdb.DuckDBPyConnection, scope: str):
        self.con = con
        self.scope = scope
        self.own_repo_names: set = set()  # connected repos' remote names (zenos.share.own_repos)

    @classmethod
    def open(cls, path: "str | Path", scope: str, read_only: bool = False) -> "Store":
        if scope not in PARTS:
            raise StoreError(f"scope must be one of {sorted(PARTS)}, got {scope!r}")
        path = Path(path)
        con = duckdb.connect(str(path), read_only=read_only, config=_DUCKDB_CONFIG)
        if not read_only:
            for stmt in SCHEMA:
                con.execute(stmt)
            for stmt in MIGRATIONS:
                con.execute(stmt)
            existing = con.execute("SELECT value FROM store_meta WHERE key = 'scope'").fetchall()
            if existing:
                stored_scope = existing[0][0]
                if stored_scope != scope:
                    raise StoreError(f"{path} was created with scope={stored_scope!r}, not {scope!r}")
            else:
                con.execute("INSERT INTO store_meta VALUES ('scope', ?)", [scope])
        else:
            existing = con.execute("SELECT value FROM store_meta WHERE key = 'scope'").fetchall()
            if existing and existing[0][0] != scope:
                raise StoreError(f"{path} was created with scope={existing[0][0]!r}, not {scope!r}")
        return cls(con, scope)

    def close(self):
        self.con.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---------------------------------------------------------------- writes
    def insert_nodes(self, rows: Iterable[dict]):
        rows = list(rows)
        if not rows:
            return
        if self.scope == "public":
            bad = [r["id"] for r in rows if r.get("part") != "public"]
            if bad:
                raise StoreError(
                    f"refusing to write {len(bad)} non-public node(s) into a public-scope store "
                    f"(e.g. {bad[:5]}) - private nodes never leave the private part"
                )
        self.con.executemany(
            f"INSERT INTO nodes ({', '.join(NODE_COLUMNS)}) "
            f"VALUES ({', '.join('?' for _ in NODE_COLUMNS)})",
            [[r.get(c) if c != "updated_at" else (r.get(c) or now()) for c in NODE_COLUMNS] for r in rows],
        )

    def insert_edges(self, rows: Iterable[dict]):
        rows = list(rows)
        if not rows:
            return
        if self.scope == "public":
            ids = {r["src"] for r in rows} | {r["dst"] for r in rows}
            present = self.node_ids_present(ids)
            missing = ids - present
            if missing:
                raise StoreError(
                    f"refusing to write edges referencing {len(missing)} node id(s) not already "
                    f"in this public store (e.g. {list(missing)[:5]}) - a public store's edges "
                    f"may only connect public nodes already in it"
                )
        self.con.executemany(
            f"INSERT INTO edges VALUES ({', '.join('?' for _ in EDGE_COLUMNS)})",
            [[r.get(c) if c != "updated_at" else (r.get(c) or now()) for c in EDGE_COLUMNS] for r in rows],
        )

    def delete_repo(self, repo_name: str, part: str = "private") -> int:
        """Removes every CodeEntity/Document node of one repo, and every edge touching them - the
        reindex step a repeat import needs before re-running zenos.build.code.import_repo /
        zenos.build.docs.import_docs on the same repo (no PRIMARY KEY is declared on nodes, so
        importing twice without first deleting the old rows would double them up, not update
        them). Returns how many nodes were removed.

        applies_to/parent edges are never deleted here, even when they touch one of this repo's
        nodes: they are manager-authored (zenos.manage.attach/kpi, not import_repo/import_docs),
        so a reindex has no business dropping a KPI/Skill/Rule/Objective's own attachment just
        because the repo it points into got re-scanned. If the node a kept edge points to is not
        recreated by the reimport that follows (the function was renamed or removed), the edge
        dangles on purpose - find_orphaned_applies_to() surfaces it for the manager to review
        instead of it disappearing silently."""
        ids = [r[0] for r in self.con.execute(
            "SELECT id FROM nodes WHERE part = ? AND type IN ('CodeEntity', 'Document') "
            "AND json_extract_string(body, '$.repo') = ?", [part, repo_name]
        ).fetchall()]
        if not ids:
            return 0
        placeholders = ", ".join("?" for _ in ids)
        self.con.execute(
            f"DELETE FROM edges WHERE (src IN ({placeholders}) OR dst IN ({placeholders})) "
            f"AND type NOT IN ('applies_to', 'parent')", ids + ids,
        )
        self.con.execute(f"DELETE FROM nodes WHERE id IN ({placeholders})", ids)
        return len(ids)

    def find_orphaned_applies_to(self, part: str = "private") -> list:
        """applies_to/parent edges whose dst node no longer exists - the case delete_repo's own
        docstring describes: a reindex renamed or removed a function a KPI/Skill/Rule/Objective
        was attached to, and the edge was kept rather than silently dropped. Returned for the
        dashboard to list; nothing here deletes them - a manager resolves each one."""
        return self.con.execute(
            "SELECT e.src, e.dst, e.type FROM edges e LEFT JOIN nodes n "
            "ON e.dst = n.id AND n.part = ? "
            "WHERE e.type IN ('applies_to', 'parent') AND n.id IS NULL",
            [part],
        ).fetchall()

    # ---------------------------------------------------------------- reads
    def count_nodes(self, type: Optional[str] = None) -> int:
        if type is None:
            return self.con.execute("SELECT count(*) FROM nodes").fetchall()[0][0]
        return self.con.execute("SELECT count(*) FROM nodes WHERE type = ?", [type]).fetchall()[0][0]

    def count_edges(self, type: Optional[str] = None) -> int:
        if type is None:
            return self.con.execute("SELECT count(*) FROM edges").fetchall()[0][0]
        return self.con.execute("SELECT count(*) FROM edges WHERE type = ?", [type]).fetchall()[0][0]

    def node_type_counts(self) -> dict:
        return dict(self.con.execute(
            "SELECT type, count(*) FROM nodes GROUP BY 1 ORDER BY 1"
        ).fetchall())

    def edge_type_counts(self) -> dict:
        return dict(self.con.execute(
            "SELECT type, count(*) FROM edges GROUP BY 1 ORDER BY 1"
        ).fetchall())

    def part_counts(self) -> dict:
        return dict(self.con.execute(
            "SELECT part, count(*) FROM nodes GROUP BY 1 ORDER BY 1"
        ).fetchall())

    def node_ids_present(self, ids) -> set:
        ids = list(ids)
        if not ids:
            return set()
        rows = self.con.execute(
            f"SELECT id FROM nodes WHERE id IN ({', '.join('?' for _ in ids)})", ids
        ).fetchall()
        return {r[0] for r in rows}

    # ---------------------------------------------------------------- M3: embeddings and clusters
    def nodes_missing_embedding(self, type: str, part: Optional[str] = None) -> list:
        """[(id, title, body, card), ...] for nodes of this type with no embedding yet.
        Excludes visibility='scratch' nodes (agent scratch files) - they never get embedded, so
        they never get a similar edge and never enter a pull_slice either."""
        where, params = "type = ? AND embedding IS NULL AND visibility IS DISTINCT FROM 'scratch'", [type]
        if part is not None:
            where += " AND part = ?"
            params.append(part)
        return self.con.execute(f"SELECT id, title, body, card FROM nodes WHERE {where}", params).fetchall()

    def get_embeddings(self, type: str, part: Optional[str] = None):
        """(ids, matrix) for every node of this type (optionally restricted to one part) that
        already has an embedding. matrix is float32 of shape (n, dim); dim=0 if n==0."""
        import numpy as np

        where, params = "type = ? AND embedding IS NOT NULL", [type]
        if part is not None:
            where += " AND part = ?"
            params.append(part)
        rows = self.con.execute(f"SELECT id, embedding FROM nodes WHERE {where}", params).fetchall()
        ids = [r[0] for r in rows]
        if not ids:
            return ids, np.zeros((0, 0), dtype="float32")
        return ids, np.array([r[1] for r in rows], dtype="float32")

    def update_embeddings(self, items):
        """items: iterable of (id, vector). Uses a temp-table join, not row-by-row UPDATE ... WHERE
        id = ? (which would be a full scan per row - no PRIMARY KEY/index is declared on nodes)."""
        items = list(items)
        if not items:
            return
        self.con.execute("CREATE OR REPLACE TEMP TABLE _emb_update(id VARCHAR, embedding FLOAT[])")
        self.con.executemany("INSERT INTO _emb_update VALUES (?, ?)", [[i, v] for i, v in items])
        self.con.execute(
            "UPDATE nodes SET embedding = _emb_update.embedding FROM _emb_update "
            "WHERE nodes.id = _emb_update.id"
        )
        self.con.execute("DROP TABLE _emb_update")

    def update_clusters(self, items):
        """items: iterable of (id, cluster_id, cluster_label)."""
        items = list(items)
        if not items:
            return
        self.con.execute(
            "CREATE OR REPLACE TEMP TABLE _cluster_update(id VARCHAR, cluster_id VARCHAR, cluster_label VARCHAR)"
        )
        self.con.executemany("INSERT INTO _cluster_update VALUES (?, ?, ?)", list(items))
        self.con.execute(
            "UPDATE nodes SET cluster_id = _cluster_update.cluster_id, "
            "cluster_label = _cluster_update.cluster_label FROM _cluster_update "
            "WHERE nodes.id = _cluster_update.id"
        )
        self.con.execute("DROP TABLE _cluster_update")

    def update_cards(self, items):
        """items: iterable of (id, card_json_string) - a Haiku card for an existing node."""
        items = list(items)
        if not items:
            return
        self.con.execute("CREATE OR REPLACE TEMP TABLE _card_update(id VARCHAR, card VARCHAR)")
        self.con.executemany("INSERT INTO _card_update VALUES (?, ?)", list(items))
        self.con.execute(
            "UPDATE nodes SET card = _card_update.card FROM _card_update WHERE nodes.id = _card_update.id"
        )
        self.con.execute("DROP TABLE _card_update")

    def update_body(self, items):
        """items: iterable of (id, body_json_string) - an in-place body update for an existing
        node (M6: the work layer's own session/checkpoint state), same temp-table pattern as
        update_cards/update_embeddings."""
        items = list(items)
        if not items:
            return
        self.con.execute("CREATE OR REPLACE TEMP TABLE _body_update(id VARCHAR, body VARCHAR)")
        self.con.executemany("INSERT INTO _body_update VALUES (?, ?)", list(items))
        self.con.execute(
            "UPDATE nodes SET body = _body_update.body FROM _body_update WHERE nodes.id = _body_update.id"
        )
        self.con.execute("DROP TABLE _body_update")

    def get_node(self, id: str) -> Optional[dict]:
        """One node by id, as {column: value}, or None."""
        row = self.con.execute(f"SELECT {', '.join(NODE_COLUMNS)} FROM nodes WHERE id = ?", [id]).fetchone()
        return dict(zip(NODE_COLUMNS, row)) if row else None

    # ---------------------------------------------------------------- M10: audit trail
    def log_audit(self, actor: str, action: str, target: Optional[str] = None, details: Optional[str] = None):
        """Append-only - never updated or deleted. The server calls this on every write a person
        can see land (a KPI/skill/rule added, a slice imported, a checkpoint saved), not on
        every internal state update."""
        self.con.execute(
            "INSERT INTO audit_log VALUES (?, ?, ?, ?, ?)", [now(), actor, action, target, details]
        )

    def get_audit_log(self, limit: int = 100) -> list:
        """Most recent first, as [{created_at, actor, action, target, details}, ...]."""
        rows = self.con.execute(
            "SELECT created_at, actor, action, target, details FROM audit_log ORDER BY created_at DESC LIMIT ?",
            [limit],
        ).fetchall()
        return [{"created_at": r[0], "actor": r[1], "action": r[2], "target": r[3], "details": r[4]} for r in rows]

    # ---------------------------------------------------------------- zenos.public: api_keys
    def username_exists(self, username: str) -> bool:
        return bool(self.con.execute("SELECT 1 FROM api_keys WHERE username = ?", [username]).fetchone())

    def register_api_key(self, username: str, key_hash: str) -> bool:
        """False (no write) if username is already taken - usernames are unique nicknames."""
        if self.username_exists(username):
            return False
        self.con.execute("INSERT INTO api_keys VALUES (?, ?, ?)", [username, key_hash, now()])
        return True

    def verify_api_key(self, username: str, key_hash: str) -> bool:
        return bool(self.con.execute(
            "SELECT 1 FROM api_keys WHERE username = ? AND key_hash = ?", [username, key_hash]
        ).fetchone())

    def delete_api_key(self, username: str):
        """C1 account deletion (Mo, 2026-12-13): revokes the key so this username can never push
        or delete again - the caller (zenos.public.server's own /account/delete) is responsible
        for also scrubbing the username out of every Pattern it contributed to."""
        self.con.execute("DELETE FROM api_keys WHERE username = ?", [username])
