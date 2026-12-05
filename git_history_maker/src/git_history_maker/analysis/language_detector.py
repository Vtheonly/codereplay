"""Language and role detection for source files.

The detector is rule-based (no external parsing dependencies). It looks
at the file extension first and, in ambiguous cases, peeks at the first
few characters of the content. The :meth:`detect_role` method uses simple
filename / path heuristics to assign one of the :class:`FileRole` values,
which the ordering layer consumes to produce a natural commit sequence.
"""

from __future__ import annotations

import os
from pathlib import PurePosixPath

from ..core.models import FileRole, Language
from ..core.interfaces import ILanguageDetector
from ..utils.logging import get_logger

_LOGGER = get_logger("analysis.language_detector")


# Extension → Language mapping. Order matters only for readability; lookup
# is O(1) via dict.
_EXTENSION_MAP: dict[str, Language] = {
    ".py": Language.PYTHON,
    ".pyi": Language.PYTHON,
    ".js": Language.JAVASCRIPT,
    ".mjs": Language.JAVASCRIPT,
    ".cjs": Language.JAVASCRIPT,
    ".jsx": Language.JAVASCRIPT,
    ".ts": Language.TYPESCRIPT,
    ".tsx": Language.TYPESCRIPT,
    ".md": Language.MARKDOWN,
    ".markdown": Language.MARKDOWN,
    ".yaml": Language.YAML,
    ".yml": Language.YAML,
    ".json": Language.JSON,
    ".sh": Language.SHELL,
    ".bash": Language.SHELL,
    ".zsh": Language.SHELL,
    ".rs": Language.RUST,
    ".go": Language.GO,
    ".java": Language.JAVA,
    ".c": Language.C,
    ".h": Language.C,
    ".cpp": Language.CPP,
    ".cc": Language.CPP,
    ".cxx": Language.CPP,
    ".hpp": Language.CPP,
    ".cs": Language.CSHARP,
    ".html": Language.HTML,
    ".htm": Language.HTML,
    ".css": Language.CSS,
    ".scss": Language.CSS,
    ".less": Language.CSS,
}


class LanguageDetector(ILanguageDetector):
    """Deterministic language classifier based on file extension and content."""

    def detect(self, relative_path: str, sample: str = "") -> Language:
        ext = PurePosixPath(relative_path).suffix.lower()
        language = _EXTENSION_MAP.get(ext)
        if language is not None:
            return language

        # Fall back to content sniffing for extensionless files.
        if sample:
            stripped = sample.lstrip()
            if stripped.startswith("#!"):
                shebang = stripped.splitlines()[0]
                if "python" in shebang:
                    return Language.PYTHON
                if any(sh in shebang for sh in ("/bash", "/sh", "/zsh")):
                    return Language.SHELL
            if stripped.startswith(("<!", "<?xml")):
                return Language.HTML
            if stripped.startswith("---") and "\n---" in sample[3:2048]:
                return Language.YAML

        _LOGGER.debug("Could not classify %s (ext=%r); marking UNKNOWN", relative_path, ext)
        return Language.UNKNOWN

    # ------------------------------------------------------------------ #
    # Role detection
    # ------------------------------------------------------------------ #

    def detect_role(self, relative_path: str, language: Language) -> FileRole:
        """Classify a file's role in the project for ordering purposes.

        Heuristics, in priority order:

        1. Filenames like ``README``, ``LICENSE``, ``CHANGELOG`` → ``DOC``.
        2. Config-ish names (``package.json``, ``pyproject.toml``,
           ``.gitignore``, ``Dockerfile``, etc.) → ``CONFIG``.
        3. Path components ``tests/`` / ``test/`` / ``__tests__`` → ``TEST``.
        4. Extensions ``.md``, ``.rst`` → ``DOC``.
        5. Asset extensions (``.png``, ``.jpg``, ``.svg`` …) → ``ASSET``.
        6. Core library paths (``src/lib``, ``core/``, ``utils/``) → ``CORE``.
        7. Everything else → ``FEATURE`` (or ``OTHER`` if unknown language).
        """

        path = PurePosixPath(relative_path)
        name = path.name.lower()
        ext = path.suffix.lower()
        parts = tuple(p.lower() for p in path.parts)

        # 1. Documentation filenames.
        if name in {
            "readme", "readme.md", "readme.rst", "readme.txt",
            "license", "license.md", "license.txt",
            "changelog", "changelog.md",
            "authors", "contributors",
            "code_of_conduct.md",
        }:
            return FileRole.DOC

        # 2. Config-ish filenames.
        if name in {
            "package.json", "pyproject.toml", "setup.py", "setup.cfg",
            "requirements.txt", "pipfile", "pipfile.lock", "poetry.lock",
            "tsconfig.json", "jsconfig.json", "babel.config.js",
            "webpack.config.js", "vite.config.js", "vite.config.ts",
            "rollup.config.js", "eslintrc", "eslintrc.json", "eslintrc.js",
            ".eslintrc", ".eslintrc.json", ".eslintrc.js",
            ".gitignore", ".gitattributes", ".editorconfig",
            "dockerfile", ".dockerignore",
            "makefile", "gemfile", "gemfile.lock",
            "cargo.toml", "go.mod", "go.sum",
            "pom.xml", "build.gradle", "build.gradle.kts",
            ".env", ".env.example", ".env.local",
            "tox.ini", "mypy.ini", ".pre-commit-config.yaml",
        }:
            return FileRole.CONFIG
        if name.startswith(".env") or name.endswith((".toml", ".ini", ".cfg")):
            # Catch-all for dotfile configs.
            if name in {".gitignore", ".gitattributes", ".editorconfig"}:
                return FileRole.CONFIG

        # 3. Test paths.
        if any(part in {"tests", "test", "__tests__", "spec"} for part in parts):
            return FileRole.TEST
        if name.startswith(("test_", "test-")) or name.endswith(("_test.py", ".test.js", ".test.ts", ".spec.js", ".spec.ts")):
            return FileRole.TEST

        # 4. Doc extensions.
        if ext in {".md", ".markdown", ".rst", ".txt"}:
            return FileRole.DOC

        # 5. Assets.
        if ext in {
            ".png", ".jpg", ".jpeg", ".gif", ".ico", ".svg",
            ".webp", ".bmp", ".tiff",
            ".mp3", ".mp4", ".wav", ".ogg", ".webm",
            ".woff", ".woff2", ".ttf", ".eot", ".otf",
            ".pdf", ".zip", ".tar", ".gz", ".tgz",
        }:
            return FileRole.ASSET

        # 6. Core library paths. ``src`` alone is too broad — most projects
        # keep feature code under ``src/`` too — so we only flag well-known
        # foundational directory names.
        if any(part in {"lib", "core", "utils", "internal", "pkg", "common"} for part in parts):
            return FileRole.CORE

        # 7. Everything else.
        if language is Language.UNKNOWN:
            return FileRole.OTHER
        return FileRole.FEATURE


# Module-level singleton for callers that don't need to subclass.
_DEFAULT_DETECTOR = LanguageDetector()


def detect_language(path: str, sample: str = "") -> Language:
    """Convenience function backed by a shared :class:`LanguageDetector`."""

    return _DEFAULT_DETECTOR.detect(path, sample)


def detect_role(path: str, language: Language) -> FileRole:
    """Convenience function backed by a shared :class:`LanguageDetector`."""

    return _DEFAULT_DETECTOR.detect_role(path, language)
