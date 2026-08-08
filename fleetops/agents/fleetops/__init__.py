"""Lazy exports for the single FleetOps product Agent."""

from typing import Any

__all__ = [
    "FleetOpsAgent",
    "FleetOpsRequest",
    "FleetOpsResponse",
    "FleetOpsResponseStatus",
    "FleetOpsSessionService",
    "SessionMetadata",
    "SessionServiceError",
    "SessionTurnResult",
]


def __getattr__(name: str) -> Any:
    if name == "FleetOpsAgent":
        from fleetops.agents.fleetops.agent import FleetOpsAgent
        return FleetOpsAgent
    if name in {"FleetOpsRequest", "FleetOpsResponse", "FleetOpsResponseStatus"}:
        from fleetops.agents.fleetops import schemas
        return getattr(schemas, name)
    if name in {"SessionMetadata", "SessionServiceError", "SessionTurnResult"}:
        from fleetops.agents.fleetops import session_schemas
        return getattr(session_schemas, name)
    if name == "FleetOpsSessionService":
        from fleetops.agents.fleetops.session_service import FleetOpsSessionService
        return FleetOpsSessionService
    raise AttributeError(name)
