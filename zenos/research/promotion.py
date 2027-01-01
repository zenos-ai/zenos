"""Owner choices stay in the source graph. Only a new, reviewed summary can be submitted."""
import json
import re

from zenos.public.privacy import private_names
from .graph import adopt, get, link, put, read, report, require, transaction, update


def choices(store, key):
    return {r["result"]: r for r in read(store, "ResearchPromotion", parent=key)}


def generic(values, terms=()):
    require(isinstance(values, dict))
    clean = report(values, terms)
    report({k: v.casefold() if k != "kind" else v for k, v in clean.items()},
           [term.casefold() for term in terms])
    text = json.dumps(clean).casefold()
    require(not re.search(r'(?:rd:|session:|agent:|[a-f0-9]{32}|[\w-]{40,})', text))
    return clean


def promote(board, actor, data):
    store, key = board.store, data["key"]
    require(store.scope == "private")
    pad = board.pad(actor, key, owner=True)
    result = get(store, "ResearchResult", data["result"], key)
    dest = data["destination"]
    require(dest in ("team", "local", "discard", "public"))
    if dest in ("local", "discard"):
        require(not any(m["result"] == result["id"] for m in read(store, "ResearchMerge", parent=key)),
                "This finding is already merged into the host graph")
    prior = choices(store, key).get(result["id"])
    require(not prior or prior["destination"] in ("local", "discard", "public"))
    fields = dict(result=result["id"], destination=dest)
    if dest == "public":
        names = private_names(store) + pad["members"] + list(store.own_repo_names)
        fields["summary"] = generic(data["summary"], names)
        require(fields["summary"]["kind"] == result["kind"])
    elif dest == "team" and result["kind"] == "CandidateSkill":
        fields["skill"] = adopt(store, result["id"])
    with transaction(store):
        if prior:
            update(store, prior, **fields, **({} if dest == "public" else {"summary": None}))
        else:
            choice = put(store, "ResearchPromotion", fields, key)
            link(store, choice, result["id"], "selects")
    return fields


def offer(store, key, result):
    choice = choices(store, key).get(result)
    require(choice and choice["destination"] == "public")
    pad = get(store, "ResearchPad", key)
    return generic(choice["summary"], private_names(store) + pad["members"] + list(store.own_repo_names))


def enqueue(store, values):
    require(store.scope == "public")
    data = generic(values)
    with transaction(store):
        for old in read(store, "ResearchOffer"):
            if old["summary"] == data and old["state"] != "rejected":
                return dict(id=old["id"], state=old["state"])
        return dict(id=put(store, "ResearchOffer", dict(summary=data, state="pending")), state="pending")


def moderate(store, data):
    require(store.scope == "public")
    if data["operation"] == "offers":
        return [r for r in read(store, "ResearchOffer") if r["state"] == "pending"]
    with transaction(store):
        item = get(store, "ResearchOffer", data["offer"])
        require(item["state"] == "pending" and type(data["accept"]) is bool)
        result = None
        if data["accept"]:
            result = put(store, "ResearchKnowledge", generic(item["summary"]))
            link(store, result, item["id"], "derived_from")
        update(store, item, state="accepted" if result else "rejected")
        return dict(result=result)
