# League server

FastAPI + SQLite service behind the league.  It watches GitHub pull request
webhooks, decides whether a submission should be played, dispatches
`arena.yml`, accepts the result the workflow reports back, and serves the Elo
tables.

Nothing here runs submitted code: the `match` job of the workflow does that,
under its own sandbox.  This service only stores ratings, the dispatch log and
match records.

## Layout

```text
server/app.py         HTTP surface, HTML leaderboard and player pages
server/auth.py        GitHub OIDC and HMAC verification for /api/results
server/db.py          SQLite schema, queries, daily quotas
server/dispatcher.py  webhook -> workflow_dispatch policy
server/github.py      GitHub API client, webhook signature check
server/elo.py         rating arithmetic
server/snapshot.py    rating table published to the data branch
tests/                unit tests (no network, no Docker)
```

## Rating snapshot

The workflows do not read ratings from this API.  After every scored result the
service pushes `ratings.json` to the `data` branch (an outbound call, catalogued
by `server/snapshot.py`), and `arena.snapshot` in the public tree reads it from
the checkout.  The branch is rewritten as a single orphan commit each time, so
it never grows a history.

Why: `GET /api/rankings` from a runner arrives through whatever proxy sits in
front of the league, and that proxy answers the default `Python-urllib`
signature with 403.  `data` never appears in a pull request, and the API
endpoint stays as the fallback for a checkout that has no snapshot yet.

## Running it

```bash
cp .env.example .env        # fill in the repository, token and secrets
docker compose up --build   # API on http://127.0.0.1:8000
docker compose --profile tunnel up -d   # same, plus a Cloudflare Tunnel
```

The `tunnel` profile puts Cloudflare in front of the API without opening a port:
the tunnel dials out, so the origin IP never reaches DNS or a certificate.  With
that profile the loopback publish is only for local debugging; without it, a
reverse proxy on the host terminates TLS and has to be restricted to
Cloudflare's ranges instead.

Without Docker:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn server.app:build_from_env --factory --port 8000
```

## Deploying

The host runs a plain copy of this directory, so `deploy.sh` is how code gets
there:

```bash
./deploy.sh --dry-run   # list the differences first
./deploy.sh
```

It backs up `server/`, `docker-compose.yml` and `.env` to
`~/gomoku-backup-<stamp>.tgz`, syncs as a tar stream over ssh (the host needs no
rsync), adds `ARENA_SNAPSHOT_BRANCH` when missing, rebuilds the container, and
then checks `/healthz`, `/api/rankings`, and that an unsigned `/api/results`
still answers 401.  On failure it shows the container state and logs and prints
the rollback command.

Host and directory default to `san-jose:~/gomoku`; override with `--host` /
`--dir` or `ARENA_DEPLOY_HOST` / `ARENA_DEPLOY_DIR`.  `.env`,
`docker-compose.yml.bak` and the `arena-data` volume are never touched, and
files that exist only on the server are reported rather than deleted.

The API is published on loopback only; a reverse proxy is expected to
terminate TLS in front of it.

## Tests

```bash
pip install -r requirements-dev.txt
python3 -m unittest discover -s tests
```

## Authentication

| Caller | Header |
| --- | --- |
| Result reporting | `Authorization: Bearer <GitHub OIDC token>`, or HMAC signature |
| GitHub webhook | `X-Hub-Signature-256: sha256=<hex>` |
| Admin endpoints | `X-Arena-Admin: <ARENA_ADMIN_TOKEN>` |

`X-Arena-CI` is not part of authentication.  `arena.report` sends it so a WAF
rule in front of the service can skip its own bot and rate rules for
`/api/results`; the bearer/HMAC checks below still decide whether a result is
accepted.

OIDC tokens are verified against GitHub's JWKS; `aud` must equal
`ARENA_OIDC_AUDIENCE`, `repository` must equal `ARENA_REPOSITORY`, and
`workflow_ref` must start with `ARENA_REPOSITORY/.github/workflows/`.  The HMAC
fallback signs `<timestamp>.<body>` with `ARENA_HMAC_KEY` using
`X-Arena-Timestamp` and `X-Arena-Signature`, and rejects a clock skew over 300
seconds.

## Endpoints

| Method | Path | Auth |
| --- | --- | --- |
| GET | `/healthz` | none |
| GET | `/api/docs` | none |
| GET | `/api/openapi.json` | none |
| POST | `/api/results` | OIDC or HMAC |
| GET | `/api/rankings` | none |
| GET | `/api/matches` | none |
| GET | `/api/playoff` | none |
| GET | `/api/dispatches` | none |
| GET | `/api/players/{login}` | none |
| POST | `/api/webhook/github` | GitHub signature |
| POST | `/api/dispatch/{pr_number}` | admin |
| POST | `/api/tournament/{kind}` | admin |
| GET | `/` | none |
| GET | `/player/{login}` | none |
| GET | `/player` | none |

`kind` is `playoff` or `masters`.  The full request and response shapes are in
the OpenAPI document served at `/api/docs`.

## Environment

| Variable | Default | Purpose |
| --- | --- | --- |
| `ARENA_DB` | `arena.db` | SQLite path |
| `ARENA_REPOSITORY` | empty | `owner/name`, also the OIDC claim check |
| `ARENA_REPO_REF` | `main` | ref passed to `workflow_dispatch` |
| `ARENA_WORKFLOW_FILE` | `arena.yml` | match workflow |
| `ARENA_WORKFLOW_PREFIX` | `<repo>/.github/workflows/` | OIDC `workflow_ref` prefix |
| `ARENA_GITHUB_TOKEN` | empty | fine-grained PAT: actions:write, pull_requests:read, contents:write |
| `ARENA_SNAPSHOT_BRANCH` | `data` | branch the rating snapshot is published to |
| `ARENA_WEBHOOK_SECRET` | empty | webhook signature key |
| `ARENA_ADMIN_TOKEN` | empty | admin endpoint token |
| `ARENA_OIDC_AUDIENCE` | `gomoku-league` | OIDC audience |
| `ARENA_HMAC_KEY` | empty | optional HMAC fallback for results |
