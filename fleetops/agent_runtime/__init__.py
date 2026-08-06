"""Thin, domain-neutral Agent runtime.

Public conveniences are loaded lazily so importing a leaf runtime module does not
eagerly construct the Tool runtime dependency graph.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fleetops.agent_runtime.runtime import AgentRuntime
    from fleetops.agent_runtime.run_context import RunContext, RunSpec

__all__ = ["AgentRuntime", "RunContext", "RunSpec"]


def __getattr__(name: str) -> Any:
    if name == "AgentRuntime":
        from fleetops.agent_runtime.runtime import AgentRuntime

        return AgentRuntime
    if name in {"RunContext", "RunSpec"}:
        from fleetops.agent_runtime.run_context import RunContext, RunSpec

        return {"RunContext": RunContext, "RunSpec": RunSpec}[name]
    raise AttributeError(name)
