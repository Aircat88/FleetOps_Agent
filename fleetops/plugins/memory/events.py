"""Runtime event subscriber that schedules bounded review work."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fleetops.application.services.memory_review_scheduler import MemoryReviewScheduler, ReviewTrigger
from fleetops.domain.project import ProjectAccessContext


class MemoryRuntimeSubscriber:
    subscription_id = "memory_review"
    event_types = ("agent_turn_completed", "context_compacted", "memory_candidate_proposed")

    def __init__(
        self, scheduler: MemoryReviewScheduler,
        access_resolver: Callable[[object], ProjectAccessContext | None] | None = None,
        enabled: Callable[[ProjectAccessContext], Awaitable[bool]] | None = None,
    ) -> None:
        self._scheduler = scheduler
        self._access_resolver = access_resolver
        self._enabled = enabled

    async def handle(self, event: object) -> None:
        payload = getattr(event, "payload", {})
        if isinstance(payload, dict) and "memory" in set(payload.get("disabled_plugin_ids", ())):
            return
        access = self._access_resolver(event) if self._access_resolver is not None else None
        if access is None:
            raw = payload.get("host_access") if isinstance(payload, dict) else None
            if isinstance(raw, dict):
                try:
                    access = ProjectAccessContext(
                        actor_id=str(raw["actor_id"]), project_id=str(raw["project_id"]),
                        session_id=str(raw["session_id"]), environment_id=str(raw["environment_id"]),
                        workspace_root=str(raw["workspace_root"]), scope_revision=int(raw["scope_revision"]),
                    )
                except (KeyError, TypeError, ValueError):
                    access = None
        if access is None:
            return
        if self._enabled is not None and not await self._enabled(access):
            return
        event_type = getattr(getattr(event, "type", None), "value", getattr(event, "type", ""))
        if event_type == "memory_candidate_proposed":
            source_ids = payload.get("source_message_ids") if isinstance(payload, dict) else None
            if not isinstance(source_ids, list) or not source_ids:
                return
            window_end = source_ids[-1]
            if not isinstance(window_end, str) or not window_end:
                return
            await self._scheduler.record_main_proposal(access, window_end=window_end)
            return
        trigger = ReviewTrigger.CONTEXT_COMPACTED if event_type == "context_compacted" else ReviewTrigger.PERIODIC
        window_end = payload.get("window_end_message_id") if isinstance(payload, dict) else None
        if not isinstance(window_end, str) or not window_end:
            return
        await self._scheduler.record_run(
            access,
            window_end=window_end,
            trigger=trigger,
        )

    async def cancel_and_drain(self) -> None:
        await self._scheduler.cancel_and_drain()
