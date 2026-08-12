"""Deterministic canary, verification, stop, and step-audit orchestration."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from typing import Any

from fleetops.application.ports.audit import (
    AuditPort,
    ControlledExecutionAuditRecord,
)
from fleetops.application.ports.remote_access import (
    ControlledShellCommand,
    DispatchStatus,
    EffectStatus,
    RemoteAccess,
    RemoteAccessError,
    RemoteCommand,
)


@dataclass(frozen=True, slots=True)
class ExecutionCorrelation:
    run_id: str
    actor_id: str
    environment_id: str
    session_id: str
    session_revision: int
    call_id: str
    prepared_action_id: str
    prepared_action_hash: str
    approval_id: str
    authorization_id: str
    raise_if_cancelled: Callable[[], None]
    emit_event: Callable[[str, dict[str, Any]], Awaitable[object]]


class ControlledExecutionService:
    def __init__(
        self, remote: RemoteAccess, audit: AuditPort, working_directory: str
    ) -> None:
        self._remote = remote
        self._audit = audit
        self._working_directory = working_directory

    async def execute(self, plan: Any, context: ExecutionCorrelation) -> dict[str, Any]:
        completed: list[str] = []
        results: list[dict[str, Any]] = []
        write_results: dict[str, dict[str, Any]] = {}
        stop_reason: str | None = None
        execution_status = "completed"

        await self._emit(
            context, "action_execution_started",
            prepared_action_id=context.prepared_action_id,
        )
        for batch_index, batch in enumerate(plan.batches):
            if batch_index == 0 and len(batch.target_ids) != 1:
                raise ValueError("first controlled batch must be a single-target canary")
            for target_id in batch.target_ids:
                context.raise_if_cancelled()
                for step in (item for item in batch.write_steps if item.target_id == target_id):
                    context.raise_if_cancelled()
                    command_text = step.command.canonical_text
                    digest = hashlib.sha256(command_text.encode("utf-8")).hexdigest()
                    if not await self._step_audit(
                        context,
                        event="write_step_started",
                        batch_id=batch.batch_id,
                        step_id=step.step_id,
                        target_id=target_id,
                        command_digest=digest,
                    ):
                        stop_reason = "controlled_step_audit_failed"
                        break
                    await self._emit_step(
                        context, "action_step_started", batch.batch_id,
                        step.step_id, target_id, "write"
                    )
                    try:
                        remote_result = await self._remote.run_shell(
                            target_id,
                            ControlledShellCommand(
                                step.step_id,
                                command_text,
                                "bash",
                                self._working_directory,
                            ),
                            timeout_seconds=step.timeout_seconds,
                        )
                        item = {
                            "step_id": step.step_id,
                            "target_id": target_id,
                            "stage": "write",
                            "dispatch_status": remote_result.dispatch_status.value,
                            "effect_status": remote_result.effect_status.value,
                            "exit_status": remote_result.exit_status,
                            "stdout": remote_result.stdout,
                            "stderr": remote_result.stderr,
                            "duration_ms": remote_result.duration_ms,
                            "error_code": remote_result.error_code,
                            "assertion_passed": None,
                        }
                    except RemoteAccessError as exc:
                        item = {
                            "step_id": step.step_id,
                            "target_id": target_id,
                            "stage": "write",
                            "dispatch_status": exc.dispatch_status.value,
                            "effect_status": exc.effect_status.value,
                            "exit_status": None,
                            "stdout": "",
                            "stderr": "",
                            "duration_ms": 0,
                            "error_code": exc.code,
                            "assertion_passed": None,
                        }
                    results.append(item)
                    write_results[step.step_id] = item
                    completed_audit = await self._step_audit(
                        context,
                        event="write_step_completed",
                        batch_id=batch.batch_id,
                        step_id=step.step_id,
                        target_id=target_id,
                        command_digest=digest,
                        result=item,
                    )
                    await self._emit_step(
                        context, "action_step_completed", batch.batch_id,
                        step.step_id, target_id, "write", item
                    )
                    if not completed_audit:
                        stop_reason = "controlled_step_audit_failed"
                    elif item["effect_status"] == EffectStatus.UNKNOWN.value:
                        stop_reason = item["error_code"] or "controlled_execution_stopped"
                        execution_status = "unknown"
                    elif item["dispatch_status"] != DispatchStatus.ACKNOWLEDGED.value or item["exit_status"] != 0:
                        stop_reason = item["error_code"] or "controlled_write_failed"
                    if stop_reason:
                        break
                if stop_reason:
                    break

                for step in (item for item in batch.verification_steps if item.target_id == target_id):
                    context.raise_if_cancelled()
                    if step.kind == "command":
                        digest_source = "\x00".join(step.argv)
                    else:
                        digest_source = step.model_dump_json()
                    digest = hashlib.sha256(digest_source.encode("utf-8")).hexdigest()
                    if not await self._step_audit(
                        context,
                        event="verification_started",
                        batch_id=batch.batch_id,
                        step_id=step.step_id,
                        target_id=target_id,
                        command_digest=digest,
                    ):
                        stop_reason = "controlled_step_audit_failed"
                        break
                    await self._emit_step(
                        context, "action_step_started", batch.batch_id,
                        step.step_id, target_id, "verification"
                    )
                    try:
                        if step.kind == "command":
                            observed = await self._remote.run(
                                target_id,
                                RemoteCommand(step.step_id, step.argv),
                                timeout_seconds=step.timeout_seconds,
                            )
                            exit_status = observed.exit_status
                            stdout = observed.stdout
                            stderr = observed.stderr
                            duration_ms = observed.duration_ms
                        else:
                            source = write_results[step.source_step_id]
                            exit_status = source["exit_status"]
                            stdout = source["stdout"]
                            stderr = source["stderr"]
                            duration_ms = 0
                        passed = self._assertion_passed(
                            step.assertion,
                            exit_status=exit_status,
                            stdout=stdout,
                            stderr=stderr,
                        )
                        item = {
                            "step_id": step.step_id,
                            "target_id": target_id,
                            "stage": "verification",
                            "dispatch_status": DispatchStatus.ACKNOWLEDGED.value,
                            "effect_status": (EffectStatus.SUCCEEDED if passed else EffectStatus.FAILED).value,
                            "exit_status": exit_status,
                            "stdout": stdout,
                            "stderr": stderr,
                            "duration_ms": duration_ms,
                            "error_code": None if passed else "controlled_verification_failed",
                            "assertion_passed": passed,
                        }
                    except RemoteAccessError as exc:
                        item = {
                            "step_id": step.step_id,
                            "target_id": target_id,
                            "stage": "verification",
                            "dispatch_status": exc.dispatch_status.value,
                            "effect_status": EffectStatus.FAILED.value,
                            "exit_status": None,
                            "stdout": "",
                            "stderr": "",
                            "duration_ms": 0,
                            "error_code": exc.code,
                            "assertion_passed": False,
                        }
                    results.append(item)
                    completed_audit = await self._step_audit(
                        context,
                        event="verification_completed",
                        batch_id=batch.batch_id,
                        step_id=step.step_id,
                        target_id=target_id,
                        command_digest=digest,
                        result=item,
                    )
                    await self._emit_step(
                        context, "action_verification_completed",
                        batch.batch_id, step.step_id, target_id, "verification", item
                    )
                    if not completed_audit:
                        stop_reason = "controlled_step_audit_failed"
                    elif not item["assertion_passed"]:
                        stop_reason = item["error_code"] or "controlled_verification_failed"
                    if stop_reason:
                        break
                if stop_reason:
                    break
                completed.append(target_id)
            if stop_reason:
                break

        not_started = tuple(target for target in plan.target_ids if not any(
            item["target_id"] == target for item in results
        ))
        if stop_reason and execution_status != "unknown":
            execution_status = "stopped"
        if stop_reason:
            await self._step_audit(
                context,
                event="execution_stopped",
                batch_id=None,
                step_id=None,
                target_id=None,
                command_digest=None,
                error_code=stop_reason,
            )
            await self._emit(
                context,
                "action_execution_stopped",
                prepared_action_id=context.prepared_action_id,
                error_code=stop_reason,
            )
        return {
            "execution_status": execution_status,
            "completed_target_ids": tuple(completed),
            "not_started_target_ids": not_started,
            "stop_reason": stop_reason,
            "step_results": tuple(results),
        }

    @staticmethod
    def _assertion_passed(
        assertion: Any,
        *,
        exit_status: int | None,
        stdout: str,
        stderr: str,
    ) -> bool:
        return (
            exit_status == assertion.expected_exit_status
            and all(value in stdout for value in assertion.stdout_contains)
            and all(value not in stdout for value in assertion.stdout_not_contains)
            and all(value in stderr for value in assertion.stderr_contains)
            and all(value not in stderr for value in assertion.stderr_not_contains)
        )

    async def _step_audit(
        self,
        context: ExecutionCorrelation,
        *,
        event: str,
        batch_id: str | None,
        step_id: str | None,
        target_id: str | None,
        command_digest: str | None,
        result: dict[str, Any] | None = None,
        error_code: str | None = None,
    ) -> bool:
        result = result or {}
        record = ControlledExecutionAuditRecord(
            event=event,
            occurred_at=datetime.now(timezone.utc),
            session_id=context.session_id,
            session_revision=context.session_revision,
            run_id=context.run_id,
            call_id=context.call_id,
            prepared_action_id=context.prepared_action_id,
            prepared_action_hash=context.prepared_action_hash,
            approval_id=context.approval_id,
            authorization_id=context.authorization_id,
            actor_id=context.actor_id,
            environment_id=context.environment_id,
            batch_id=batch_id,
            step_id=step_id,
            target_id=target_id,
            command_digest=command_digest,
            dispatch_status=result.get("dispatch_status"),
            effect_status=result.get("effect_status"),
            exit_status=result.get("exit_status"),
            verification_passed=result.get("assertion_passed"),
            error_code=error_code or result.get("error_code"),
        )
        try:
            await self._audit.append(record)
            return True
        except asyncio.CancelledError:
            raise
        except Exception:
            return False

    @staticmethod
    async def _emit(
        context: ExecutionCorrelation, event_type: str, **payload: Any
    ) -> None:
        await context.emit_event(event_type, payload)

    @staticmethod
    async def _emit_step(
        context: ExecutionCorrelation,
        event_type: str,
        batch_id: str,
        step_id: str,
        target_id: str,
        stage: str,
        result: dict[str, Any] | None = None,
    ) -> None:
        payload = {
            "prepared_action_id": context.prepared_action_id,
            "batch_id": batch_id,
            "step_id": step_id,
            "target_id": target_id,
            "stage": stage,
        }
        if result is not None:
            payload.update(
                dispatch_status=result.get("dispatch_status"),
                effect_status=result.get("effect_status"),
                error_code=result.get("error_code"),
                assertion_passed=result.get("assertion_passed"),
            )
        await context.emit_event(event_type, payload)
