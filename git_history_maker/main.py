"""Entry point for `python main.py`.

This module exists only so the project can be run from the repository root
without installing it as a package. The real entry point is
`git_history_maker.cli:main`, which is exposed as the `git-history-maker`
console script in pyproject.toml.
"""

from __future__ import annotations

import sys

from git_history_maker.cli import main

if __name__ == "__main__":
    sys.exit(main())
