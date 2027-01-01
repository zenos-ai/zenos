"""zenos.share.labels - what each file of a private graph does and which area it belongs to, in
general words (PLAN.md section 17, step 7b part 1). A lesson for the public graph names the area
of the code it came from, and another company's zenos finds the lesson through the areas of its
own files, so both sides need good labels.

Where a label comes from, strongest first (a weaker one never replaces a stronger one):
  user   a person wrote or corrected it
  agent  the user's own AI, through the chat (labels_needed / labels_save) - measured on 100 files
         whose paid cards were hidden: first area right 78%, an area right 94% (2026-12-25,
         scripts/eval_ai_labels.py)
  card   a paid card from the card pipeline (M2)
  guess  zenos's own free guess, when no AI is connected: the file's text against each area's
         description and the public graph's files with cards (first area right 61%, an area
         right 66% on the same files); a test file takes the areas of the code it uses
A label is {"does", "areas", "from", "by", "at"} in the node's body under "label"; a card stays
in the card column and counts as a label of its own.
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Optional

from zenos.share import area_list
from zenos.share import areas as area_mod

TRUST = {"guess": 1, "card": 2, "agent": 3, "user": 4}
MAX_AREAS = 3
DOES_CHARS = 300
CONTEXT_CHARS = 2400
# What a file is, as the user's AI tells it; "test" and "test helper" decide how its areas are found.
KINDS = ("code", "test", "test helper", "document", "release notes", "configuration", "data")

PROMPT = """You label code and documents for a shared knowledge graph that agents of many companies read.
For each item below, give:
- "does": one sentence on what it does, in general words. Never use names from the project:
  no product, company, package, class, function or file names.
- "kind": one of {kinds}. A file that runs checks on other code is a "test"; one that only
  supports tests (shared setup, fake data, mocks) is a "test helper".
- "areas": 1 to 3 area ids from the list below, the most fitting first. Choose by the subject
  the item deals with. For a test, choose by what it tests; "testing/fixtures" only for test
  helpers.
- "new_area": only when no area on the list fits: {{"id": "...", "group": "...", "text": "..."}}
  proposing one in general words (still give the closest areas). It is shown to the people
  who keep the list.
Areas, by group:
{areas}

