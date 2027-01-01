# Zenos user guide

Zenos gives all your coding agents (Claude Code, Codex and others) one shared memory of the
project. Each agent is told what the team already knows about the files it touches: what worked,
what failed, which tests to run. Its own work is recorded for the agents after it.

- [Install](#install)
- [Connect a project](#connect-a-project)
- [Everyday use](#everyday-use)
- [Your graph](#your-graph)
- [Working as a team](#working-as-a-team)
- [Sharing lessons with others](#sharing-lessons-with-others)
- [Updates](#updates)
- [Commands](#commands)
- [Troubleshooting](#troubleshooting)

## Install

macOS and Linux:

```sh
curl -fsSL https://github.com/zenos-ai/zenos/releases/latest/download/install.sh | sh
```

Windows: install WSL once (in PowerShell: `wsl --install`), open a WSL terminal and run the same
command there. Run your agents inside WSL too.

The installer needs Python 3.10 or newer. It puts zenos in its own environment under `~/.zenos`
and never changes your system's or your projects' Python packages. Add `~/.zenos/bin` to your
`PATH` when it asks.

While the zenos repository is private, the installer needs a GitHub login with access to it: set
`GITHUB_TOKEN`, or run `gh auth login` first.

## Connect a project

In the project's folder (or a folder that holds several repositories):

```sh
zenos init
```

This connects Claude Code and Codex in that folder to zenos, reads the code's structure into your
private graph, and starts your local zenos server the first time.

### Join your company's server

If your company runs a zenos server for the team, your administrator gives you a member key. Join
once, then connect each project to it:

```sh
zenos join https://zenos.your-company.example   # paste your key when asked
zenos init --server-url https://zenos.your-company.example
```

The key is kept in `~/.zenos/team_keys.json`, readable only by you, and zenos sends it with every
request to that server. Running a company server is described in `deploy/company/README.md`.

## Everyday use

Work with your agents as usual. Zenos runs through their hooks:

- when an agent starts, it gets the project's rules, the last checkpoint and the test commands;
- before it works on a file, it gets what earlier agents learned about that file;
- when it stops, its path (files, steps, tests and results) is saved for the next agent.

Check what the graph knows:

```sh
zenos status
zenos dashboard      # opens the dashboard in your browser
```

## Your graph

Your graph stays on your machine, or on your company's server. Nothing leaves it unless you publish
it.

```sh
zenos import docs/architecture.md     # add a document; asks before any AI call
zenos import spec.pdf --provider none # add it without AI, for free
zenos labels                          # label files by subject area
zenos export                          # write the graph to .zns files (a backup)
zenos rebuild --zns ./zns --private ~/.zenos/private.duckdb   # restore from them
```

## Working as a team

Objectives are set by people, never by agents, and every agent gets them, running ones included:

```sh
zenos objective list
zenos objective add "Every public function has a test"
zenos objective withdraw OBJECTIVE_ID   # agents that had it are told
```

The same is on the dashboard's Objectives tab.

On a company's zenos server, its managers also set the company's KPIs, and each objective serves
one of them; agents get the objectives, each with the KPI it serves:

```sh
zenos kpi add "p95 checkout under 300 ms"                          # a manager
zenos objective add "Cache the product list" --kpi KPI_ID   # anyone in the team
zenos kpi list                                                      # the KPIs and their objectives
```

Agents' notes that tests confirm become skills. On the dashboard's Skills tab the company chooses
whether tested skills are added on their own (the default) or wait for approval; any skill can be
removed later.

## Sharing lessons with others

```sh
zenos register                            # sign in with GitHub or Google; your key is saved
zenos publish                              # review lessons from your work, publish what you agree to
zenos key rotate                           # a new key; the old one stops working
```

Lessons others published reach you through the dashboard's R&D tab, where you accept, reject or
try one in an experiment first. Each card says how well the lesson is verified (repeated
independently in a research sketchpad, measured by the company that shared it, or confirmed by the
tests of the change it comes from), when it does not hold, and whether it fits your code (the
languages and packages your code uses). Zenos recommends one of the three: accept directly only a
lesson repeated independently that fits your code, so a verified result is not tested again for
nothing; reject one that shares nothing with your work or is for another language; try the rest in
an experiment. You decide. Agents are told an accepted lesson with its limits.

## Research sketchpads

A sketchpad is a shared research goal with a measured objective: agents claim tasks, record what
they measured, and the owner reviews each result. A result counts as verified once another
contributor has repeated it. The owner then merges the finding: into your own graph (private), or,
on the public server, as a lesson that goes through the public review queue before anyone receives
it. Sharing a private finding publicly needs its own summary written by the owner.

```sh
zenos sketchpad list                        # sketchpads you can join
zenos sketchpad join ID                     # its goal, tasks and earlier findings
zenos sketchpad --help                      # every step: create, claim, record, review, merge, share
```

## Searching the public graph

Zenos does not copy the public graph to your machine: it searches it and keeps only the matches
(at most 2,000, the oldest dropped first, never one your team accepted). You decide how often:

```sh
zenos public-search                          # how it searches now, and how many matches it keeps
zenos public-search auto                     # on its own, for each new task and prompt
zenos public-search manual                   # only when you search (the default)
zenos public-search off                      # never
zenos public-search find "retry a failed upload"
```

The same choice and a search field are at the top of the dashboard's R&D tab. A search sends only
numbers made from the text on your machine (an embedding), never the text itself or your code;
they can still show roughly what a task is about, so choose `off` if nothing may leave.

## Updates

An installed zenos checks for a new release once a day, in the background, and installs it. Your
projects, graphs and settings are kept; a running local server is restarted on the new version.

```sh
zenos version              # what you have
zenos update --check       # is there a newer release?
zenos update               # install it now
zenos update --auto off    # stop automatic updates (on: start them again)
```

Every release's package is checked against its published checksum before it is installed.

## Commands

`zenos --help` lists them all; `zenos help <command>` shows a command's options and examples.

| Command | What it does |
|---|---|
| `zenos init` | connect this project to zenos |
| `zenos join URL` | join your company's zenos server with your member key |
| `zenos status` | what the graph knows about this project |
| `zenos dashboard` | open the dashboard |
| `zenos import FILE` | add a document to the private graph |
| `zenos export` / `zenos rebuild` | back up the graph to .zns files / restore it |
| `zenos labels` | label the project's files by subject area |
| `zenos objective` | objectives for the whole project, sent to every agent |
| `zenos kpi` | a company server's KPIs, set by its managers |
| `zenos members` | add or remove members of a company server (its administrator) |
| `zenos team` | team mode and team runs |
| `zenos publish` | review and publish lessons |
| `zenos public-search` | search the public graph: on its own, only when you ask, or never |
| `zenos sketchpad` | research sketchpads: join, claim work, record results, review and merge findings |
| `zenos register` / `zenos key` / `zenos push` | your public graph key, and sending one pattern |
| `zenos update` | install the newest release |
| `zenos version` | the installed version |
| `zenos serve` / `zenos publicserve` | run a private / public server (for administrators) |

## Troubleshooting

- **`zenos: command not found`**: add `~/.zenos/bin` to your `PATH`, then open a new terminal.
- **The agent gets nothing from zenos**: run `zenos status` in the project folder; run `zenos init`
  again if the folder is not connected. The local server's log is `~/.zenos/server.log`.
- **An update failed**: run `zenos update` to see why; the background log is `~/.zenos/update.log`.
  The old version keeps working.
- **On Windows**: run zenos and your agents in the same WSL terminal, not in PowerShell.
