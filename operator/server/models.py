"""Request models for the result endpoint.

FastAPI's automatic body parsing is deliberately not used here: the body is read
through :func:`server.app.read_body_capped` so the size limit is enforced before
anything is buffered, and only then is the parsed document handed to these
models.  Validating at the HTTP boundary keeps ``Database.record`` taking plain
dicts, which is also what the unit tests feed it directly.

Unknown keys are ignored on purpose.  ``arena.daily`` sends ``schema``,
``errors``, ``warnings``, ``base_sha`` and ``first_color`` for the pull request
comment; none of them is stored, and refusing them would break a payload the
league itself produces.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

# Mirrors server.db.VARIANTS.  Kept here as well so the model can reject an
# obviously wrong board before the route does; the route still owns the error
# message that lists the choices.
VARIANT_KEYS = ("main", "big", "renju", "big_renju")

LOGIN = Field(min_length=1, max_length=100)


class Move(BaseModel):
    """One stone.  ``color`` is optional: older payloads omit it."""

    model_config = ConfigDict(extra="ignore")

    x: int
    y: int
    color: str | None = None


class Game(BaseModel):
    """One game of a series, in the shape ``arena.referee.GameResult.to_dict``."""

    model_config = ConfigDict(extra="ignore")

    black: str = Field(min_length=1, max_length=100)
    white: str = Field(min_length=1, max_length=100)
    # The winner is a side, not a login: the server maps it back to a player
    # through ``black``/``white``.  Anything else used to be scored as a loss for
    # the challenger without saying so.
    winner: Literal["black", "white"] | None = None
    reason: str = Field(default="", max_length=64)
    variant: str = Field(default="", max_length=32)
    duration_ms: int = 0
    opening: list[Move] = Field(default_factory=list)
    moves: list[Move] = Field(default_factory=list)
    # Only present when a player wrote something to stderr.  Diagnostic, kept
    # bounded by the referee before it ever reaches here.
    stderr: dict[str, str] | None = None


class ResultPayload(BaseModel):
    """One match result as posted to ``POST /api/results``."""

    model_config = ConfigDict(extra="ignore")

    match_key: str = Field(min_length=1, max_length=512)
    challenger: str = LOGIN
    opponent: str = LOGIN
    status: str = Field(min_length=1, max_length=64)
    kind: str = Field(default="daily", max_length=32)
    variant: str = Field(default="main", max_length=32)
    pr_number: int | None = None
    score: float = 0.0
    commit: str | None = Field(default=None, max_length=100)
    created_at: str | None = Field(default=None, max_length=64)
    games: list[Game] = Field(default_factory=list)

    @model_validator(mode="after")
    def _players_differ(self) -> "ResultPayload":
        # A self-match collapses ``ratings_before`` into one entry and then
        # updates the same row twice, which doubles its game count and corrupts
        # the record the playoff roster is chosen from.
        if self.challenger.lower() == self.opponent.lower():
            raise ValueError("challenger and opponent must be different players")
        return self
