"""Filesystem helpers.

All functions are deliberately defensive: they return sentinel values or
raise typed :class:`FileSystemError` exceptions instead of letting raw
``OSError`` instances bubble up. This keeps the rest of the codebase free
of try/except boilerplate.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable

from ..exceptions import FileSystemError, SourceNotFoundError

# A small set of byte sequences that, when present in the first 8 KiB of a
# file, strongly suggest a binary file. This is a heuristic; text files
# containing stray NUL bytes are the main target.
_BINARY_SIGNATURES: tuple[bytes, ...] = (b"\x00",)
_SNIFF_SIZE: int = 8192


def ensure_dir(path: str | os.PathLike[str]) -> Path:
    """Create ``path`` (and parents) if it does not exist. Return as Path."""

    p = Path(path)
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise FileSystemError(
            f"Failed to create directory: {p}",
            details={"path": str(p)},
            cause=exc,
        ) from exc
    return p


def safe_read_text(
    path: str | os.PathLike[str],
    *,
    encoding: str = "utf-8",
    errors: str = "ignore",
) -> str:
    """Read a text file defensively.

    Returns an empty string for missing files instead of raising, because
    the analysis layer must tolerate source trees that change underneath it.

    ``newline=""`` disables universal-newline translation so CRLF line
    endings survive the read unchanged (essential for byte-faithful
    reconstruction; the default translation would silently rewrite
    ``\\r\\n`` to ``\\n``).
    """

    p = Path(path)
    if not p.is_file():
        return ""
    try:
        with p.open("r", encoding=encoding, errors=errors, newline="") as fh:
            return fh.read()
    except OSError as exc:
        raise FileSystemError(
            f"Failed to read file: {p}",
            details={"path": str(p)},
            cause=exc,
        ) from exc


def safe_write_text(
    path: str | os.PathLike[str],
    content: str,
    *,
    encoding: str = "utf-8",
    errors: str = "strict",
) -> None:
    """Write ``content`` to ``path``, creating parent dirs as needed.

    ``errors`` defaults to ``strict`` for general use, but the executor
    passes ``surrogateescape`` so any byte sequence written through the
    round-trip-safe encoding is preserved exactly.
    """

    p = Path(path)
    ensure_dir(p.parent)
    try:
        with p.open("w", encoding=encoding, errors=errors, newline="") as fh:
            fh.write(content)
    except OSError as exc:
        raise FileSystemError(
            f"Failed to write file: {p}",
            details={"path": str(p)},
            cause=exc,
        ) from exc


def is_binary_file(path: str | os.PathLike[str]) -> bool:
    """Heuristically detect whether a file is binary.

    The check reads at most :data:`_SNIFF_SIZE` bytes and looks for NUL
    bytes or other binary signatures. Missing files return ``False``; the
    caller is expected to filter them earlier.
    """

    p = Path(path)
    if not p.is_file():
        return False
    try:
        with p.open("rb") as fh:
            chunk = fh.read(_SNIFF_SIZE)
    except OSError:
        return True
    if not chunk:
        return False
    return any(sig in chunk for sig in _BINARY_SIGNATURES)


def assert_source_exists(path: str | os.PathLike[str]) -> Path:
    """Raise :class:`SourceNotFoundError` if ``path`` is not a directory."""

    p = Path(path)
    if not p.is_dir():
        raise SourceNotFoundError(
            f"Source directory does not exist: {p}",
            details={"path": str(p)},
        )
    return p


def relativize_paths(
    base: str | os.PathLike[str],
    paths: Iterable[str | os.PathLike[str]],
) -> list[str]:
    """Return each path in ``paths`` relative to ``base`` as POSIX strings."""

    base_p = Path(base)
    out: list[str] = []
    for raw in paths:
        rel = Path(raw)
        if not rel.is_absolute():
            rel = base_p / rel
        try:
            out.append(rel.relative_to(base_p).as_posix())
        except ValueError:
            out.append(rel.as_posix())
    return out


# ---------------------------------------------------------------------- #
# Sandbox / path-safety helpers
# ---------------------------------------------------------------------- #


def assert_path_inside(child: str | os.PathLike[str], parent: str | os.PathLike[str]) -> Path:
    """Raise :class:`FileSystemError` if ``child`` does not live inside ``parent``.

    Both paths are resolved to absolute form (with symlinks followed) before
    the check, so symlink-based escapes are also caught. This is the
    foundation of the pipeline's isolated-execution guarantee: every file
    written by the executor must live inside the target root, and every
    file read from the source must live inside the source root.
    """

    child_p = Path(child).resolve(strict=False)
    parent_p = Path(parent).resolve(strict=False)
    try:
        child_p.relative_to(parent_p)
    except ValueError as exc:
        raise FileSystemError(
            f"Path escape detected: {child_p} is not inside {parent_p}",
            details={"child": str(child_p), "parent": str(parent_p)},
        ) from exc
    return child_p


def assert_target_safe(target: str | os.PathLike[str]) -> Path:
    """Validate that ``target`` is a safe place to create a new git repo.

    The check refuses:

    * the filesystem root (``/``),
    * the user's home directory,
    * any path that already contains a ``.git`` directory AND files
      (an empty existing dir is fine — the pipeline will initialize it).

    Refusing these prevents accidental destruction of important state
    when a user misconfigures ``--target``.
    """

    import os

    p = Path(target).resolve(strict=False)
    if p == Path("/"):
        raise FileSystemError(
            "Refusing to use filesystem root as target",
            details={"target": str(p)},
        )
    home = Path.home()
    try:
        if p == home or home in p.parents:
            raise FileSystemError(
                f"Refusing to use a path inside the home directory as target: {p}",
                details={"target": str(p), "home": str(home)},
            )
    except RuntimeError:
        # Path.home() can raise on some platforms; ignore the home check.
        pass
    if p.is_dir():
        existing = list(p.iterdir())
        if any(entry.name == ".git" for entry in existing) and len(existing) > 1:
            raise FileSystemError(
                f"Target directory already contains a git repo plus other files: {p}",
                details={"target": str(p), "entries": [e.name for e in existing]},
            )
    return p
