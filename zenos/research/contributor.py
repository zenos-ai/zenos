"""Prepare an authenticated, public-safe contribution without forwarding private context."""
import http.client
import json
import re
from urllib.parse import urlsplit

from .graph import report, require
from .workspace import client


def account():
    from zenos.public.register_cli import credentials_path
    try:
        data = json.loads(credentials_path().read_text())
        if isinstance(data, dict) and all(isinstance(data.get(k), str) and data[k]
                                          for k in ("public_url", "username", "api_key")):
            return data
    except (OSError, ValueError):
        pass
    raise ValueError("Use your registered Zenos public account to contribute")


def local_terms(server, timeout):
    endpoint = urlsplit(server)
    require(endpoint.scheme == "http" and endpoint.hostname in ("localhost", "127.0.0.1", "::1"),
            "A local Zenos privacy check is required before submitting")
    conn = http.client.HTTPConnection(endpoint.hostname, endpoint.port, timeout=timeout)
    try:
        conn.request("GET", endpoint.path.rstrip("/") + "/privacy_dictionary")
        response = conn.getresponse()
        require(response.status == 200, "Local privacy check unavailable")
        terms = json.load(response).get("terms")
        require(isinstance(terms, list) and all(isinstance(term, str) for term in terms),
                "Invalid local privacy dictionary")
        return terms
    finally:
        conn.close()


def prepare(config, state, action, data, timeout):
    require(state.get("active") and state["active"] == data.get("key"),
            "Join this public sketchpad before contributing")
    ids = ("key",) if action == "next" else ("key", "task")
    require(all(isinstance(data.get(k), str) and re.fullmatch(r"rd:[0-9a-f]{32}", data[k])
                for k in ids), "Choose a task from the joined sketchpad")
    user = account()
    require(user["public_url"].rstrip("/") == state["url"].rstrip("/"),
            "The registered account belongs to a different public server")
    body = dict(username=user["username"], client=client(config, state), key=data["key"])
    if action != "next":
        body["task"] = data["task"]
    if action == "feedback":
        from .recommendations import OUTCOMES
        require(isinstance(data["recommendation"], str)
                and re.fullmatch(r"rd:[0-9a-f]{32}", data["recommendation"])
                and data["outcome"] in OUTCOMES, "Use a suggested public ID and a feedback label")
        body.update(recommendation=data["recommendation"], outcome=data["outcome"])
    if action == "submit":
        terms = local_terms(state["server"], timeout)
        body["values"] = report(data["values"], terms)
        require(user["api_key"] not in json.dumps(body["values"]), "Remove credentials from the report")
    return body, {"Authorization": "Bearer " + user["api_key"]}
