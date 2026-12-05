"""External-AI JSON workflow (``commits.json``, ``comments.json``,
``symbols.json``) and the reconstruction session store.

The package implements the manual export/import workflow:

.. code-block:: text

    plan -> export (commits.json / comments.json / symbols.json)
         -> external AI (e.g. Google AI Studio)
         -> import (partial responses merged, validated)
         -> preview / approve / reject
         -> apply (reconstruction with approved messages, verified)
"""

from .plan_io import (
    SCHEMA_VERSION,
    ImportResult,
    apply_messages,
    export_plan,
    import_messages,
    simulate_plan_states,
    write_json,
)
from .comment_extractor import CommentItem, extract_comments, extract_file_comments
from .comment_io import (
    ApplyReport,
    RevisionImportResult,
    RevisionRecord,
    apply_revisions,
    code_only,
    export_comments,
    import_revisions,
    preview_revisions,
)
from .symbol_io import (
    RenameImportResult,
    RenameRecord,
    SymbolItem,
    apply_renames,
    export_symbols,
    extract_symbols,
    import_renames,
)
from .session import SessionStore

__all__ = [
    "SCHEMA_VERSION",
    "ImportResult",
    "apply_messages",
    "export_plan",
    "import_messages",
    "simulate_plan_states",
    "write_json",
    "CommentItem",
    "extract_comments",
    "extract_file_comments",
    "ApplyReport",
    "RevisionImportResult",
    "RevisionRecord",
    "apply_revisions",
    "code_only",
    "export_comments",
    "import_revisions",
    "preview_revisions",
    "RenameImportResult",
    "RenameRecord",
    "SymbolItem",
    "apply_renames",
    "export_symbols",
    "extract_symbols",
    "import_renames",
    "SessionStore",
]
