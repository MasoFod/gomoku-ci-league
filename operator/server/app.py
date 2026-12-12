"""HTTP surface for the league.

    GET  /healthz              liveness plus which write paths are configured
    GET  /readyz               readiness, including a database round trip
    POST /api/webhook/github   GitHub pull_request events (signature required)
    POST /api/dispatch/{n}     force one match, admin token required
    POST /api/results          append one match result (OIDC or HMAC required)
    GET  /api/rankings         Elo table
    GET  /api/matches          recent match log
    GET  /api/playoff          roster for the next playoff round
    GET  /api/dispatches       recent dispatch decisions
    GET  /api/players/{login}  one player's record, ladder by ladder
    GET  /                     human-readable leaderboard
    GET  /player/{login}       human-readable player card
"""

from __future__ import annotations

import html
import hmac
import json
import logging
import os
import uuid
from urllib.parse import quote

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from server.auth import DEFAULT_WORKFLOW_FILES, AuthError, GitHubOIDC, authenticate
from server.db import DEFAULT_VARIANT, VARIANTS, Database, DuplicateMatch
from server.dispatcher import Dispatcher
from server.github import GitHubClient, GitHubError, verify_delivery
from server.limits import RateLimiter
from server.models import ResultPayload
from server.snapshot import SNAPSHOT_BRANCH, publish_safely

logger = logging.getLogger("arena")

# Methods that never change state, and so are counted against the read budget.
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# Applied to every HTML page the app renders.  The pages carry no scripts at all,
# so the policy can forbid them outright; the inline <style> block is the only
# thing that needs an exemption.  ``/api/docs`` is excluded: Swagger UI is a
# third-party bundle and would need a much looser policy of its own.
CONTENT_SECURITY_POLICY = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
    "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)

# Shown as the tab labels on the leaderboard page.  Ratings are per variant, so
# the page would be meaningless without saying which board is on screen.
VARIANT_LABELS = {
    "main": "15x15",
    "big": "20x20",
    "renju": "15x15 renju",
    "big_renju": "20x20 renju",
}

# The site is Chinese by default; ``?lang=en`` switches a page without touching
# any stored data, so the language never has to be remembered server-side.
LANGS = (("zh", "中文"), ("en", "EN"))
DEFAULT_LANG = "zh"

PROJECT_URL = "https://github.com/MasoFod/gomoku-ci-league"
HOME_URL = "https://masofod.top"
BLOG_URL = "https://blog.masofod.top"

# Outbound links to the author's sites carry a campaign tag so the other side
# can tell a league visit from a direct one.
TRACKING_QUERY = "utm_source=gomoku-ci-league&utm_medium=referral"

GITHUB_ICON = (
    "<svg viewBox='0 0 16 16' aria-hidden='true' focusable='false'>"
    "<path d='M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38"
    " 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13"
    "-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66"
    ".07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15"
    "-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27"
    ".68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12"
    ".51.56.82 1.28.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48"
    " 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.012 8.012 0 0 0 16 8"
    "c0-4.42-3.58-8-8-8z'/></svg>"
)

# Every human-readable string in the three page templates.  Names, board labels
# and timestamps never live here: they are the same in both languages.
TEXT = {
    "zh": {
        "html_lang": "zh-CN",
        "site": "五子棋 CI 联赛",
        "sub": "每个 PR 都会为每个入口文件打十局。等级分使用 Elo，K=16，初始 1500，每个棋盘独立排行。",
        "repo": "项目地址",
        "home": "个人主页",
        "blog": "个人博客",
        "search_label": "玩家登录名",
        "search_placeholder": "输入 GitHub 登录名",
        "find": "查找",
        "leaderboard": "排行榜",
        "recent": "最近比赛",
        "no_players": "还没有对局记录",
        "no_matches": "还没有对局",
        "player": "玩家",
        "kind": "类型",
        "board": "棋盘",
        "challenger": "挑战者",
        "opponent": "对手",
        "score": "比分",
        "date": "日期",
        "rank": "排名",
        "games": "场次",
        "wins": "胜",
        "draws": "平",
        "losses": "负",
        "win_rate": "胜率",
        "last_played": "最近对局",
        "ladders": "赛项",
        "back": "← 排行榜",
        "games_played": "{games} 场对局",
        "first_seen": "首次出现于 {date}",
        "missing_title": "无此玩家",
        "missing_sub": "<strong>{login}</strong> 还没有任何联赛对局。",
    },
    "en": {
        "html_lang": "en",
        "site": "Gomoku CI League",
        "sub": "Every pull request plays ten games per entry file. Ratings are Elo, K=16, starting at 1500, and each board has its own ladder.",
        "repo": "Repository",
        "home": "Homepage",
        "blog": "Blog",
        "search_label": "Player login",
        "search_placeholder": "Look up a player",
        "find": "Find",
        "leaderboard": "Leaderboard",
        "recent": "Recent matches",
        "no_players": "no matches recorded yet",
        "no_matches": "nothing played yet",
        "player": "Player",
        "kind": "Kind",
        "board": "Board",
        "challenger": "Challenger",
        "opponent": "Opponent",
        "score": "Score",
        "date": "Date",
        "rank": "Rank",
        "games": "Games",
        "wins": "W",
        "draws": "D",
        "losses": "L",
        "win_rate": "Win rate",
        "last_played": "Last played",
        "ladders": "Ladders",
        "back": "← Leaderboard",
        "games_played": "{games} games recorded",
        "first_seen": "first seen {date}",
        "missing_title": "No such player",
        "missing_sub": "<strong>{login}</strong> has no recorded league match.",
    },
}

