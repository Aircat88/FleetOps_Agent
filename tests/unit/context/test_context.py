from __future__ import annotations

import json

from fleetops.tools.core.types import ToolDirective, ToolOutcome, ToolResult
from fleetops.context.instructions import ProjectInstructionResolver
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.config.context import ContextSettings
from fleetops.llm.types import LLMMessage, LLMRole, LLMToolCall


def test_truncated_tool_result_remains_valid_json():
    assembler = FleetOpsContextAssembler(
        ContextSettings(
            max_evidence_tokens=100,
            max_packet_bytes=500,
            max_packet_chars=500,
        )
    )
    content, truncated = assembler.project_tool_outcome(
        ToolOutcome(ToolResult.success(
            "large result",
            data={"stdout": "0123456789" * 1000},
            artifact_refs=("ev-large",),
        ), ToolDirective.CONTINUE_REASONING)
    )

    payload = json.loads(content)
    assert truncated is True
    assert payload["status"] == "success"
    assert payload["data"]["truncated"] is True
    assert payload["data"]["original_bytes"] > len(content.encode("utf-8"))
    assert payload["evidence_refs"] == ["ev-large"]


def test_projector_combines_llm_summary_with_recent_tail():
    assembler = FleetOpsContextAssembler(ContextSettings(max_tokens=257))
    inventory_call = LLMToolCall(
        id="inventory-1",
        name="fleetops_get_environment_context",
        arguments_json="{}",
    )
    messages = (
        LLMMessage(role=LLMRole.USER, content="old " + "x" * 2000),
        LLMMessage(role=LLMRole.ASSISTANT, tool_calls=(inventory_call,)),
        LLMMessage(
            role=LLMRole.TOOL,
            tool_call_id="inventory-1",
            content='{"environment":"demo"}',
        ),
        LLMMessage(role=LLMRole.USER, content="recent one"),
        LLMMessage(role=LLMRole.ASSISTANT, content="noted"),
        LLMMessage(role=LLMRole.USER, content="recent two"),
        LLMMessage(role=LLMRole.ASSISTANT, content="noted"),
        LLMMessage(role=LLMRole.USER, content="recent three"),
    )
    selected = assembler.project_compacted_history(
        messages,
        summary="invalid_arguments plan_step_id_not_unique ev-plan",
        context_window_tokens=None,
        max_output_tokens=None,
    )

    assert all("old " not in (message.content or "") for message in selected)
    assert "plan_step_id_not_unique" in selected[0].content
    assert "invalid_arguments" in selected[0].content
    assert "ev-plan" in selected[0].content


def test_single_turn_compaction_keeps_recent_tool_exchange_without_dangling_calls():
    messages = [LLMMessage(role=LLMRole.USER, content="one long operator request")]
    for index in range(6):
        name = "fleetops_get_environment_context" if index == 0 else "test_lookup"
        call = LLMToolCall(
            id=f"call-{index}",
            name=name,
            arguments_json="{}",
        )
        messages.extend(
            (
                LLMMessage(role=LLMRole.ASSISTANT, tool_calls=(call,)),
                LLMMessage(
                    role=LLMRole.TOOL,
                    tool_call_id=call.id,
                    content=f'{{"index":{index},"payload":"' + "x" * 500 + '"}',
                ),
            )
        )
    assembler = FleetOpsContextAssembler(ContextSettings(max_tokens=257))

    selected = assembler.project_compacted_history(
        tuple(messages),
        summary="anchored summary",
        context_window_tokens=None,
        max_output_tokens=None,
    )

    assert len(selected) < len(messages) + 1
    selected_call_ids = {
        call.id for message in selected for call in message.tool_calls
    }
    selected_result_ids = {
        message.tool_call_id
        for message in selected
        if message.role is LLMRole.TOOL
    }
    assert selected_call_ids == selected_result_ids
    assert "call-5" in selected_call_ids
    assert "call-0" not in selected_call_ids
    assert "call-1" not in selected_call_ids


def test_history_compaction_summarizes_oversized_plain_message_and_keeps_tail():
    messages = (
        LLMMessage(role=LLMRole.USER, content="x" * 2000),
        LLMMessage(role=LLMRole.ASSISTANT, content="recent response"),
    )
    assembler = FleetOpsContextAssembler(ContextSettings(max_tokens=257))

    selected = assembler.project_compacted_history(
        messages,
        summary="anchored summary",
        context_window_tokens=None,
        max_output_tokens=None,
    )

    assert selected[0].role is LLMRole.SYSTEM
    assert "anchored summary" in (selected[0].content or "")
    assert selected[-1] is messages[-1]
    assert messages[0] not in selected


def test_project_instructions_apply_parent_before_nearest_override(tmp_path):
    (tmp_path / "AGENTS.md").write_text("root", encoding="utf-8")
    (tmp_path / "src" / "feature").mkdir(parents=True)
    (tmp_path / "src" / "AGENTS.md").write_text("parent", encoding="utf-8")
    (tmp_path / "src" / "feature" / "AGENTS.md").write_text(
        "nearest", encoding="utf-8"
    )

    documents = ProjectInstructionResolver().resolve(
        tmp_path, ("src/feature/module.py",)
    )

    assert [item.path for item in documents] == [
        "AGENTS.md",
        "src/AGENTS.md",
        "src/feature/AGENTS.md",
    ]
    assert [item.content for item in documents] == ["root", "parent", "nearest"]
