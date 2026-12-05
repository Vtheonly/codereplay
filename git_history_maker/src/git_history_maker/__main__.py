"""Allow ``python -m git_history_maker`` to work as a command."""

from __future__ import annotations

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
