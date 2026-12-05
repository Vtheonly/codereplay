"""Analysis layer: turn a source directory into an ordered, chunked catalog.

Public surface
--------------

* :class:`LanguageDetector`    — classify a file by extension + content.
* :class:`CodebaseScanner`     — walk a directory, produce :class:`FileInfo`.
* :class:`FileChunker`         — adapter that delegates to a chunking strategy.
* :class:`DependencyOrderer`   — adapter that delegates to an ordering strategy.
"""

from __future__ import annotations

from .language_detector import LanguageDetector
from .codebase_scanner import CodebaseScanner
from .file_chunker import FileChunker
from .dependency_orderer import DependencyOrderer

__all__ = [
    "LanguageDetector",
    "CodebaseScanner",
    "FileChunker",
    "DependencyOrderer",
]
