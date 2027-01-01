"""zenos.share.area_list - the one list of areas every zenos uses (PLAN.md section 17, 7b).

Files, documents and lessons are labelled with areas so that lessons from different companies
meet: two companies must say the same area for the same kind of work. The live list is in the
public graph (Area nodes, zenos.public.server: GET /areas, and POST /areas for its admin); each
zenos keeps the copy it last synced in its own store (store_meta "areas"), so an area added to
the public graph is supported by every zenos at its next sync. Before the first sync, and for
a store with no copy, the list shipped with zenos (areas.json, the same list the public graph
is seeded from) is used.

An area: {"id", "group", "text"}; text says in plain words what belongs in it.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

DEFAULT_FILE = Path(__file__).with_name("areas.json")
META_KEY = "areas"


@lru_cache(maxsize=1)
def default() -> dict:
    data = json.loads(DEFAULT_FILE.read_text())
    return {"version": data["version"], "areas": data["areas"]}


def valid(data) -> bool:
    """A usable list: a version and areas each with an id, a group and a text, no id twice."""
    if not isinstance(data, dict) or not isinstance(data.get("areas"), list) or not data["areas"]:
        return False
    seen = set()
    for a in data["areas"]:
        if not isinstance(a, dict) or not all(isinstance(a.get(k), str) and a[k].strip() for k in ("id", "group", "text")):
            return False
        if a["id"] in seen:
            return False
        seen.add(a["id"])
    return True


def current(store=None) -> dict:
    """{"version", "areas"}: the store's synced copy when it has one, else the shipped list."""
    if store is not None:
        try:
            row = store.con.execute("SELECT value FROM store_meta WHERE key = ?", [META_KEY]).fetchone()
        except Exception:
            row = None
        if row:
            try:
                data = json.loads(row[0])
            except (TypeError, ValueError):
                data = None
            if valid(data):
                return data
    return default()


def ids(store=None) -> list:
    return [a["id"] for a in current(store)["areas"]]


def texts(store=None) -> dict:
    """{id: text}."""
    return {a["id"]: a["text"] for a in current(store)["areas"]}


def by_group(store=None) -> dict:
    """{group: [ids]} in the list's order."""
    out = {}
    for a in current(store)["areas"]:
        out.setdefault(a["group"], []).append(a["id"])
    return out


def group_of(store=None) -> dict:
    return {a["id"]: a["group"] for a in current(store)["areas"]}


def prompt_text(store=None) -> str:
    """The list for an AI's instructions: one line per group."""
    return "\n".join(f"- {g}: {', '.join(a)}" for g, a in by_group(store).items())


def save(store, data: dict) -> bool:
    """Keeps a synced copy in the store (a newer version only). Returns whether it changed."""
    if not valid(data):
        raise ValueError("not a valid area list")
    mine = current(store)
    row = store.con.execute("SELECT value FROM store_meta WHERE key = ?", [META_KEY]).fetchone()
    if row and int(data.get("version") or 0) <= int(mine.get("version") or 0):
        return False
    store.con.execute("DELETE FROM store_meta WHERE key = ?", [META_KEY])
    store.con.execute("INSERT INTO store_meta VALUES (?, ?)",
                      [META_KEY, json.dumps({"version": int(data["version"]), "areas": data["areas"]})])
    return True


def sync(store, public_url: str, timeout: int = 10) -> dict:
    """Fetches the public graph's list and keeps it. {"version", "changed"} or {"error"}."""
    from zenos.connect import http_client
    try:
        data = http_client.get(public_url.rstrip("/") + "/areas", timeout=timeout)
        changed = save(store, data)
    except Exception as exc:  # a scheduled sync never raises into a hook
        return {"error": str(exc)}
    return {"version": data.get("version"), "changed": changed}
