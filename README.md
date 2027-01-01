# zenos

One graph for all of a team's coding agents. Zenos remembers what each agent did on the code:
where it worked, what it tried, what failed, which tests pass. It hands that to the next agent
before it starts. Notes that tests confirm become skills. With your agreement, general lessons go
to a public graph, and lessons others published can come back through R&D.

Works with Claude Code and Codex on macOS, Linux and Windows (through WSL).

## Install

```sh
curl -fsSL https://github.com/zenos-ai/zenos/releases/latest/download/install.sh | sh
```

On Windows, run it in a WSL terminal (`wsl --install` once, from PowerShell).

Then, in a project folder:

```sh
zenos init        # connect this project; starts your local zenos server the first time
zenos status      # what the graph knows about this project
zenos dashboard   # open the dashboard
zenos version     # the installed version
zenos --help      # all commands
```

Your graph stays on your machine or your company's server. Nothing goes to the public graph unless
you publish it yourself. The [user guide](docs/USER_GUIDE.md) covers every command; a server for a
whole team is in [deploy/company](deploy/company/README.md).

## Development

```sh
uv sync --extra connect
uv run pytest
```

## License

Apache License 2.0, see [LICENSE](LICENSE).

## Changes

See [CHANGELOG.md](CHANGELOG.md).
