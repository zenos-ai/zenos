"""zenos.connect.import_doc - build a private reasoning graph from a document using a selected
AI helper, then write it through the connected private Zenos server.
"""
from __future__ import annotations

import sys
import os
import shutil
import getpass
from pathlib import Path


def main():
    import argparse

    from zenos.connect import client, config as config_mod
    from zenos.build.graph_import import estimate_import, estimate_text, generate_graph
    from zenos.build.docs import document_text

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("path", help="A document to convert into a private reasoning graph.")
    ap.add_argument("--workspace", default=None, help="Defaults to walking up from the current "
                    "directory to find .zenos.json (same as `zenos init` connected).")
    ap.add_argument("--provider", choices=("server", "codex", "claude", "anthropic", "openai", "openrouter", "none"),
                    default=None, help="AI helper to use; prompts when more than one is available. "
                    "none: store the sections as they are, free, no model call.")
    ap.add_argument("--yes", action="store_true", help="Accept the printed estimate without asking.")
    args = ap.parse_args()

    path = Path(args.path)
    if path.suffix.lower() not in (".md", ".markdown", ".txt", ".rst", ".html", ".htm", ".pdf", ".docx"):
        print(f"zenos import: unsupported document format {path.suffix!r}", file=sys.stderr)
        sys.exit(2)
    if not path.is_file():
        print(f"zenos import: {args.path} is not a file", file=sys.stderr)
        sys.exit(2)

    config = config_mod.find_config(args.workspace)
    if config is None:
        print("zenos import: no .zenos.json found - run `zenos init` in this workspace first", file=sys.stderr)
        sys.exit(1)

    server_url = config_mod.server_url(config)
    try:
        content = document_text(path.name, path.read_bytes())
    except ValueError as exc:
        print(f"zenos import: {exc}", file=sys.stderr)
        sys.exit(1)
    body = {"filename": path.name, "content": content, "source_ref": str(path.resolve())}
    try:
        provider = args.provider
        if provider is None:
            server_settings = client.get(server_url, "/api/import/settings", config)
            candidates = ["server"] if server_settings.get("configured") else []
            candidates += [name for name, executable in (("codex", "codex"), ("claude", "claude"))
                           if shutil.which(executable)]
            # Offer API providers even when their key is not already in the environment;
            # the selected key is requested securely below and used only for this import.
            candidates += ["anthropic", "openai", "openrouter", "none"]
            candidates = list(dict.fromkeys(candidates))
            if len(candidates) == 1 and not sys.stdin.isatty():
                provider = candidates[0]
            elif not sys.stdin.isatty():
                print("Choose an AI helper with --provider (codex, claude, anthropic, openai, openrouter, server, or none for a free import without AI).",
                      file=sys.stderr)
                sys.exit(2)
            else:
                if not candidates:
                    print("No AI helper found. Connect Codex/Claude or configure an API provider on the server.",
                          file=sys.stderr)
                    sys.exit(2)
                print("Choose the AI helper for this import:")
                for index, name in enumerate(candidates, 1):
                    print(f"  {index}. {name}")
                choice = input(f"Selection [1-{len(candidates)}]: ").strip()
                try:
                    provider = candidates[int(choice) - 1]
                except (ValueError, IndexError):
                    print("No valid AI helper selected.", file=sys.stderr)
                    sys.exit(2)
        if provider == "none":
            body["provider"] = "none"
        else:
            name, model = provider, None
            if provider == "server":
                server_settings = client.get(server_url, "/api/import/settings", config)
                name, model = server_settings.get("provider") or "server", server_settings.get("model")
            print(estimate_text(estimate_import(path.name, content, name, model)))
            if not args.yes:
                if not sys.stdin.isatty():
                    print("zenos import: nothing was sent. Add --yes to accept this estimate.", file=sys.stderr)
                    sys.exit(2)
                if input("Continue? [y/N] ").strip().lower() not in ("y", "yes"):
                    print("Nothing was sent.")
                    return
        if provider not in ("server", "none"):
            settings = {"provider": provider}
            key_env = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY",
                       "openrouter": "OPENROUTER_API_KEY"}.get(provider)
            if key_env and not os.environ.get(key_env):
                settings["api_key"] = getpass.getpass(f"{provider.title()} API key (used for this import only): ")
                if not settings["api_key"].strip():
                    print("zenos import: an API key is required for this provider", file=sys.stderr)
                    sys.exit(2)
            graph = generate_graph(path.name, content, settings)
            body["graph"] = graph
            body["provider"] = provider
        result = client.post(server_url, "/import_doc", body, config, timeout=300)
    except ConnectionError as exc:
        print(f"zenos import: could not reach the zenos server at {server_url}: {exc}", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f"zenos import: AI graph creation failed: {exc}", file=sys.stderr)
        sys.exit(1)
    if not result:
        print("zenos import: private server returned no result", file=sys.stderr)
        sys.exit(1)
    if "error" in result:
        print(f"zenos import: {result['error']}", file=sys.stderr)
        sys.exit(1)

    if provider == "none":
        print(f"Imported {args.path}: {result.get('documents', 0)} section(s), without AI.")
        print(f"Private graph: {server_url.rstrip('/')}/")
        return
    print(f"Imported {args.path}: {result.get('documents', 0)} section cards, "
          f"{result.get('knowledge_nodes', result.get('nodes', 0))} subject/goal/concept nodes, "
          f"{result.get('edges', 0)} semantic links.")
    usage = result.get("card_usage") or {}
    if usage.get("real_cost_usd") is not None:
        print(f"Haiku card usage: {usage.get('input_tokens', 0)} input / "
              f"{usage.get('output_tokens', 0)} output tokens, ${usage['real_cost_usd']:.4f}.")
    print(f"Private graph: {server_url.rstrip('/')}/")


if __name__ == "__main__":
    main()
