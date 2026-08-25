"""Authenticated WebSocket transport for FleetOps Session commands and events."""

from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from uuid import uuid4

from pydantic import ValidationError
from starlette.websockets import WebSocket, WebSocketDisconnect

from fleetops.agents.fleetops.session_schemas import SessionErrorCode, SessionServiceError
from fleetops.agents.fleetops.session_store import SessionMode
from fleetops.webui.auth import WebUITokenManager, is_local_origin
from fleetops.webui.event_hub import EventSubscription, SessionEventHub
from fleetops.webui.projections import event_payload, session_payload, thread_payload
from fleetops.webui.ws_protocol import (
    AttachFrame,
    CompactFrame,
    INBOUND_FRAME_ADAPTER,
    InteractionResponseFrame,
    MessageFrame,
    NewChatFrame,
    SetModelFrame,
    StopFrame,
    SessionControlsFrame,
)
from fleetops.infrastructure.attachments.service import AttachmentError
from fleetops.plugins.memory.module import MEMORY_SERVICE
from fleetops.application.services.memory_service import MemoryServiceError


class WebUIGateway:
    def __init__(
        self,
        application,
        *,
        event_hub: SessionEventHub,
        tokens: WebUITokenManager,
        actor_id: str = "fleetops-webui",
        max_frame_bytes: int = 128 * 1024,
    ) -> None:
        self.application = application
        self.events = event_hub
        self.tokens = tokens
        self.actor_id = actor_id
        self.environment_id = application.profile.environment_id
        self.max_frame_bytes = max_frame_bytes
        self._tasks: set[asyncio.Task[object]] = set()

    async def websocket(self, websocket: WebSocket) -> None:
        if not is_local_origin(websocket.headers.get("origin")) or not self.tokens.validate(
            websocket.query_params.get("token")
        ):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        subscriptions: dict[str, tuple[EventSubscription, asyncio.Task[None]]] = {}
        outbound: asyncio.Queue[dict[str, object]] = asyncio.Queue(maxsize=512)

        async def send(payload: dict[str, object]) -> None:
            if outbound.full():
                with suppress(asyncio.QueueEmpty):
                    outbound.get_nowait()
            with suppress(asyncio.QueueFull):
                outbound.put_nowait(payload)

        async def attach(session_id: str) -> None:
            result = await self.application.sessions.read_session_history(
                session_id=session_id, actor_id=self.actor_id
            )
            if session_id not in subscriptions:
                subscription = self.events.subscribe(session_id)
                task = asyncio.create_task(self._forward_guarded(subscription, send))
                subscriptions[session_id] = (subscription, task)
            await send({"type": "attached", **thread_payload(result)})

        receive_task = asyncio.create_task(websocket.receive())
        outbound_task = asyncio.create_task(outbound.get())
        try:
            while True:
                completed, _ = await asyncio.wait(
                    (receive_task, outbound_task),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if outbound_task in completed:
                    await websocket.send_json(outbound_task.result())
                    outbound_task = asyncio.create_task(outbound.get())
                if receive_task not in completed:
                    continue
                message = receive_task.result()
                if message.get("type") == "websocket.disconnect":
                    break
                receive_task = asyncio.create_task(websocket.receive())
                raw = message.get("text")
                if raw is None:
                    await send(self._error("binary_frames_unsupported", "Binary frames are unsupported"))
                    continue
                if len(raw.encode("utf-8")) > self.max_frame_bytes:
                    await send(self._error("frame_too_large", "Frame exceeds the configured limit"))
                    continue
                try:
                    frame = INBOUND_FRAME_ADAPTER.validate_python(json.loads(raw))
                    if isinstance(frame, NewChatFrame):
                        metadata = await self.application.sessions.create_session(
                            environment_id=self.environment_id,
                            actor_id=self.actor_id,
                            project_id=frame.project_id,
                            mode=SessionMode(frame.mode),
                            machine_scope=frame.machine_scope,
                            model_id=frame.model_id,
                        )
                        await attach(metadata.session_id)
                    elif isinstance(frame, AttachFrame):
                        await attach(frame.session_id)
                    elif isinstance(frame, MessageFrame):
                        if frame.session_id not in subscriptions:
                            raise PermissionError("Session must be attached before sending a message")
                        if frame.text.strip() == "/remember" or frame.text.strip().startswith("/remember "):
                            self._spawn(self._remember(frame, send))
                        elif _memory_toggle(frame.text) is not None:
                            self._spawn(self._set_memory_enabled(frame, send))
                        else:
                            self._spawn(self._submit(frame, send))
                    elif isinstance(frame, CompactFrame):
                        if frame.session_id not in subscriptions:
                            raise PermissionError("Session must be attached before compacting")
                        self._spawn(self._compact(frame, send))
                    elif isinstance(frame, StopFrame):
                        if frame.session_id not in subscriptions:
                            raise PermissionError("Session must be attached before cancelling")
                        result = await self.application.sessions.cancel_run(
                            session_id=frame.session_id, actor_id=self.actor_id
                        )
                        await send({"type": "cancel_requested", **result.model_dump(mode="json")})
                    elif isinstance(frame, InteractionResponseFrame):
                        if frame.session_id not in subscriptions:
                            raise PermissionError("Session must be attached before replying")
                        self._spawn(self._reply(frame, send))
                    elif isinstance(frame, SessionControlsFrame):
                        if frame.session_id not in subscriptions:
                            raise PermissionError("Session must be attached before changing controls")
                        metadata = await self._set_controls(frame)
                        await send({"type": "session_updated", "session": session_payload(metadata)})
                    elif isinstance(frame, SetModelFrame):
                        if frame.session_id not in subscriptions:
                            raise PermissionError("Session must be attached before changing model")
                        metadata = await self.application.sessions.set_model(
                            session_id=frame.session_id,
                            model_id=frame.model_id,
                            actor_id=self.actor_id,
                            expected_revision=frame.revision,
                        )
                        await send({"type": "session_updated", "session": session_payload(metadata)})
                except ValidationError:
                    await send(self._error("invalid_frame", "Frame validation failed"))
                except PermissionError as exc:
                    await send(self._error("invalid_frame", str(exc)))
                except (json.JSONDecodeError, ValueError):
                    await send(self._error("invalid_frame", "Invalid frame payload"))
                except SessionServiceError as exc:
                    await send(self._error(exc.code.value, str(exc)))
        except WebSocketDisconnect:
            pass
        finally:
            receive_task.cancel()
            outbound_task.cancel()
            for subscription, task in subscriptions.values():
                subscription.close()
                task.cancel()
            for _, task in subscriptions.values():
                with suppress(asyncio.CancelledError):
                    await task

    async def _forward(self, subscription: EventSubscription, send) -> None:
        while True:
            event = await subscription.queue.get()
            payload = event_payload(event)
            if payload["type"] in {"fleetops_approval", "fleetops_input"}:
                result = None
                for _ in range(100):
                    result = await self.application.sessions.resume_session(
                        session_id=event.session_id, actor_id=self.actor_id
                    )
                    if result.interaction_request is not None:
                        break
                    await asyncio.sleep(0.05)
                if result is not None and result.interaction_request is not None:
                    payload["interaction"] = result.interaction_request.model_dump(mode="json")
                    payload["session"] = session_payload(result.metadata)
                elif result is not None:
                    payload["session"] = session_payload(result.metadata)
            await send(payload)

    async def _forward_guarded(self, subscription: EventSubscription, send) -> None:
        try:
            await self._forward(subscription, send)
        except asyncio.CancelledError:
            raise
        except Exception:
            await send(self._error("event_delivery_failed", "FleetOps event delivery failed", session_id=subscription.session_id))

    async def _submit(self, frame: MessageFrame, send) -> object:
        try:
            if frame.attachment_ids:
                await self.application.attachments.validate_for_message(
                    frame.attachment_ids,
                    actor_id=self.actor_id,
                    session_id=frame.session_id,
                )
            result = await self.application.sessions.submit_message(
                session_id=frame.session_id,
                user_input=frame.text,
                actor_id=self.actor_id,
                expected_revision=frame.revision,
                selected_skill_ids=frame.selected_skill_ids,
                attachment_ids=frame.attachment_ids,
            )
            metadata = await self.application.sessions.get_session(
                session_id=frame.session_id, actor_id=self.actor_id
            )
            await send({"type": "session_updated", "session": session_payload(metadata)})
            await send(
                {
                    "type": "turn_end",
                    "session_id": frame.session_id,
                    "run_id": result.run_id,
                    "status": result.run.status,
                    **(
                        {"answer": result.response.answer}
                        if result.response.answer and result.response.answer.strip()
                        else {}
                    ),
                }
            )
            return result
        except SessionServiceError as exc:
            await send(self._error(exc.code.value, str(exc), session_id=frame.session_id))
            await send({"type": "turn_end", "session_id": frame.session_id, "status": "failed"})
            return exc
        except AttachmentError as exc:
            await send(self._error(exc.code, str(exc), session_id=frame.session_id))
            await send({"type": "turn_end", "session_id": frame.session_id, "status": "failed"})
            return exc
        except Exception:
            correlation_id = uuid4().hex
            await send(self._error(
                "run_failed",
                f"FleetOps run failed (reference: {correlation_id})",
                session_id=frame.session_id,
            ))
            await send({"type": "turn_end", "session_id": frame.session_id, "status": "failed"})
            return None

    async def _compact(self, frame: CompactFrame, send) -> object:
        try:
            result = await self.application.sessions.compact_session(
                session_id=frame.session_id,
                actor_id=self.actor_id,
                expected_revision=frame.revision,
            )
            metadata = await self.application.sessions.get_session(
                session_id=frame.session_id, actor_id=self.actor_id
            )
            await send({"type": "session_updated", "session": session_payload(metadata)})
            await send({
                "type": "command_result",
                "command": "/compact",
                "session_id": frame.session_id,
                "compacted": result.compacted,
                "message": (
                    "会话上下文已压缩。"
                    if result.compacted
                    else "当前会话还不需要压缩。"
                ),
            })
            await send({
                "type": "turn_end",
                "session_id": frame.session_id,
                "run_id": result.run_id,
                "status": result.run.status,
            })
            return result
        except SessionServiceError as exc:
            await send(self._error(exc.code.value, str(exc), session_id=frame.session_id))
            return exc
        except Exception:
            correlation_id = uuid4().hex
            await send(self._error(
                "compaction_failed",
                f"Context compaction failed (reference: {correlation_id})",
                session_id=frame.session_id,
            ))
            return None

    async def _remember(self, frame: MessageFrame, send) -> object:
        try:
            metadata = await self.application.sessions.get_session(
                session_id=frame.session_id, actor_id=self.actor_id,
            )
            if metadata.revision != frame.revision:
                raise SessionServiceError(SessionErrorCode.STALE_REVISION)
            registry = self.application.plugin_registry
            if registry is None:
                raise MemoryServiceError("memory_disabled", "Memory is not installed.")
            service = registry.require(MEMORY_SERVICE)
            if self.application.projects is None:
                raise MemoryServiceError("memory_scope_denied", "An active project is required.")
            access = await self.application.projects.access_context(
                project_id=metadata.project_id, actor_id=self.actor_id,
                session_id=metadata.session_id, environment_id=self.environment_id,
            )
            focus = frame.text.strip()[len("/remember"):].strip()
            job = await service.request_review(access, focus=focus)
            await send({
                "type": "command_result", "command": "/remember",
                "session_id": frame.session_id, "job_id": job.job_id,
                "message": "记忆审查已加入后台队列。",
            })
            await send({"type": "turn_end", "session_id": frame.session_id, "status": "completed"})
            return job
        except SessionServiceError as exc:
            await send(self._error(exc.code.value, str(exc), session_id=frame.session_id))
            return exc
        except MemoryServiceError as exc:
            await send(self._error(exc.code, exc.safe_message, session_id=frame.session_id))
            return exc
        except Exception:
            correlation_id = uuid4().hex
            await send(self._error(
                "memory_review_unavailable",
                f"Memory review is unavailable (reference: {correlation_id})",
                session_id=frame.session_id,
            ))
            return None

    async def _set_memory_enabled(self, frame: MessageFrame, send) -> object:
        enabled = _memory_toggle(frame.text)
        assert enabled is not None
        try:
            metadata = await self.application.sessions.set_plugin_enabled(
                session_id=frame.session_id,
                plugin_id="memory",
                enabled=enabled,
                actor_id=self.actor_id,
                expected_revision=frame.revision,
            )
            await send({"type": "session_updated", "session": session_payload(metadata)})
            await send({
                "type": "command_result", "command": "/memory",
                "session_id": frame.session_id,
                "enabled": enabled,
                "message": "本会话已启用记忆。" if enabled else "本会话已关闭记忆。",
            })
            await send({"type": "turn_end", "session_id": frame.session_id, "status": "completed"})
            return metadata
        except SessionServiceError as exc:
            await send(self._error(exc.code.value, str(exc), session_id=frame.session_id))
            return exc


    async def _reply(self, frame: InteractionResponseFrame, send) -> object:
        try:
            result = await self.application.sessions.reply_interaction(
                session_id=frame.session_id,
                interaction_id=frame.interaction_id,
                interaction_revision=frame.interaction_revision,
                response=frame.response,
                prepared_action_hash=frame.prepared_action_hash,
                actor_id=self.actor_id,
                expected_revision=frame.revision,
            )
            metadata = await self.application.sessions.get_session(
                session_id=frame.session_id, actor_id=self.actor_id
            )
            await send({"type": "session_updated", "session": session_payload(metadata)})
            await send(
                {
                    "type": "turn_end",
                    "session_id": frame.session_id,
                    "run_id": result.run_id,
                    "status": result.run.status,
                    **(
                        {"answer": result.response.answer}
                        if result.response.answer and result.response.answer.strip()
                        else {}
                    ),
                }
            )
            return result
        except SessionServiceError as exc:
            await send(self._error(exc.code.value, str(exc), session_id=frame.session_id))
            return exc
        except Exception:
            await send(self._error("interaction_failed", "Interaction reply failed", session_id=frame.session_id))
            return None

    async def _set_controls(self, frame: SessionControlsFrame):
        revision = frame.revision
        metadata = await self.application.sessions.get_session(
            session_id=frame.session_id, actor_id=self.actor_id
        )
        if metadata.revision != revision:
            from fleetops.agents.fleetops.session_schemas import SessionErrorCode
            raise SessionServiceError(SessionErrorCode.STALE_REVISION)
        if frame.machine_scope is not None:
            metadata = await self.application.sessions.set_machine_scope(
                session_id=frame.session_id,
                machine_ids=frame.machine_scope,
                actor_id=self.actor_id,
                expected_revision=revision,
            )
            revision = metadata.revision
        if frame.mode is not None:
            metadata = await self.application.sessions.set_mode(
                session_id=frame.session_id,
                mode=SessionMode(frame.mode),
                actor_id=self.actor_id,
                expected_revision=revision,
            )
        return metadata

    def _spawn(self, coroutine) -> None:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    @staticmethod
    def _error(code: str, message: str, *, session_id: str | None = None) -> dict[str, object]:
        payload: dict[str, object] = {
            "type": "error",
            "error": {"code": code, "message": message[:500]},
        }
        if session_id is not None:
            payload["session_id"] = session_id
        return payload


def _memory_toggle(text: str) -> bool | None:
    command = text.strip().lower()
    if command == "/memory on":
        return True
    if command == "/memory off":
        return False
    return None
