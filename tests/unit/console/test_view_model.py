from fleetops.console.view_model import (
    AssistantDelta,
    AssistantStarted,
    CancelRequested,
    CommandFailed,
    ConsolePhase,
    ConsoleUiReducer,
    ToolCompleted,
    ToolFailed,
    ToolPrepared,
    TurnCompleted,
    InteractionRequested,
    InteractionDecided,
)
from types import SimpleNamespace


def test_assistant_delta_uses_stable_key_and_rejects_cross_block_append():
    reducer = ConsoleUiReducer()
    reducer.reduce(AssistantStarted("run-1"))
    reducer.reduce(AssistantDelta("run-1", "block-1", "hello"))
    state = reducer.reduce(AssistantDelta("run-1", "block-2", "wrong"))

    assert state.active is not None
    assert state.active.content == "hello"
    assert state.diagnostics == ("assistant delta key mismatch: run-1/block-2",)


def test_tool_terminal_is_idempotent_and_committed_once():
    reducer = ConsoleUiReducer()
    reducer.reduce(ToolPrepared("run-1", "call-1", "read_workspace_file"))
    reducer.reduce(ToolCompleted("run-1", "read_workspace_file", "call-1", "ok"))
    state = reducer.reduce(
        ToolCompleted("run-1", "read_workspace_file", "call-1", "duplicate")
    )

    assert len(state.scrollback) == 1
    assert state.scrollback[0].content == "ok"
    assert state.active is None


def test_unknown_tool_effect_is_not_downgraded_to_failed_or_success():
    reducer = ConsoleUiReducer()
    reducer.reduce(ToolPrepared("run-1", "call-1", "run_command"))
    state = reducer.reduce(ToolFailed(
        "run-1", "run_command", "call-1",
        "Effect could not be confirmed", status="unknown",
    ))
    assert state.scrollback[0].details["status"] == "unknown"


def test_phase_priority_is_error_cancel_wait_tool_thinking_ready():
    reducer = ConsoleUiReducer()
    assert reducer.state.phase is ConsolePhase.READY
    assert reducer.reduce(AssistantStarted("run-1")).phase is ConsolePhase.THINKING
    assert reducer.reduce(ToolPrepared("run-1", "call-1", "tool")).phase is ConsolePhase.TOOL
    assert reducer.reduce(InteractionRequested(SimpleNamespace())).phase is ConsolePhase.WAITING
    assert reducer.reduce(CancelRequested()).phase is ConsolePhase.CANCELLING
    assert reducer.reduce(CommandFailed("failed")).phase is ConsolePhase.ERROR


def test_turn_completion_clears_unfinished_completion_tool_projection():
    reducer = ConsoleUiReducer()
    reducer.reduce(ToolPrepared("run-1", "completion-1", "fleetops_submit_completion"))

    state = reducer.reduce(TurnCompleted("run-1", "completed"))

    assert state.active is None
    assert state.active_run_id is None
    assert state.phase is ConsolePhase.READY


def test_rejected_interaction_updates_the_same_entry_in_place():
    request = SimpleNamespace(
        interaction_id="interaction-1", kind="approval", safe_payload={
            "preview": {"summary": "Write one file"}
        }, source_run_id="run-1", created_at=None,
    )
    reducer = ConsoleUiReducer()
    pending = reducer.reduce(InteractionRequested(request))
    decided = reducer.reduce(InteractionDecided("rejected"))

    assert len(pending.scrollback) == len(decided.scrollback) == 1
    assert pending.scrollback[0].entry_id == decided.scrollback[0].entry_id
    assert decided.scrollback[0].content == "Rejected · no action executed"


def test_session_approval_and_input_answer_have_distinct_decision_text():
    request = SimpleNamespace(
        interaction_id="interaction-1", kind="approval", safe_payload={},
        source_run_id="run-1", created_at=None,
    )
    reducer = ConsoleUiReducer()
    reducer.reduce(InteractionRequested(request))
    approved = reducer.reduce(InteractionDecided("approved_session"))
    assert approved.scrollback[0].content == (
        "Approved for session · executing frozen action"
    )

    input_request = SimpleNamespace(
        interaction_id="interaction-2", kind="user_input",
        safe_payload={"prompt": "Which service?"},
        source_run_id="run-2", created_at=None,
    )
    reducer.reduce(InteractionRequested(input_request))
    answered = reducer.reduce(InteractionDecided("answered"))
    assert answered.scrollback[-1].content == "Input submitted · continuing Run"