# A match result is a few tens of kilobytes and a pull_request delivery is well
# under a megabyte.  Both limits have to be enforced while reading: awaiting the
# whole body first would let an unauthenticated caller spend the server's memory
# before any signature is checked.
MAX_BODY_BYTES = 2 * 1024 * 1024

# Scheduled tournaments are started by hand, never by a timer.  Both workflows
# are still plain workflow_dispatch, so this is the only way they begin.
TOURNAMENTS = {
    "playoff": "playoff.yml",
    "masters": "masters.yml",
}


async def read_body_capped(request: Request, limit: int = MAX_BODY_BYTES) -> bytes:
    """Read the request body, refusing anything above ``limit`` bytes.

    Streamed on purpose: ``await request.body()`` would buffer whatever arrives,
    so the cap has to be applied chunk by chunk while reading.
    """
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            size = int(declared)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="invalid content-length") from exc
        if size > limit:
            raise HTTPException(status_code=413, detail="request body too large")

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise HTTPException(status_code=413, detail="request body too large")
        chunks.append(chunk)
    return b"".join(chunks)


def create_app(
    db_path: str | None = None,
    oidc: GitHubOIDC | None = None,
    hmac_secret: str | None = None,
    github: GitHubClient | None = None,
    webhook_secret: str | None = None,
    admin_token: str | None = None,
    default_branch: str = "main",
    snapshot_branch: str = SNAPSHOT_BRANCH,
    repository: str | None = None,
    limiter: RateLimiter | None = None,
) -> FastAPI:
    database = Database(db_path or os.environ.get("ARENA_DB", "arena.db"))
    dispatcher = Dispatcher(github, database, default_branch) if github else None
    limiter = limiter or RateLimiter()
    app = FastAPI(title="Gomoku CI League", docs_url="/api/docs", openapi_url="/api/openapi.json")

    @app.middleware("http")
    async def harden(request: Request, call_next):
        """Rate-limit every request and attach the response headers pages lack."""
        client = request.headers.get("cf-connecting-ip") or (
            request.client.host if request.client else "unknown"
        )
        if not limiter.allow(client, request.method not in SAFE_METHODS):
            return JSONResponse(
                {"detail": "too many requests"},
                status_code=429,
                headers={"Retry-After": str(int(limiter.window_s))},
            )

        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("X-Frame-Options", "DENY")
        if not request.url.path.startswith("/api/docs"):
            response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
        return response

    def require_admin(request: Request) -> None:
        supplied = request.headers.get("x-arena-admin", "")
        if not admin_token or not hmac.compare_digest(supplied, admin_token):
            raise HTTPException(status_code=401, detail="admin token required")

    def known_variant(variant: str) -> str:
        """Refuse an unknown board name rather than showing an empty ladder."""
        if variant not in VARIANTS:
            raise HTTPException(
                status_code=422,
                detail=f"unknown variant {variant!r}; choose from {', '.join(VARIANTS)}",
            )
        return variant

    @app.get("/healthz")
    def healthz() -> dict:
        """Liveness plus the configuration the write paths depend on.

        The status code stays 200 so a container that serves pages but cannot
        accept a result is not restarted in a loop; the ``ready`` block is what
        ``deploy.sh`` inspects, because a missing environment variable used to be
        invisible until the first pull request failed.
        """
        return {
            "ok": True,
            "ready": {
                "oidc": oidc is not None,
                "hmac": bool(hmac_secret),
                "webhook": bool(webhook_secret),
                "dispatcher": dispatcher is not None,
                "admin": bool(admin_token),
                "snapshot": github is not None,
            },
        }

    @app.get("/readyz")
    def readyz() -> dict:
        """Readiness: the process can reach the database it serves from."""
        database.connect().execute("SELECT 1").fetchone()
        return {"ok": True}

    @app.post("/api/results")
    async def submit(request: Request, background: BackgroundTasks) -> dict:
        body = await read_body_capped(request)
        try:
            # Authentication is a synchronous JWKS fetch on a cold cache, and the
            # endpoint is async: running it inline would park the whole event
            # loop for as long as the key server takes to answer.
            scheme = await run_in_threadpool(
                authenticate, dict(request.headers), body, oidc, hmac_secret
            )
        except AuthError as exc:
            # The reason is for the server log, not for the caller: it tells a
            # prober which half of the credential was wrong.
            logger.warning("result rejected: %s", exc)
            raise HTTPException(status_code=401, detail="invalid credentials") from exc

        try:
            document = json.loads(body)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail="invalid json") from exc

        try:
            model = ResultPayload.model_validate(document)
        except ValidationError as exc:
            detail = "; ".join(
                f"{'.'.join(str(part) for part in error['loc']) or 'body'}: {error['msg']}"
                for error in exc.errors()[:5]
            )
            raise HTTPException(status_code=422, detail=detail) from exc
        payload = model.model_dump()

        # An unknown board would silently create a rating pool nobody can look
        # at, so a typo is refused while the match is still unsaved.
        known_variant(payload["variant"])

        try:
            # SQLite writes are blocking; the same thread-pool rule as above.
            summary = await run_in_threadpool(database.record, payload)
        except DuplicateMatch as exc:
            raise HTTPException(status_code=409, detail="duplicate match") from exc

        # Only a result that moved a rating changes the table.  Publishing is an
        # outbound call and a background task on purpose: the workflow reads the
        # snapshot instead of asking the CDN for /api/rankings, and a snapshot
        # that cannot be pushed must never fail a result that was already
        # scored.
        if summary["scored"] and github is not None:
            background.add_task(publish_safely, database, github, snapshot_branch)

        return {"authenticated_as": scheme, **summary}

    @app.get("/api/rankings")
    def rankings(limit: int = 100, variant: str = DEFAULT_VARIANT) -> dict:
        board = known_variant(variant)
        return {
            "variant": board,
            "players": database.leaderboard(min(max(limit, 1), 500), board),
        }

    @app.get("/api/matches")
    def matches(limit: int = 20, variant: str = "") -> dict:
        board = known_variant(variant) if variant else None
        return {
            "variant": board,
            "matches": database.recent_matches(min(max(limit, 1), 200), board),
        }

    @app.get("/api/playoff")
    def playoff(limit: int = 8, variant: str = DEFAULT_VARIANT) -> dict:
        board = known_variant(variant)
        return {
            "variant": board,
            "players": database.fewest_games(min(max(limit, 2), 64), board),
        }

    @app.get("/api/dispatches")
    def dispatches(limit: int = 20) -> dict:
        return {"dispatches": database.recent_dispatches(limit)}

    @app.get("/api/players/{login}")
    def player(login: str, variant: str = DEFAULT_VARIANT) -> dict:
        board = known_variant(variant)
        # A login may have played only on another board, so the 404 is decided
        # by the whole record and not by the ladder that was asked for.
        boards = database.player_boards(login)
        if not boards:
            raise HTTPException(status_code=404, detail=f"unknown player {login!r}")
        return {
            "login": login,
            "variant": board,
            "player": database.player(login, board),
            "boards": boards,
            "matches": database.player_matches(login, 20, board),
        }

    @app.post("/api/webhook/github")
    async def github_webhook(request: Request, background: BackgroundTasks) -> dict:
        body = await read_body_capped(request)
        if not verify_delivery(
            webhook_secret or "", body, request.headers.get("x-hub-signature-256")
        ):
            raise HTTPException(status_code=401, detail="bad webhook signature")

        event = request.headers.get("x-github-event", "")
        if event == "ping":
            return {"ok": True, "pong": True}
        if event != "pull_request":
            return {"ok": True, "ignored": event}

        try:
            payload = json.loads(body)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail="invalid json") from exc
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="invalid json")

        # The signature proves the delivery came from GitHub, not that it came
        # from *this* repository: the same secret pasted into another repo would
        # otherwise drive this one's dispatcher.  Checked before the dispatcher
        # availability so a misdirected delivery is refused for the right reason.
        if repository:
            delivered = (payload.get("repository") or {}).get("full_name")
            if delivered and delivered != repository:
                logger.warning("webhook for %s ignored", delivered)
                raise HTTPException(status_code=403, detail="wrong repository")

        if dispatcher is None:
            raise HTTPException(
                status_code=503, detail="ARENA_GITHUB_TOKEN is not configured"
            )

        # Answer immediately; the dispatch happens after the response is sent so
        # a slow GitHub API call cannot make the webhook time out.
        delivery = request.headers.get("x-github-delivery", "")
        background.add_task(
            dispatcher.handle_safe, payload, delivery, str(payload.get("action", ""))
        )
        return {"ok": True, "queued": True}

    @app.post("/api/dispatch/{pr_number}")
    def force_dispatch(pr_number: int, request: Request) -> dict:
        if dispatcher is None:
            raise HTTPException(
                status_code=503, detail="ARENA_GITHUB_TOKEN is not configured"
            )
        require_admin(request)
        try:
            dispatcher.client.dispatch(pr_number)
        except GitHubError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        database.record_dispatch(
            f"manual:match:{uuid.uuid4().hex}", pr_number, None, "manual", "dispatched", "admin"
        )
        return {"ok": True, "pr_number": pr_number}

    @app.post("/api/tournament/{kind}")
    def run_tournament(kind: str, request: Request) -> dict:
        """Start the playoff or masters tournament. Nothing starts them on a timer."""
        if dispatcher is None:
            raise HTTPException(
                status_code=503, detail="ARENA_GITHUB_TOKEN is not configured"
            )
        require_admin(request)
        workflow = TOURNAMENTS.get(kind)
        if workflow is None:
            raise HTTPException(
                status_code=404,
                detail=f"unknown tournament {kind!r}; choose from {sorted(TOURNAMENTS)}",
            )
        try:
            dispatcher.client.dispatch_workflow(workflow)
        except GitHubError as exc:
            database.record_dispatch(
                f"manual:{kind}:{uuid.uuid4().hex}", 0, None, kind, "failed", str(exc)
            )
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        database.record_dispatch(
            f"manual:{kind}:{uuid.uuid4().hex}", 0, None, kind, "dispatched", "admin"
        )
        return {"ok": True, "tournament": kind, "workflow": workflow}

    @app.get("/", response_class=HTMLResponse)
    def leaderboard(variant: str = DEFAULT_VARIANT, lang: str = DEFAULT_LANG) -> str:
        board = known_variant(variant)
        language = normalise_lang(lang)
        return render(
            board, language, database.leaderboard(100, board), database.recent_matches(15, board)
        )

    @app.get("/player/{login}", response_class=HTMLResponse)
    def player_page(
        login: str, variant: str = DEFAULT_VARIANT, lang: str = DEFAULT_LANG
    ) -> HTMLResponse:
        language = normalise_lang(lang)
        boards = database.player_boards(login)
        if not boards:
            return HTMLResponse(render_missing(login, language), status_code=404)
        # A hand-edited query string should not 422 a page a person is reading;
        # an unknown board simply means "no particular ladder on screen".
        board = variant if variant in VARIANTS else DEFAULT_VARIANT
        return HTMLResponse(
            render_player(login, board, language, boards, database.player_matches(login, 25))
        )

    @app.get("/player")
    def player_search(login: str = "", lang: str = DEFAULT_LANG) -> RedirectResponse:
        """Behind the search box: canonicalise the URL, then let the page decide."""
        wanted = login.strip()
        language = normalise_lang(lang)
        if not wanted:
            return RedirectResponse("/" + _query(language), status_code=303)
        return RedirectResponse(
            f"/player/{quote(wanted)}" + _query(language), status_code=303
        )

    return app


