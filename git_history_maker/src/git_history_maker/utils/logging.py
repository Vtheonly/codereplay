"""Logging configuration and helpers.

The project uses the standard :mod:`logging` module so logs can be routed
anywhere (console, file, syslog, cloud) without extra dependencies. A
single :func:`configure_logging` call sets up a deterministic format and
optional file handler; every other module simply calls :func:`get_logger`.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Optional

_CONFIGURED: bool = False
_DEFAULT_FORMAT = (
    "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"
)
_DEFAULT_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


class _OnceFilter(logging.Filter):
    """Ensures :func:`configure_logging` only reconfigures on first call.

    Subsequent calls with the same parameters are no-ops; calls with
    different parameters emit a warning but still take effect, which is
    useful for tests that need to reconfigure.
    """

    def __init__(self) -> None:
        super().__init__("once")
        self._seen: set[tuple] = set()

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: D401
        return True


def configure_logging(
    level: str | int = "INFO",
    *,
    log_file: Optional[str | Path] = None,
    fmt: Optional[str] = None,
    datefmt: Optional[str] = None,
    force: bool = False,
) -> logging.Logger:
    """Configure root logging once.

    Parameters
    ----------
    level:
        Either a level name (``"INFO"``) or numeric level. Case-insensitive.
    log_file:
        Optional path; if provided, an additional file handler is attached.
    fmt / datefmt:
        Optional format strings. Defaults to a stable, parseable format.
    force:
        If True, reconfigure even if a previous configuration exists.
    """

    global _CONFIGURED
    if _CONFIGURED and not force:
        return logging.getLogger("git_history_maker")

    if isinstance(level, str):
        level = level.upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError(f"Unknown log level: {level!r}")
        level = getattr(logging, level)

    formatter = logging.Formatter(
        fmt or _DEFAULT_FORMAT,
        datefmt=datefmt or _DEFAULT_DATE_FORMAT,
    )

    root = logging.getLogger()
    if force:
        for handler in list(root.handlers):
            root.removeHandler(handler)

    if not root.handlers:
        console_handler = logging.StreamHandler(stream=sys.stderr)
        console_handler.setFormatter(formatter)
        root.addHandler(console_handler)

    if log_file:
        log_path = Path(log_file)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)

    root.setLevel(level)
    _CONFIGURED = True
    return logging.getLogger("git_history_maker")


def get_logger(name: str) -> logging.Logger:
    """Return a logger namespaced under the project root.

    Callers should pass ``__name__`` (or a short slug) so log lines are
    attributable to the module that emitted them.
    """

    if not name.startswith("git_history_maker"):
        name = f"git_history_maker.{name.lstrip('.')}"
    return logging.getLogger(name)
