"""Bounded research context, selected locally from the current graph."""
import json

from zenos.recommend.textutil import STOPWORDS, words_of

from .graph import FIELDS, KINDS, read

IGNORE = STOPWORDS | set("measure compare experiment research reduce improve increase check result results".split())
LABELS = {"Failure": "Prior failure", "Finding": "Reviewed finding",
          "CandidateSkill": "Candidate skill", "Skill": "Team skill"}


def terms(text):
    return {w for w in words_of(text) if len(w) > 2 and w not in IGNORE and not w.isdigit()}


OUTCOMES = ("helpful", "neutral", "harmful")


def visible(store, actor, target, pad):
    if pad.get("public") is True:
        return True
    return (not target["public"] and store.scope == "private" and actor
            and (actor == pad.get("owner") or actor in pad.get("members", [])))


def feedback_counts(store, actor, target):
    # Only accepted experiment results have a supported_by edge. The reader
    # must be able to access both the experiment and the original suggestion.
    rows = store.con.execute("""
        SELECT p.body, f.body FROM nodes f
        JOIN edges s ON s.src=f.id AND s.type='supported_by' AND s.source='research'
        JOIN nodes r ON r.id=s.dst AND r.type='ResearchResult'
        JOIN edges c ON c.dst=r.id AND c.type='contains' AND c.source='research'
        JOIN nodes p ON p.id=c.src AND p.type='ResearchPad'
        WHERE f.type='ResearchFeedback' AND f.source='research'
          AND p.source='research' AND r.source='research'
          AND p.part=? AND r.part=? AND f.part=?
        """, [store.scope]*3).fetchall()
    counts = {}
    for pad, body in rows:
        if visible(store, actor, target, json.loads(pad)):
            item = json.loads(body)
            votes = counts.setdefault(item["recommendation"], dict.fromkeys(OUTCOMES, 0))
            votes[item["outcome"]] += 1
    return counts


def sources(store, actor, target):
    # Only contains edges from actual pads establish membership. A mirror,
    # proposal, raw run or handoff is never a reviewed finding.
    rows = store.con.execute("""
        SELECT p.id, p.body, r.id, r.body
        FROM nodes p JOIN edges e ON p.id=e.src JOIN nodes r ON r.id=e.dst
        WHERE p.type='ResearchPad' AND r.type='ResearchResult'
          AND p.source='research' AND r.source='research'
          AND e.source='research' AND e.type='contains' AND p.part=? AND r.part=?
        """, [store.scope, store.scope]).fetchall()
    decisions = {r["result"]: r["destination"] for r in read(store, "ResearchPromotion")}
    for parent, raw, key, body in rows:
        pad = json.loads(raw)
        choice = decisions.get(key)
        if choice == "discard" or (choice in ("local", "public") and target["id"] != parent):
            continue
        if choice == "team" and not target["public"] and store.scope == "private":
            yield key, json.loads(body), None, "Team research", "private"
            continue
        if not visible(store, actor, target, pad):
            continue
        yield key, json.loads(body), parent, pad["title"], "public" if pad["public"] else "private"

    if store.scope == "public":
        for item in read(store, "ResearchKnowledge"):
            yield item["id"], item, None, "Released research", "public"
    elif not target["public"]:
        for item in read(store, "ResearchKnowledge"):
            yield item["id"], item, None, "Company research", "private"
        for key, body in store.con.execute("""
            SELECT id,body FROM nodes WHERE part='private' AND type='ResearchResult'
            AND source='research' AND id LIKE 'imported:%'
            """).fetchall():
            item = json.loads(body)
            if item.get("imported_from") and key == "imported:" + item["imported_from"]:
                yield key, item, None, "Imported research", "private"
        for key, title, body in store.con.execute("""
            SELECT id,title,body FROM nodes WHERE part='private' AND type='Skill'
            AND source='manage' AND visibility='normal'
            """).fetchall():
            skill = json.loads(body)
            # Do not broaden role-specific guidance or bypass source-pad access.
            if skill.get("agents") or skill.get("learned_from") or not skill.get("text"):
                continue
            yield key, dict(kind="Skill", lesson=skill["text"], approach=title), None, "Team skills", "private"


def recommend(store, actor, pad, focus):
    goal = terms(" ".join(pad[k] for k in ("title", "goal", "criteria")))
    task = terms(focus)
    ranked = []
    counts = feedback_counts(store, actor, pad)
    for key, item, parent, title, visibility in sources(store, actor, pad):
        kind = item.get("kind")
        if kind not in (*KINDS, "Skill"):
            continue
        words = terms(" ".join(item.get(k, "") for k in FIELDS))
        matches = words & (goal | task)
        same = parent == pad["id"]
        if not matches and not same:
            continue
        score = 4 * len(task & words) + 2 * len(goal & words) + int(same)
        hint = dict(id=key, kind=kind, label=LABELS[kind], source=title[:120], visibility=visibility,
                    matched=sorted(matches)[:6], sketchpad_id=parent)
        hint.update({k: item[k][:240] for k in FIELDS if item.get(k)})
        if key in counts:
            votes = hint["feedback"] = counts[key]
            # Break relevance ties without letting popular items displace closer matches.
            score += (votes["helpful"] - votes["harmful"]) / (2 * (sum(votes.values()) + 2))
        ranked.append((score, hint))

    # Keep a relevant warning or skill visible even when many similar findings exist.
    ranked.sort(key=lambda pair: (-pair[0], pair[1]["id"]))
    selected, seen, categories = [], set(), set()
    for diverse in (True, False):
        for _, hint in ranked:
            category = hint["kind"]
            fingerprint = (category, hint["lesson"].casefold())
            if fingerprint in seen or (diverse and category in categories):
                continue
            selected.append(hint)
            seen.add(fingerprint)
            categories.add(category)
            if len(selected) == 5:
                return selected
    return selected
