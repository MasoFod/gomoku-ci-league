"""SQLite persistence for match results and ratings.

The match log is the source of truth: ratings are a fold over it, so the whole
table can be recomputed if a scoring bug is ever found.  Writes happen inside a
single transaction per result, which also makes duplicate submissions harmless.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from server.elo import DEFAULT_RATING, apply_series

# Mirrors arena.variants in the public tree.  The two trees are deployed
# separately, so the board list is repeated rather than imported across the
# boundary; a variant the league adds must be added in both places.
VARIANTS = ("main", "big", "renju", "big_renju")
DEFAULT_VARIANT = "main"

# Position on a ladder, computed the way leaderboard() sorts it: the higher
# rating wins, and the player with more games breaks a tie.  Written once rather
# than twice because the two callers must never disagree about a rank.
_RANK_SQL = (
    "(SELECT COUNT(*) FROM players q WHERE q.variant = p.variant"
    " AND (q.rating > p.rating OR (q.rating = p.rating AND q.games > p.games)))"
)

DAILY_PR_LIMIT = 3
# Limits on the *cost* side, not just on what ends up in the ratings.  Without
# these a single account could reopen the same pull request all day and start an
# unbounded number of match jobs; the scored-result cap would never notice,
# because nothing ever gets scored.
DAILY_DISPATCH_LIMIT = 6
MAX_DISPATCHES_PER_HEAD = 2

SCHEMA = """
-- One row per (player, variant): the rating pools are independent, because a
-- 20x20 round robin and a 15x15 renju ladder measure different things.
CREATE TABLE IF NOT EXISTS players (
    login       TEXT NOT NULL,
    variant     TEXT NOT NULL DEFAULT 'main',
    rating      REAL NOT NULL,
    games       INTEGER NOT NULL DEFAULT 0,
    wins        INTEGER NOT NULL DEFAULT 0,
    draws       INTEGER NOT NULL DEFAULT 0,
    losses      INTEGER NOT NULL DEFAULT 0,
    first_seen  TEXT NOT NULL,
    last_played TEXT,
    PRIMARY KEY (login, variant)
);

