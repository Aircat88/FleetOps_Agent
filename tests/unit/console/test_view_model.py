from fleetops.console.view_model import (
    AssistantDelta,
    AssistantStarted,
    CancelRequested,
    CommandFailed,
    ConsolePhase,
    ConsoleUiReducer,
    ToolCompleted,
    ToolPrepared,
    TurnCompleted,
    InteractionRequested,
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
