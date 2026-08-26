"""Prompt contract for Python and TypeScript semantic navigation."""

DESCRIPTION = (
    "Query the configured local Python or TypeScript language server for a definition, references, "
    "hover text, document symbols, or workspace symbols. Use only ordinary workspace files and "
    "positions obtained from a file read. LSP output is investigation evidence, not permission to "
    "edit. If a language server is unavailable, crashed, timed out, or lacks an operation, report "
    "the structured failure and use the available file Tools instead of guessing semantic results."
)
