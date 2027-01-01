"""Project verified findings into the existing public pattern review queue."""
import hashlib
import json
import re

from zenos.public import area_nodes, lesson, privacy
from zenos.share import area_list
from .graph import clean, link, put, read, require

EDITABLE = {*lesson.TEXT_FIELDS, "areas"}


def validate(pattern, known, names=()):
    require(isinstance(pattern, dict) and set(pattern) == set(lesson.FIELDS))
    require(not lesson.validate(pattern, known), "Invalid lesson fields or areas")
    evidence = pattern["evidence"]
    require(set(evidence) == {"measured", "seen"} and evidence["measured"] is True
            and evidence["seen"] in lesson.COUNT_BUCKETS[1:] and pattern["outcome"] == "resolved")
    dictionary = [name.casefold() for name in names if name]
    for field in lesson.TEXT_FIELDS:
        value = clean(pattern[field])
        require(value == pattern[field])
        clean(value.casefold(), dictionary)
        require(not re.search(r"(?:rd:|session:|agent:|[a-f0-9]{32}|[\w-]{40,})", value, re.I))


def prepare(store, pad, result, draft):
    """Only owner-written public text and a coarse repeat count leave this host."""
    require(store.scope == "private" and isinstance(draft, dict) and set(draft) == EDITABLE)
    audit = next((r for r in read(store, "ResearchMerge", parent=pad["id"])
                  if r["result"] == result and r.get("pattern")), None)
    require(audit and audit["destination"] == "company", "Merge a verified finding first")
    checks = audit["research"]["verification"]
    require(checks and all(c["passed"] and c["constraint_met"] for c in checks))
    pattern = dict(draft, kind=lesson.KIND, outcome="resolved",
                   evidence=dict(measured=True, seen=lesson.bucket(1 + len(checks))))
    names = privacy.private_names(store) + pad["members"] + list(store.own_repo_names)
    validate(pattern, area_list.ids(store), names)
    return pattern


def confirmation(url, pattern):
    return hashlib.sha256(json.dumps([url, pattern], sort_keys=True).encode()).hexdigest()


def queue(store, pattern, audit=None):
    """Caller holds the public writer lock and transaction. Replays never reset moderation."""
    from zenos.public.pattern import pattern_hash as _pattern_hash
    from .integration import connect

    require(store.scope == "public")
    known = [a["id"] for a in area_nodes.listing(store)["areas"]] or area_list.ids(store)
    validate(pattern, known)
    digest = _pattern_hash(pattern)
    key = "pattern:" + digest[:16]
    existing = store.get_node(key)
    if existing:
        body = json.loads(existing["body"])
        require(existing["type"] == "Pattern" and body.get("hash") == digest)
        if audit:
            link(store, key, audit, "derived_from")
        return dict(id=key, status=body["status"])

    # A company attestation is not independent verification by the catalog.
    verification = "catalog_verified" if audit else "company_reported"
    body = dict(pattern, status="pending", hash=digest, verification=verification,
                evidence_count=1, contributors=[], version_history=[], outcomes={})
    put(store, "Pattern", body, key=key)
    connect(store, key, audit, pattern, dict(technologies=[], checks=""))
    card = store.get_node(key)["card"]
    if card:
        body.update(json.loads(card))
    store.con.execute("UPDATE nodes SET title=?, body=? WHERE id=?",
                      [pattern["problem_kind"], json.dumps(body), key])
    return dict(id=key, status="pending")
