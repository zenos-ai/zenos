"""zenos.public.area_nodes - the live area list in the public graph (PLAN.md section 17, 7b).

Each area is an Area node ("area:<id>", body {group, text, added_by, added_at}); the list's
version (store_meta "areas_version") goes up with every change, so each zenos knows when to sync
(zenos.share.area_list). The public graph is seeded from the list shipped with zenos, and an
area of a newer shipped list is added on start; the admin adds or rewords one with POST /areas.
"""
from __future__ import annotations

import json

from zenos.share import area_list
from zenos.store.schema import now

VERSION_KEY = "areas_version"


def _version(store) -> int:
    row = store.con.execute("SELECT value FROM store_meta WHERE key = ?", [VERSION_KEY]).fetchone()
    return int(row[0]) if row else 0


def _set_version(store, version: int) -> None:
    store.con.execute("DELETE FROM store_meta WHERE key = ?", [VERSION_KEY])
    store.con.execute("INSERT INTO store_meta VALUES (?, ?)", [VERSION_KEY, str(version)])


def listing(store) -> dict:
    """{"version", "areas": [{"id", "group", "text"}]} in the order they were added."""
    rows = store.con.execute("SELECT id, body FROM nodes WHERE type = 'Area' ORDER BY created_at, id").fetchall()
    areas = []
    for node_id, body_s in rows:
        body = json.loads(body_s or "{}")
        areas.append({"id": node_id.split(":", 1)[1], "group": body["group"], "text": body["text"]})
    return {"version": _version(store), "areas": areas}


def put(store, area: dict, by: str) -> str:
    """Adds an area or rewords one. Returns "added", "changed" or "same"."""
    if not area_list.valid({"version": 1, "areas": [area]}):
        raise ValueError("an area needs an id, a group and a text")
    node_id = "area:" + area["id"].strip()
    old = store.get_node(node_id)
    body = {"group": area["group"].strip(), "text": area["text"].strip()}
    if old:
        before = json.loads(old["body"] or "{}")
        if {k: before.get(k) for k in body} == body:
            return "same"
        store.con.execute("UPDATE nodes SET body = ?, updated_at = ? WHERE id = ?",
                          [json.dumps({**before, **body, "changed_by": by, "changed_at": str(now())}), now(), node_id])
        outcome = "changed"
    else:
        store.insert_nodes([{"id": node_id, "part": "public", "type": "Area", "title": area["id"].strip(),
                             "body": json.dumps({**body, "added_by": by, "added_at": str(now())}),
                             "source": "areas", "created_at": now()}])
        outcome = "added"
    _set_version(store, _version(store) + 1)
    store.log_audit(by, f"area_{outcome}", target=node_id, details=body["text"])
    return outcome


def seed(store) -> int:
    """Adds the shipped list's areas the public graph does not have yet. Returns how many."""
    have = {i for i, in store.con.execute("SELECT id FROM nodes WHERE type = 'Area'").fetchall()}
    added = 0
    for area in area_list.default()["areas"]:
        if "area:" + area["id"] not in have:
            put(store, area, by="zenos (shipped list)")
            added += 1
    return added
