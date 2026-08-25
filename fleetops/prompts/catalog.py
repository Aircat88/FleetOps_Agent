"""The single runtime registry for Claude-derived FleetOps prompts."""

from fleetops.context.compaction import (
    COMPACTION_CONTINUATION_PROMPT, COMPACTION_PARTIAL_PROMPT,
    COMPACTION_PROMPT, COMPACTION_UP_TO_PROMPT,
)
from fleetops.context.working_summary import WORKING_SUMMARY_PROMPT_DEFINITION
from fleetops.plugins.memory.instructions import (
    MEMORY_POLICY_PROMPT,
    REMEMBER_PROMPT,
    REVIEW_POLICY_PROMPT,
    SELECTOR_PROMPT,
)
from fleetops.prompts.registry import PromptRegistry


PROMPT_REGISTRY = PromptRegistry((
    COMPACTION_PROMPT,
    COMPACTION_PARTIAL_PROMPT,
    COMPACTION_UP_TO_PROMPT,
    COMPACTION_CONTINUATION_PROMPT,
    WORKING_SUMMARY_PROMPT_DEFINITION,
    MEMORY_POLICY_PROMPT,
    REVIEW_POLICY_PROMPT,
    SELECTOR_PROMPT,
    REMEMBER_PROMPT,
))