def normalise_lang(lang: str) -> str:
    """An unknown ``lang`` falls back to Chinese instead of 422-ing a page."""
    return lang if lang in TEXT else DEFAULT_LANG


def _text(lang: str) -> dict:
    return TEXT[lang]


def _query(lang: str, variant: str | None = None) -> str:
    """In-site query string: board first, language only when it is not the default."""
    parts: list[str] = []
    if variant:
        parts.append(f"variant={quote(variant)}")
    if lang != DEFAULT_LANG:
        parts.append(f"lang={quote(lang)}")
    return "?" + "&".join(parts) if parts else ""


def _tracked(url: str) -> str:
    """Append the campaign tag to an outbound link, keeping any existing query."""
    separator = "&" if "?" in url else "?"
    return url + separator + TRACKING_QUERY


def _actions(lang: str, path: str, variant: str | None = None) -> str:
    """Repository, author links and the language switch, shared by every page."""
    t = _text(lang)
    langs = "".join(
        f"<a href='{html.escape(path + _query(code, variant))}'"
        f"{' class=\"on\"' if code == lang else ''}>{label}</a>"
        for code, label in LANGS
    )
    return (
        f"<a class='btn' href='{PROJECT_URL}' target='_blank' rel='noopener'>"
        f"{GITHUB_ICON}{html.escape(t['repo'])}</a>"
        f"<a class='btn' href='{html.escape(_tracked(HOME_URL))}' target='_blank'"
        f" rel='noopener'>{html.escape(t['home'])}</a>"
        f"<a class='btn' href='{html.escape(_tracked(BLOG_URL))}' target='_blank'"
        f" rel='noopener'>{html.escape(t['blog'])}</a>"
        f"<span class='langs'>{langs}</span>"
    )


