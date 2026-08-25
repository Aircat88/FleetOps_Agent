from __future__ import annotations

import asyncio

import pytest

from fleetops.context.contributions import ContextContributionCoordinator
from fleetops.plugins.contracts import ContextAttachment


class _Contributor:
    max_attachments = 1
    max_bytes = 256

    def __init__(self, contributor_id: str, started: asyncio.Event, release: asyncio.Event) -> None:
        self.contributor_id = contributor_id
        self._started = started
        self._release = release

    async def contribute(self, request):
        del request
        self._started.set()
        await self._release.wait()
        return (ContextAttachment(self.contributor_id, f"{self.contributor_id}-1", "test", "bounded"),)


@pytest.mark.asyncio
async def test_contributors_start_concurrently_and_merge_in_registry_order() -> None:
    first_started = asyncio.Event()
    second_started = asyncio.Event()
    release = asyncio.Event()
    coordinator = ContextContributionCoordinator((
        ("plugin-b", _Contributor("b", second_started, release)),
        ("plugin-a", _Contributor("a", first_started, release)),
    ))
    task = asyncio.create_task(coordinator.collect_with_status(
        access=object(), user_text="review this", cancellation=None,
        token_budget=64, timeout_seconds=0.2,
    ))
    await asyncio.wait_for(first_started.wait(), timeout=0.05)
    await asyncio.wait_for(second_started.wait(), timeout=0.05)
    release.set()

    results = await task
    assert [item.contributor_id for item in results] == ["a", "b"]
    assert [item.attachments[0].attachment_id for item in results] == ["a-1", "b-1"]
