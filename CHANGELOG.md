# Changelog

## 0.1.0 (2027-01-01)

First release.

- One private graph per project or company: code, documents, agent sessions, checkpoints, notes,
  tests, and the path each agent took.
- Hooks and a tool server for Claude Code and Codex: an agent is told what the team already knows
  about the files it works on, and its work is recorded.
- Skills from agents' notes once tests confirm them; the company chooses automatic or approved.
- Publish agreed lessons to the public graph; import others' lessons through R&D (accept, reject,
  or try in an experiment first).
- Dashboard: the graph, skills, lessons to publish, R&D.
- The public graph is searched, not copied: a private server keeps only the matches of its
  searches (at most 2,000). `zenos public-search auto|manual|off` (and the R&D tab) decide whether
  it searches on its own, only when a person searches (the default), or never. Only an embedding
  leaves the machine, never the text or the code.
- Research sketchpads (`zenos sketchpad`): shared research goals with measured objectives, tasks
  agents claim, owner review, independent repeats, and merging a verified finding into a company's
  own graph or, through the public review queue, into the public graph.
- Objectives for the whole project (`zenos objective`, the Objectives tab) reach every agent. KPIs
  belong to a company's server: its managers set them (`zenos kpi`, `zenos members add NAME
  --manager`), anyone sets objectives that serve one, and agents get each objective with its KPI.
  A person's own server sets objectives only.
- R&D cards say how well a lesson is verified, when it does not hold and whether it fits your code,
  and recommend accepting it directly, trying it in an experiment first, or rejecting it. Agents are
  told an accepted lesson's principle and limits.
- Learned test commands are given only to agents in the workspace they were learned in when they
  name an absolute path.
- Install on macOS and Linux; on Windows through WSL. The installer takes the newest GitHub release
  and checks it against the release's SHA256SUMS.
- `zenos update`, and a daily automatic update in the background (`zenos update --auto off` stops
  it); projects, graphs and settings are kept.
- `zenos help <command>`: what each command does, its options and examples; user guide in
  docs/USER_GUIDE.md.
- `zenos register` signs you in with GitHub or Google in the browser and saves your key; signing
  in again replaces a lost key. The public server keeps a one-way hash of the account id, no
  e-mail or name.
- Public server: terms page, version in /healthz, daily backups kept for 14 days, restore into a
  new store, deploy guide for sign-in, backups and upgrades.
- A company server for the whole team (deploy/company): HTTPS through Caddy, a member key per
  person (`zenos members`, `zenos join`), each member's own person key, its own copies of several
  repositories pulled every hour, daily backups, upgrade guide.
- Open source under Apache-2.0: the command line, the agents' hooks and tool server, and the
  private and company servers.
