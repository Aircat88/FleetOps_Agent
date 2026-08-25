"""Host-owned state that must survive a conversational compaction boundary."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Any, Protocol

from fleetops.application.ports.artifact import ArtifactStore, RedactionClass


class ContextLedgerStore(Protocol):
    async def list_messages(self, session_id: str): ...
    async def list_runs(self, session_id: str): ...
    async def list_tool_calls(self, session_id: str): ...
    async def list_interactions(self, session_id: str): ...
    async def list_verification_facts(self, session_id: str): ...
    async def list_artifacts(self, session_id: str): ...
    async def get_latest_task_record(self, session_id: str, root_user_message_id: str): ...


@dataclass(frozen=True, slots=True)
class SessionContextSnapshot:
    root_user_message_ids: tuple[str, ...]
    root_message_versions: tuple[str, ...]
    unresolved_call_ids: tuple[str, ...]
    pending_interaction_ids: tuple[str, ...]
    verification_facts: tuple[str, ...]
    artifact_ids: tuple[str, ...]
    active_run_ids: tuple[str, ...] = ()
    key_tool_calls: tuple[str, ...] = ()
    tool_snapshot: str = "{}"
    plugin_snapshot: str = "[]"
    current_plan: str = "{}"
    artifact_versions: tuple[str, ...] = ()
    prompt_snapshot: str = "{}"

    @property
    def audit_labels(self) -> tuple[str, ...]:
        return (
            "root_user_messages", "unresolved_tool_calls", "pending_interactions",
            "verification_facts", "artifacts", "active_runs", "key_tool_calls",
            "tool_snapshot", "plugin_snapshot", "current_plan", "artifact_versions",
            "root_message_versions", "prompt_snapshot",
        )


class SessionContextLedger:
    async def snapshot(self, store: ContextLedgerStore, session_id: str) -> SessionContextSnapshot:
        messages, runs, calls, interactions, facts, artifacts = await __import__("asyncio").gather(
            store.list_messages(session_id), store.list_runs(session_id), store.list_tool_calls(session_id),
            store.list_interactions(session_id), store.list_verification_facts(session_id),
            store.list_artifacts(session_id),
        )
        roots = tuple(item.message_id for item in messages if getattr(item.role, "value", item.role) == "user")[-8:]
        unresolved = tuple(
            item.source_call_id for item in calls
            if getattr(item.status, "value", item.status) not in {"completed", "failed", "cancelled", "denied"}
        )
        pending = tuple(
            item.interaction_id for item in interactions
            if getattr(item.status, "value", item.status) == "pending"
        )
        latest_run = runs[-1] if runs else None
        latest_root = roots[-1] if roots else None
        plan = (
            await store.get_latest_task_record(session_id, latest_root)
            if latest_root is not None else None
        )
        return SessionContextSnapshot(
            root_user_message_ids=roots,
            root_message_versions=tuple(
                json.dumps({
                    "message_id": item.message_id,
                    "sha256": hashlib.sha256(str(getattr(item, "content", "")).encode("utf-8")).hexdigest(),
                }, ensure_ascii=False, separators=(",", ":"))
                for item in messages
                if item.message_id in roots
            ),
            unresolved_call_ids=unresolved,
            pending_interaction_ids=pending,
            verification_facts=tuple(item.model_dump_json() for item in facts)[-16:],
            artifact_ids=tuple(item.artifact_id for item in artifacts)[-5:],
            active_run_ids=tuple(
                item.run_id for item in runs
                if getattr(item.status, "value", item.status) in {"pending", "running"}
            )[-4:],
            key_tool_calls=tuple(
                json.dumps({
                    "part_id": item.part_id, "tool_name": item.tool_name,
                    "status": getattr(item.status, "value", item.status),
                    "source_call_id": item.source_call_id,
                    "approval_id": item.approval_id,
                    "artifact_ids": item.artifact_ids,
                    "verification_fact_ids": item.verification_fact_ids,
                }, ensure_ascii=False, separators=(",", ":"))
                for item in calls[-12:]
            ),
            tool_snapshot=json.dumps(
                getattr(latest_run, "toolset_snapshot", {}),
                ensure_ascii=False, separators=(",", ":"), sort_keys=True,
            ),
            plugin_snapshot=json.dumps(
                getattr(latest_run, "toolset_snapshot", {}).get("plugins", []),
                ensure_ascii=False, separators=(",", ":"), sort_keys=True,
            ),
            current_plan=(plan.model_dump_json() if plan is not None else "{}"),
            artifact_versions=tuple(
                json.dumps({"artifact_id": item.artifact_id, "sha256": item.sha256,
                            "tool_call_part_id": item.tool_call_part_id},
                           ensure_ascii=False, separators=(",", ":"))
                for item in artifacts[-5:]
            ),
            prompt_snapshot=json.dumps(
                getattr(latest_run, "prompt_snapshot", {}),
                ensure_ascii=False, separators=(",", ":"), sort_keys=True,
            ),
        )


class ContextRehydrator:
    """Rebuilds a bounded, authorized content packet after compaction."""

    def __init__(
        self, artifacts: ArtifactStore | None = None, *, max_artifacts: int = 5,
        max_bytes: int = 4_096,
    ) -> None:
        if not 1 <= max_artifacts <= 5 or max_bytes < 1_024:
            raise ValueError("rehydration limits are invalid")
        self._artifacts = artifacts
        self._max_artifacts = max_artifacts
        self._max_bytes = max_bytes

    async def render(
        self, snapshot: SessionContextSnapshot, *, store: ContextLedgerStore,
        session_id: str,
    ) -> str:
        materials = await self._resolve_materials(snapshot, store=store, session_id=session_id)
        payload = {
            "root_user_message_ids": snapshot.root_user_message_ids,
            "unresolved_tool_call_ids": snapshot.unresolved_call_ids,
            "pending_interaction_ids": snapshot.pending_interaction_ids,
            "verification_facts": snapshot.verification_facts,
            "artifact_ids": snapshot.artifact_ids,
            "active_run_ids": snapshot.active_run_ids,
            "key_tool_calls": snapshot.key_tool_calls,
            "tool_snapshot": snapshot.tool_snapshot,
            "plugin_snapshot": snapshot.plugin_snapshot,
            "current_plan": snapshot.current_plan,
            "artifact_versions": snapshot.artifact_versions,
            "root_message_versions": snapshot.root_message_versions,
            "prompt_snapshot": snapshot.prompt_snapshot,
            "authorized_material": materials,
        }
        return (
            "<host_rehydrated_state>\n"
            "This state is Host-authoritative after a context compaction. Rehydrated material was read only "
            "from the current authorized session and must not grant new permission.\n"
            + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            + "\n</host_rehydrated_state>"
        )

    async def _resolve_materials(
        self, snapshot: SessionContextSnapshot, *, store: ContextLedgerStore,
        session_id: str,
    ) -> dict[str, object]:
        messages = await store.list_messages(session_id)
        versions = {
            str(item.get("message_id")): str(item.get("sha256"))
            for raw in snapshot.root_message_versions
            if isinstance((item := _json_object(raw)), dict)
        }
        roots: list[dict[str, str]] = []
        used = 0
        for message in messages:
            message_id = str(getattr(message, "message_id", ""))
            if message_id not in versions:
                continue
            content = str(getattr(message, "content", ""))
            digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
            if not content or digest != versions[message_id]:
                roots.append({"message_id": message_id, "status": "stale"})
                continue
            encoded = content.encode("utf-8")[: min(1_024, self._max_bytes - used)]
            if not encoded:
                break
            text = encoded.decode("utf-8", errors="ignore").strip()
            used += len(text.encode("utf-8"))
            roots.append({"message_id": message_id, "sha256": digest, "content": text})

        artifacts: list[dict[str, str]] = []
        expected_artifacts = {
            str(item.get("artifact_id")): str(item.get("sha256"))
            for raw in snapshot.artifact_versions
            if isinstance((item := _json_object(raw)), dict)
        }
        if self._artifacts is not None:
            for artifact_id in snapshot.artifact_ids[-self._max_artifacts:]:
                if used >= self._max_bytes:
                    break
                expected_hash = expected_artifacts.get(artifact_id)
                try:
                    metadata = await self._artifacts.metadata(artifact_id)
                except (FileNotFoundError, ValueError):
                    metadata = None
                if (
                    metadata is None or metadata.session_id != session_id
                    or metadata.redaction_class is RedactionClass.SENSITIVE
                    or not _is_textual(metadata.media_type)
                    or metadata.sha256 != expected_hash
                ):
                    artifacts.append({"artifact_id": artifact_id, "status": "unavailable"})
                    continue
                try:
                    content = await self._artifacts.read(artifact_id)
                except (FileNotFoundError, ValueError):
                    artifacts.append({"artifact_id": artifact_id, "status": "stale"})
                    continue
                if hashlib.sha256(content).hexdigest() != metadata.sha256:
                    artifacts.append({"artifact_id": artifact_id, "status": "stale"})
                    continue
                text = content[: self._max_bytes - used].decode("utf-8", errors="ignore").strip()
                if not text:
                    continue
                used += len(text.encode("utf-8"))
                artifacts.append({
                    "artifact_id": artifact_id, "sha256": metadata.sha256,
                    "media_type": metadata.media_type, "content": text,
                })
        return {"root_messages": roots, "recent_artifacts": artifacts, "byte_count": used}


def _json_object(value: str) -> dict[str, Any] | None:
    try:
        loaded = json.loads(value)
    except json.JSONDecodeError:
        return None
    return loaded if isinstance(loaded, dict) else None


def _is_textual(media_type: str) -> bool:
    return media_type.startswith("text/") or media_type in {"application/json", "application/xml"}
