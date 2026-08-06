"""Inventory-backed stable target resolution boundary."""

from dataclasses import dataclass

from typing import Protocol

from pydantic import BaseModel


@dataclass(frozen=True, slots=True)
class TargetResolutionRequest:
    environment_id: str
    validated_input: BaseModel

    def __post_init__(self) -> None:
        if not self.environment_id:
            raise ValueError("target resolution environment must not be blank")


class TargetResolutionError(Exception):
    def __init__(self, safe_message: str = "Tool target could not be resolved") -> None:
        self.safe_message = safe_message
        super().__init__(safe_message)


class TargetResolver(Protocol):
    async def resolve(
        self,
        request: TargetResolutionRequest,
    ) -> tuple[str, ...]: ...
