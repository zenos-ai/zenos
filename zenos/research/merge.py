"""Owner-reviewed release of a verified result into its host graph."""
import hashlib
import json
from uuid import uuid4

from .attribution import stamp
from .graph import get, link, private_terms, put, read, report, require, transaction, update
from .patterns import draft
from .technologies import ConfigurationError
from .promotion import choices, generic


def preview(board, pad, conclusion):
    store, key = board.store, pad["id"]
    if (conclusion["verdict"] != "achieved" or not conclusion["verified"]
            or conclusion["pending"] or conclusion["unresolved"]):
        return None
    best = conclusion["best"]
    result = best["id"]
    checks = [c["id"] for c in conclusion["checks"] if c["repeats"] == result
              and c["author"] != best["author"] and c["passed"]]
    if not checks:
        return None
    destination = "public" if store.scope == "public" else "company"
    previous = next((row for row in read(store, "ResearchMerge", parent=key)
                     if row["result"] == result), None)
    if previous:
        pid = previous.get("distribution_pattern") or previous.get("pattern")
        # Older catalog merges stopped at a host-only reviewed node. Reuse the
        # existing audit and ask for fresh consent before entering moderation.
        node = store.get_node(pid) if pid and store.scope == "public" else None
        if not node or json.loads(node["body"]).get("status") != "reviewed":
            return dict(status="merged", destination=destination, knowledge=previous["knowledge"],
                        result=result, **({"pattern": pid} if pid else {}))
    if choices(store, key).get(result, {}).get("destination") in ("discard", "local"):
        return dict(status="blocked", reason="The winning result is excluded or restricted to this sketchpad.")
    summary = get(store, "ResearchResult", result, key)
    summary.pop("id")
    try:
        summary = generic(summary) if store.scope == "public" else report(summary, private_terms(store))
        require(float(summary["baseline"]) == conclusion["objective"]["baseline"]
                and float(summary["result"]) == best["value"])
        pattern, details = draft(store, key, conclusion, summary, checks)
    except ConfigurationError as exc:
        return dict(status="blocked", reason=str(exc))
    except (ValueError, TypeError, OverflowError):
        return dict(status="blocked", reason="Review privacy and numeric evidence before merging this finding.")
    release = dict(destination=destination, result=result, checks=sorted(checks),
                   objective=conclusion["objective"], summary=summary, pattern=pattern, research=details)
    if store.scope == "public":
        if previous:
            release["previous_audit"] = previous["id"]
        release["distribution"] = "Submit this lesson for public pattern review"
    # Bind consent to the displayed evidence and revision. This is not an access token.
    body = json.dumps([key, pad["version"], release], sort_keys=True)
    return dict(status="ready", confirm=hashlib.sha256(body.encode()).hexdigest(), **release)


def merge(board, actor, data):
    from .lifecycle import conclusion

    require(set(data) <= {"key", "operation", "confirm"})
    store, key = board.store, data["key"]
    with transaction(store):
        pad = board.pad(actor, key, owner=True)
        item = preview(board, pad, conclusion(board, pad))
        if not item:
            require(not data.get("confirm"), "No verified result")
            return dict(status="blocked", reason="Finish the tasks and independently verify the goal first.")
        if item["status"] == "merged" or not data.get("confirm"):
            return item
        require(item["status"] == "ready" and data["confirm"] == item["confirm"], "Refresh the merge preview")
        if item.get("previous_audit"):
            from .distribution import queue
            previous = get(store, "ResearchMerge", item["previous_audit"], key)
            pattern = queue(store, item["pattern"], previous["id"])["id"]
            update(store, previous, distribution_pattern=pattern)
            return dict(status="merged", destination="public", knowledge=previous["knowledge"],
                        result=item["result"], pattern=pattern)
        summary = item["summary"]
        knowledge = next((r["id"] for r in read(store, "ResearchKnowledge")
                          if all(r.get(k) == v for k, v in summary.items())), None)
        if not knowledge:
            knowledge = put(store, "ResearchKnowledge", summary)
        audit = put(store, "ResearchMerge", dict(result=item["result"], knowledge=knowledge,
                    research=item["research"], objective=item["objective"],
                    destination=item["destination"], approved_by=actor, recorded=stamp(board.clock())), key)
        if store.scope == "public":
            from .distribution import queue
            pattern = queue(store, item["pattern"], audit)["id"]
        else:
            from .integration import connect
            pattern = put(store, "Pattern", dict(item["pattern"], status="reviewed"),
                          key="pattern:" + uuid4().hex)
            connect(store, pattern, audit, item["pattern"], item["research"])
        update(store, get(store, "ResearchMerge", audit), pattern=pattern)
        link(store, knowledge, audit, "derived_from")
        link(store, audit, item["result"], "selects")
        for check in item["checks"]:
            link(store, audit, check, "verified_by")
        return dict(status="merged", destination=item["destination"], knowledge=knowledge,
                    result=item["result"], pattern=pattern)


def lookup(store, query):
    """Search only merged knowledge, never raw pad evidence or restricted notes."""
    from .recommendations import terms
    words = terms(query[:500])
    if not words:
        return []
    ranked = []
    rows = store.con.execute("""
        SELECT DISTINCT k.id,k.body FROM nodes k JOIN edges e ON k.id=e.src
        JOIN nodes m ON m.id=e.dst
        WHERE k.source='research' AND k.type='ResearchKnowledge' AND k.part=?
          AND e.source='research' AND e.type='derived_from'
          AND m.source='research' AND m.type='ResearchMerge' AND m.part=?
        """, [store.scope, store.scope]).fetchall()
    for key, raw in rows:
        item = json.loads(raw)
        score = len(words & terms(" ".join(item.values())))
        if score:
            ranked.append((score, key, dict(id=key, **item)))
    return [item for _, _, item in sorted(ranked, reverse=True)[:3]]
