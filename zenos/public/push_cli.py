"""zenos.public.push_cli - `zenos push`: one of this organisation's own Path nodes -> a generic
pattern on the public graph. Generic by default (no model call): zenos.public.pattern.
generate_pattern, from step types, task-card areas, tests run and the outcome only - never a
file, repo, function or company name. --llm adds a one-sentence description from a real Haiku
call, only with the user's own ANTHROPIC_API_KEY, after showing its free estimate.

Privacy check: the same zenos.public.privacy.find_leaks the public service re-runs, using this
organisation's own private graph as the dictionary (zenos.connect.server's own
/privacy_dictionary) - run here, locally, before the preview; a pattern that fails it is never
shown a preview for and never sent. The dictionary is sent along with the push request too, so
the public service can repeat the identical check instead of trusting this one.
"""
from __future__ import annotations

import json
import os
import sys


def main():
    import argparse

    from zenos.connect import client, config as config_mod, http_client
    from zenos.public import privacy
    from zenos.public.pattern import add_llm_description
    from zenos.public.register_cli import credentials_path

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("path_id", help="The Path node id to build a pattern from, e.g. path:s1 (skills and "
                    "rules are published as lessons: zenos publish).")
    ap.add_argument("--task-id", default=None, help="Overrides the Path's own task, if any.")
    ap.add_argument("--workspace", default=None)
    ap.add_argument("--llm", action="store_true", help="Add a one-sentence description from a "
                    "real Haiku call, on your own ANTHROPIC_API_KEY - shows the free estimate "
                    "and asks first (skip the ask with --yes too).")
    ap.add_argument("--yes", action="store_true", help="Skip every confirmation prompt.")
    ap.add_argument("--zenos-home", default=None, help="Where `zenos register` stored your "
                    "public API key (default: the usual ~/.zenos).")
    args = ap.parse_args()

    config = config_mod.find_config(args.workspace)
    if config is None:
        print("zenos push: no .zenos.json found - run `zenos init` in this workspace first", file=sys.stderr)
        sys.exit(1)
    server_url = config_mod.server_url(config)

    cred_path = credentials_path(args.zenos_home)
    if not cred_path.exists():
        print(f"zenos push: no public API key at {cred_path} - run `zenos register` first", file=sys.stderr)
        sys.exit(1)
    creds = json.loads(cred_path.read_text())
    public_url = config_mod.public_url(config, creds.get("public_url"))

    if args.path_id.split(":", 1)[0] in ("skill", "rule"):
        print("zenos push: skills and rules are published as lessons, which your AI writes in general words "
              "and you agree to: run zenos publish", file=sys.stderr)
        sys.exit(1)

    try:
        gen = client.get(server_url, "/generate_pattern", config, params={"path_id": args.path_id,
                                                                           "task_id": args.task_id or ""})
    except ConnectionError as exc:
        print(f"zenos push: could not reach the zenos server at {server_url}: {exc}", file=sys.stderr)
        sys.exit(1)
    if "error" in gen:
        print(f"zenos push: {gen['error']}", file=sys.stderr)
        sys.exit(1)
    pattern = gen["pattern"]

    if args.llm:
        est = gen["llm_estimate"]
        print(f"LLM-assisted description: estimated ${est['cost']:.4f} ({est['input_tokens']} "
              f"input + {est['output_tokens']} output tokens).")
        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            print("zenos push: --llm needs ANTHROPIC_API_KEY in your environment (your own key "
                  "- zenos never uses its own); continuing without a description.", file=sys.stderr)
        elif args.yes or input(f"Generate it for ${est['cost']:.4f} on your own key? [y/N] "
                              ).strip().lower() == "y":
            pattern = add_llm_description(pattern, api_key)
        else:
            print("Skipped the description.")

    dictionary = client.get(server_url, "/privacy_dictionary", config)["terms"]
    pattern_text = json.dumps(pattern, sort_keys=True)
    leaks = privacy.find_leaks(pattern_text, dictionary)
    if leaks:
        print("zenos push: blocked - this pattern mentions organisation-specific terms or "
              "looks like it contains a secret/path/e-mail/URL:", file=sys.stderr)
        for leak in leaks:
            print(f"  {leak['kind']}: {leak['match']!r}", file=sys.stderr)
        sys.exit(1)

    print("Preview (generic - none of your file, repo, function or project names):")
    print(json.dumps(pattern, indent=2, sort_keys=True))
    if not args.yes and input(f"Push this as {creds['username']!r}? [y/N] ").strip().lower() != "y":
        print("Not pushed.")
        return

    try:
        result = http_client.post(public_url + "/push", {
            "username": creds["username"], "api_key": creds["api_key"], "pattern": pattern,
            "dictionary": dictionary,
        })
    except ConnectionError as exc:
        print(f"zenos push: could not reach the public service at {public_url}: {exc}",
              file=sys.stderr)
        sys.exit(1)
    if "error" in result:
        print(f"zenos push: refused by the public service - {result['error']}", file=sys.stderr)
        for leak in result.get("leaks", []):
            print(f"  {leak['kind']}: {leak['match']!r}", file=sys.stderr)
        sys.exit(1)

    if result["status"] == "duplicate":
        print(f"Already published (same pattern, id {result['id']}) - not stored twice.")
    else:
        print(f"Pushed as pending (id {result['id']}) - visible to search once accepted.")


if __name__ == "__main__":
    main()
