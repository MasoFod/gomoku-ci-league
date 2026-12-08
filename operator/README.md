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
tests/                unit tests (no network, no Docker)
```

## Running it

```bash
cp .env.example .env        # fill in the repository, token and secrets
docker compose up --build   # API on http://127.0.0.1:8000
```

Without Docker:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn server.app:build_from_env --factory --port 8000
```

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
| `ARENA_GITHUB_TOKEN` | empty | fine-grained PAT, actions:write + pull_requests:read |
| `ARENA_WEBHOOK_SECRET` | empty | webhook signature key |
| `ARENA_ADMIN_TOKEN` | empty | admin endpoint token |
| `ARENA_OIDC_AUDIENCE` | `gomoku-league` | OIDC audience |
| `ARENA_HMAC_KEY` | empty | optional HMAC fallback for results |
