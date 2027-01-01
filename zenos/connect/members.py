"""Team members of a company server (RELEASE_PLAN.md, R4).

A server whose config has "members_required": true answers only requests that carry a member's
key (Authorization: Bearer <key>); /healthz and the dashboard's page and scripts stay open, its
data does not. The administrator (ZENOS_TEAM_ADMIN_TOKEN on the server) adds and removes members:

    zenos members add alice          # prints alice's key once; give it privately
    zenos members add bo --manager   # a manager: sets the company's KPIs
    zenos members role alice manager # or member
    zenos members remove alice       # the key stops working at once
    zenos members list

Each member runs `zenos join <server address>` once, pastes the key (it is kept in
~/.zenos/team_keys.json, readable only by them), then `zenos init --server-url <address>` in each
project. A person's own actions (goals, approvals, publishing) still need that person's own
person key as well (zenos.connect.person), one per member.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets

from flask import g, jsonify, request

from zenos.store.schema import now

_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,38}")
_OPEN = {"/healthz", "/"}


def required(config: dict) -> bool:
    return bool(config.get("members_required"))


def digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


ROLES = ("member", "manager")


def current() -> "str | None":
    """The member making this request, on a server that requires members."""
    return g.get("zenos_member")


def is_manager() -> bool:
    """The member making this request is one of the company's managers (they set its KPIs)."""
    return g.get("zenos_member_role") == "manager"


def _bearer() -> str:
    auth = request.headers.get("Authorization", "")
    return auth[7:] if auth.startswith("Bearer ") else ""


def _is_admin(config: dict) -> bool:
    token = config.get("team_admin_token") or os.environ.get("ZENOS_TEAM_ADMIN_TOKEN") or ""
    return bool(token) and secrets.compare_digest(_bearer().encode(), token.encode())


def install(app, store, lock, config: dict) -> None:
    """Registers the member check (before every other check) and the admin routes."""
    if not required(config):
        return

    @app.before_request
    def members_only():
        path = request.path
        if path in _OPEN or path.startswith("/static/"):
            return None
        if path.startswith("/api/team/members") or path == "/api/team/backup":
            return None if _is_admin(config) else (jsonify(error="the team administrator's token is needed"), 401)
        key = _bearer()
        if key:
            with lock:
                row = store.con.execute("SELECT name, role FROM members WHERE key_hash = ?",
                                        [digest(key)]).fetchone()
            if row:
                g.zenos_member, g.zenos_member_role = row[0], row[1] or "member"
                return None
        return jsonify(error="this zenos server is for its team members: run zenos join with its address "
                             "and the key your administrator gave you"), 401

    @app.post("/api/team/members/add")
    def team_member_add():
        data = request.get_json(force=True) or {}
        name = str(data.get("name") or "").strip().lower()
        if not _NAME.fullmatch(name):
            return jsonify(error="a member name is letters, digits, dots, dashes or underscores"), 400
        key = secrets.token_urlsafe(32)
        with lock:
            exists = store.con.execute("SELECT role FROM members WHERE name = ?", [name]).fetchone()
            if exists and not data.get("replace"):
                return jsonify(error=f"{name} is already a member (replace gives a new key)"), 409
            role = "manager" if data.get("manager") else (exists[0] if exists and exists[0] else "member")
            store.con.execute("DELETE FROM members WHERE name = ?", [name])
            store.con.execute("INSERT INTO members (name, key_hash, created_at, role) VALUES (?, ?, ?, ?)",
                              [name, digest(key), now(), role])
            store.log_audit("admin", "member_key_replaced" if exists else "member_added", target=name,
                            details=role)
        return jsonify(name=name, key=key, role=role)

    @app.post("/api/team/members/role")
    def team_member_role():
        data = request.get_json(force=True) or {}
        name, role = str(data.get("name") or "").strip().lower(), data.get("role")
        if role not in ROLES:
            return jsonify(error="the role is member or manager"), 400
        with lock:
            if not store.con.execute("SELECT 1 FROM members WHERE name = ?", [name]).fetchone():
                return jsonify(error=f"no member {name}"), 404
            store.con.execute("UPDATE members SET role = ? WHERE name = ?", [role, name])
            store.log_audit("admin", "member_role_set", target=name, details=role)
        return jsonify(name=name, role=role)

    @app.post("/api/team/members/remove")
    def team_member_remove():
        name = str((request.get_json(force=True) or {}).get("name") or "").strip().lower()
        with lock:
            found = store.con.execute("SELECT 1 FROM members WHERE name = ?", [name]).fetchone()
            store.con.execute("DELETE FROM members WHERE name = ?", [name])
            if found:
                store.log_audit("admin", "member_removed", target=name)
        return (jsonify(status="removed", name=name) if found else (jsonify(error=f"no member {name}"), 404))

    @app.get("/api/team/members")
    def team_member_list():
        with lock:
            rows = store.con.execute("SELECT name, created_at, role FROM members ORDER BY name").fetchall()
        return jsonify(members=[{"name": n, "since": str(t)[:10], "role": r or "member"} for n, t, r in rows])

    @app.get("/api/team/repos")
    def team_repos():
        """The server's repos by name and the repo each was cloned from (no addresses: they could
        carry credentials), so `zenos init` names a member's project the way the server does."""
        from zenos.share.own_repos import repo_key
        sources = config.get("repo_sources") or {}
        return jsonify(repos=[{"name": n, "repo": repo_key(u)} for n, u in sources.items()])

    @app.get("/api/team/whoami")
    def team_whoami():
        return jsonify(member=current(), role=g.get("zenos_member_role"))
