"""Loopback research pilot. No credentials or external services by default."""
from threading import RLock

from flask import Flask, abort, jsonify, render_template, request

from .board import Board
from .graph import get, recommend, require


def create_app(store, tokens, public=None, demo=False):
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024
    board = Board(store)
    lock = RLock()
    require(all(isinstance(k, str) and k and isinstance(v, str) and v
                for k, v in tokens.items()), "Invalid session settings")

    @app.get("/")
    @app.get("/pads/<key>")
    def overview(key=None):
        with lock:
            try:
                pad = board.snapshot(None, key) if key else None
                return render_template("research.html", pads=board.explore(None), pad=pad,
                                       port=request.environ["SERVER_PORT"], demo=demo)
            except ValueError:
                abort(404)

    @app.post("/research/<action>")
    def request_action(action):
        authorization = request.headers.get("Authorization", "")
        actor = tokens.get(authorization.removeprefix("Bearer ")) if authorization.startswith("Bearer ") else None
        if not actor and (authorization or action not in ("explore", "snapshot", "recommend", "knowledge")):
            abort(403)
        operations = {name: getattr(board, name) for name in
                      ("explore", "snapshot", "claim", "submit", "queue", "decide", "replicate", "archive")}
        data = request.get_json()
        if not isinstance(data, dict):
            abort(400)
        with lock:
            try:
                if action == "knowledge" and public is not None:
                    return jsonify(get(public, "ResearchKnowledge", data.get("key")))
                if action == "recommend" and public is not None:
                    return jsonify(recommend(public, **data))
                if action == "create" and actor == "owner":
                    return jsonify(board.create(actor, **data))
                if action == "release" and public is not None:
                    return jsonify(board.release(actor, public=public, **data))
                if action == "decide" and type(data.get("accept")) is not bool:
                    abort(400)
                if action not in operations:
                    abort(404)
                return jsonify(operations[action](actor, **data))
            except (ValueError, TypeError, AttributeError):
                return jsonify(error="Unavailable or invalid research request"), 400

    return app
