"""zenos.public.source_rules - what is particular to one source of agent runs (PLAN.md section
17, 7b): which files its own harness creates as scratch, what kind of record an id is, and how
its task ids name a repo and a change number. These are data kept with the source (for the
public benchmark runs: examples/public-benchmarks/source_rules.json) and passed by whoever
imports from it; zenos's own sessions use none, so none of a company's files is ever taken for
a benchmark's scratch file.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class SourceRules:
    scratch_root_words: tuple = ()      # a root-level file whose name has one of these is scratch
    scratch_names: tuple = ()           # full-name patterns of scratch files (any folder)
    source_kinds: dict = field(default_factory=dict)  # {source: {"default": kind, "if_id_has": {pattern: kind}}}
    task_ids: tuple = ()                # patterns with named groups org, repo, number, first match wins

    def is_root_scratch(self, path: str) -> bool:
        return "/" not in path and bool(self.scratch_root_words) and bool(
            re.search("|".join(self.scratch_root_words), path, re.I))

    def is_scratch_name(self, path: str) -> bool:
        name = path.rsplit("/", 1)[-1]
        return any(re.fullmatch(p, name, re.I) for p in self.scratch_names)

    def source_kind(self, record_id: str, source):
        rule = self.source_kinds.get(source)
        if not rule:
            return None
        for pattern, kind in (rule.get("if_id_has") or {}).items():
            if re.search(pattern, record_id):
                return kind
        return rule.get("default")

    def repo_and_number(self, task_id: str):
        for pattern in self.task_ids:
            m = re.match(pattern, task_id)
            if m:
                return (f"{m.group('org')}/{m.group('repo')}", int(m.group("number")))
        return None


NONE = SourceRules()


def load(path) -> SourceRules:
    data = json.loads(Path(path).read_text())
    return SourceRules(scratch_root_words=tuple(data.get("scratch_root_words") or ()),
                       scratch_names=tuple(data.get("scratch_names") or ()),
                       source_kinds=dict(data.get("source_kinds") or {}),
                       task_ids=tuple(data.get("task_ids") or ()))
