"""Claude-derived Memory policy and review prompts, with FleetOps adaptations."""

from __future__ import annotations

from fleetops.plugins.contracts import ModelInstruction
from fleetops.prompts.claude_source import source_constant, source_string_array
from fleetops.prompts.registry import PromptDefinition


_TYPES = source_string_array("memory_types.ts", "TYPES_SECTION_INDIVIDUAL")
_EXCLUSIONS = source_string_array("memory_types.ts", "WHAT_NOT_TO_SAVE_SECTION")
_WHEN_TO_ACCESS = source_string_array("memory_types.ts", "WHEN_TO_ACCESS_SECTION")
_TRUSTING_RECALL = source_string_array("memory_types.ts", "TRUSTING_RECALL_SECTION")


def _adapt(lines: tuple[str, ...], replacements: tuple[tuple[str, str], ...]) -> tuple[str, ...]:
    adapted: list[str] = []
    for line in lines:
        for source, target in replacements:
            line = line.replace(source, target)
        adapted.append(line)
    return tuple(adapted)


MEMORY_POLICY_TEXT = "\n".join((
    "# Persistent Memory",
    "",
    "You have a persistent, governed memory system. Build it over time so future conversations retain "
    "a complete picture of the user, how they prefer to collaborate, and durable context behind their work.",
    "",
    "If the user explicitly asks you to remember something, propose it immediately as whichever type fits best. "
    "If they ask you to forget something, explain that they can retire or purge the matching confirmed record.",
    "",
    *_TYPES,
    "",
    *_EXCLUSIONS,
    "",
    "## How to save memories",
    "",
    "Saving a memory is a two-step process:",
    "",
    "**Step 1** - call `propose_memory` with a concise reusable conclusion, applicable conditions, and one "
    "or more authorized opaque session-message IDs. The Host, never the model, chooses actor-private or project scope.",
    "",
    "**Step 2** - wait for the authenticated user to confirm, edit, reject, retire, or purge the pending candidate. "
    "A candidate is not a confirmed fact and is not available for retrieval.",
    "",
    "- Organize memories semantically by topic, not chronologically.",
    "- Update or retire memories that turn out to be wrong or outdated.",
    "- Do not write duplicate memories. Search confirmed records and pending candidates before proposing a new one.",
    "",
    *_adapt(_WHEN_TO_ACCESS, (
        ("MEMORY.md", "confirmed memory records"),
        ("access memory", "use `search_memory` or `read_memory`"),
        ("by reading the current state of the files or resources", "through an authorized Host tool or source"),
    )),
    "",
    *_adapt(_TRUSTING_RECALL, (
        ("grep for it", "verify it through an authorized Host tool"),
        ("`git log` or reading the code", "current workspace observations or an authorized Host tool"),
    )),
    "",
    "## Memory and other forms of persistence",
    "Memory is one of several persistence mechanisms. Use a plan for a non-trivial implementation approach and "
    "tasks for discrete work in the current conversation; reserve memory for information useful in future conversations.",
    "",
    "## FleetOps write contract",
    "`propose_memory` creates a pending candidate only. It cannot select an actor or project, grant authority, or "
    "confirm a record. State that user confirmation is still required.",
))

MEMORY_POLICY_PROMPT = PromptDefinition(
    prompt_id="memory.policy",
    runtime_version="2.0.0",
    text=MEMORY_POLICY_TEXT,
    source_repo="claude-code-main",
    source_commit_or_build="2026-08-24-source-snapshot",
    source_files_and_symbols=("memdir/memdir.ts#buildMemoryLines", "memdir/memoryTypes.ts"),
    source_sha256=(
        "244CD4A01A4C82660DBEFFE6F60808A45A12482D6342601F2B640542604F3E7C",
        "DD4D891FAF3856C2DDB0EBAC7763C16FE576EBDB4F4C8703DCA897E217BE0D93",
    ),
    adaptation_manifest=(
        {"block": "TYPES_SECTION_INDIVIDUAL", "kind": "verbatim", "reason": "Claude taxonomy, examples, Why/How-to-apply guidance"},
        {"block": "WHAT_NOT_TO_SAVE_SECTION", "kind": "verbatim", "reason": "Claude exclusions and explicit-save gate"},
        {"block": "WHEN_TO_ACCESS_SECTION", "kind": "adapted", "reason": "file-backed reads become authorized record reads"},
        {"block": "TRUSTING_RECALL_SECTION", "kind": "adapted", "reason": "verification remains mandatory through Host tools"},
        {"block": "buildMemoryLines.write", "kind": "adapted", "reason": "Markdown writes become propose_memory candidates"},
        {"block": "scope", "kind": "fleetops_added", "reason": "actor_private/project scope is Host-authorized"},
    ),
    input_schema="trusted access + bounded user text",
    output_schema="instruction text",
    token_budget=900,
)

