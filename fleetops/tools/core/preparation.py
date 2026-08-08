"""Immutable values produced by Tool validation and governance preflight."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel

from fleetops.application.ports.policy import PermissionRequest
from fleetops.tools.core.registry import ToolRegistration
from fleetops.tools.core.types import ToolCallIntent


@dataclass(frozen=True, slots=True)
class ValidatedCall:
    intent: ToolCallIntent
    registration: ToolRegistration
    input: BaseModel


@dataclass(frozen=True, slots=True)
class PreparedExecution:
    """Schema-valid, target-resolved, authorized input ready for dispatch."""

    intent: ToolCallIntent
    registration: ToolRegistration
    input: BaseModel
    target_ids: tuple[str, ...]
    permission: PermissionRequest
    input_digest: str