def _player_link(login: str, lang: str, variant: str | None = None) -> str:
    target = f"/player/{quote(login)}" + _query(lang, variant)
    return f"<a href='{html.escape(target)}'>{html.escape(login)}</a>"


def _row(player: dict, rank: int, variant: str, lang: str) -> str:
    games = player["games"] or 0
    win_rate = f"{player['wins'] / games * 100:.0f}%" if games else "-"
    return (
        "<tr>"
        f"<td class='rank'>{rank}</td>"
        f"<td class='login'>{_player_link(player['login'], lang, variant)}</td>"
        f"<td class='rating'>{player['rating']:.1f}</td>"
        f"<td>{games}</td>"
        f"<td>{player['wins']}</td>"
        f"<td>{player['draws']}</td>"
        f"<td>{player['losses']}</td>"
        f"<td>{win_rate}</td>"
        "</tr>"
    )


def _match(match: dict) -> str:
    flag = "" if match["status"] == "ok" else f" <span class='tag'>{html.escape(match['reason'])}</span>"
    return (
        "<tr>"
        f"<td>{html.escape(match['kind'])}</td>"
        f"<td>{html.escape(match.get('variant') or DEFAULT_VARIANT)}</td>"
        f"<td>{html.escape(match['challenger'])}</td>"
        f"<td>{html.escape(match['opponent'])}</td>"
        f"<td>{match['score']:.1f}</td>"
        f"<td>{html.escape(match['recorded_at'][:10])}{flag}</td>"
        "</tr>"
    )