REVIEW_POLICY_TEXT = "\n".join((
    "You are now acting as the memory extraction subagent. Analyze only the bounded ReviewWindow supplied by FleetOps "
    "and use it to propose governed persistent-memory candidates.",
    "",
    "Available tools: none. The ReviewWindow and its authorized source manifest are the complete input. Do not "
    "investigate, read files, call tools, or verify content outside the supplied window.",
    "",
    "You have one bounded turn. Inspect the supplied source manifest before proposing a candidate and update neither "
    "records nor files. Return an empty candidate list rather than duplicating a supplied confirmed record or pending candidate.",
    "Do not write duplicate memories. First check the supplied manifest for an existing memory you can update before "
    "proposing a new one.",
    "",
    "You MUST only use content from the bounded ReviewWindow. Do not infer facts from code, investigate a pattern, "
    "or use current workspace state to confirm a claim.",
    "",
    "If the user explicitly asks you to remember or forget something, report the applicable candidate or cleanup "
    "proposal. Every candidate remains pending until user confirmation.",
    "",
    *_TYPES,
    "",
    *_EXCLUSIONS,
    "",
    "## FleetOps candidate contract",
    "Each candidate must include `source_ids` containing only the exact opaque source citations that support that "
    "candidate, plus a concise reason, kind, suggested scope, conclusion, and applicable conditions. Never reuse "
    "the whole ReviewWindow as evidence for every candidate. Return only the declared JSON result schema.",
))

REVIEW_POLICY_PROMPT = PromptDefinition(
    prompt_id="memory.review",
    runtime_version="2.0.0",
    text=REVIEW_POLICY_TEXT,
    source_repo="claude-code-main",
    source_commit_or_build="2026-08-24-source-snapshot",
    source_files_and_symbols=(
        "services/extractMemories/prompts.ts",
        "memdir/memoryTypes.ts#TYPES_SECTION_INDIVIDUAL",
        "memdir/memoryTypes.ts#WHAT_NOT_TO_SAVE_SECTION",
    ),
    source_sha256=(
        "0AC1179D56716466629822A15C2C2C736847E092708E9D14D7F9A6202DB86C9E",
        "DD4D891FAF3856C2DDB0EBAC7763C16FE576EBDB4F4C8703DCA897E217BE0D93",
    ),
    adaptation_manifest=(
        {"block": "opener", "kind": "adapted", "reason": "bounded Host ReviewWindow replaces the Claude conversation fork"},
        {"block": "TYPES_SECTION_INDIVIDUAL", "kind": "verbatim", "reason": "Claude extraction taxonomy and examples"},
        {"block": "WHAT_NOT_TO_SAVE_SECTION", "kind": "verbatim", "reason": "Claude extraction exclusions"},
        {"block": "file_tools", "kind": "removed", "reason": "review worker has no tools"},
        {"block": "candidate_schema", "kind": "fleetops_added", "reason": "worker may only return pending candidates"},
    ),
    input_schema="bounded ReviewWindow",
    output_schema="MemoryReviewResult candidates",
    token_budget=1200,
)

SELECTOR_PROMPT = PromptDefinition(
    prompt_id="memory.selector",
    runtime_version="2.0.0",
    text=source_constant("find_relevant_memories.ts", "SELECT_MEMORIES_SYSTEM_PROMPT").replace(
        "filenames", "opaque revision IDs"
    ).replace("memory files", "authorized memory records"),
    source_repo="claude-code-main",
    source_commit_or_build="2026-08-24-source-snapshot",
    source_files_and_symbols=("memdir/findRelevantMemories.ts#SELECT_MEMORIES_SYSTEM_PROMPT",),
    source_sha256=("360C291993881D94EB3B427ED60F25E61ABFCCE020292B4FD528C97908BF52ED",),
    adaptation_manifest=(
        {"block": "SELECT_MEMORIES_SYSTEM_PROMPT", "kind": "adapted", "reason": "opaque revision IDs replace file names"},
        {"block": "manifest", "kind": "fleetops_added", "reason": "Host authorizes and bounds records"},
    ),
    input_schema="authorized bounded manifest",
    output_schema="JSON array of revision IDs",
    token_budget=500,
)

REMEMBER_PROMPT = PromptDefinition(
    prompt_id="memory.remember",
    runtime_version="2.0.0",
    text=source_constant("remember.ts", "SKILL_PROMPT").replace(
        "CLAUDE.md and CLAUDE.local.md", "confirmed FleetOps memory records"
    ).replace("auto-memory", "FleetOps memory").replace(
        "Do NOT modify files", "Do NOT confirm, revise, retire, or purge records"
    ),
    source_repo="claude-code-main",
    source_commit_or_build="2026-08-24-source-snapshot",
    source_files_and_symbols=("skills/remember/index.ts#SKILL_PROMPT",),
    source_sha256=("25E7D7AA7BDC0907D47F4CBB81D38AAB277CB4A4A373F9FC75DF67367F89698E",),
    adaptation_manifest=(
        {"block": "SKILL_PROMPT", "kind": "adapted", "reason": "governed records replace file-backed memory layers"},
        {"block": "apply_changes", "kind": "removed", "reason": "review reports never mutate records"},
    ),
    input_schema="authorized memory records and candidates",
    output_schema="proposal-only review report",
    token_budget=1_500,
)

MEMORY_POLICY_INSTRUCTION = ModelInstruction(
    instruction_id="memory_policy",
    text=MEMORY_POLICY_TEXT,
    tool_names=("propose_memory", "read_memory", "search_memory"),
    prompt_id=MEMORY_POLICY_PROMPT.prompt_id,
    prompt_version=MEMORY_POLICY_PROMPT.runtime_version,
    prompt_sha256=MEMORY_POLICY_PROMPT.runtime_sha256,
    token_budget=MEMORY_POLICY_PROMPT.token_budget,
)
