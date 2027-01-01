"""Local, private sketchpad workflow for the initial Zenos release.

Sketchpad records and drafts live in the company's private store. An explicit owner/member
approval sends only the selected generic pattern through the existing public push and review
routes. The public graph remains a separate store and is never opened for direct writes here.
"""
from __future__ import annotations

import json
import os
import uuid

from flask import jsonify, request

from zenos.connect import config as config_mod, http_client
from zenos.public import privacy
from zenos.public.register_cli import credentials_path
from zenos.store.schema import now


def install_routes(app, store, lock, config, public_store=None):
    store.con.execute("""CREATE TABLE IF NOT EXISTS sketchpads (
        id VARCHAR, title VARCHAR, goal VARCHAR, acceptance_criteria VARCHAR,
        readme VARCHAR, visibility VARCHAR, owner VARCHAR, created_at TIMESTAMP,
        updated_at TIMESTAMP, status VARCHAR)""")
    store.con.execute("""CREATE TABLE IF NOT EXISTS sketchpad_proposals (
        id VARCHAR, sketchpad_id VARCHAR, author VARCHAR, summary VARCHAR, pattern VARCHAR,
        status VARCHAR, public_pattern_id VARCHAR, created_at TIMESTAMP, updated_at TIMESTAMP,
        decision_by VARCHAR, decision_note VARCHAR)""")
    store.con.execute("ALTER TABLE sketchpad_proposals ADD COLUMN IF NOT EXISTS body_markdown VARCHAR")
    store.con.execute("""CREATE TABLE IF NOT EXISTS sketchpad_revisions (
        id VARCHAR, proposal_id VARCHAR, revision INTEGER, author VARCHAR, summary VARCHAR,
        body_markdown VARCHAR, pattern VARCHAR, created_at TIMESTAMP)""")
    store.con.execute("""CREATE TABLE IF NOT EXISTS sketchpad_comments (
        id VARCHAR, sketchpad_id VARCHAR, proposal_id VARCHAR, author VARCHAR, role VARCHAR,
        body_markdown VARCHAR, created_at TIMESTAMP)""")

    def private_node(node_id, node_type, title, body, stamp=None):
        stamp = stamp or now()
        existing = store.con.execute("SELECT 1 FROM nodes WHERE id=? AND part='private' AND type=? LIMIT 1",
                                     [node_id, node_type]).fetchone()
        if existing:
            store.con.execute("UPDATE nodes SET title=?,body=?,updated_at=?,visibility='private' "
                              "WHERE id=? AND part='private' AND type=?",
                              [title, json.dumps(body, ensure_ascii=False, sort_keys=True), stamp, node_id, node_type])
        else:
            store.insert_nodes([{"id": node_id, "part": "private", "type": node_type, "title": title,
                "body": json.dumps(body, ensure_ascii=False, sort_keys=True), "weight": 1.0, "importance": 1.0,
                "source": "sketchpad", "created_at": stamp, "updated_at": stamp, "visibility": "private"}])

    def private_edge(src, dst, edge_type, stamp=None):
        if not store.con.execute("SELECT 1 FROM edges WHERE src=? AND dst=? AND type=? LIMIT 1",
                                 [src, dst, edge_type]).fetchone():
            stamp = stamp or now()
            store.con.execute("INSERT INTO edges VALUES (?, ?, ?, NULL, NULL, 'sketchpad', 1.0, ?, ?)",
                              [src, dst, edge_type, stamp, stamp])

    def markdown_for(summary, body_markdown=None):
        return body_markdown.strip() if isinstance(body_markdown, str) and body_markdown.strip() else \
            "## " + summary.strip() + "\n\nProposal details and evidence are recorded in the pattern fields below."

    def add_revision(sketchpad_id, proposal_id, author, summary, body_markdown, pattern, stamp=None):
        stamp = stamp or now()
        revision = store.con.execute("SELECT coalesce(max(revision),0)+1 FROM sketchpad_revisions "
                                     "WHERE proposal_id=?", [proposal_id]).fetchone()[0]
        revision_id = f"{proposal_id}:revision:{revision}"
        body_markdown = markdown_for(summary, body_markdown)
        pattern_json = json.dumps(pattern, ensure_ascii=False, sort_keys=True)
        store.con.execute("INSERT INTO sketchpad_revisions VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [
            revision_id, proposal_id, revision, author, summary, body_markdown, pattern_json, stamp])
        store.con.execute("UPDATE sketchpad_proposals SET summary=?, pattern=?, body_markdown=?, updated_at=? "
                          "WHERE id=?", [summary, pattern_json, body_markdown, stamp, proposal_id])
        private_node(revision_id, "ProposalRevision", f"{summary} · revision {revision}", {
            "proposal_id": proposal_id, "revision": revision, "author": author,
            "summary": summary, "body_markdown": body_markdown, "pattern": pattern,
        }, stamp)
        private_edge(proposal_id, revision_id, "contains", stamp)
        private_node(proposal_id, "Proposal", summary, {
            "sketchpad_id": sketchpad_id, "summary": summary, "body_markdown": body_markdown,
            "pattern": pattern, "status": "pending", "current_revision": revision_id,
        }, stamp)
        return revision, revision_id

    # Project existing sketchpad records into the private graph. The relational tables remain a
    # local workflow index; nodes and edges are the durable, searchable graph representation.
    with lock:
        old_pads = store.con.execute("SELECT id,title,goal,acceptance_criteria,readme,visibility,owner,"
            "created_at,status FROM sketchpads").fetchall()
        for row in old_pads:
            pad_id, title, goal, criteria, readme, visibility, owner, created, status = row
            private_node(pad_id, "Sketchpad", title, {"goal": goal, "acceptance_criteria": json.loads(criteria),
                "readme": readme, "visibility": visibility, "owner": owner, "status": status}, created)
        old_proposals = store.con.execute("SELECT id,sketchpad_id,author,summary,pattern,status,created_at,"
            "body_markdown FROM sketchpad_proposals").fetchall()
        for row in old_proposals:
            proposal_id, pad_id, author, summary, pattern_s, status, created, body_markdown = row
            pattern = json.loads(pattern_s)
            body_markdown = markdown_for(summary, body_markdown)
            if not body_markdown:
                body_markdown = "## " + summary
            store.con.execute("UPDATE sketchpad_proposals SET body_markdown=coalesce(body_markdown,?) WHERE id=?",
                              [body_markdown, proposal_id])
            if not store.con.execute("SELECT 1 FROM sketchpad_revisions WHERE proposal_id=? LIMIT 1",
                                     [proposal_id]).fetchone():
                rev_id = f"{proposal_id}:revision:1"
                store.con.execute("INSERT INTO sketchpad_revisions VALUES (?, ?, 1, ?, ?, ?, ?, ?)", [
                    rev_id, proposal_id, author, summary, body_markdown, pattern_s, created])
            revisions = store.con.execute("SELECT id,revision,author,summary,body_markdown,pattern,created_at "
                "FROM sketchpad_revisions WHERE proposal_id=? ORDER BY revision", [proposal_id]).fetchall()
            private_node(pad_id, "Sketchpad", next((p[1] for p in old_pads if p[0] == pad_id), pad_id), {
                "goal": next((p[2] for p in old_pads if p[0] == pad_id), ""),
                "acceptance_criteria": json.loads(next((p[3] for p in old_pads if p[0] == pad_id), "[]")),
                "readme": next((p[4] for p in old_pads if p[0] == pad_id), ""),
                "visibility": "private", "owner": next((p[6] for p in old_pads if p[0] == pad_id), ""),
            }, created)
            private_edge(pad_id, proposal_id, "contains", created)
            private_node(proposal_id, "Proposal", summary, {"sketchpad_id": pad_id, "summary": summary,
                "body_markdown": body_markdown, "pattern": pattern, "status": status,
                "current_revision": revisions[-1][0] if revisions else None}, created)
            for rev in revisions:
                rev_id, number, rev_author, rev_summary, rev_md, rev_pattern, rev_created = rev
                private_node(rev_id, "ProposalRevision", f"{rev_summary} · revision {number}", {
                    "proposal_id": proposal_id, "revision": number, "author": rev_author,
                    "summary": rev_summary, "body_markdown": rev_md, "pattern": json.loads(rev_pattern)}, rev_created)
                private_edge(proposal_id, rev_id, "contains", rev_created)
        old_comments = store.con.execute("SELECT id,sketchpad_id,proposal_id,author,role,body_markdown,created_at "
                                         "FROM sketchpad_comments").fetchall()
        for comment in old_comments:
            cid, pad_id, proposal_id, author, role, body_md, created = comment
            private_node(cid, "Discussion", author, {"sketchpad_id": pad_id, "proposal_id": proposal_id,
                "author": author, "role": role, "body_markdown": body_md}, created)
            private_edge(proposal_id, cid, "contains", created)

    def readme_required(value):
        return isinstance(value, str) and bool(value.strip())

    @app.get("/api/sketchpads")
    def list_sketchpads():
        with lock:
            rows = store.con.execute(
                "SELECT id,title,goal,acceptance_criteria,visibility,owner,created_at,status "
                "FROM sketchpads ORDER BY updated_at DESC"
            ).fetchall()
        return jsonify({"sketchpads": [dict(zip(("id", "title", "goal", "acceptance_criteria",
            "visibility", "owner", "created_at", "status"), row)) for row in rows]})

    @app.post("/api/sketchpads")
    def create_sketchpad():
        data = request.get_json(force=True)
        title, goal = data.get("title"), data.get("goal")
        criteria, readme = data.get("acceptance_criteria"), data.get("readme")
        visibility = data.get("visibility", "private")
        owner = (data.get("owner") or "owner").strip()
        if not isinstance(title, str) or not title.strip() or not isinstance(goal, str) or not goal.strip():
            return jsonify(error="title and goal are required"), 400
        if not isinstance(criteria, list) or not criteria or not all(
                isinstance(item, str) and item.strip() for item in criteria):
            return jsonify(error="acceptance_criteria must be a non-empty list of text items"), 400
        if visibility != "private":
            return jsonify(error="this release supports private sketchpads only"), 400
        if not owner:
            return jsonify(error="owner is required"), 400
        if not readme_required(readme):
            readme = "# " + title.strip() + "\n\n## Goal\n\n" + goal.strip() + "\n\n## Acceptance criteria\n" + \
                "\n".join(f"- {item.strip()}" for item in criteria)
        sketchpad_id = "sketchpad:" + uuid.uuid4().hex
        stamp = now()
        with lock:
            store.con.execute("INSERT INTO sketchpads VALUES (?, ?, ?, ?, ?, 'private', ?, ?, ?, 'active')", [
                sketchpad_id, title.strip(), goal.strip(), json.dumps([item.strip() for item in criteria]),
                readme, owner, stamp, stamp,
            ])
            private_node(sketchpad_id, "Sketchpad", title.strip(), {"goal": goal.strip(),
                "acceptance_criteria": [item.strip() for item in criteria], "readme": readme,
                "visibility": "private", "owner": owner, "status": "active"}, stamp)
            store.log_audit(owner, "sketchpad_created", target=sketchpad_id, details="private")
        return jsonify({"id": sketchpad_id, "visibility": "private", "status": "active"}), 201

    @app.get("/api/sketchpads/<path:sketchpad_id>")
    def get_sketchpad(sketchpad_id):
        with lock:
            row = store.con.execute(
                "SELECT id,title,goal,acceptance_criteria,readme,visibility,owner,created_at,status "
                "FROM sketchpads WHERE id = ?", [sketchpad_id]).fetchone()
            if row is None:
                return jsonify(error="sketchpad not found"), 404
            proposals = store.con.execute(
                "SELECT id,author,summary,pattern,status,public_pattern_id,created_at,updated_at,"
                "decision_by,decision_note,body_markdown FROM sketchpad_proposals WHERE sketchpad_id = ? "
                "ORDER BY created_at", [sketchpad_id]).fetchall()
            comments = store.con.execute("SELECT id,proposal_id,author,role,body_markdown,created_at "
                "FROM sketchpad_comments WHERE sketchpad_id=? ORDER BY created_at,id", [sketchpad_id]).fetchall()
            revisions = store.con.execute("SELECT id,proposal_id,revision,author,summary,body_markdown,pattern,created_at "
                "FROM sketchpad_revisions WHERE proposal_id IN (SELECT id FROM sketchpad_proposals "
                "WHERE sketchpad_id=?) ORDER BY proposal_id,revision", [sketchpad_id]).fetchall()
        keys = ("id", "title", "goal", "acceptance_criteria", "readme", "visibility", "owner", "created_at", "status")
        proposal_keys = ("id", "author", "summary", "pattern", "status", "public_pattern_id", "created_at",
                         "updated_at", "decision_by", "decision_note", "body_markdown")
        result = dict(zip(keys, row))
        result["acceptance_criteria"] = json.loads(result["acceptance_criteria"])
        result["proposals"] = [dict(zip(proposal_keys, item)) for item in proposals]
        for proposal in result["proposals"]:
            proposal["pattern"] = json.loads(proposal["pattern"])
            proposal["discussion"] = [dict(zip(("id", "proposal_id", "author", "role", "body_markdown", "created_at"), c))
                for c in comments if c[1] == proposal["id"]]
            proposal["revisions"] = [dict(zip(("id", "proposal_id", "revision", "author", "summary",
                "body_markdown", "pattern", "created_at"), revision)) for revision in revisions
                if revision[1] == proposal["id"]]
            for revision in proposal["revisions"]:
                revision["pattern"] = json.loads(revision["pattern"])
        return jsonify(result)

    @app.post("/api/sketchpads/<path:sketchpad_id>/proposals")
    def create_proposal(sketchpad_id):
        data = request.get_json(force=True)
        author = (data.get("author") or "agent").strip()
        summary = data.get("summary")
        pattern = data.get("pattern")
        body_markdown = data.get("body_markdown")
        if not isinstance(summary, str) or not summary.strip():
            return jsonify(error="summary is required"), 400
        if not isinstance(pattern, dict):
            return jsonify(error="pattern must be an object"), 400
        allowed = {"problem_kind", "approach", "checks", "areas", "outcome", "outcome_detail"}
        clean = {key: pattern[key] for key in allowed if key in pattern}
        if not all(isinstance(clean.get(key), str) and clean[key].strip()
                   for key in ("problem_kind", "approach", "checks")):
            return jsonify(error="pattern requires problem_kind, approach, and checks text"), 400
        if body_markdown is not None and (not isinstance(body_markdown, str) or len(body_markdown) > 20000):
            return jsonify(error="body_markdown must be text up to 20000 characters"), 400
        clean.setdefault("outcome", "unknown")
        proposal_id = "proposal:" + uuid.uuid4().hex
        stamp = now()
        with lock:
            exists = store.con.execute("SELECT 1 FROM sketchpads WHERE id = ? AND status = 'active'",
                                       [sketchpad_id]).fetchone()
            if exists is None:
                return jsonify(error="sketchpad not found"), 404
            store.con.execute("INSERT INTO sketchpad_proposals "
                "(id,sketchpad_id,author,summary,pattern,status,public_pattern_id,created_at,updated_at,decision_by,decision_note) "
                "VALUES (?, ?, ?, ?, ?, 'pending', NULL, ?, ?, NULL, NULL)", [
                proposal_id, sketchpad_id, author, summary.strip(), json.dumps(clean, sort_keys=True), stamp, stamp,
            ])
            markdown = markdown_for(summary, body_markdown)
            store.con.execute("UPDATE sketchpad_proposals SET body_markdown=? WHERE id=?", [markdown, proposal_id])
            add_revision(sketchpad_id, proposal_id, author, summary.strip(), markdown, clean, stamp)
            private_edge(sketchpad_id, proposal_id, "contains", stamp)
            store.log_audit(author, "sketchpad_proposal_created", target=proposal_id, details=sketchpad_id)
        return jsonify({"id": proposal_id, "status": "pending"}), 201

    @app.post("/api/sketchpads/<path:sketchpad_id>/proposals/<path:proposal_id>/comments")
    def add_proposal_comment(sketchpad_id, proposal_id):
        data = request.get_json(force=True)
        author = (data.get("author") or "owner").strip()
        message = data.get("body_markdown")
        if not author or not isinstance(message, str) or not message.strip() or len(message) > 12000:
            return jsonify(error="author and a Markdown message up to 12000 characters are required"), 400
        comment_id, stamp = "discussion:" + uuid.uuid4().hex, now()
        with lock:
            pad = store.con.execute("SELECT owner FROM sketchpads WHERE id=? AND status='active'", [sketchpad_id]).fetchone()
            proposal = store.con.execute("SELECT status FROM sketchpad_proposals WHERE id=? AND sketchpad_id=?",
                                         [proposal_id, sketchpad_id]).fetchone()
            if pad is None or proposal is None:
                return jsonify(error="sketchpad or proposal not found"), 404
            if proposal[0] != "pending":
                return jsonify(error="discussion is closed for this proposal"), 409
            role = "user" if author == pad[0] else "agent"
            store.con.execute("INSERT INTO sketchpad_comments VALUES (?, ?, ?, ?, ?, ?, ?)", [
                comment_id, sketchpad_id, proposal_id, author, role, message.strip(), stamp])
            private_node(comment_id, "Discussion", author, {"sketchpad_id": sketchpad_id,
                "proposal_id": proposal_id, "author": author, "role": role, "body_markdown": message.strip()}, stamp)
            private_edge(proposal_id, comment_id, "contains", stamp)
            store.con.execute("UPDATE sketchpads SET updated_at=? WHERE id=?", [stamp, sketchpad_id])
            store.log_audit(author, "sketchpad_discussion_added", target=proposal_id, details=comment_id)
        return jsonify({"id": comment_id, "role": role, "status": "recorded"}), 201

    @app.post("/api/sketchpads/<path:sketchpad_id>/proposals/<path:proposal_id>/revise")
    def revise_proposal(sketchpad_id, proposal_id):
        data = request.get_json(force=True)
        author = (data.get("author") or "agent").strip()
        summary, body_markdown, pattern = data.get("summary"), data.get("body_markdown"), data.get("pattern")
        if not author or not isinstance(summary, str) or not summary.strip():
            return jsonify(error="author and summary are required"), 400
        if not isinstance(pattern, dict) or not isinstance(body_markdown, str) or not body_markdown.strip():
            return jsonify(error="a pattern and Markdown proposal body are required"), 400
        if len(body_markdown) > 20000:
            return jsonify(error="body_markdown must be at most 20000 characters"), 400
        allowed = {"problem_kind", "approach", "checks", "areas", "outcome", "outcome_detail"}
        clean = {key: pattern[key] for key in allowed if key in pattern}
        if not all(isinstance(clean.get(key), str) and clean[key].strip()
                   for key in ("problem_kind", "approach", "checks")):
            return jsonify(error="pattern requires problem_kind, approach, and checks text"), 400
        clean.setdefault("outcome", "unknown")
        stamp = now()
        with lock:
            pad = store.con.execute("SELECT 1 FROM sketchpads WHERE id=? AND status='active'", [sketchpad_id]).fetchone()
            existing = store.con.execute("SELECT status FROM sketchpad_proposals WHERE id=? AND sketchpad_id=?",
                                         [proposal_id, sketchpad_id]).fetchone()
            if pad is None or existing is None:
                return jsonify(error="sketchpad or proposal not found"), 404
            if existing[0] != "pending":
                return jsonify(error="only pending proposals can be revised"), 409
            revision, revision_id = add_revision(sketchpad_id, proposal_id, author, summary.strip(),
                                                  body_markdown.strip(), clean, stamp)
            store.con.execute("UPDATE sketchpads SET updated_at=? WHERE id=?", [stamp, sketchpad_id])
            store.log_audit(author, "sketchpad_proposal_revised", target=proposal_id,
                            details=f"revision {revision}")
        return jsonify({"id": proposal_id, "revision": revision, "revision_id": revision_id, "status": "pending"})

    @app.post("/api/sketchpads/<path:sketchpad_id>/proposals/<path:proposal_id>/approve")
    def approve_proposal(sketchpad_id, proposal_id):
        data = request.get_json(force=True)
        actor = (data.get("actor") or "owner").strip()
        with lock:
            sketchpad = store.con.execute("SELECT owner FROM sketchpads WHERE id = ? AND status = 'active'",
                                          [sketchpad_id]).fetchone()
            proposal = store.con.execute("SELECT summary,pattern,status FROM sketchpad_proposals "
                "WHERE id = ? AND sketchpad_id = ?", [proposal_id, sketchpad_id]).fetchone()
            if sketchpad is None or proposal is None:
                return jsonify(error="sketchpad or proposal not found"), 404
            if actor != sketchpad[0]:
                return jsonify(error="only the sketchpad owner can approve this proposal"), 403
            if proposal[2] != "pending":
                return jsonify(error="proposal is not pending"), 409
            terms = store.con.execute("SELECT DISTINCT title FROM nodes WHERE part='private' "
                "AND type IN ('CodeEntity','Document') AND title IS NOT NULL").fetchall()
        creds_path = credentials_path(config.get("zenos_home"))
        if not creds_path.is_file():
            return jsonify(error=f"public graph credentials are missing; run zenos register first ({creds_path})"), 503
        try:
            creds = json.loads(creds_path.read_text())
        except (OSError, json.JSONDecodeError):
            return jsonify(error="could not read public graph credentials"), 503
        base_url = config_mod.public_url(config, creds.get("public_url"))
        admin_token = os.environ.get("ZENOS_PUBLIC_ADMIN_TOKEN", "")
        if not admin_token:
            return jsonify(error="ZENOS_PUBLIC_ADMIN_TOKEN must be available to the local Zenos server to merge after approval"), 503
        pattern = json.loads(proposal[1])
        leaks = privacy.find_leaks(json.dumps(pattern, sort_keys=True), [row[0] for row in terms])
        if leaks:
            return jsonify(error="privacy check blocked this proposal", leaks=leaks), 422
        payload = {"username": creds.get("username"), "api_key": creds.get("api_key"),
                   "pattern": pattern, "dictionary": [row[0] for row in terms]}
        try:
            pushed = http_client.post(base_url + "/push", payload)
            if not pushed or pushed.get("error") or not pushed.get("id"):
                return jsonify(error=(pushed or {}).get("error", "public graph rejected the proposal")), 502
            accepted = http_client.post(base_url + f"/patterns/{pushed['id']}/accept",
                                        {"by": actor}, bearer=admin_token)
            if not accepted or accepted.get("error") or accepted.get("status") != "accepted":
                return jsonify(error=(accepted or {}).get("error", "public graph did not accept the proposal"),
                               public_pattern_id=pushed["id"], status="pending_public_review"), 502
        except ConnectionError as exc:
            return jsonify(error=f"could not reach the configured public graph: {exc}"), 503
        with lock:
            store.con.execute("UPDATE sketchpad_proposals SET status='merged',public_pattern_id=?,updated_at=?,"
                "decision_by=?,decision_note=? WHERE id=? AND status='pending'",
                [pushed["id"], now(), actor, "approved and merged into the local public graph", proposal_id])
            graph_proposal = store.con.execute("SELECT body FROM nodes WHERE id=? AND part='private' "
                                               "AND type='Proposal' LIMIT 1", [proposal_id]).fetchone()
            if graph_proposal:
                graph_body = json.loads(graph_proposal[0])
                graph_body.update(status="merged", public_pattern_id=pushed["id"], decision_by=actor)
                private_node(proposal_id, "Proposal", proposal[0], graph_body)
            store.log_audit(actor, "sketchpad_proposal_merged_public", target=proposal_id,
                            details=pushed["id"])
        return jsonify({"id": proposal_id, "status": "merged", "public_pattern_id": pushed["id"]})

    @app.post("/api/sketchpads/<path:sketchpad_id>/proposals/<path:proposal_id>/reject")
    def reject_proposal(sketchpad_id, proposal_id):
        data = request.get_json(force=True)
        actor, note = (data.get("actor") or "owner").strip(), (data.get("note") or "").strip()
        with lock:
            owner = store.con.execute("SELECT owner FROM sketchpads WHERE id = ?", [sketchpad_id]).fetchone()
            if owner is None:
                return jsonify(error="sketchpad not found"), 404
            if actor != owner[0]:
                return jsonify(error="only the sketchpad owner can reject this proposal"), 403
            changed = store.con.execute("UPDATE sketchpad_proposals SET status='rejected',updated_at=?,"
                "decision_by=?,decision_note=? WHERE id=? AND sketchpad_id=? AND status='pending' RETURNING id",
                [now(), actor, note, proposal_id, sketchpad_id]).fetchone()
            if changed is None:
                return jsonify(error="pending proposal not found"), 404
            graph_proposal = store.con.execute("SELECT title,body FROM nodes WHERE id=? AND part='private' "
                                               "AND type='Proposal' LIMIT 1", [proposal_id]).fetchone()
            if graph_proposal:
                graph_body = json.loads(graph_proposal[1])
                graph_body.update(status="rejected", decision_by=actor, decision_note=note)
                private_node(proposal_id, "Proposal", graph_proposal[0], graph_body)
            store.log_audit(actor, "sketchpad_proposal_rejected", target=proposal_id, details=note)
        return jsonify({"id": proposal_id, "status": "rejected"})