def _tabs(current: str, lang: str) -> str:
    return "".join(
        f"<a href='{html.escape('/' + _query(lang, key))}'"
        f"{' class=\"on\"' if key == current else ''}>"
        f"{html.escape(VARIANT_LABELS.get(key, key))}</a>"
        for key in VARIANTS
    )


def _board_row(board: dict, current: str) -> str:
    games = board["games"] or 0
    win_rate = f"{board['wins'] / games * 100:.0f}%" if games else "-"
    label = html.escape(VARIANT_LABELS.get(board["variant"], board["variant"]))
    if board["variant"] == current:
        label = f"<strong>{label}</strong>"
    last_played = (board["last_played"] or "-")[:10]
    return (
        "<tr>"
        f"<td>{label}</td>"
        f"<td class='rating'>{board['rating']:.1f}</td>"
        f"<td>{board['rank']}</td>"
        f"<td>{games}</td>"
        f"<td>{board['wins']}</td>"
        f"<td>{board['draws']}</td>"
        f"<td>{board['losses']}</td>"
        f"<td>{win_rate}</td>"
        f"<td>{html.escape(last_played)}</td>"
        "</tr>"
    )


def _player_match(match: dict, login: str, lang: str) -> str:
    """A match row from one player's side: the other name, and their points."""
    opponent = match["opponent"] if match["challenger"] == login else match["challenger"]
    flag = "" if match["status"] == "ok" else f" <span class='tag'>{html.escape(match['reason'])}</span>"
    score = f"{match['points']:.1f}/{match['games']}" if match["games"] else "-"
    return (
        "<tr>"
        f"<td>{html.escape(match['kind'])}</td>"
        f"<td>{html.escape(match.get('variant') or DEFAULT_VARIANT)}</td>"
        f"<td class='login'>{_player_link(opponent, lang)}</td>"
        f"<td>{score}</td>"
        f"<td>{html.escape(match['recorded_at'][:10])}{flag}</td>"
        "</tr>"
    )


