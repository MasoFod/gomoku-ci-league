"""Static gate for pull requests that add or update a player.

This module must never execute submitted code: it only looks at paths, sizes,
byte content and the parsed AST.  It runs in an unprivileged job, so a bug here
costs a bad merge, not a leaked secret.

    python -m arena.validate --author alice --changed-files changed.txt
    python -m arena.validate --author alice --file players/alice/big.py

A player directory may hold one entry file per variant -- ``main.py``,
``big.py``, ``renju.py`` and ``big_renju.py`` -- of which any subset is allowed.
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path, PurePosixPath

from arena.variants import ENTRIES, VARIANTS, Variant

MAX_BYTES = 64 * 1024
ROOT = "players"
ENTRY = "main.py"


class Rejection(Exception):
    """A single reason the pull request cannot be accepted."""


def _ensure_layout(relative: str, author: str) -> None:
    path = PurePosixPath(relative)
    if path.is_absolute() or ".." in path.parts:
        raise Rejection(f"{relative}: path traversal is not allowed")
    if len(path.parts) != 3:
        raise Rejection(
            f"{relative}: expected {ROOT}/<you>/<entry>.py and nothing else"
        )
    if path.parts[0] != ROOT:
        raise Rejection(f"{relative}: players are only accepted under {ROOT}/")
    if path.parts[1] != author:
        # Exact match, not case-insensitive: otherwise one account could end up
        # owning both players/alice and players/Alice and farm two ratings.
        raise Rejection(
            f"{relative}: directory must be exactly your GitHub login ({author})"
        )
    if path.parts[2].lower() not in {entry.lower() for entry in ENTRIES}:
        raise Rejection(
            f"{relative}: the accepted file names are {', '.join(ENTRIES)}"
        )


# Static deny-lists.  These are noise reduction, not a security boundary: the
# container is what actually stops a hostile program.  They exist so that a
# submission reaching for obvious escape tools is rejected before it runs, with
# a message the author can act on.
FORBIDDEN_MODULES = {
    "ctypes",
    "subprocess",
    "socket",
    "multiprocessing",
    "shutil",
    "pty",
    # ``importlib`` reaches the modules above at runtime, and ``builtins``
    # re-exports the forbidden builtins under a different name.
    "importlib",
}

FORBIDDEN_BUILTINS = {
    "eval",
    "exec",
    "compile",
    "__import__",
    "open",
    "input",
    "breakpoint",
}

FORBIDDEN_CALL_PREFIXES = (
    "os.system",
    "os.popen",
    "os.fork",
    "os.exec",
    "os.spawn",
    "os.kill",
    "os.remove",
    "os.unlink",
    "os.rmdir",
    "os.mkdir",
    "os.chmod",
    "os.chown",
    "os.setuid",
    "os.setgid",
    "os.chroot",
    "os.putenv",
    "os.open",
    "os.rename",
    "os.replace",
    "os.symlink",
    "os.truncate",
    "os.dup2",
    "io.open",
    # ``builtins`` is not banned as a module (``builtins.print`` is harmless),
    # but the names it re-exports are the same escape hatches under a new path.
    "builtins.eval",
    "builtins.exec",
    "builtins.compile",
    "builtins.__import__",
    "builtins.open",
    "builtins.input",
    "builtins.breakpoint",
)


def _import_aliases(tree: ast.AST) -> dict[str, str]:
    """Map a local name to the dotted name it was imported from.

    Without this, ``from os import system`` hides the call behind a bare name and
    slips past the deny-list.  ``import os.path`` keeps the binding ``os``.
    """
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    aliases[alias.asname] = alias.name
                else:
                    root = alias.name.split(".")[0]
                    aliases[root] = root
        elif isinstance(node, ast.ImportFrom):
            if node.level or not node.module:
                continue
            for alias in node.names:
                aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return aliases


def _call_name(node: ast.AST, aliases: dict[str, str]) -> str:
    if isinstance(node, ast.Name):
        return aliases.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        base = _call_name(node.value, aliases)
        return f"{base}.{node.attr}" if base else node.attr
    return ""


def _hazardous_calls(tree: ast.AST) -> list[str]:
    aliases = _import_aliases(tree)
    hits: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _call_name(node.func, aliases)
        if name in FORBIDDEN_BUILTINS:
            hits.add(name)
        for prefix in FORBIDDEN_CALL_PREFIXES:
            if name.startswith(prefix):
                hits.add(name)
    return sorted(hits)


def _imports(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                names.add("<relative import>")
            elif node.module:
                names.add(node.module.split(".")[0])
    return names


def check_source(relative: str, source: str, author: str) -> list[str]:
    """Validate submitted source text; raise Rejection on the first blocker."""
    _ensure_layout(relative, author)

    size = len(source.encode("utf-8"))
    if size > MAX_BYTES:
        raise Rejection(f"{relative}: {size} bytes exceeds the {MAX_BYTES} limit")
    if not source.strip():
        raise Rejection(f"{relative}: file is empty")

    try:
        tree = ast.parse(source, filename=relative)
    except SyntaxError as exc:
        raise Rejection(f"{relative}: syntax error at line {exc.lineno}: {exc.msg}")

    modules = _imports(tree)
    foreign = sorted(modules - set(sys.stdlib_module_names))
    if foreign:
        raise Rejection(
            f"{relative}: only the standard library is available, "
            f"found {', '.join(foreign)}"
        )

    banned = sorted(modules & FORBIDDEN_MODULES)
    if banned:
        raise Rejection(
            f"{relative}: these modules are not available to players: "
            f"{', '.join(banned)}"
        )

    hazards = _hazardous_calls(tree)
    if hazards:
        raise Rejection(
            f"{relative}: this program calls APIs players may not use: "
            f"{', '.join(hazards)}"
        )

    warnings: list[str] = []
    if len(source.splitlines()) > 2000:
        warnings.append(f"{relative}: {len(source.splitlines())} lines is unusually long")
    return warnings


def check_file(absolute: Path, relative: str, author: str) -> list[str]:
    """Validate a file already present on disk."""
    _ensure_layout(relative, author)
    if not absolute.is_file():
        raise Rejection(f"{relative}: file is missing")
    try:
        source = absolute.read_text("utf-8")
    except UnicodeDecodeError as exc:
        raise Rejection(f"{relative}: must be valid UTF-8 ({exc})") from exc
    except OSError as exc:
        # A directory in place of the entry, a permission error or a file that
        # vanished between the diff and the read is still the author's problem to
        # see, not a traceback in the job log.
        raise Rejection(f"{relative}: could not be read ({exc})") from exc
    return check_source(relative, source, author)


def entry_path(author: str, variant: Variant | None = None) -> str:
    entry = variant.entry if variant is not None else ENTRY
    return f"{ROOT}/{author}/{entry}"


def entry_variants(relatives: list[str], author: str) -> list[Variant]:
    """Variants whose entry file this pull request touches, in registry order.

    Compared case-insensitively because the path arrives from git on a case
    preserving filesystem while the login comes from the API.
    """
    wanted = {
        f"{ROOT}/{author}/{variant.entry}".lower(): variant
        for variant in VARIANTS.values()
    }
    touched = {wanted[rel.lower()] for rel in relatives if rel.lower() in wanted}
    return [variant for variant in VARIANTS.values() if variant in touched]


def validate(
    root: Path,
    author: str,
    relatives: list[str],
    overrides: dict[str, str] | None = None,
) -> tuple[list[str], list[str]]:
    """Validate every changed path; return (warnings, errors).

    ``overrides`` maps a repository-relative path to source text that is not on
    disk.  The workflow uses it for the submitted program, which lives only in
    the pull request commit and must never be written into the trusted tree.
    """
    warnings: list[str] = []
    errors: list[str] = []
    supplied = {key.lower(): text for key, text in (overrides or {}).items()}

    if not relatives:
        return warnings, ["no files changed"]

    if not entry_variants(relatives, author):
        accepted = ", ".join(f"{ROOT}/{author}/{entry}" for entry in ENTRIES)
        errors.append(f"the pull request must contain at least one of: {accepted}")

    for relative in relatives:
        try:
            key = relative.lower()
            if key in supplied:
                warnings.extend(check_source(relative, supplied[key], author))
            else:
                warnings.extend(check_file(root / relative, relative, author))
        except Rejection as exc:
            errors.append(str(exc))
    return warnings, errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="arena.validate", description=__doc__)
    parser.add_argument("--author", required=True, help="pull request author login")
    parser.add_argument("--root", type=Path, default=Path("."), help="repository root")
    parser.add_argument(
        "--changed-files", type=Path, help="file with one changed path per line"
    )
    parser.add_argument(
        "--file", dest="files", action="append", default=[], help="changed path"
    )
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)

    relatives = list(args.files)
    if args.changed_files:
        lines = args.changed_files.read_text("utf-8").splitlines()
        relatives.extend(line.strip() for line in lines if line.strip())

    warnings, errors = validate(args.root, args.author, relatives)
    ok = not errors

    if args.json:
        print(
            json.dumps(
                {
                    "ok": ok,
                    "author": args.author,
                    "files": relatives,
                    "warnings": warnings,
                    "errors": errors,
                },
                ensure_ascii=False,
            )
        )
    else:
        for warning in warnings:
            print(f"warning: {warning}")
        for error in errors:
            print(f"error: {error}")
        print("validation passed" if ok else "validation failed")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
