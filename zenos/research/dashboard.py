"""Read sketchpad state under the existing server's graph lock."""
from pathlib import Path

from flask import send_from_directory

from .graph import read, require


def install_page(app):
    directory = Path(__file__).resolve().parent.parent / "dashboard" / "static" / "research"

    @app.get("/research")
    def research_page():
        response = send_from_directory(directory, "index.html")
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; object-src 'none'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        return response

    @app.get("/research/<name>")
    def research_asset(name):
        if name == "logo.svg":
            return send_from_directory(directory.parent / "brand", "logo-horizontal.svg")
        return send_from_directory(directory, name)


def dashboard(board, key=None, actor=None):
    public = board.store.scope == "public"
    require(public or actor == "owner")
    pads = []
    for p in read(board.store, "ResearchPad"):
        visible = p.get("public") is True and p["status"] == "active" if public else p.get("owner") == actor
        if visible:
            pads.append(dict(id=p["id"], title=p["title"], status=p["status"]))
    if key is None and pads:
        key = next((p["id"] for p in pads if p["status"] == "active"), pads[0]["id"])
    data = dict(pads=pads, read_only=public)
    if key is None:
        return data
    require(any(p["id"] == key for p in pads))
    data.update(board.snapshot(actor, key))
    if public:
        return data
    store = board.store
    from .lifecycle import manage
    from .promotion import choices
    pad = board.pad(actor, key)
    data["conclusion"] = manage(board, actor, dict(key=key, operation="report"))
    if pad["status"] == "active":
        data["conclusion"].pop("recorded", None)
    from .merge import preview
    data["merge"] = preview(board, pad, data["conclusion"])
    data["archives"] = read(store, "ResearchConclusion", parent=key)
    data["parent"] = pad.get("parent")
    data["promotions"] = choices(store, key)
    data["proposals"] = board.queue(actor, key)
    data["handoffs"] = read(store, "ResearchHandoff", parent=key)
    data["assignments"] = read(store, "ResearchAssignment", parent=key)
    for assignment in data["assignments"]:
        assignment.pop("session", None)
        assignment["plans"] = read(store, "ResearchPlan", parent=assignment["id"])
        for plan in assignment["plans"]:
            plan["runs"] = read(store, "ResearchRun", parent=plan["id"])
    by_id = {t["id"]: t for t in data["tasks"]}
    for task in read(store, "ResearchTask", parent=key):
        row = by_id[task["id"]]
        if row["state"] in ("claimed", "review", "done"):
            row["assignment"] = task.get("assignment")
        if row["state"] == "claimed":
            row["until"] = task["until"]
    return data
