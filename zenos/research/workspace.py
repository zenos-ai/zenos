"""Remember the server selected during init and the active ID, never credentials or contents."""
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from zenos.connect.config import public_url, server_url
from zenos.connect import person


def path(root):
    key = hashlib.sha256(os.fsencode(Path(root).resolve())).hexdigest()
    return person.home() / "workspaces" / (key + ".json")


def save(root, state):
    dest = path(root)
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with NamedTemporaryFile("w", dir=dest.parent, delete=False) as f:
        json.dump(state, f)
    os.replace(f.name, dest)


def initialize(root, server, solo, agents):
    cfg = json.loads((Path(root) / ".zenos.json").read_text())
    url = public_url(cfg, "https://graph.zenos.ai") if solo else server
    state = dict(server=server, url=url, solo=solo, agents=agents)
    prior = binding(dict(cfg, workspace=str(root)))
    if prior and prior["url"] == url and prior["solo"] == solo and prior.get("active"):
        state["active"] = prior["active"]
    save(root, state)


def binding(config):
    if not config or not config.get("workspace"):
        return None
    try:
        state = json.loads(path(config["workspace"]).read_text())
    except FileNotFoundError:
        # Older local installs identify themselves by zenos_home.
        # Only anonymous public reads can be inferred from a checkout.
        if config.get("zenos_home") and config.get("server_url") == server_url(config):
            return dict(server=config["server_url"], solo=True, agents=[],
                        url=public_url(config, "https://graph.zenos.ai"))
        return None
    if state["server"] != server_url(config):
        return None
    return state


def select(config, key):
    state = binding(config)
    if state:
        save(config["workspace"], dict(state, active=key))


def client(config, state):
    name = config.get("_research_client") or os.getenv("ZENOS_TOOL") or ""
    if not name and len(state["agents"]) == 1:
        name = state["agents"][0]
    for tool in ("codex", "antigravity", "grok"):
        if tool in name.lower():
            return tool
    return "claude"
