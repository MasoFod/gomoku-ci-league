# Gomoku CI League

English | [简体中文](README.md)

Submit a Gomoku program through a pull request. CI arranges the matches and updates the Elo leaderboard, and the PR is squash-merged automatically once every variant passes.

Leaderboard and match records: <https://gomokuleague.dpdns.org>

## Variants

| Entry file | Board | Rules |
| --- | --- | --- |
| `main.py` | 15×15 | free-style |
| `big.py` | 20×20 | free-style |
| `renju.py` | 15×15 | Renju |
| `big_renju.py` | 20×20 | Renju |

The four variants are independent: you may enter one, several, or all of them, and each keeps its own Elo rating.

## Taking part

1. Fork this repository.
2. Create `players/<your GitHub login>/`. The directory name must exactly match the PR author's login (case-sensitive).
3. Start from `players/example-bot/main.py` and save your program as an entry file from the table above.
4. Test it locally (see [Local testing](#local-testing)).
5. Open a PR against the default branch and wait for the report. A PR should only touch files under `players/<your login>/`.

Draft PRs are not played until they are marked ready for review. Once a match is dispatched:

- the submission is statically validated (your code is not executed);
- an opponent is drawn by Elo; each variant of a PR is drawn only once, so later pushes do not reroll the opponent;
- 10 games are played for every changed variant;
- the report for each variant is posted as a PR comment;
- if every variant passes, the PR is squash-merged automatically.

Quotas: each commit is dispatched at most twice; each author gets at most 6 dispatches and at most 3 scored PRs per day. A board that already scored cannot score again, so a multi-board pull request can be fixed one entry at a time.

## Program requirements

- A single Python 3 file, standard library only, running on a digest-pinned `python:3.12-slim`.
- At most 64 KiB, UTF-8 encoded.
- Only the entry files listed above may exist under `players/<login>/`; no other files.
- A fresh process is started for every game, so do not rely on cross-game state. `stderr` never affects the outcome, but the last 800 characters of each game are quoted in the pull request comment, which is the easiest way to debug.
- Forbidden imports: `ctypes`, `subprocess`, `socket`, `multiprocessing`, `shutil`, `pty`, `importlib`.
- Forbidden calls: `eval`, `exec`, `compile`, `__import__`, `open`, `input`, `breakpoint` (including their `builtins.*` spellings), and `os.system`, `os.popen`, `os.fork`, `os.exec*`, `os.spawn*`, `os.kill`, `os.remove`, `os.unlink`, `os.rmdir`, `os.mkdir`, `os.chmod`, `os.chown`, `os.setuid`, `os.setgid`, `os.chroot`, `os.putenv`, `os.open`, `os.rename`, `os.replace`, `os.symlink`, `os.truncate`, `os.dup2`, `io.open`. Aliased imports such as `from os import system` are resolved too.
- That list only keeps obvious escape tools away from the sandbox; the container is what actually enforces isolation. Do not rely on the list being exhaustive.
- Sandbox limits: no network, read-only root filesystem, non-root, no capabilities, 256 MB memory, 64 PIDs, 1 CPU.

## Protocol

Your program talks to the referee over stdin/stdout, one line per exchange, UTF-8 encoded:

```text
referee -> program   start <black|white> <size> <free|renju>
referee -> program   opening x1 y1 x2 y2 ...    # stones the referee has placed, black first; just "opening" when there are none
referee -> program   -1 -1                      # you are to move and no opponent move is unseen
referee -> program   <x> <y>                    # the opponent's latest move
program -> referee   <x> <y>                    # your move, 0-indexed, origin at the top-left
referee -> program   EOF                        # the game is over
```

- Black moves first, and coordinates range over `0..size-1`.
- Each reply must be exactly two decimal integers, at most 4096 bytes per line.
- See the module docs in `arena/protocol.py` for the full details.

## Time limits and forfeits

- 1 second per move; each player also has a 30-second thinking bank charged only on their own turns. Running out loses.
- Each player's first move gets a 5-second window (including container startup). A first-move timeout counts as an infrastructure failure, and the game is replayed and not scored.
- An illegal move, a timeout, malformed or overlong output, or exiting or closing stdout early loses immediately.

## Game rules

- Free-style: five or more in a row wins for either colour; a full board with no winner is a draw.
- Renju: Black wins with exactly five. An overline (six or more), a double-four, or a double-three is forbidden for Black and loses immediately. White wins with five or more, overline included.
- The forbidden-move test follows the RIF recursion: a three only counts when one more stone would turn it into an open four *and that stone is itself legal*, so a false three whose continuation runs through a double three or a double four does not count towards a double three. Fours need no recursion — the stone that completes one always makes five, and a five is never forbidden.
- Every game starts from a short referee-placed opening (two or four stones), so both players see the same position before either moves. Each opening is used once per series; the book is reshuffled only when a series is longer than it.
- 10 games per variant, with colours alternating; each pair of consecutive games shares an opening and swaps colours.

## Local testing

Run these from the repository root:

```bash
python3 -m arena.local players/example-bot/main.py players/MasoFod/main.py --games 4
python3 -m arena.local players/MasoFod/big.py players/example-bot/main.py --variant big --mode docker
python3 -m unittest discover -s tests
```

`arena.local` runs players with your local interpreter by default; add `--mode docker` to use the same sandbox as CI. `--seed` fixes the opening draw so a series can be replayed.

## Repository layout

```text
arena/     referee, board, protocol, sandbox, validation and CLI entry points
players/   all submitted programs
operator/  league server (FastAPI + SQLite, see operator/README.md)
tests/     unit tests
```

## Friend links

- [Linux.do](https://linux.do)
