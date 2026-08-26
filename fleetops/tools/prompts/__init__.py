"""Deterministic model-visible Tool descriptions for the Phase 10 contract."""

from fleetops.tools.prompts.local_readonly import DESCRIPTION as LOCAL_READONLY_DESCRIPTION
from fleetops.tools.prompts.lsp import DESCRIPTION as LSP_DESCRIPTION
from fleetops.tools.prompts.verification import DESCRIPTION as VERIFICATION_DESCRIPTION
from fleetops.tools.prompts.web_search import DESCRIPTION as WEB_SEARCH_DESCRIPTION

__all__ = (
    "LOCAL_READONLY_DESCRIPTION",
    "LSP_DESCRIPTION",
    "VERIFICATION_DESCRIPTION",
    "WEB_SEARCH_DESCRIPTION",
)