def _find_form(lang: str) -> str:
    """The search box; the language is carried so the redirect keeps it."""
    t = _text(lang)
    hidden = (
        ""
        if lang == DEFAULT_LANG
        else f"<input type='hidden' name='lang' value='{html.escape(lang)}'>"
    )
    return (
        "<form class='find' action='/player' method='get'>"
        f"{hidden}"
        f"<input name='login' placeholder='{html.escape(t['search_placeholder'])}'"
        f" aria-label='{html.escape(t['search_label'])}'"
        " autocomplete='off' spellcheck='false'>"
        f"<button type='submit'>{html.escape(t['find'])}</button>"
        "</form>"
    )


def render(variant: str, lang: str, players: list[dict], matches: list[dict]) -> str:
    t = _text(lang)
    rows = "".join(_row(p, i + 1, variant, lang) for i, p in enumerate(players)) or (
        f"<tr><td colspan='8' class='empty'>{html.escape(t['no_players'])}</td></tr>"
    )
    recent = "".join(_match(m) for m in matches) or (
        f"<tr><td colspan='6' class='empty'>{html.escape(t['no_matches'])}</td></tr>"
    )
    label = html.escape(VARIANT_LABELS.get(variant, variant))
    return PAGE.format(
        style=STYLE,
        t=t,
        lang_attr=t["html_lang"],
        rows=rows,
        recent=recent,
        tabs=_tabs(variant, lang),
        find=_find_form(lang),
        actions=_actions(lang, "/", variant),
        variant_label=label,
    )


def render_player(
    login: str, current: str, lang: str, boards: list[dict], matches: list[dict]
) -> str:
    t = _text(lang)
    rows = "".join(_board_row(board, current) for board in boards)
    recent = "".join(_player_match(match, login, lang) for match in matches) or (
        f"<tr><td colspan='5' class='empty'>{html.escape(t['no_matches'])}</td></tr>"
    )
    games = sum(board["games"] or 0 for board in boards)
    seen = min((b["first_seen"] for b in boards if b["first_seen"]), default="")
    summary = t["games_played"].format(games=games)
    if seen:
        summary += " &middot; " + t["first_seen"].format(date=html.escape(seen[:10]))
    return PLAYER_PAGE.format(
        style=STYLE,
        t=t,
        lang_attr=t["html_lang"],
        login=html.escape(login),
        summary=summary,
        boards=rows,
        recent=recent,
        find=_find_form(lang),
        back="/" + _query(lang),
        actions=_actions(lang, f"/player/{quote(login)}", current),
    )


def render_missing(login: str, lang: str) -> str:
    t = _text(lang)
    return MISSING_PAGE.format(
        style=STYLE,
        t=t,
        lang_attr=t["html_lang"],
        login=html.escape(login),
        summary=t["missing_sub"].format(login=html.escape(login)),
        find=_find_form(lang),
        back="/" + _query(lang),
        actions=_actions(lang, f"/player/{quote(login)}"),
    )


