from datetime import datetime, timezone
import json
from pathlib import Path

import pytest

from fleetops.agents.fleetops.session_store import (
    MessageKind,
    MessageRecord,
    MessageRole,
)
from fleetops.context.compaction import (
    COMPACTION_PROMPT,
    CompactionPromptTooLong,
    ContextCompactor,
    calculate_context_budget,
    format_compaction_summary,
    truncate_head_for_ptl_retry,
)
from fleetops.context.token_counter import HeuristicTokenEstimator


def _nine_section_summary(current_state: str) -> str:
    return f"""1. User Intent
- continue

2. Technical Context
- (none)

3. Files and Code
- (none)

4. Errors and Fixes
- (none)

5. Problem-Solving Chain
- (none)

6. User Messages
- (none)

7. Pending Work
- (none)

8. Current State
- {current_state}

9. Next Step
1. continue"""


def _message(
    sequence: int,
    role: MessageRole,
    kind: MessageKind,
    content: str,
    protocol=None,
) -> MessageRecord:
    return MessageRecord(
        message_id=f"m-{sequence}",
        session_id="s-1",
        run_id="r-1",
        sequence=sequence,
        role=role,
        kind=kind,
        content=content,
        protocol=protocol or {},
        coverage_start_message_id=None,
        coverage_end_message_id=None,
        tail_start_message_id=None,
        created_at=datetime.now(timezone.utc),
    )


def _compactor(**overrides) -> ContextCompactor:
    values = {
        "max_input_tokens": 6000,
        "trigger_percent": 80,
        "buffer_tokens": 1024,
        "summary_output_tokens": 512,
        "preserve_recent_min_tokens": 2000,
        "preserve_recent_max_tokens": 8000,
        "tool_output_max_chars": 100,
        "tail_turns": 2,
    }
    values.update(overrides)
    return ContextCompactor(HeuristicTokenEstimator(), **values)


def test_compaction_budget_uses_model_limit_buffer_and_dynamic_recent_budget():
    compactor = _compactor()

    large = compactor.budget(context_window_tokens=128_000, max_output_tokens=4096)
    constrained = compactor.budget(
        context_window_tokens=5000, max_output_tokens=1024
    )

    assert large.usable_input_tokens == 123_904
    assert large.preserve_recent_tokens == 8000
    assert constrained.usable_input_tokens == 3976
    assert constrained.preserve_recent_tokens == 994
    assert not compactor.should_compact(
        3180, context_window_tokens=5000, max_output_tokens=1024
    )
    assert compactor.should_compact(
        3181, context_window_tokens=5000, max_output_tokens=1024
    )


def test_context_budget_freezes_documented_model_reserves() -> None:
    budget = calculate_context_budget(
        provider_context_window=128_000, model_max_output_tokens=32_000,
    )

    assert budget.max_output_tokens == 20_000
    assert budget.effective_context_window == 108_000
    assert budget.auto_compact_threshold == 95_000
    assert budget.manual_blocking_threshold == 105_000

    with pytest.raises(ValueError, match="context_budget_invalid"):
        calculate_context_budget(
            provider_context_window=20_000, model_max_output_tokens=20_000,
        )


def test_compaction_discards_model_analysis_before_persisting_summary():
    raw = "<analysis>private drafting text</analysis>\n<summary>" + _nine_section_summary("continue") + "</summary>"
    assert format_compaction_summary(raw) == _nine_section_summary("continue")


def test_ptl_retry_trims_a_complete_oldest_user_turn() -> None:
    messages = (
        _message(1, MessageRole.USER, MessageKind.TEXT, "first request"),
        _message(2, MessageRole.ASSISTANT, MessageKind.TOOL_CALLS, "", {"tool_calls": [{"id": "call-1"}]}),
        _message(3, MessageRole.TOOL, MessageKind.TOOL_RESULT, "first result", {"tool_call_id": "call-1"}),
        _message(4, MessageRole.USER, MessageKind.TEXT, "second request"),
        _message(5, MessageRole.ASSISTANT, MessageKind.TEXT, "second response"),
    )

    assert tuple(item.message_id for item in truncate_head_for_ptl_retry(messages)) == ("m-4", "m-5")


def test_ptl_retry_preserves_each_frozen_protocol_group_fixture() -> None:
    fixture = json.loads(Path("tests/fixtures/context/protocol_groups.json").read_text(encoding="utf-8"))
    for group in fixture["groups"]:
        messages = tuple(
            _message(
                item["sequence"], MessageRole(item["role"]), MessageKind(item["kind"]),
                item["content"],
                ({"tool_call_id": item["tool_call_id"]} if "tool_call_id" in item else {}),
            )
            for item in group["messages"]
        )
        assert tuple(item.message_id for item in truncate_head_for_ptl_retry(messages)) == tuple(
            group["expected_remaining_ids"]
        ), group["id"]


