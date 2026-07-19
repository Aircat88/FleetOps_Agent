"""Minimal Agent identity and invocation contract."""

from dataclasses import dataclass
from typing import Protocol, TypeVar

from fleetops.agent_runtime.run_context import RunContext

RequestT = TypeVar("RequestT", contravariant=True)
ResultT = TypeVar("ResultT", covariant=True)


@dataclass(frozen=True, slots=True)
class AgentDescriptor:
    agent_id: str
    name: str
    version: str
    description: str

    def __post_init__(self) -> None:
        if not all((self.agent_id, self.name, self.version, self.description)):
            raise ValueError("agent descriptor fields must not be empty")


class Agent(Protocol[RequestT, ResultT]):
    @property
    def descriptor(self) -> AgentDescriptor: ...

    async def run(self, request: RequestT, context: RunContext) -> ResultT: ...

