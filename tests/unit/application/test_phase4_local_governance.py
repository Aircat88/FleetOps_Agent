import pytest
from fleetops.application.ports.local_execution import (
    AnalysisCompleteness,
    LocalEffect,
    ParsedCommandElement,
    ParsedCommandSegment,
    ParsedLocalCommand,
    local_actual_effect,
)
from fleetops.application.services.local_execution import (
    analyze_local_command,
    normalize_local_execution,
)
from fleetops.application.ports.local_execution import LocalExecutionSettingsSnapshot

from fleetops.application.services.prepared_action_service import (
    ActionPreview,
    EffectDescriptor,
    PolicySnapshot,
    PreparedActionError,
    PreparedActionService,
    ReplaySemantics,
    LocalExecutionSnapshot,
    NoExecutionSnapshot,
)
from fleetops.application.services.verification_service import VerificationContract


def _action():
    return PreparedActionService().create(
        actor_id="operator", session_id="session-1",
        session_scope_revision=2, config_revision=3, environment_id="demo",
        root_user_message_id="root-1", source_run_id="run-1",
        source_call_id="call-1", requested_by="model", tool_name="edit_file",
        tool_version="1", tool_schema_hash="a" * 64,
        parser_id=None, parser_version=None, executor_version="workspace-v1",
        adapter_version=None,
        normalized_arguments={"path": "test.txt", "content": "value"},
        resolved_targets=(), workspace_root="D:/workspace", identity_refs=(),
        inventory_snapshot_id=None, execution_snapshot=NoExecutionSnapshot(),
        effect=EffectDescriptor(effect_class="write", external_side_effect=True, reversible=True),
        preview=ActionPreview(kind="workspace.edit", summary="Edit test.txt", details={"path": "test.txt"}),
        verification_contract=VerificationContract(
            contract_id="workspace:test.txt", required=True, owner="tool",
            method="workspace_content_hash", target_refs=("test.txt",),
            success_criteria={"matches": True}, unavailable_policy="block",
        ),
        replay_semantics=ReplaySemantics.NON_REPLAYABLE, idempotency_key=None,
        policy_snapshot=PolicySnapshot(
            policy_version="policy-v1", config_revision=3,
            session_scope_revision=2, capability_clauses=(), rule_set_refs=(),
        ),
    )


def test_prepared_action_hash_binds_every_nested_execution_fact():
    action = _action()
    PreparedActionService.verify(action)
    with pytest.raises(PreparedActionError, match="hash"):
        PreparedActionService.verify(
            action.model_copy(update={"workspace_root": "D:/other"})
        )


def test_prepared_action_timestamps_and_identity_are_runtime_owned():
    action = _action()
    assert action.action_id.startswith("action-")
    assert action.expires_at > action.created_at
    assert action.action_hash != "0" * 64


def test_legacy_empty_execution_snapshot_upgrades_to_typed_none():
    payload = _action().model_dump(mode="json")
    payload["execution_snapshot"] = {}

    restored = type(_action()).model_validate(payload)

    assert isinstance(restored.execution_snapshot, NoExecutionSnapshot)


def test_local_execution_snapshot_requires_typed_frozen_execution():
    with pytest.raises(Exception):
        LocalExecutionSnapshot.model_validate({
            "kind": "local_execution",
            "schema_version": "v1",
            "execution": {"schema_version": "unsupported"},
        })


def _parsed(*values: str) -> ParsedLocalCommand:
    return ParsedLocalCommand(
        parser_id="fixture",
        parser_version="1",
        commands=(ParsedCommandSegment(
            elements=tuple(
                ParsedCommandElement(text=value, ast_type="StringConstantExpressionAst")
                for value in values
            ),
            invocation_operator="Unknown",
        ),),
        token_kinds=(),
    )


class _FixtureParser:
    parser_id = "phase62-fixture"
    parser_version = "1"

    def parse(self, command_text: str) -> ParsedLocalCommand:
        return _parsed(*command_text.split())


def test_reviewed_powershell_query_is_read_but_external_version_is_unknown(tmp_path):
    builtin = analyze_local_command(_parsed("Get-Command", "python"), str(tmp_path))
    external = analyze_local_command(_parsed("fixture-runtime", "--version"), str(tmp_path))

    assert builtin.completeness is AnalysisCompleteness.COMPLETE
    assert builtin.effects == {LocalEffect.WORKSPACE_READ}
    assert external.completeness is AnalysisCompleteness.INCOMPLETE
    assert external.effects == {LocalEffect.UNKNOWN}
    assert external.reason_codes == ("unsupported_command:fixture-runtime",)


def test_cross_domain_local_investigations_share_schema_protocol_and_effect_path(tmp_path):
    settings = LocalExecutionSettingsSnapshot(
        observe_window_ms=10,
        global_timeout_ms=1000,
        pending_output_limit_chars=1000,
        tail_output_limit_chars=1000,
        doom_loop_threshold=2,
        termination_grace_ms=100,
    )
    parser = _FixtureParser()
    commands = (
        "Get-Command python",
        "Get-Command java",
        "Get-Command node",
        "Get-Command fixture-7f39c2",
    )
    executions = tuple(
        normalize_local_execution(
            action="start",
            command_text=command,
            working_directory=str(tmp_path),
            shell_dialect="powershell",
            process_id=None,
            workspace_root=str(tmp_path),
            session_id="session-1",
            source_run_id="run-1",
            source_call_id=f"call-{index}",
            retention_scope="run",
            settings=settings,
            parser=parser,
            policy_version="policy-v1",
            executor_version="executor-v1",
        )
        for index, command in enumerate(commands)
    )

    assert {local_actual_effect(item) for item in executions} == {"read"}
    assert {item.analysis.evidence[0].provenance for item in executions} == {
        "builtin_effect_rule:v1"
    }
    assert {item.schema_version for item in executions} == {"frozen-local-execution-v1"}


def test_dynamic_local_execution_is_normalized_once_before_dispatch():
    class CountingParser(_FixtureParser):
        def __init__(self):
            self.calls = 0

        def parse(self, command_text: str) -> ParsedLocalCommand:
            self.calls += 1
            return super().parse(command_text)

    parser = CountingParser()
    settings = LocalExecutionSettingsSnapshot(
        observe_window_ms=10,
        global_timeout_ms=1000,
        pending_output_limit_chars=1000,
        tail_output_limit_chars=1000,
        doom_loop_threshold=2,
        termination_grace_ms=100,
    )
    execution = normalize_local_execution(
        action="start",
        command_text="Get-Command fixture-runtime",
        working_directory=".",
        shell_dialect="powershell",
        process_id=None,
        workspace_root=".",
        session_id="session-1",
        source_run_id="run-1",
        source_call_id="call-1",
        retention_scope="run",
        settings=settings,
        parser=parser,
        policy_version="policy-v1",
        executor_version="executor-v1",
    )

    assert parser.calls == 1
    assert local_actual_effect(execution) == "read"