@pytest.mark.asyncio
async def test_llm_compaction_uses_structured_prompt_prunes_old_tool_output_and_injects_facts():
    compactor = _compactor(
        max_input_tokens=200,
        preserve_recent_min_tokens=5,
        preserve_recent_max_tokens=5,
    )
    records = (
        _message(1, MessageRole.USER, MessageKind.TEXT, "old objective"),
        _message(
            2,
            MessageRole.ASSISTANT,
            MessageKind.TOOL_CALLS,
            "",
            {"tool_calls": [{"id": "plan-1", "name": "fleetops_present_plan"}]},
        ),
        _message(
            3,
            MessageRole.TOOL,
            MessageKind.TOOL_RESULT,
            "p" * 300,
            {"tool_call_id": "plan-1"},
        ),
        _message(
            4,
            MessageRole.ASSISTANT,
            MessageKind.TOOL_CALLS,
            "",
            {"tool_calls": [{"id": "call-1", "name": "search_text"}]},
        ),
        _message(
            5,
            MessageRole.TOOL,
            MessageKind.TOOL_RESULT,
            "x" * 1000,
            {"tool_call_id": "call-1"},
        ),
        _message(6, MessageRole.USER, MessageKind.TEXT, "recent request"),
    )
    prompts = []

    async def summarize(prompt: str, max_tokens: int) -> str:
        prompts.append((prompt, max_tokens))
        return _nine_section_summary("continue")

    result = await compactor.compact(
        records,
        context_window_tokens=8000,
        max_output_tokens=512,
        protected_facts=("scope_revision=3",),
        protected_call_ids=("plan-1",),
        summarize=summarize,
    )

    assert result is not None and result.created is True
    assert COMPACTION_PROMPT.text in prompts[0][0]
    assert "<host_bounded_conversation>" in prompts[0][0]
    assert "[tool output pruned]" in prompts[0][0]
    assert "p" * 300 in prompts[0][0]
    assert "scope_revision=3" in result.summary
    assert result.coverage_end_message_id == "m-5"
    assert result.tail_start_message_id == "m-6"


@pytest.mark.asyncio
async def test_empty_compaction_summary_does_not_create_derived_fact():
    compactor = _compactor(
        max_input_tokens=100,
        preserve_recent_min_tokens=10,
        preserve_recent_max_tokens=20,
    )

    result = await compactor.compact(
        (
            _message(1, MessageRole.USER, MessageKind.TEXT, "x" * 200),
            _message(2, MessageRole.ASSISTANT, MessageKind.TEXT, "tail"),
        ),
        context_window_tokens=8000,
        max_output_tokens=256,
        protected_facts=(),
        summarize=lambda _prompt, _tokens: _empty(),
    )

    assert result is None


@pytest.mark.asyncio
async def test_compaction_retries_prompt_too_long_with_complete_turn_truncation():
    compactor = _compactor(
        max_input_tokens=10_000,
        preserve_recent_min_tokens=5,
        preserve_recent_max_tokens=5,
    )
    prompts = []

    async def summarize(prompt: str, _tokens: int) -> str:
        prompts.append(prompt)
        if len(prompts) == 1:
            raise CompactionPromptTooLong
        return _nine_section_summary("after PTL retry")

    result = await compactor.compact(
        (
            _message(1, MessageRole.USER, MessageKind.TEXT, "first request"),
            _message(2, MessageRole.ASSISTANT, MessageKind.TOOL_CALLS, "", {"tool_calls": [{"id": "call-1"}]}),
            _message(3, MessageRole.TOOL, MessageKind.TOOL_RESULT, "first result", {"tool_call_id": "call-1"}),
            _message(4, MessageRole.USER, MessageKind.TEXT, "second request"),
            _message(5, MessageRole.ASSISTANT, MessageKind.TEXT, "second response"),
            _message(6, MessageRole.USER, MessageKind.TEXT, "tail"),
        ),
        context_window_tokens=20_000,
        max_output_tokens=256,
        protected_facts=(),
        summarize=summarize,
    )

    assert result is not None
    assert len(prompts) == 2
    assert "first request" not in prompts[1]
    assert "first result" not in prompts[1]
    assert result.coverage_start_message_id == "m-4"
    assert result.ptl_trimmed_message_ids == ("m-1", "m-2", "m-3")


@pytest.mark.asyncio
async def test_compaction_updates_previous_summary_and_keeps_original_coverage_start():
    compactor = _compactor(
        max_input_tokens=100,
        preserve_recent_min_tokens=5,
        preserve_recent_max_tokens=5,
    )
    previous = MessageRecord(
        message_id="summary-1",
        session_id="s-1",
        run_id="r-1",
        sequence=3,
        role=MessageRole.SYSTEM,
        kind=MessageKind.COMPACTION,
        content=_nine_section_summary("original goal"),
        protocol={"strategy": "llm_claude_snapshot_v3"},
        coverage_start_message_id="m-1",
        coverage_end_message_id="m-1",
        tail_start_message_id="m-2",
        created_at=datetime.now(timezone.utc),
    )
    prompts = []

    async def summarize(prompt: str, _tokens: int) -> str:
        prompts.append(prompt)
        return _nine_section_summary("updated goal")

    result = await compactor.compact(
        (
            _message(1, MessageRole.USER, MessageKind.TEXT, "first"),
            _message(2, MessageRole.ASSISTANT, MessageKind.TEXT, "second"),
            previous,
            _message(4, MessageRole.USER, MessageKind.TEXT, "third " * 100),
            _message(5, MessageRole.ASSISTANT, MessageKind.TEXT, "tail"),
        ),
        context_window_tokens=8000,
        max_output_tokens=256,
        protected_facts=(),
        summarize=summarize,
    )

    assert result is not None
    assert "<host_previous_summary>" in prompts[0]
    assert "original goal" in prompts[0]
    assert result.coverage_start_message_id == "m-1"
    assert result.coverage_end_message_id == "m-4"


async def _empty() -> str:
    return ""
