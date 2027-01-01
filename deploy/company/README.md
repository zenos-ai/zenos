# A company's zenos server

One zenos server for the whole team. Everyone's agents share one graph of the company's code, sessions, notes, skills, objectives and KPIs. The server runs in Docker on one machine, with Caddy in front for HTTPS. It keeps its own copies of the team's repositories and pulls them every hour. Every request needs a member key; each person gets their own.

(`deploy/private` is different: it runs a server for one person, reachable only from their own machine.)

## What you need

- A Linux machine the team can reach: a cloud VM, or a machine on the office network or VPN. 2 vCPU, 4 GB RAM and 40 GB disk are enough for a few repositories.
- A DNS name for it, such as `zenos.your-company.example`, pointing to the machine. For HTTPS, Caddy needs ports 80 and 443 open to it. On a network the internet cannot reach, use your own certificate (see [HTTPS inside a private network](#https-inside-a-private-network)).
- Docker Engine with the Compose plugin.
- For private repositories: a read-only token. On GitHub, use a fine-grained token with only **Contents: read** on those repositories.

## Deploy it

1. Clone this repository on the machine and create the settings file:

   ```sh
   cp deploy/company/.env.example .env
   python3 -c 'import secrets; print(secrets.token_urlsafe(48))'
   ```

2. Edit `.env`:
   - `ZENOS_DOMAIN`: the DNS name.
   - `ZENOS_ORG`: the company's name.
   - `ZENOS_REPOS`: the team's repositories, as `name=address` pairs separated by commas.
   - `ZENOS_GIT_TOKEN`: the read-only token, for private repositories.
   - `ZENOS_TEAM_ADMIN_TOKEN`: the value printed in step 1.

   Docker reads `.env` when the server starts; the values are not copied into the image. Keep `.env` private.

3. Start it:

   ```sh
   docker compose -f deploy/company/compose.yaml up -d --build
   ```

   On its first start the server downloads its embedding model and clones the repositories, then reads them into the graph. That takes a few minutes; `docker compose -f deploy/company/compose.yaml logs -f zenos` shows the progress. Then check:

   ```sh
   curl -fsS https://zenos.your-company.example/healthz
   ```

## Add the team

The administrator adds each person on the server machine, and the command prints their key once:

```sh
docker compose -f deploy/company/compose.yaml exec zenos zenos members add alice
```

Send each person their key privately, for example in a password manager's shared item, not in a chat channel. Each person then runs, on their own machine:

```sh
zenos join https://zenos.your-company.example    # paste the key when asked
cd ~/code/backend
zenos init --server-url https://zenos.your-company.example
```

`zenos init` names the project after the server's repository with the same git remote, so everyone's sessions land on the same files. `zenos dashboard` opens the team's dashboard. Each person's goals, approvals and publishing need their own person key, which `zenos init` makes; an agent cannot use it.

Managers set the company's KPIs; everyone else sets objectives that serve them. Make someone a manager when you add them, or later:

```sh
docker compose -f deploy/company/compose.yaml exec zenos zenos members add maya --manager
docker compose -f deploy/company/compose.yaml exec zenos zenos members role alice manager   # or member
```

Other member commands, run on the server:

```sh
docker compose -f deploy/company/compose.yaml exec zenos zenos members list
docker compose -f deploy/company/compose.yaml exec zenos zenos members add alice --new-key   # her old key stops working
docker compose -f deploy/company/compose.yaml exec zenos zenos members remove alice
```

From the administrator's own machine, use the same commands with `--server-url https://zenos.your-company.example` and `ZENOS_TEAM_ADMIN_TOKEN` set in that shell.

## Repositories

To add or remove a repository, edit `ZENOS_REPOS` in `.env` and run `docker compose -f deploy/company/compose.yaml up -d`. The server clones a new repository at start. Every `ZENOS_REPO_PULL_MINUTES` (default 60) it pulls each repository and reads it into the graph again when its commit changed. What agents change before a pull reaches the graph through their hooks, as on one machine.

## Backups and restore

The server copies its whole graph, members included, into the `backups` volume every `ZENOS_BACKUP_EVERY_HOURS` hours (default 24) and keeps the newest `ZENOS_BACKUP_KEEP` (default 14). To take one now, for example before an upgrade:

```sh
curl -fsS -X POST -H "Authorization: Bearer $ZENOS_TEAM_ADMIN_TOKEN" http://127.0.0.1:8787/api/team/backup
```

Copy backups off the machine as well, because a volume does not survive the loss of the machine:

```sh
docker run --rm -v zenos-company_backups:/b -v "$PWD":/out alpine tar czf /out/zenos-backups.tgz -C /b .
```

To restore: stop the server, make a new graph file from a backup, swap it in, and start again:

```sh
docker compose -f deploy/company/compose.yaml stop zenos
docker compose -f deploy/company/compose.yaml run --rm --no-deps zenos \
  python -m zenos.store.backup restore --private --from /backups/backup-YYYYMMDD-HHMMSS --store /data/restored.duckdb
docker compose -f deploy/company/compose.yaml run --rm --no-deps zenos \
  sh -c 'mv /data/private.duckdb /data/private.duckdb.old && mv /data/restored.duckdb /data/private.duckdb'
docker compose -f deploy/company/compose.yaml up -d
```

## Upgrade

Take a backup, then pull the new version and rebuild:

```sh
git pull
docker compose -f deploy/company/compose.yaml up -d --build
curl -fsS https://zenos.your-company.example/healthz
```

The graph's schema is brought up to date when the server starts. Team members' own `zenos` updates itself every day (`zenos update`).

## HTTPS inside a private network

If the internet cannot reach the machine, Caddy cannot get a certificate by itself. Put your company's certificate and key next to the Caddyfile and replace its contents with:

```
zenos.your-company.example {
	tls /etc/caddy/cert.pem /etc/caddy/key.pem
	encode gzip
	reverse_proxy zenos:8787
}
```

Then mount both files in the `caddy` service (`./cert.pem:/etc/caddy/cert.pem:ro`, `./key.pem:/etc/caddy/key.pem:ro`).

## Stop it

```sh
docker compose -f deploy/company/compose.yaml stop
```

`down` also stops it. `down -v` deletes the graph and the backups.
