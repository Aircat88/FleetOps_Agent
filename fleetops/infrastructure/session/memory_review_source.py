"""Session-backed implementation of the bounded Memory review source port."""

from __future__ import annotations

import hashlib
import json

from fleetops.agents.fleetops.session_store import SessionStore
from fleetops.application.ports.memory import (
    MemoryReviewSourcePort, MemoryReviewWindow, MemorySourceDeniedError,
)
from fleetops.application.services.verification_service import VerificationDisposition
from fleetops.domain.memory import MemorySourceRef
from fleetops.domain.project import ProjectAccessContext


class SessionMemoryReviewSource(MemoryReviewSourcePort):
    def __init__(self, sessions: SessionStore) -> None:
        self._sessions = sessions

    async def read_window(
        self, *, session_id: str, after_cursor: str | None, window_end: str, max_bytes: int
    ) -> MemoryReviewWindow:
        messages = await self._sessions.list_messages(session_id)
        end_index = next(
            (index for index, item in enumerate(messages) if item.message_id == window_end),
            None,
        )
        if end_index is None:
            # Manual focus labels are intentionally not cursors; only a real cursor
            # may authorize a bounded automatic review window.
            if window_end.startswith("manual:"):
                end_index = len(messages) - 1
            else:
                return MemoryReviewWindow(material="", sources=(), end_cursor=after_cursor)
        messages = messages[:end_index + 1]
        if after_cursor is not None:
            boundary = next(
                (index for index, item in enumerate(messages)
                 if item.message_id == after_cursor),
                None,
            )
            messages = messages[boundary + 1 :] if boundary is not None else messages
        supporting = await self._supporting_context(session_id, messages, max_bytes)
        support_bytes = len(supporting.encode("utf-8"))
        message_budget = max(1, max_bytes - support_bytes)
        selected = []
        used = 0
        for item in reversed(messages):
            if item.kind.value == "compaction":
                continue
            if item.content:
                value = f"[{item.role.value} message:{item.message_id}] {item.content}"
            elif item.kind.value == "tool_calls":
                calls = item.protocol.get("tool_calls", ())
                names = [str(call.get("name", "tool")) for call in calls if isinstance(call, dict)]
                if not names:
                    continue
                value = f"[assistant tool_calls:{item.message_id}] " + ", ".join(names)
            else:
                continue
            size = len(value.encode("utf-8"))
            if not selected and size > message_budget:
                value = value.encode("utf-8")[:message_budget].decode("utf-8", errors="ignore")
                size = len(value.encode("utf-8"))
            if selected and used + size > message_budget:
                break
            selected.append((item, value))
            used += size
        selected.reverse()
        return MemoryReviewWindow(
            material=(supporting + ("\n\n" if supporting and selected else "")
                      + "\n\n".join(value for _, value in selected)),
            sources=tuple(
                MemorySourceRef("session_message", f"session-message:{item.message_id}")
                for item, _ in selected if item.content
            ),
            end_cursor=(selected[-1][0].message_id if selected else None),
        )

    async def _supporting_context(self, session_id: str, messages, max_bytes: int) -> str:
        """Attach bounded derived context without turning it into source authority."""

        limit = min(max_bytes // 4, 4 * 1024)
        if limit <= 0:
            return ""
        blocks: list[str] = []
        get_summary = getattr(self._sessions, "get_working_summary", None)
        if get_summary is not None:
            summary = await get_summary(session_id)
            if summary is not None and getattr(summary, "content", ""):
                blocks.append("[session working summary]\n" + str(summary.content))
        compacted = next(
            (item for item in reversed(messages)
             if item.kind.value == "compaction" and item.content),
            None,
        )
        if compacted is not None:
            blocks.append("[latest compaction summary]\n" + str(compacted.content))
        tool_names = [
            str(call.get("name", "tool"))
            for item in messages if item.kind.value == "tool_calls"
            for call in item.protocol.get("tool_calls", ()) if isinstance(call, dict)
        ]
        if tool_names:
            blocks.append("[tool-call manifest]\n" + json.dumps(tool_names[-16:]))
        if not blocks:
            return ""
        value = "\n\n".join(blocks)
        return value.encode("utf-8")[:limit].decode("utf-8", errors="ignore")

    async def resolve_sources(
        self, access: ProjectAccessContext, source_ids: tuple[str, ...]
    ) -> tuple[MemorySourceRef, ...]:
        if not source_ids or len(source_ids) > 16 or len(set(source_ids)) != len(source_ids):
            raise MemorySourceDeniedError("memory source IDs are invalid")
        messages = await self._sessions.list_messages(access.session_id)
        by_id = {item.message_id: item for item in messages}
        requested_facts = tuple(
            source_id.removeprefix("verification-fact:") for source_id in source_ids
            if source_id.startswith("verification-fact:")
        )
        facts = (
            {item.fact_id: item for item in await self._sessions.list_verification_facts(access.session_id)}
            if requested_facts else {}
        )
        resolved: list[MemorySourceRef] = []
        for source_id in source_ids:
            if source_id.startswith("verification-fact:"):
                fact_id = source_id.removeprefix("verification-fact:")
                fact = facts.get(fact_id)
                if fact is None or fact.disposition is not VerificationDisposition.PASSED:
                    raise MemorySourceDeniedError("verification fact is unavailable or did not pass")
                payload = fact.model_dump_json()
                resolved.append(MemorySourceRef(
                    "verification_fact", f"verification-fact:{fact.fact_id}",
                    content_hash=hashlib.sha256(payload.encode("utf-8")).hexdigest(),
                ))
                continue
            message_id = source_id.removeprefix("session-message:")
            item = by_id.get(message_id)
            if item is None or item.kind.value == "compaction" or not item.content:
                raise MemorySourceDeniedError("memory source is unavailable")
            resolved.append(MemorySourceRef(
                "session_message", f"session-message:{item.message_id}",
                content_hash=hashlib.sha256(item.content.encode("utf-8")).hexdigest(),
            ))
        return tuple(resolved)
