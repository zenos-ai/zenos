"""Human output for interactive use. Scripts can pass --json."""
import shlex
import sys


def lines(item, indent=""):
    if isinstance(item, list):
        for i, child in enumerate(item, 1):
            yield f"{indent}{i}."
            yield from lines(child, indent + "  ")
    elif isinstance(item, dict):
        for key, value in item.items():
            label = key.replace("_", " ").capitalize()
            if isinstance(value, (list, dict)):
                if value:
                    yield f"{indent}{label}"
                    yield from lines(value, indent + "  ")
            elif value is not None:
                yield f"{indent}{label}: {value}"
    else:
        yield indent + str(item)


def suggestions(value):
    hints = value.get("recommendations", []) if isinstance(value, dict) else []
    if not hints:
        return ""
    lines = ["", "Relevant prior work"]
    for hint in hints:
        lines.append(f"- {hint['label']} from {hint['source']} ({hint['visibility']}) — {hint['lesson']}")
        if hint.get("feedback"):
            counts = ", ".join(f"{n} {label}" for label, n in hint["feedback"].items() if n)
            lines.append("  Agent ratings from reviewed experiments — " + counts)
        if hint.get("limitations"):
            lines.append("  Limits — " + hint["limitations"])
    return "\n".join(lines)


def message(a, value):
    command = shlex.join([sys.executable, "-m", "zenos", "sketchpad"])
    if a.action == "merge":
        if value["status"] == "blocked":
            return value["reason"]
        dest = value["destination"]
        if value["status"] == "merged":
            return f"Verified finding in the {dest} graph. Knowledge ID {value['knowledge']}"
        details = "\n".join(lines(value["summary"]))
        if value.get("distribution"):
            details += "\n" + value["distribution"] + "\n" + "\n".join(lines(value["pattern"]))
        return (f"Preview for the {dest} graph\n{details}\n"
                f"Independent checks: {len(value['checks'])}\n"
                f"To approve, run zenos sketchpad merge {shlex.quote(a.pad)} --confirm {value['confirm']}")
    if a.action == "list":
        if not value:
            return "No matching sketchpads found."
        return "\n\n".join(
            f"{p['title']} ({p['visibility']}, {p['open_tasks']} open)\n{p['goal']}\n"
            f"  zenos sketchpad join {shlex.quote(p['id'])}" for p in value)
    if a.action == "join" and getattr(a, "connected", False):
        brief = value["brief"]
        if value.get("planning"):
            rows = []
            for task in value["tasks"]:
                rows.append(f"- {task['title']} ({task['state']})")
                if task.get("design"):
                    design = task["design"]
                    direction = "at most" if design["direction"] == "at_most" else "at least"
                    rows.append(f"  {design['variable']} = {design['setting']}. "
                                f"Target {design['metric']} {direction} {design['target']}.")
            tasks = "\n".join(rows)
            return (f"Joined {brief['title']}\nGoal: {brief['goal']}\nSuccess: {brief['criteria']}\n"
                    f"Review mode: {brief.get('mode', 'supervised')}\n"
                    f"Experiment plan\n{tasks}\n"
                    "Ask your connected agent to work on this sketchpad for up to 2 tasks."
                    + suggestions(value))
        return (f"Joined {brief['title']}\nGoal: {brief['goal']}\n"
                f"Success: {brief['criteria']}\nAsk your agent to read the active sketchpad and suggest a task." + suggestions(value))
    if a.action == "create" and not a.task:
        return (f"Sketchpad created — {a.title}\nGoal: {a.goal}\nSuccess: {a.criteria}\n"
                "Zenos prepared a baseline, a trial and a verification task. "
                "The baseline is ready to claim. No experiment has run yet.\n"
                "For automatic review on private semi-autonomous pads, set a numeric objective in Report first.\n"
                f"Join with zenos sketchpad join {value}")
    if getattr(a, "connected", False) and a.action == "create":
        return (f"Sketchpad created — {a.title}\nGoal: {a.goal}\nSuccess: {a.criteria}\n"
                f"First task: {a.task[0]}\nAsk your connected agent to discover “{a.title}” and join it.\n"
                f"Inspect it with {command} join {value}")
    if a.action == "create":
        url = f"http://127.0.0.1:{a.port}/pads/{value}"
        access = ("Open " + url if a.public else "Private. Only invited contributors can join.")
        return (f"Sketchpad created — {a.title}\nGoal: {a.goal}\nSuccess: {a.criteria}\n"
                f"{len(a.task)} open task(s). First task: {a.task[0]}\n{access}\n\n"
                "Next, give an invited contributor these commands. Use their own session and graph.\n"
                f"{command} --port {a.port} --graph contributor.duckdb clone {value}\n"
                f"{command} --graph contributor.duckdb status {value}")
    if a.action == "demo":
        return ("Example complete — Reduce energy use by batching requests\n"
                "These figures are fictional. No energy measurements were taken.\n"
                f"Goal: {value['goal']}\n"
                "Smaller batches met both targets. Larger batches exceeded the latency limit.\n"
                "The temporary example has been discarded.\n\n"
                f"Start a measured two-worker exercise instead:\n{command} trial start")
    if a.action == "trial":
        suffix = "" if a.file == "var/sketchpad-trial.duckdb" else " --file " + shlex.quote(a.file)
        prefix = "Sketchpad created" if a.step == "start" else "Private research"
        output = [f"{prefix} — {value['title']}", value["goal"], value["criteria"],
                  "Local Python workers • generated SQLite data • no model calls"]
        for q in value["proposals"]:
            r = q["report"]
            output.extend(["", f"{q['author']} · {q['state']}", r["approach"], r["result"],
                           r["evidence"], r["lesson"]])
        if value.get("report"):
            output.extend(["", "Open this read-only snapshot: " + value["report"]])
        step = value["next_step"]
        if step == "review":
            output.extend(["", "Your decision is pending. Review both findings, then choose one:",
                           f"{command} trial accept{suffix}", f"{command} trial reject{suffix}"])
        elif step == "finished":
            output.append("Review complete. Nothing was published.")
        else:
            output.extend(["", "Next, run the " + step + " worker:", f"{command} trial {step}{suffix}"])
        return "\n".join(output)
    if a.action in ("pull", "clone") and not getattr(a, "connected", False):
        return f"Sketchpad ready. See the tasks with:\n{command} --graph {shlex.quote(a.graph)} status {a.pad}"
    if a.action == "claim" and isinstance(value, dict) and value.get("visibility") == "public":
        return "Task claimed for one hour. Run the experiment locally and share only public-safe results." + suggestions(value)
    if a.action == "claim":
        return f"Task claimed for one hour. Record your plan with {command} plan --help" + suggestions(value)
    if a.action == "submit" and a.confirm:
        if isinstance(value, dict) and value.get("status") == "pending":
            return f"Submitted for moderator review. Proposal {value['proposal']} is pending."
        return f"Submitted. Check the sketchpad for the review status. Proposal {value}"
    if isinstance(value, (dict, list)):
        return "\n".join(lines(value)) or "Nothing to show yet."
    return f"Done. Reference: {value}"
