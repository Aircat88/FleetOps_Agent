"""Generic, bounded dynamic context contribution coordinator."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from uuid import uuid4

from fleetops.plugins.contracts import ContextAttachment, ContextContributionRequest, ContextContributor


@dataclass(frozen=True, slots=True)
class ContextContributionResult:
    attachments: tuple[ContextAttachment, ...]
    contributor_id: str
    status: str
    error_code: str | None = None
    input_digest: str | None = None


class ContextContributionCoordinator:
    """Runs each contributor once per user turn and fails closed on errors."""

    def __init__(self, contributors: tuple[tuple[str, ContextContributor], ...] = ()) -> None:
        self._contributors = tuple(sorted(contributors, key=lambda item: (item[0], item[1].contributor_id)))
        self._accepted: dict[str, dict[tuple[str, str, str], ContextAttachment]] = {}

    async def collect(
        self,
        *,
        access: object,
        user_text: str,
        cancellation: object,
        token_budget: int,
        timeout_seconds: float = 0.05,
        request_id: str | None = None,
        iteration: int = 0,
        disabled_plugin_ids: frozenset[str] = frozenset(),
    ) -> tuple[ContextAttachment, ...]:
        results = await self.collect_with_status(
            access=access, user_text=user_text, cancellation=cancellation,
            token_budget=token_budget, timeout_seconds=timeout_seconds, request_id=request_id,
            iteration=iteration, disabled_plugin_ids=disabled_plugin_ids,
        )
        return tuple(item for result in results for item in result.attachments)

    async def collect_with_status(
        self,
        *,
        access: object,
        user_text: str,
        cancellation: object,
        token_budget: int,
        timeout_seconds: float = 0.05,
        request_id: str | None = None,
        iteration: int = 0,
        disabled_plugin_ids: frozenset[str] = frozenset(),
    ) -> tuple[ContextContributionResult, ...]:
        if not self._contributors or not user_text.strip() or token_budget <= 0:
            return ()
        request_id = request_id or uuid4().hex
        accepted = self._accepted.setdefault(request_id, {})
        scheduled = tuple(
            (plugin_id, contributor)
            for plugin_id, contributor in self._contributors
            if plugin_id not in disabled_plugin_ids
        )

        async def invoke(plugin_id: str, contributor: ContextContributor):
            contributor_id = str(contributor.contributor_id)
            request = ContextContributionRequest(
                access=access, user_text=user_text[:16 * 1024], request_id=request_id,
                token_budget=token_budget, cancellation=cancellation,
                iteration=iteration,
                phase="initial" if iteration == 0 else "subsequent",
            )
            try:
                attachments = await asyncio.wait_for(
                    contributor.contribute(request), timeout=max(0.001, timeout_seconds)
                )
                return plugin_id, contributor, contributor_id, attachments, None
            except asyncio.CancelledError:
                raise
            except asyncio.TimeoutError:
                return plugin_id, contributor, contributor_id, (), "contributor_timeout"
            except Exception:
                return plugin_id, contributor, contributor_id, (), "contributor_unavailable"

        # Contributors may independently perform I/O. Run them concurrently under
        # one wall-clock deadline, then merge in deterministic registry order.
        raw_results = await asyncio.gather(*(invoke(*item) for item in scheduled))
        results: list[ContextContributionResult] = []
        total_bytes = 0
        total_limit = token_budget * 4
        for plugin_id, contributor, contributor_id, attachments, error_code in raw_results:
            if error_code is not None:
                results.append(ContextContributionResult((), contributor_id, "failed", error_code))
                continue
            bounded: list[ContextAttachment] = []
            used = 0
            for item in attachments:
                if item.contributor_id != contributor_id:
                    continue
                key = (plugin_id, item.contributor_id, item.attachment_id)
                if key not in accepted:
                    accepted[key] = item
            for key, item in accepted.items():
                if key[0] != plugin_id or key[1] != contributor_id:
                    continue
                if len(bounded) >= int(contributor.max_attachments):
                    break
                size = len(item.text.encode("utf-8"))
                if used + size > int(contributor.max_bytes) or total_bytes + size > total_limit:
                    break
                used += size
                total_bytes += size
                bounded.append(item)
            results.append(ContextContributionResult(tuple(bounded), contributor_id, "ready"))
        return tuple(results)

    async def discard(self, request_id: str) -> None:
        """Release turn-local attachments after the run has reached a terminal state."""
        self._accepted.pop(request_id, None)
        for _, contributor in self._contributors:
            cleanup = getattr(contributor, "discard", None)
            if cleanup is not None:
                value = cleanup(request_id)
                if asyncio.iscoroutine(value):
                    await value
