"""Shared pytest fixtures."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

# Make the src layout importable when tests are run without installation.
_ROOT = Path(__file__).resolve().parent.parent
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))


@pytest.fixture()
def sample_codebase(tmp_path: Path) -> Path:
    """Create a small but representative codebase inside ``tmp_path``.

    The fixture populates the directory with a mix of file roles
    (config, doc, core, feature, test) so orderer tests have something
    realistic to work with.
    """

    root = tmp_path / "source"
    (root / "src" / "core").mkdir(parents=True)
    (root / "tests").mkdir(parents=True)

    (root / "README.md").write_text(
        "# Sample Project\n\nA small project for testing git_history_maker.\n",
        encoding="utf-8",
    )
    (root / "pyproject.toml").write_text(
        "[project]\nname = 'sample'\nversion = '0.1.0'\n",
        encoding="utf-8",
    )
    (root / "src" / "__init__.py").write_text('"""Sample package."""\n', encoding="utf-8")
    (root / "src" / "core" / "__init__.py").write_text('"""Core module."""\n', encoding="utf-8")
    (root / "src" / "core" / "calculator.py").write_text(
        '"""Simple calculator module."""\n\n\n'
        "def add(a, b):\n"
        "    return a + b\n\n\n"
        "def subtract(a, b):\n"
        "    return a - b\n\n\n"
        "def multiply(a, b):\n"
    ,
        encoding="utf-8",
    )
    (root / "src" / "main.py").write_text(
        '"""Entry point."""\n\n'
        "from src.core.calculator import add\n\n\n"
        "def main():\n"
        "    print(add(1, 2))\n\n\n"
        "if __name__ == '__main__':\n"
        "    main()\n",
        encoding="utf-8",
    )
    (root / "tests" / "test_calculator.py").write_text(
        "from src.core.calculator import add\n\n\n"
        "def test_add():\n"
        "    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )
    yield root
    # Cleanup not strictly required (pytest tmp_path), but be tidy.
    shutil.rmtree(root, ignore_errors=True)
