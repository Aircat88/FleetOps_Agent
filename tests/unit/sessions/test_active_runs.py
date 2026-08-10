import asyncio

import pytest

from fleetops.agent_runtime.run_context import CancellationToken
from fleetops.agents.fleetops.active_runs import ActiveRunRegistry


@pytest.mark.asyncio
async def test_cancel_is_idempotent_and_wait_all_observes_run_completion():
    registry = ActiveRunRegistry()
    ready = asyncio.Event()

    async def worker():
        token = CancellationToken()
        registry.register("session-1", "run-1", "actor-1", token)
        ready.set()
        await token.wait()
        registry.unregister("session-1", "run-1")

    task = asyncio.create_task(worker())
    await ready.wait()
    assert registry.cancel_actor_run("actor-1").run_id == "run-1"
    assert registry.cancel("session-1").run_id == "run-1"
    await registry.wait_all()

    assert task.done()
    assert registry.get("session-1") is None
