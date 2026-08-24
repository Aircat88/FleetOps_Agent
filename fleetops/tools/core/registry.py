"""Frozen registry binding Tool definitions to their sole execution objects."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib

from fleetops.llm.types import LLMToolSpec
from fleetops.tools.core.base import FleetOpsTool
from fleetops.domain.tool_contract import ToolContractSnapshot
from fleetops.tools.core.types import ToolDefinition


class DuplicateToolError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ToolRegistration:
    definition: ToolDefinition
    tool: FleetOpsTool
    owner_plugin_id: str = "fleetops.core"
    definition_hash: str = ""
    binding_hash: str = ""


@dataclass(frozen=True, slots=True)
class ToolsetSnapshot:
    definitions: tuple[ToolDefinition, ...]
    registrations: tuple[ToolRegistration, ...]
    contracts: tuple[ToolContractSnapshot, ...]
    snapshot_hash: str

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(item.name for item in self.contracts)


class ToolRegistry:
    def __init__(self) -> None:
        self._registrations: dict[str, ToolRegistration] = {}
        self._frozen = False

    def register(
        self, tool: FleetOpsTool, *, owner_plugin_id: str = "fleetops.core",
        owner_resolution_hash: str = "fleetops.core@1",
    ) -> None:
        if self._frozen:
            raise RuntimeError("tool registry is frozen")
        definition = tool.get_definition()
        if definition.name != tool.name:
            raise ValueError("Tool definition and execution binding names do not match")
        if definition.description != tool.description:
            raise ValueError("Tool definition and execution descriptions do not match")
        if definition.input_model is not tool.input_model or definition.output_model is not tool.output_model:
            raise ValueError("Tool definition and execution schemas do not match")
        if tool.get_llm_spec() != definition.to_llm_spec():
            raise ValueError("Tool LLM spec does not match its frozen definition")
        if definition.name in self._registrations:
            raise DuplicateToolError(f"Duplicate tool: {definition.name}")
        definition_hash = definition.definition_hash
        binding_hash = hashlib.sha256(
            f"{owner_plugin_id}:{owner_resolution_hash}:{definition_hash}".encode("utf-8")
        ).hexdigest()
        self._registrations[definition.name] = ToolRegistration(
            definition, tool, owner_plugin_id, definition_hash, binding_hash
        )

    def freeze(self) -> ToolRegistry:
        self._registrations = dict(sorted(self._registrations.items()))
        self._frozen = True
        return self

    @property
    def frozen(self) -> bool:
        return self._frozen

    def resolve(self, name: str) -> ToolRegistration | None:
        if not self._frozen:
            raise RuntimeError("tool registry must be frozen before use")
        return self._registrations.get(name)

    def snapshot(self) -> ToolsetSnapshot:
        if not self._frozen:
            raise RuntimeError("tool registry must be frozen before use")
        definitions = tuple(item.definition for item in self._registrations.values())
        registrations = tuple(self._registrations.values())
        contracts = tuple(
            ToolContractSnapshot(
                name=item.definition.name,
                owner_plugin_id=item.owner_plugin_id,
                definition_hash=item.definition_hash,
                binding_hash=item.binding_hash,
            )
            for item in registrations
        )
        digest = hashlib.sha256(
            "|".join(
                f"{item.name}:{item.owner_plugin_id}:{item.definition_hash}:{item.binding_hash}"
                for item in contracts
            ).encode("utf-8")
        ).hexdigest()
        return ToolsetSnapshot(definitions, registrations, contracts, digest)

    def get_llm_specs(self, names: tuple[str, ...]) -> tuple[LLMToolSpec, ...]:
        if len(set(names)) != len(names):
            raise ValueError("Tool names must be unique")
        specs: list[LLMToolSpec] = []
        for name in names:
            registration = self.resolve(name)
            if registration is None:
                raise KeyError(f"Tool is not registered: {name}")
            specs.append(registration.definition.to_llm_spec())
        return tuple(specs)
