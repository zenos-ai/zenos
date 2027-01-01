"""Small, opt-in context profiles for measuring graph context delivery.

The full profile is the existing behavior. selective-v1 is an experiment only: it narrows
scope delivery and split-checkpoint rendering while leaving the stored graph and default behavior
unchanged. A profile is selected by the benchmark/server config, never by public graph settings.
"""

from __future__ import annotations


_FULL = {
    "session_context_budget_chars": 9000,
    "earlier_requests_chars": 5000,
    "scope_budget_chars": 9000,
    "scope_max_files": 25,
    "team_status_limit": 6,
    "checkpoint_rich_limit": None,
    "checkpoint_files_read_limit": None,
    "checkpoint_task_prompts_limit": None,
    "checkpoint_include_last_thought": True,
    "strict_scope_budget": False,
    "prioritize_requirements": False,
    # how much of the team's board and earlier work an agent is given at a time, and how many
    # files a session is asked to label (PLAN.md section 17, 7b): settings, not measured yet
    "notes_at_start": 6,
    "notes_per_prompt": 4,
    "notes_per_tool_call": 3,
    "earlier_work_per_prompt": 4,
    "label_asks_per_session": 3,
}

_SELECTIVE_V1 = {
    "session_context_budget_chars": 4000,
    "earlier_requests_chars": 1500,
    "scope_budget_chars": 2400,
    "scope_max_files": 5,
    "team_status_limit": 2,
    "checkpoint_rich_limit": 1500,
    "checkpoint_files_read_limit": 4,
    "checkpoint_task_prompts_limit": 2,
    "checkpoint_include_last_thought": False,
    "strict_scope_budget": True,
    "prioritize_requirements": True,
    "notes_at_start": 3,
    "notes_per_prompt": 2,
    "notes_per_tool_call": 2,
    "earlier_work_per_prompt": 2,
    "label_asks_per_session": 3,
}


def get_context_policy(name: str | None, overrides: dict | None = None) -> dict:
    """Return a fresh policy dict. ``full`` is exactly the pre-profile behavior. overrides: the
    workspace's own "settings" (.zenos.json), for any key of the profile."""
    if name in (None, "", "full"):
        policy = dict(_FULL)
    elif name == "selective-v1":
        policy = dict(_SELECTIVE_V1)
    else:
        raise ValueError(f"unknown context profile {name!r}; choose 'full' or 'selective-v1'")
    unknown = sorted(set(overrides or {}) - set(policy))
    if unknown:
        raise ValueError(f"unknown setting(s): {', '.join(unknown)}; known: {', '.join(sorted(policy))}")
    policy.update(overrides or {})
    return policy
