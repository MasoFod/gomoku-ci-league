"""Player process isolation.

Two modes:

``docker`` (used in CI)
    Every player runs in its own disposable container with no network, a
    read-only root filesystem, no Linux capabilities, a non-root uid, capped
    memory/PIDs/CPU/file descriptors and a 16 MiB tmpfs for scratch space.  This
    is the only mode that ever executes untrusted code in CI.

``local`` (developer machines)
    Runs the player with the current interpreter, isolated mode on, in a
    temporary directory that is deleted afterwards.  Convenient for iterating
    on a bot; never rely on it for safety.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass

# Pinned by digest.  A floating tag would let the interpreter change under
# players between a local run and a CI run, which breaks reproducibility.
DEFAULT_IMAGE = (
    "python:3.12-slim@sha256:"
    "5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"
)

CONTAINER_PREFIX = "gomoku-arena-"


@dataclass(frozen=True)
class PlayerSource:
    """A single-file player program, identified by its GitHub login."""

    label: str
    code: str


def docker_run_arguments(
    workdir: str, name: str, image: str = DEFAULT_IMAGE
) -> list[str]:
    """The full container invocation for one player.

    Kept as a pure function so the hardening flags can be asserted in tests
    without a Docker daemon.  ``-v`` parses on ``:`` and ``,``, so a temporary
    directory containing either would be split into extra fields and could mount
    something else entirely; the caller's ``TMPDIR`` decides that path.
    """
    if ":" in workdir or "," in workdir:
        raise ValueError(f"temporary directory is not safe to mount: {workdir!r}")
    return [
        "docker", "run", "--rm", "-i",
        "--name", name,
        # No network at all: a player cannot fetch, exfiltrate or attack.
        "--network", "none",
        # Resource ceiling: memory, processes, CPU, file descriptors.
        "--memory", "256m",
        "--memory-swap", "256m",
        "--pids-limit", "64",
        "--cpus", "1",
        "--ulimit", "nofile=256:256",
        # A tiny init reaps orphans, so a player cannot leave stragglers behind
        # for the lifetime of the container.
        "--init",
        # Least privilege: no capabilities, no setuid escalation, read-only root.
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--read-only",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
        # Never root inside the container.
        "--user", "65534:65534",
        "-e", "HOME=/tmp",
        "-e", "PYTHONDONTWRITEBYTECODE=1",
        # The program is mounted read-only and is the only thing visible.
        "-v", f"{workdir}:/player:ro",
        "-w", "/player",
        image,
        "python", "-I", "-B", "/player/main.py",
    ]


class Sandbox:
    def __init__(self, mode: str = "docker", image: str = DEFAULT_IMAGE) -> None:
        if mode not in ("docker", "local"):
            raise ValueError(f"unknown sandbox mode: {mode}")
        self.mode = mode
        self.image = image
        self._root = tempfile.mkdtemp(prefix="arena-")
        # mkdtemp is 0700; the container runs as an unprivileged uid and must be
        # able to traverse down to the mounted work directory.
        os.chmod(self._root, 0o755)
        self._containers: set[str] = set()
        self._by_proc: dict[subprocess.Popen, str] = {}
        self._workdirs: dict[subprocess.Popen, str] = {}

    def __enter__(self) -> "Sandbox":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def close(self) -> None:
        """Remove leftover containers, then the temporary tree.

        Killing the ``docker run`` client does not necessarily stop the
        container, so timed-out games are reaped explicitly here and, per game,
        in :meth:`release`.  Local-mode processes get the same treatment: without
        it, an exception path that missed ``release`` leaves an orphan whose
        working directory is deleted underneath it.
        """
        if self.mode == "docker":
            for name in tuple(self._containers):
                subprocess.run(
                    ["docker", "rm", "-f", name],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
        for proc in tuple(self._workdirs):
            if proc.poll() is None:
                proc.kill()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
        self._containers.clear()
        self._by_proc.clear()
        self._workdirs.clear()
        shutil.rmtree(self._root, ignore_errors=True)

    def spawn(self, player: PlayerSource) -> subprocess.Popen:
        workdir = tempfile.mkdtemp(dir=self._root)
        entry = os.path.join(workdir, "main.py")
        with open(entry, "w", encoding="utf-8") as fh:
            fh.write(player.code)
        os.chmod(workdir, 0o755)
        os.chmod(entry, 0o644)

        name = None
        if self.mode == "docker":
            name = f"{CONTAINER_PREFIX}{uuid.uuid4().hex[:12]}"
            self._containers.add(name)
            cmd = docker_run_arguments(workdir, name, self.image)
            cwd = None
        else:
            cmd = [sys.executable, "-I", "-B", entry]
            cwd = workdir

        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                # Captured rather than discarded: the referee keeps the last few
                # hundred characters so a player can see its own traceback in the
                # pull request comment.  A reader thread bounds the memory.
                stderr=subprocess.PIPE,
                cwd=cwd,
                text=True,
                bufsize=1,
            )
        except OSError:
            # Nothing was started, so nothing will ever call release() for it.
            if name is not None:
                self._containers.discard(name)
            shutil.rmtree(workdir, ignore_errors=True)
            raise

        if name is not None:
            self._by_proc[proc] = name
        self._workdirs[proc] = workdir
        return proc

    def release(self, proc: subprocess.Popen) -> None:
        """Stop and remove the sandbox behind ``proc`` right away.

        A player that ignores EOF keeps its container alive after the ``docker
        run`` client is killed, and every such container holds a full CPU.  In a
        round robin that is enough to starve the rest of the tournament into
        timeouts, so reaping is per game, not per series.
        """
        name = self._by_proc.pop(proc, None)
        if name is not None:
            self._containers.discard(name)
            subprocess.run(
                ["docker", "rm", "-f", name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        if proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                pass
        # One directory per game per player: a 28-pair round robin is a hundred
        # of them, and nothing else ever collects them before close().
        workdir = self._workdirs.pop(proc, None)
        if workdir is not None:
            shutil.rmtree(workdir, ignore_errors=True)