Answer with only a JSON array: [{{"id": "<id>", "does": "...", "kind": "...", "areas": ["..."]}}, ...]"""

# The guess's thresholds (measured with scripts/eval_areas.py): one area when it leads the
# second by ONE_AREA, else the top two when together they hold TWO_AREAS and the second holds
# SECOND_AREA, else no area.
ONE_AREA, TWO_AREAS, SECOND_AREA = 0.15, 0.4, 0.1
# A file used by more than this share of the tests is a shared helper, not what a test is about.
HELPER_SHARE = 0.1
# A test takes an area when at least two of the files it tests agree on it, and they are this share.
TEST_AGREE = 0.5


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def kinds(store) -> dict:
    """{node id: kind} from the labels that tell it (the user's AI, a person)."""
    rows = store.con.execute(
        "SELECT id, json_extract_string(body, '$.label.kind') FROM nodes WHERE part = 'private' "
        "AND json_extract_string(body, '$.label.kind') IS NOT NULL").fetchall()
    return {node_id: kind for node_id, kind in rows}


def is_test(node_id: str, known: Optional[dict] = None) -> bool:
    """A test file: what its label says when it has one (known: kinds()), else the test runners'
    own default rules (zenos.work.git_changes.is_test_path) - a guess for a project that changed them."""
    from zenos.work.git_changes import is_test_path

    if known and node_id in known:
        return known[node_id] == "test"
    return is_test_path(node_id.split(":", 1)[-1])


def _card_label(card_s):
    try:
        card = json.loads(card_s) if card_s else None
    except (TypeError, ValueError):
        return None
    areas = [a for a in (card or {}).get("areas") or [] if isinstance(a, str) and a and a != "other"]
    if not areas:
        return None
    return {"does": card.get("does") or "", "areas": areas, "from": "card"}


def best(body: dict, card_s) -> "dict | None":
    """The strongest label a node has (its body's label or its card), or None."""
    own = body.get("label") if isinstance(body.get("label"), dict) else None
    card = _card_label(card_s)
    found = [x for x in (own, card) if x and x.get("areas")]
    return max(found, key=lambda x: TRUST.get(x.get("from"), 0)) if found else None


def strength(body: dict, card_s) -> int:
    label = best(body, card_s)
    return TRUST.get(label["from"], 0) if label else 0


def _items(store) -> dict:
    """{id: (body, card)} of every labelable private node: code files and documents."""
    out = {}
    for node_id, body_s, card_s in store.con.execute(
            "SELECT id, body, card FROM nodes WHERE part = 'private' AND ((type = 'CodeEntity' AND id NOT LIKE '%::%') "
            "OR type = 'Document') ORDER BY id").fetchall():
        out[node_id] = (json.loads(body_s or "{}"), card_s)
    return out


def needing(store, below: str = "agent", ids=None, limit: "int | None" = None) -> list:
    """Labelable nodes whose best label is weaker than `below`, in id order."""
    items = _items(store)
    wanted = [i for i in (ids if ids is not None else items) if i in items]
    out = [i for i in wanted if strength(*items[i]) < TRUST[below]]
    return out[:limit] if limit else out


def new_areas(store) -> list:
    """Areas the user's AI proposed because none on the list fit: [{"id", "group", "text", "for"}]."""
    found = {}
    for node_id, (body, _) in _items(store).items():
        proposed = (body.get("label") or {}).get("new_area")
        if proposed:
            found.setdefault(proposed["id"], {**proposed, "for": []})["for"].append(node_id)
    return sorted(found.values(), key=lambda a: -len(a["for"]))


def counts(store) -> dict:
    """{"agent": n, "user": n, "card": n, "guess": n, "none": n} over the labelable nodes."""
    found = Counter()
    for body, card in _items(store).values():
        label = best(body, card)
        found[label["from"] if label else "none"] += 1
    return {k: found.get(k, 0) for k in ("user", "agent", "card", "guess", "none")}


# ---- the context a label is written from (the same for the AI and for the guess) ----

def _module_keys(node_id: str) -> set:
    """The names other files may import this file by: its path without the extension, with '/'
    or '.' between parts, and each tail of it (a source folder may not be part of the name)."""
    path = node_id.split(":", 1)[-1]
    stem = re.sub(r"\.[A-Za-z0-9]+$", "", path)
    stem = re.sub(r"/(__init__|index|mod)$", "", stem)
    parts = [p for p in stem.split("/") if p]
    return {".".join(parts[i:]) for i in range(len(parts))} if parts else set()


def _links(store, texts: dict) -> tuple:
    """(uses, used_by): {file: set of project files}, from import and call edges."""
    index = defaultdict(set)
    for f in texts:
        for key in _module_keys(f):
            index[key].add(f)
    uses, used_by = defaultdict(set), defaultdict(set)
    for src, dst in store.con.execute("SELECT src, dst FROM edges WHERE type IN ('imports', 'calls')").fetchall():
        a = src.split("::")[0]
        if a not in texts:
            continue
        b = dst.split("::")[0]
        if b not in texts:
            name = re.sub(r"^(\.{1,2}/)+", "", b.split(":", 1)[-1]).replace("/", ".")
            name = re.sub(r"\.(py|ts|tsx|js|jsx|mjs|cjs|go|rb|java|kt|cs|php|rs)$", "", name)
            b = None
            while name:  # "pkg.mod.Name" is the file of "pkg.mod"
                hits = index.get(name, set())
                if hits:
                    b = next(iter(hits)) if len(hits) == 1 else None
                    break
                name = name.rpartition(".")[0]
        if b and b != a:
            uses[a].add(b)
            used_by[b].add(a)
    return uses, used_by


def _texts(store) -> dict:
    texts = area_mod.add_imports(store, area_mod.file_texts(store))
    for node_id, title, body_s in store.con.execute(
            "SELECT id, title, body FROM nodes WHERE part = 'private' AND type = 'Document'").fetchall():
        body = json.loads(body_s or "{}")
        texts[node_id] = "\n".join(filter(None, [title, str(body.get("text") or "")]))[:area_mod.TEXT_CAP]
    return texts


def contexts(store, ids) -> dict:
    """{id: text}: the node's own text and its project neighbours (what it uses, what uses it)."""
    texts = _texts(store)
    uses, used_by = _links(store, texts)

    def first(f):
        return " - ".join(texts[f].split("\n")[:2])[:160]

    out = {}
    for f in ids:
        if f not in texts:
            continue
        part = [texts[f]]
        if uses[f]:
            part.append("uses: " + "; ".join(first(x) for x in sorted(uses[f])[:6]))
        if used_by[f]:
            part.append("used by: " + "; ".join(first(x) for x in sorted(used_by[f])[:4]))
        out[f] = "\n".join(part)[:CONTEXT_CHARS]
    return out


def work_for_ai(store, ids=None, limit: int = 20) -> dict:
    """What the user's AI needs to write labels: the instructions and each node's context, for
    nodes with no label from an AI or a person yet. `tokens` is an estimate of the size."""
    todo = needing(store, "agent", ids=ids, limit=limit)
    ctx = contexts(store, todo)
    items = [{"id": i, "context": ctx[i]} for i in todo if i in ctx]
    instructions = PROMPT.format(areas=area_list.prompt_text(store), kinds=", ".join(f'"{k}"' for k in KINDS))
    size = len(instructions) + sum(len(x["context"]) + len(x["id"]) + 10 for x in items)
    return {"instructions": instructions, "items": items, "tokens": int(size / 3.5) + 60 * len(items),
            "remaining": max(0, len(needing(store, "agent", ids=ids)) - len(items))}


# ---- saving labels ----

def check(label: dict, own_names=(), known=None) -> list:
    """What is wrong with a label, as a list of problems (empty when it is good). known: the area
    ids allowed (default: the shipped list)."""
    from zenos.public.privacy import find_leaks
    problems = []
    areas = label.get("areas")
    if not isinstance(areas, list) or not 1 <= len(areas) <= MAX_AREAS:
        problems.append(f"areas: give 1 to {MAX_AREAS} areas from the list")
    else:
        allowed = set(known if known is not None else area_list.ids())
        wrong = [a for a in areas if a not in allowed]
        if wrong:
            problems.append(f"areas not on the list: {', '.join(map(str, wrong))}")
    does = label.get("does")
    if not isinstance(does, str) or not does.strip():
        problems.append("does: one sentence is required")
    elif len(does) > DOES_CHARS:
        problems.append(f"does: at most {DOES_CHARS} characters")
    else:
        leaks = find_leaks(does)
        for name in own_names:
            if re.search(r"\w*" + re.escape(name) + r"\w*", does, re.I):
                leaks.append({"kind": "own name", "match": name})
        if leaks:
            problems.append("does: no names, paths, addresses or keys (found: "
                            + ", ".join(sorted({x["match"] for x in leaks})) + ")")
    return problems


def save(store, labels: list, by: str, source: str = "agent", own_names=()) -> dict:
    """Stores each good label unless the node already has a stronger one. Returns
    {"saved": [ids], "kept": [ids that have a stronger label], "refused": [{"id", "problems"}]}."""
    if source not in TRUST:
        raise ValueError(f"source must be one of {', '.join(TRUST)}")
    items = _items(store)
    known = area_list.ids(store)
    out = {"saved": [], "kept": [], "refused": [], "new_areas": []}
    updates = []
    for raw in labels or []:
        node_id = (raw or {}).get("id")
        if node_id not in items:
            out["refused"].append({"id": node_id, "problems": ["no such file or document in the private graph"]})
            continue
        problems = check(raw, own_names, known=known)
        if problems:
            out["refused"].append({"id": node_id, "problems": problems})
            continue
        body, card = items[node_id]
        if strength(body, card) > TRUST[source]:
            out["kept"].append(node_id)
            continue
        label = {"does": raw["does"].strip(), "areas": list(raw["areas"]), "from": source, "by": by, "at": _now()}
        if raw.get("kind") in KINDS:
            label["kind"] = raw["kind"]
        proposed = raw.get("new_area")
        if isinstance(proposed, dict) and area_list.valid({"version": 1, "areas": [proposed]}) \
                and not check({"does": proposed["text"], "areas": list(raw["areas"])}, own_names, known=known):
            label["new_area"] = {k: proposed[k].strip() for k in ("id", "group", "text")}
            out["new_areas"].append({"id": node_id, **label["new_area"]})
        body = {**body, "label": label}
        updates.append([json.dumps(body), node_id])
        out["saved"].append(node_id)
    if updates:
        store.con.executemany("UPDATE nodes SET body = ? WHERE id = ?", updates)
        store.log_audit(by, "labels_saved", details=json.dumps({"from": source, "count": len(updates)}))
    return out


# ---- zenos's own guess, when no AI is connected ----

THRESHOLDS_KEY = "label_guess_thresholds"
DEFAULT_THRESHOLDS = {"one_area": ONE_AREA, "two_areas": TWO_AREAS, "second_area": SECOND_AREA}
# Fewer labelled files than this and the measurement says too little: the defaults stay.
MIN_KNOWN = 30


def pick_areas(scored: dict, limits: Optional[dict] = None) -> tuple:
    """([area] or [area, area] or [], confidence) from {area: score}."""
    limits = limits or DEFAULT_THRESHOLDS
    ranked = sorted(scored.items(), key=lambda kv: -kv[1])
    if not ranked:
        return [], 0.0
    first = ranked[0]
    second = ranked[1] if len(ranked) > 1 else (None, 0.0)
    if first[1] - second[1] >= limits["one_area"]:
        return [first[0]], round(first[1] - second[1], 3)
    if first[1] + second[1] >= limits["two_areas"] and second[1] >= limits["second_area"]:
        return [first[0], second[0]], round(first[1] + second[1], 3)
    return [], 0.0


def thresholds(store) -> dict:
    """The guess's thresholds measured on this graph (calibrate), else the defaults."""
    row = store.con.execute("SELECT value FROM store_meta WHERE key = ?", [THRESHOLDS_KEY]).fetchone()
    try:
        return {**DEFAULT_THRESHOLDS, **json.loads(row[0])["limits"]} if row else dict(DEFAULT_THRESHOLDS)
    except (TypeError, ValueError, KeyError):
        return dict(DEFAULT_THRESHOLDS)


def calibrate(store, public_store=None, model=None) -> dict:
    """Measures the guess's thresholds on this graph: the files that already have a good label
    (a card, the user's AI, a person) are guessed with their labels hidden, and the thresholds
    that give the most right first areas, a wrong one counting twice (a wrong area is worse than
    none), are kept with what they scored. Test files are left out: they take their code's areas."""
    from zenos.share import areas as area_mod_
    items = _items(store)
    known = kinds(store)
    answer = {f: set((best(*items[f]) or {}).get("areas") or []) for f in items
              if strength(*items[f]) >= TRUST["card"] and not is_test(f, known)}
    texts = _texts(store)
    answer = {f: a for f, a in answer.items() if a and f in texts}
    if len(answer) < MIN_KNOWN:
        return {"measured": False, "known": len(answer), "limits": thresholds(store)}
    if model is None:
        from zenos.recommend.scope import _embed_model
        model = _embed_model()
    examples = None
    if public_store is not None:
        own = sorted({f.split(":", 1)[0] + ":" for f in texts if ":" in f})
        examples = area_mod_.public_examples(public_store, exclude_repos=own)
        examples = examples if examples[0] else None
    scored = area_mod_.score_files({f: texts[f] for f in answer}, model, examples,
                                   weight=0.5 if examples else 1.0, folder=0, area_text=area_list.texts(store))
    best_found = None
    for one in (0.05, 0.08, 0.1, 0.12, 0.15, 0.2, 0.25, 0.3):
        for two in (0.3, 0.35, 0.4, 0.45, 0.5, 0.6, 1.1):
            for second in (0.05, 0.1, 0.15, 0.2):
                limits = {"one_area": one, "two_areas": two, "second_area": second}
                given = right = 0
                for f, s in scored.items():
                    picked = pick_areas(s, limits)[0]
                    if picked:
                        given += 1
                        right += picked[0] in answer[f]
                value = right - 2 * (given - right)
                if best_found is None or value > best_found[0]:
                    best_found = (value, limits, given, right)
    _, limits, given, right = best_found
    result = {"measured": True, "known": len(answer), "limits": limits,
              "given_share": round(given / len(answer), 3), "first_right": round(right / given, 3) if given else None,
              "at": _now()}
    store.con.execute("DELETE FROM store_meta WHERE key = ?", [THRESHOLDS_KEY])
    store.con.execute("INSERT INTO store_meta VALUES (?, ?)", [THRESHOLDS_KEY, json.dumps(result)])
    return result


def guess(store, public_store=None, model=None) -> dict:
    """zenos's own free labels for nodes that have none (no model call: the local embedding model
    only). A test takes the most common first areas of the project files it uses. Returns
    {"guessed": n, "no_area": n}."""
    todo = needing(store, "guess")
    if not todo:
        return {"guessed": 0, "no_area": 0}
    texts = _texts(store)
    known = kinds(store)
    limits = thresholds(store)
    if model is None:
        from zenos.recommend.scope import _embed_model
        model = _embed_model()
    examples = None
    if public_store is not None:
        own = sorted({f.split(":", 1)[0] + ":" for f in texts if ":" in f})
        examples = area_mod.public_examples(public_store, exclude_repos=own)
        if not examples[0]:
            examples = None
    scored = area_mod.score_files({f: texts[f] for f in todo if f in texts}, model, examples,
                                  weight=0.5 if examples else 1.0, folder=0, area_text=area_list.texts(store))
    items = _items(store)
    areas_of = {f: (best(*items[f]) or {}).get("areas") or [] for f in items}
    for f, s in scored.items():
        if not is_test(f, known):
            areas_of[f] = areas_of[f] or pick_areas(s, limits)[0]
    uses, _ = _links(store, texts)
    tests = [f for f in todo if is_test(f, known)]
    users = Counter(u for f in tests for u in uses.get(f, ()))
    labels = []
    for f in todo:
        if is_test(f, known):  # by what it tests: never just "testing"
            votes = Counter()
            for u in uses.get(f, ()):  # a helper most tests use says nothing about this one's subject
                if areas_of.get(u) and not is_test(u, known) and users[u] <= max(2, HELPER_SHARE * len(tests)):
                    votes[areas_of[u][0]] += 1
            # only from the code it tests: a test's own words name the tools it uses more than its
            # subject, and a wrong area is worse than none
            top = votes.most_common(1)
            picked = [top[0][0]] if top and top[0][1] >= 2 and top[0][1] >= TEST_AGREE * sum(votes.values()) else []
        else:
            picked = areas_of[f]
        if picked:
            labels.append({"id": f, "does": "", "areas": picked})
    updates = []
    for raw in labels:
        body, _ = items[raw["id"]]
        updates.append([json.dumps({**body, "label": {"does": "", "areas": raw["areas"], "from": "guess",
                                                      "by": "zenos", "at": _now()}}), raw["id"]])
    if updates:
        store.con.executemany("UPDATE nodes SET body = ? WHERE id = ?", updates)
    return {"guessed": len(updates), "no_area": len(todo) - len(updates)}