# Shared by every page, so the templates below are formatted rather than
# concatenated.  Kept as a plain string: braces in here survive .format().
STYLE = """
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  body {
    margin: 0; padding: 2.5rem 1.25rem;
    background: #0f1115; color: #e6e8ee;
    font: 15px/1.55 ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif;
  }
  .wrap { max-width: 960px; margin: 0 auto; }
  h1 { font-size: 1.5rem; margin: 0 0 .25rem; letter-spacing: -.01em; }
  .sub { color: #8b93a7; margin: 0 0 1.5rem; font-size: .9rem; }
  h2 { font-size: .8rem; text-transform: uppercase; letter-spacing: .12em;
       color: #8b93a7; margin: 2.5rem 0 .75rem; }
  table { width: 100%; border-collapse: collapse; font-variant-numeric: tabular-nums; }
  th { font-size: .72rem; text-transform: uppercase; letter-spacing: .08em;
       color: #8b93a7; text-align: right; padding: .5rem .6rem;
       border-bottom: 1px solid #232838; font-weight: 600; }
  th:nth-child(-n+2) { text-align: left; }
  td { padding: .55rem .6rem; border-bottom: 1px solid #191d27; text-align: right; }
  td:nth-child(-n+2) { text-align: left; }
  table.cards th:nth-child(-n+2), table.cards td:nth-child(-n+2) { text-align: right; }
  table.cards th:first-child, table.cards td:first-child { text-align: left; }
  tbody tr:hover { background: #151922; }
  .rank { color: #6b7385; width: 3ch; }
  .login { font-weight: 600; }
  .rating { color: #6ee7a8; font-weight: 600; }
  .tag { background: #2a2130; color: #d8a6c8; border-radius: 4px;
         padding: 0 .35rem; font-size: .72rem; }
  .empty { color: #6b7385; text-align: center; padding: 2rem; }
  a { color: #6ee7a8; text-decoration: none; }
  td a { color: inherit; border-bottom: 1px dotted #3a4152; }
  td a:hover { border-bottom-color: #6ee7a8; }
  .tabs { display: flex; flex-wrap: wrap; gap: .4rem; }
  .tabs a { color: #8b93a7; text-decoration: none; font-size: .85rem;
            padding: .3rem .7rem; border: 1px solid #232838; border-radius: 999px; }
  .tabs a:hover { color: #e6e8ee; border-color: #3a4152; }
  .tabs a.on { color: #0f1115; background: #6ee7a8; border-color: #6ee7a8;
               font-weight: 600; }
  .find { display: flex; gap: .45rem; margin: 0 0 2rem; }
  .find input { flex: 0 1 15rem; padding: .45rem .65rem; font: inherit;
                background: #151922; color: #e6e8ee;
                border: 1px solid #232838; border-radius: 6px; }
  .find input:focus { outline: none; border-color: #6ee7a8; }
  .find button { padding: .45rem .85rem; font: inherit; font-weight: 600;
                 color: #0f1115; background: #6ee7a8; border: 1px solid #6ee7a8;
                 border-radius: 6px; cursor: pointer; }
  .find button:hover { background: #8bf0bd; }
  .back { font-size: .85rem; margin: 0 0 1rem; }
  /* Two columns, not a wrapping flex row: a long subtitle (the English one is
     twice the width of the Chinese one) used to push the action group onto a
     second line, where space-between left it under the title instead of at the
     top right.  The title column shrinks and wraps; the buttons never move. */
  .top { display: grid; grid-template-columns: minmax(0, 1fr) auto;
         gap: .9rem 1.5rem; align-items: start;
         margin: 0 0 1.8rem; }
  .top .sub { margin: 0; }
  .actions { display: flex; flex-wrap: wrap; gap: .45rem; align-items: center;
             justify-content: flex-end; }
  @media (max-width: 640px) {
    .top { grid-template-columns: minmax(0, 1fr); }
    .actions { justify-content: flex-start; }
  }
  .actions .btn { display: inline-flex; align-items: center; gap: .35rem;
                  font-size: .8rem; color: #e6e8ee; padding: .35rem .7rem;
                  border: 1px solid #232838; border-radius: 6px; }
  .actions .btn:hover { color: #6ee7a8; border-color: #6ee7a8; }
  .actions .btn svg { width: 14px; height: 14px; flex: none; fill: currentColor; }
  .langs { display: inline-flex; border: 1px solid #232838; border-radius: 6px;
           overflow: hidden; }
  .langs a { font-size: .78rem; padding: .35rem .6rem; color: #8b93a7; }
  .langs a:hover { color: #e6e8ee; }
  .langs a.on { color: #0f1115; background: #6ee7a8; font-weight: 600; }
  .langs a.on:hover { color: #0f1115; }
"""


PAGE = """<!doctype html>
<html lang="{lang_attr}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{t[site]}</title>
<style>{style}</style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <div>
      <h1>{t[site]}</h1>
      <p class="sub">{t[sub]}</p>
    </div>
    <div class="actions">{actions}</div>
  </div>

  {find}

  <nav class="tabs">{tabs}</nav>

  <h2>{t[leaderboard]} &mdash; {variant_label}</h2>
  <table>
    <thead><tr>
      <th>#</th><th>{t[player]}</th><th>Elo</th><th>{t[games]}</th>
      <th>{t[wins]}</th><th>{t[draws]}</th><th>{t[losses]}</th><th>{t[win_rate]}</th>
    </tr></thead>
    <tbody>{rows}</tbody>
  </table>

  <h2>{t[recent]}</h2>
  <table>
    <thead><tr>
      <th>{t[kind]}</th><th>{t[board]}</th><th>{t[challenger]}</th><th>{t[opponent]}</th><th>{t[score]}</th><th>{t[date]}</th>
    </tr></thead>
    <tbody>{recent}</tbody>
  </table>
</div>
</body>
</html>
"""


