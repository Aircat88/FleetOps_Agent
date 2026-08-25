"""Provider-neutral derived retrieval contracts.

The provider never receives actor/project identity from a model.  Callers build
the namespace and scope filter from a trusted Host access context.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class RetrievalEntry:
    entry_id: str
    namespace: str
    title: str
    text: str
    metadata: dict[str, str]

    def __post_init__(self) -> None:
        if not self.entry_id.strip() or not self.namespace.strip():
            raise ValueError("retrieval entry identity must not be blank")
        if len(self.text.encode("utf-8")) > 32 * 1024:
            raise ValueError("retrieval entry text is too large")


@dataclass(frozen=True, slots=True)
class RetrievalFilter:
    scope: str
    project_id: str | None = None
    actor_id: str | None = None


@dataclass(frozen=True, slots=True)
class RetrievalHit:
    entry_id: str
    title: str
    snippet: str
    score: float
    metadata: dict[str, str]


class RetrievalIndexPort(Protocol):
    async def upsert(self, entries: tuple[RetrievalEntry, ...]) -> None: ...

    async def delete(self, entry_ids: tuple[str, ...]) -> None: ...

    async def rebuild(self, entries: tuple[RetrievalEntry, ...]) -> None: ...

    async def query(
        self,
        *,
        namespace: str,
        query: str,
        filters: RetrievalFilter,
        limit: int = 10,
        deadline_ms: int = 100,
        max_bytes: int = 16 * 1024,
    ) -> tuple[RetrievalHit, ...]: ...