CREATE TABLE IF NOT EXISTS matches (
    match_key   TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    variant     TEXT NOT NULL DEFAULT 'main',
    pr_number   INTEGER,
    challenger  TEXT NOT NULL,
    opponent    TEXT NOT NULL,
    score       REAL NOT NULL,
    games_json  TEXT NOT NULL,
    commit_sha  TEXT,
    status      TEXT NOT NULL,
    reason      TEXT NOT NULL,
    scored      INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT,
    recorded_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_matches_challenger_day
    ON matches (challenger, kind, scored, recorded_at);

-- Both the leaderboard page and /api/matches sort by this column.
CREATE INDEX IF NOT EXISTS idx_matches_recorded_at
    ON matches (recorded_at);

CREATE TABLE IF NOT EXISTS rating_changes (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    match_key    TEXT NOT NULL REFERENCES matches (match_key),
    login        TEXT NOT NULL,
    rating_before REAL NOT NULL,
    rating_after  REAL NOT NULL
);

-- One row per webhook delivery the server decided to act on.  The unique
-- delivery_id makes GitHub's at-least-once redelivery harmless.
CREATE TABLE IF NOT EXISTS dispatches (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    delivery_id  TEXT UNIQUE,
    pr_number    INTEGER NOT NULL,
    head_sha     TEXT,
    action       TEXT,
    author       TEXT,
    status       TEXT NOT NULL,
    reason       TEXT,
    created_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_dispatches_pr ON dispatches (pr_number, head_sha);
"""


class DuplicateMatch(Exception):
    """The same match_key was submitted twice."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def challenger_score(game: dict, challenger: str) -> float:
    """Convert one recorded game into the challenger's score.

    ``winner`` is a side (``black``/``white``), so it is mapped back to a login
    through the game's own colours.  A row written by an older or hand-edited
    client may hold something else; it is scored as a loss rather than raising,
    because one bad row used to break every player page.
    """
    winner = game.get("winner")
    if winner is None:
        return 0.5
    if not isinstance(winner, str) or winner not in ("black", "white"):
        return 0.0
    side = game.get(winner)
    return 1.0 if side == challenger else 0.0


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self._local = threading.local()
        self._init_lock = threading.Lock()
        self._initialised = False
        self.connect()

    def connect(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            # isolation_level=None turns off the implicit transaction the driver
            # would otherwise open before the first write.  Every multi-statement
            # write here starts its own explicit transaction, so the lock is taken
            # when it is asked for rather than halfway through a decision.
            conn = sqlite3.connect(
                self.path, check_same_thread=False, timeout=10, isolation_level=None
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            # The match log is the only source of truth; WAL's default NORMAL
            # can drop the last commits on a power loss.
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
        with self._init_lock:
            if not self._initialised:
                conn.executescript(SCHEMA)
                self._migrate(conn)
                conn.commit()
                self._initialised = True
        return conn

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """Bring a database written by an older build up to the current schema."""
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(dispatches)")}
        if "author" not in columns:
            # Every pre-existing row keeps a NULL author and is therefore exempt
            # from the per-author quota, which is the safe direction: it can only
            # ever be more permissive for history, never retroactively blocking.
            conn.execute("ALTER TABLE dispatches ADD COLUMN author TEXT")

        columns = {row["name"] for row in conn.execute("PRAGMA table_info(matches)")}
        if "variant" not in columns:
            # Every match played before the league had more than one board was a
            # 15x15 free-style game, so 'main' is the honest value for history.
            conn.execute(
                "ALTER TABLE matches ADD COLUMN variant TEXT NOT NULL DEFAULT 'main'"
            )

        columns = {row["name"] for row in conn.execute("PRAGMA table_info(players)")}
        if "variant" not in columns:
            # The primary key has to grow a column, which SQLite only supports by
            # rebuilding the table.  Existing ratings become the 'main' pool.
            conn.execute(
                "CREATE TABLE players_by_variant ("
                " login TEXT NOT NULL,"
                " variant TEXT NOT NULL DEFAULT 'main',"
                " rating REAL NOT NULL,"
                " games INTEGER NOT NULL DEFAULT 0,"
                " wins INTEGER NOT NULL DEFAULT 0,"
                " draws INTEGER NOT NULL DEFAULT 0,"
                " losses INTEGER NOT NULL DEFAULT 0,"
                " first_seen TEXT NOT NULL,"
                " last_played TEXT,"
                " PRIMARY KEY (login, variant))"
            )
            conn.execute(
                "INSERT INTO players_by_variant (login, variant, rating, games, wins,"
                " draws, losses, first_seen, last_played)"
                " SELECT login, 'main', rating, games, wins, draws, losses,"
                " first_seen, last_played FROM players"
            )
            conn.execute("DROP TABLE players")
            conn.execute("ALTER TABLE players_by_variant RENAME TO players")

    # ---------------------------------------------------------------- queries

    def leaderboard(self, limit: int = 100, variant: str = DEFAULT_VARIANT) -> list[dict]:
        rows = self.connect().execute(
            "SELECT login, variant, rating, games, wins, draws, losses, last_played "
            "FROM players WHERE variant = ? ORDER BY rating DESC, games DESC LIMIT ?",
            (variant, limit),
        )
        return [dict(row) for row in rows]

    def recent_matches(self, limit: int = 20, variant: str | None = None) -> list[dict]:
        conn = self.connect()
        if variant is None:
            rows = conn.execute(
                "SELECT match_key, kind, variant, challenger, opponent, score, status,"
                " reason, recorded_at FROM matches ORDER BY recorded_at DESC LIMIT ?",
                (limit,),
            )
        else:
            rows = conn.execute(
                "SELECT match_key, kind, variant, challenger, opponent, score, status,"
                " reason, recorded_at FROM matches WHERE variant = ?"
                " ORDER BY recorded_at DESC LIMIT ?",
                (variant, limit),
            )
        return [dict(row) for row in rows]

    def fewest_games(self, limit: int = 8, variant: str = DEFAULT_VARIANT) -> list[str]:
        """Playoff roster: registered players with the thinnest record."""
        rows = self.connect().execute(
            "SELECT login FROM players WHERE variant = ?"
            " ORDER BY games ASC, rating ASC LIMIT ?",
            (variant, limit),
        )
        return [row["login"] for row in rows]

    def player(self, login: str, variant: str = DEFAULT_VARIANT) -> dict | None:
        """One player's record on one ladder, with the position it earns."""
        row = self.connect().execute(
            "SELECT p.login, p.variant, p.rating, p.games, p.wins, p.draws, p.losses,"
            f" p.first_seen, p.last_played, {_RANK_SQL} AS ahead"
            " FROM players p WHERE p.login = ? AND p.variant = ?",
            (login, variant),
        ).fetchone()
        if row is None:
            return None
        player = dict(row)
        player["rank"] = int(player.pop("ahead")) + 1
        return player

    def player_boards(self, login: str) -> list[dict]:
        """Every ladder this login has played on; empty for an unknown player."""
        rows = self.connect().execute(
            "SELECT p.login, p.variant, p.rating, p.games, p.wins, p.draws, p.losses,"
            f" p.first_seen, p.last_played, {_RANK_SQL} AS ahead"
            " FROM players p WHERE p.login = ? ORDER BY p.variant",
            (login,),
        )
        boards = []
        for row in rows:
            board = dict(row)
            board["rank"] = int(board.pop("ahead")) + 1
            boards.append(board)
        return boards

    def player_matches(
        self, login: str, limit: int = 20, variant: str | None = None
    ) -> list[dict]:
        """Matches this login was part of, scored from that player's side.

        The stored ``score`` is always the challenger's, so it cannot be shown
        as-is next to an opponent.  The per-game log is replayed here instead:
        the caller gets the points the named player collected and how many games
        they came from, which reads the same either side of the board.
        """
        conn = self.connect()
        sql = (
            "SELECT match_key, kind, variant, pr_number, challenger, opponent,"
            " games_json, status, reason, recorded_at FROM matches"
            " WHERE (challenger = ? OR opponent = ?)"
        )
        params: list = [login, login]
        if variant is not None:
            sql += " AND variant = ?"
            params.append(variant)
        sql += " ORDER BY recorded_at DESC LIMIT ?"
        params.append(min(max(limit, 1), 200))

        matches = []
        for row in conn.execute(sql, params):
            match = dict(row)
            try:
                games = json.loads(match.pop("games_json") or "[]")
            except ValueError:
                # One malformed row must not turn a player page into a permanent
                # 500; the match is still shown, just without a per-game score.
                games = []
            if not isinstance(games, list):
                games = []
            points = [
                challenger_score(game, match["challenger"])
                for game in games
                if isinstance(game, dict)
            ]
            if match["challenger"] != login:
                points = [1.0 - point for point in points]
            match["games"] = len(points)
            match["points"] = sum(points)
            matches.append(match)
        return matches

    # ------------------------------------------------------------- dispatch log

    def delivery_seen(self, delivery_id: str) -> bool:
        if not delivery_id:
            return False
        row = self.connect().execute(
            "SELECT 1 FROM dispatches WHERE delivery_id = ?", (delivery_id,)
        ).fetchone()
        return row is not None

    def record_dispatch(
        self,
        delivery_id: str,
        pr_number: int,
        head_sha: str | None,
        action: str,
        status: str,
        reason: str,
        author: str | None = None,
    ) -> None:
        conn = self.connect()
        with conn:
            # OR IGNORE makes GitHub's redelivery of the same delivery id a no-op
            # instead of an error; the first decision wins.
            conn.execute(
                "INSERT OR IGNORE INTO dispatches (delivery_id, pr_number, head_sha,"
                " action, author, status, reason, created_at) VALUES (?,?,?,?,?,?,?,?)",
                (
                    delivery_id or None,
                    pr_number,
                    head_sha,
                    action,
                    author,
                    status,
                    reason,
                    _now(),
                ),
            )

    def dispatch_count(self, pr_number: int, head_sha: str | None) -> int:
        """How many times this exact commit was sent to the match workflow."""
        if not head_sha:
            return 0
        row = self.connect().execute(
            "SELECT COUNT(*) FROM dispatches WHERE pr_number = ? AND head_sha = ?"
            " AND status = 'dispatched'",
            (pr_number, head_sha),
        ).fetchone()
        return int(row[0])

    def dispatches_today(self, author: str | None) -> int:
        """Match jobs this author caused today, whatever their outcome."""
        if not author:
            return 0
        row = self.connect().execute(
            "SELECT COUNT(*) FROM dispatches WHERE author = ? AND status = 'dispatched'"
            " AND substr(created_at, 1, 10) = ?",
            (author, _now()[:10]),
        ).fetchone()
        return int(row[0])

    def recent_dispatches(self, limit: int = 20) -> list[dict]:
        rows = self.connect().execute(
            "SELECT delivery_id, pr_number, head_sha, action, status, reason,"
            " created_at FROM dispatches ORDER BY id DESC LIMIT ?",
            (min(max(limit, 1), 200),),
        )
        return [dict(row) for row in rows]

    # ---------------------------------------------------------------- writes

    def record(self, payload: dict) -> dict:
        """Persist one match and return a summary of what was applied.

        A key that has already settled (``scored``) is immutable.  A key whose
        earlier attempt never settled may be replaced by a scorable result, so
        a sandbox timeout can be replayed without changing the match key.
        """
        key = payload["match_key"]
        challenger = payload["challenger"]
        variant = payload.get("variant", DEFAULT_VARIANT)
        status = payload.get("status", "ok")
        games = payload.get("games") or []
        now = _now()

        conn = self.connect()
        # IMMEDIATE takes the write lock before the first read.  The duplicate
        # check, the daily quota and the insert are one decision, and a deferred
        # transaction lets two concurrent submitters both read "nothing here"
        # before either of them writes -- which produced a 500 from the primary
        # key or a quota bypass, depending on which one lost.
        conn.execute("BEGIN IMMEDIATE")
        try:
            summary = self._record_locked(
                conn, payload, key, challenger, variant, status, games, now
            )
        except sqlite3.IntegrityError as exc:
            conn.rollback()
            raise DuplicateMatch(key) from exc
        except BaseException:
            conn.rollback()
            raise
        conn.commit()
        return summary

    def _record_locked(
        self,
        conn: sqlite3.Connection,
        payload: dict,
        key: str,
        challenger: str,
        variant: str,
        status: str,
        games: list,
        now: str,
    ) -> dict:
        existing = conn.execute(
            "SELECT scored FROM matches WHERE match_key = ?", (key,)
        ).fetchone()
        if existing is not None and existing["scored"]:
            raise DuplicateMatch(key)

        scored, reason = self._admission(conn, payload, status, games)

        if existing is not None and not scored:
            # A previous attempt at this key never settled -- for example the
            # sandbox failed to start.  Only a result that can score may
            # replace it, so a repeat failure stays idempotent.
            raise DuplicateMatch(key)

        row = (
            payload.get("kind", "daily"),
            variant,
            payload.get("pr_number"),
            challenger,
            payload["opponent"],
            float(payload.get("score", 0.0)),
            json.dumps(games, ensure_ascii=False),
            payload.get("commit"),
            status,
            reason,
            int(scored),
            payload.get("created_at"),
            now,
        )
        if existing is None:
            # The match row goes in first: rating_changes references it.
            conn.execute(
                "INSERT INTO matches (match_key, kind, variant, pr_number,"
                " challenger, opponent, score, games_json, commit_sha, status,"
                " reason, scored, created_at, recorded_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (key, *row),
            )
        else:
            # Retry of an unsettled match: keep its key, replace the outcome.
            conn.execute(
                "UPDATE matches SET kind = ?, variant = ?, pr_number = ?,"
                " challenger = ?, opponent = ?, score = ?, games_json = ?,"
                " commit_sha = ?, status = ?, reason = ?, scored = ?,"
                " created_at = ?, recorded_at = ? WHERE match_key = ?",
                (*row, key),
            )

        ratings_before: dict[str, float] = {}
        ratings_after: dict[str, float] = {}
        if scored:
            ratings_before, ratings_after = self._apply_elo(
                conn, key, variant, challenger, payload["opponent"], games, now
            )

        return {
            "accepted": True,
            "scored": bool(scored),
            "reason": reason,
            "ratings_before": ratings_before,
            "ratings_after": ratings_after,
        }

    def _admission(
        self, conn: sqlite3.Connection, payload: dict, status: str, games: list
    ) -> tuple[bool, str]:
        if status != "ok" or not games:
            return False, "not_ok"
        if payload.get("kind", "daily") != "daily":
            return True, "ok"

        challenger = payload["challenger"]
        variant = payload.get("variant", DEFAULT_VARIANT)
        pr_number = payload.get("pr_number")
        if pr_number is not None:
            # Keyed on the variant as well: one pull request may legitimately
            # produce one match per board, and only a repeat on the same board
            # is a duplicate.
            already = conn.execute(
                "SELECT 1 FROM matches WHERE challenger = ? AND kind = 'daily'"
                " AND pr_number = ? AND variant = ? AND scored = 1",
                (challenger, pr_number, variant),
            ).fetchone()
            if already:
                return False, "duplicate_pr"

        day = _now()[:10]
        used = conn.execute(
            "SELECT COUNT(DISTINCT pr_number) FROM matches WHERE challenger = ?"
            " AND kind = 'daily' AND scored = 1 AND substr(recorded_at, 1, 10) = ?",
            (challenger, day),
        ).fetchone()[0]
        if used >= DAILY_PR_LIMIT:
            return False, "daily_cap"
        return True, "ok"

    def _apply_elo(
        self,
        conn: sqlite3.Connection,
        key: str,
        variant: str,
        challenger: str,
        opponent: str,
        games: list,
        now: str,
    ) -> tuple[dict[str, float], dict[str, float]]:
        before = {
            challenger: self._ensure_player(conn, challenger, variant, now),
            opponent: self._ensure_player(conn, opponent, variant, now),
        }
        scores = [challenger_score(game, challenger) for game in games]
        after_a, after_b, _ = apply_series(
            before[challenger], before[opponent], scores
        )

        wins = sum(1 for s in scores if s == 1.0)
        draws = sum(1 for s in scores if s == 0.5)
        losses = sum(1 for s in scores if s == 0.0)

        for login, rating, won, drawn, lost in (
            (challenger, after_a, wins, draws, losses),
            (opponent, after_b, losses, draws, wins),
        ):
            conn.execute(
                "UPDATE players SET rating = ?, games = games + ?, wins = wins + ?,"
                " draws = draws + ?, losses = losses + ?, last_played = ?"
                " WHERE login = ? AND variant = ?",
                (rating, len(scores), won, drawn, lost, now, login, variant),
            )

        # Per-game deltas are reproducible from the stored match log; only the
        # net change per player is kept to keep the audit trail small.
        for login in (challenger, opponent):
            conn.execute(
                "INSERT INTO rating_changes (match_key, login, rating_before,"
                " rating_after) VALUES (?,?,?,?)",
                (key, login, before[login], {challenger: after_a, opponent: after_b}[login]),
            )
        return before, {challenger: after_a, opponent: after_b}

    @staticmethod
    def _ensure_player(
        conn: sqlite3.Connection, login: str, variant: str, now: str
    ) -> float:
        conn.execute(
            "INSERT INTO players (login, variant, rating, first_seen, last_played)"
            " VALUES (?,?,?,?,?) ON CONFLICT(login, variant) DO NOTHING",
            (login, variant, DEFAULT_RATING, now, now),
        )
        row = conn.execute(
            "SELECT rating FROM players WHERE login = ? AND variant = ?",
            (login, variant),
        ).fetchone()
        return float(row["rating"])