PLAYER_PAGE = """<!doctype html>
<html lang="{lang_attr}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{login} &middot; {t[site]}</title>
<style>{style}</style>
</head>
<body>
<div class="wrap">
  <p class="back"><a href="{back}">{t[back]}</a></p>
  <div class="top">
    <div>
      <h1>{login}</h1>
      <p class="sub">{summary}</p>
    </div>
    <div class="actions">{actions}</div>
  </div>

  {find}

  <h2>{t[ladders]}</h2>
  <table class="cards">
    <thead><tr>
      <th>{t[board]}</th><th>Elo</th><th>{t[rank]}</th><th>{t[games]}</th>
      <th>{t[wins]}</th><th>{t[draws]}</th><th>{t[losses]}</th><th>{t[win_rate]}</th><th>{t[last_played]}</th>
    </tr></thead>
    <tbody>{boards}</tbody>
  </table>

  <h2>{t[recent]}</h2>
  <table>
    <thead><tr>
      <th>{t[kind]}</th><th>{t[board]}</th><th>{t[opponent]}</th><th>{t[score]}</th><th>{t[date]}</th>
    </tr></thead>
    <tbody>{recent}</tbody>
  </table>
</div>
</body>
</html>
"""


MISSING_PAGE = """<!doctype html>
<html lang="{lang_attr}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{t[missing_title]} &middot; {t[site]}</title>
<style>{style}</style>
</head>
<body>
<div class="wrap">
  <p class="back"><a href="{back}">{t[back]}</a></p>
  <div class="top">
    <div>
      <h1>{t[missing_title]}</h1>
      <p class="sub">{summary}</p>
    </div>
    <div class="actions">{actions}</div>
  </div>

  {find}
</div>
</body>
</html>
"""


def build_from_env() -> FastAPI:
    """Assemble the app from environment variables (the container entry point).

    Deliberately a factory rather than a module-level singleton: importing this
    module must not create a database file as a side effect.  Uvicorn is started
    with ``--factory``.
    """
    audience = os.environ.get("ARENA_OIDC_AUDIENCE", "gomoku-league")
    repository = os.environ.get("ARENA_REPOSITORY", "")
    workflow_files = tuple(
        name.strip()
        for name in os.environ.get("ARENA_WORKFLOW_FILES", ",".join(DEFAULT_WORKFLOW_FILES)).split(",")
        if name.strip()
    )
    oidc = None
    if repository:
        workflow_prefix = os.environ.get(
            "ARENA_WORKFLOW_PREFIX",
            f"{repository}/.github/workflows/",
        )
        oidc = GitHubOIDC(audience, repository, workflow_prefix, workflow_files)

    ref = os.environ.get("ARENA_REPO_REF", "main")
    token = os.environ.get("ARENA_GITHUB_TOKEN", "")
    github = None
    if token and repository:
        github = GitHubClient(
            token,
            repository,
            workflow_file=os.environ.get("ARENA_WORKFLOW_FILE", "arena.yml"),
            ref=ref,
        )

    # A missing variable used to disable a write path silently, with /healthz
    # still reporting success.  Say it once, at start-up, where the log is read.
    for name, value in (
        ("ARENA_REPOSITORY", repository),
        ("ARENA_GITHUB_TOKEN", token),
        ("ARENA_WEBHOOK_SECRET", os.environ.get("ARENA_WEBHOOK_SECRET", "")),
        ("ARENA_ADMIN_TOKEN", os.environ.get("ARENA_ADMIN_TOKEN", "")),
        ("ARENA_HMAC_KEY", os.environ.get("ARENA_HMAC_KEY", "")),
    ):
        if not value:
            logger.warning("%s is not set; the feature it guards is disabled", name)

    return create_app(
        db_path=os.environ.get("ARENA_DB", "arena.db"),
        oidc=oidc,
        hmac_secret=os.environ.get("ARENA_HMAC_KEY"),
        github=github,
        webhook_secret=os.environ.get("ARENA_WEBHOOK_SECRET"),
        admin_token=os.environ.get("ARENA_ADMIN_TOKEN"),
        default_branch=ref,
        snapshot_branch=os.environ.get("ARENA_SNAPSHOT_BRANCH", SNAPSHOT_BRANCH),
        repository=repository or None,
    )
