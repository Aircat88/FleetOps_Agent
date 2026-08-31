"""Small explicit plugin composition container with transactional lifecycle."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import asyncio
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel

from fleetops.plugins.catalog import PluginCatalog
from fleetops.plugins.context import DeclaredServiceResolver
from fleetops.plugins.contracts import (
    CoreServiceBinding, PluginContribution, PluginDescriptor, PluginFactory, PluginHealth,
    PluginModule, PluginSnapshot, ServiceBinding, ServiceKey,
    PluginLimits, ContextContributor, RuntimeEventSubscriber,
)
from fleetops.plugins.graph import topological_order
from fleetops.application.ports.plugin import (
    PluginAvailability,
    PluginInventoryRecord,
    PluginLifecycleEvent,
    PluginLifecycleObserver,
)
from fleetops.tools.core.base import FleetOpsTool


class PluginRegistryError(RuntimeError):
    pass


class PluginRegistry:
    """Configure/freeze/initialize/close state machine for trusted modules."""

    def __init__(
        self,
        catalog: PluginCatalog | None = None,
        *,
        configs: Mapping[str, BaseModel | Mapping[str, Any]] | None = None,
        core_services: tuple[CoreServiceBinding[object], ...] = (),
        data_root: Path | None = None,
        limits: PluginLimits = PluginLimits(),
        lifecycle_timeout_seconds: float = 30.0,
        lifecycle_observer: PluginLifecycleObserver | None = None,
    ) -> None:
        self._catalog = catalog or PluginCatalog()
        self._configs = dict(configs or {})
        self._core_services = _core_service_bindings(core_services)
        self._data_root = (data_root or Path("fleetops-data/plugins")).expanduser().resolve()
        self._limits = limits
        if lifecycle_timeout_seconds <= 0:
            raise ValueError("plugin lifecycle timeout must be positive")
        self._lifecycle_timeout_seconds = lifecycle_timeout_seconds
        self._lifecycle_observer = lifecycle_observer
        self._modules: dict[str, PluginModule] = {}
        self._order: tuple[str, ...] = ()
        self._services: dict[tuple[str, int], object] = {
            identity: binding.value for identity, binding in self._core_services.items()
        }
        self._service_resolutions = {
            identity: "sha256:" + _sha256({
                "owner": "fleetops.core",
                "service": identity,
                "implementation_id": binding.implementation_id,
                "implementation_version": binding.implementation_version,
            })
            for identity, binding in self._core_services.items()
        }
        self._plugin_resolutions: dict[str, str] = {}
        self._config_fingerprints: dict[str, str] = {}
        self._snapshots: tuple[PluginSnapshot, ...] = ()
        self._tools: tuple[tuple[str, FleetOpsTool], ...] = ()
        self._instructions: tuple[tuple[str, object], ...] = ()
        self._context_contributors: tuple[tuple[str, ContextContributor], ...] = ()
        self._event_subscribers: tuple[tuple[str, RuntimeEventSubscriber], ...] = ()
        self._state = "new"
        self._close_errors: tuple[BaseException, ...] = ()
        self._health_by_id: dict[str, PluginHealth] = {
            "fleetops.core": PluginHealth(
                status="ready",
                code="core_ready",
                safe_summary="Core capabilities are ready.",
                checked_at=datetime.now(timezone.utc),
            )
        }

    @property
    def state(self) -> str:
        return self._state

    @property
    def snapshots(self) -> tuple[PluginSnapshot, ...]:
        self._require_frozen()
        return self._snapshots

    @property
    def tool_contributions(self) -> tuple[tuple[str, FleetOpsTool], ...]:
        self._require_frozen()
        return self._tools

    @property
    def instructions(self) -> tuple[tuple[str, object], ...]:
        self._require_frozen()
        return self._instructions

    @property
    def context_contributors(self) -> tuple[tuple[str, ContextContributor], ...]:
        self._require_frozen()
        return self._context_contributors

    @property
    def event_subscribers(self) -> tuple[tuple[str, RuntimeEventSubscriber], ...]:
        self._require_frozen()
        return self._event_subscribers

    def require(self, key: ServiceKey[Any]) -> Any:
        self._require_frozen()
        try:
            return self._services[key.identity]
        except KeyError as exc:
            raise KeyError(f"Service unavailable: {key.name}@{key.contract_version}") from exc

    def configure(self) -> "PluginRegistry":
        if self._state != "new":
            raise PluginRegistryError("registry is already configured")
        factories = self._catalog.by_id()
        unknown = sorted(set(self._configs) - set(factories))
        if unknown:
            raise PluginRegistryError(f"unknown plugin: {unknown[0]}")
        enabled = []
        for plugin_id, factory in factories.items():
            if plugin_id not in self._configs:
                continue
            descriptor = factory.descriptor
            raw = self._configs[plugin_id]
            _require_frozen_forbid_model(
                factory.config_model,
                plugin_id=plugin_id,
                role="config",
            )
            if len(descriptor.requires) > self._limits.max_required_services_per_plugin:
                raise PluginRegistryError(
                    f"required service count exceeds limit: {plugin_id}"
                )
            if len(descriptor.provides) > self._limits.max_provided_services_per_plugin:
                raise PluginRegistryError(
                    f"provided service count exceeds limit: {plugin_id}"
                )
            config = (
                raw if isinstance(raw, factory.config_model)
                else factory.config_model.model_validate(
                    raw.model_dump(mode="json") if isinstance(raw, BaseModel) else raw
                )
            )
            canonical = config.model_dump(mode="json")
            if len(_canonical_json(canonical).encode("utf-8")) > self._limits.max_config_bytes:
                raise PluginRegistryError(f"plugin config exceeds limit: {plugin_id}")
            self._config_fingerprints[plugin_id] = "sha256:" + _sha256(canonical)
            enabled.append((factory, config))
        descriptors = tuple(factory.descriptor for factory, _ in enabled)
        if len(descriptors) > self._limits.max_plugins:
            raise PluginRegistryError("enabled plugin count exceeds the server limit")
        ordered = topological_order(descriptors, tuple(
            binding.key for binding in self._core_services.values()
        ))
        by_id = {factory.descriptor.plugin_id: (factory, config) for factory, config in enabled}
        for descriptor in ordered:
            factory, config = by_id[descriptor.plugin_id]
            data_dir = (self._data_root / descriptor.plugin_id).resolve()
            if self._data_root not in data_dir.parents:
                raise PluginRegistryError("plugin data directory escaped managed root")
            resolver = DeclaredServiceResolver(descriptor.requires, self._services)
            module = factory.create(config, resolver, data_dir)
            if module.descriptor != descriptor:
                raise PluginRegistryError(f"module descriptor mismatch: {descriptor.plugin_id}")
            contribution = module.contribution
            if len(contribution.services) > self._limits.max_services_per_plugin:
                raise PluginRegistryError(f"service count exceeds limit: {descriptor.plugin_id}")
            provided = {binding.key.identity for binding in contribution.services}
            declared = {key.identity for key in descriptor.provides}
            if provided != declared:
                raise PluginRegistryError(f"service contribution mismatch: {descriptor.plugin_id}")
            for binding in contribution.services:
                if binding.key.identity in self._services:
                    raise PluginRegistryError(
                        f"duplicate service provider: {binding.key.name}@{binding.key.contract_version}"
                    )
                self._services[binding.key.identity] = binding.value
            resolution = "sha256:" + _sha256({
                "descriptor": _descriptor_payload(descriptor),
                "config_fingerprint": self._config_fingerprints[descriptor.plugin_id],
                "requirements": [
                    {"service": key.identity, "resolution": self._service_resolutions[key.identity]}
                    for key in descriptor.requires
                ],
            })
            self._plugin_resolutions[descriptor.plugin_id] = resolution
            for key in descriptor.provides:
                self._service_resolutions[key.identity] = resolution
            self._modules[descriptor.plugin_id] = module
        self._order = tuple(item.plugin_id for item in ordered)
        self._state = "configured"
        return self

    def freeze(self) -> "PluginRegistry":
        if self._state == "new":
            self.configure()
        if self._state != "configured":
            raise PluginRegistryError("registry is not configurable")
        tool_names: set[str] = set()
        instruction_ids: set[tuple[str, str]] = set()
        tool_contributions: list[tuple[str, FleetOpsTool]] = []
        instruction_contributions: list[tuple[str, object]] = []
        contributor_contributions: list[tuple[str, ContextContributor]] = []
        subscriber_contributions: list[tuple[str, RuntimeEventSubscriber]] = []
        snapshots: list[PluginSnapshot] = []
        for plugin_id in self._order:
            module = self._modules[plugin_id]
            contribution = module.contribution
            if len(contribution.tools) > self._limits.max_tools_per_plugin:
                raise PluginRegistryError(f"tool count exceeds limit: {plugin_id}")
            if len(contribution.instructions) > self._limits.max_instructions_per_plugin:
                raise PluginRegistryError(f"instruction count exceeds limit: {plugin_id}")
            if sum(len(item.text.encode("utf-8")) for item in contribution.instructions) > self._limits.max_instruction_bytes:
                raise PluginRegistryError(f"instruction size exceeds limit: {plugin_id}")
            if len(contribution.context_contributors) > self._limits.max_context_contributors_per_plugin:
                raise PluginRegistryError(f"context contributor count exceeds limit: {plugin_id}")
            if len(contribution.event_subscribers) > self._limits.max_event_subscribers_per_plugin:
                raise PluginRegistryError(f"event subscriber count exceeds limit: {plugin_id}")
            if len(contribution.audit_assets) > 16:
                raise PluginRegistryError(f"audit asset count exceeds limit: {plugin_id}")
            if len(_canonical_json(contribution.audit_assets).encode("utf-8")) > self._limits.max_instruction_bytes:
                raise PluginRegistryError(f"audit assets exceed limit: {plugin_id}")
            for tool in contribution.tools:
                definition = tool.get_definition()
                _require_frozen_forbid_model(
                    definition.input_model,
                    plugin_id=plugin_id,
                    role=f"Tool {definition.name} input",
                )
                _require_frozen_forbid_model(
                    definition.output_model,
                    plugin_id=plugin_id,
                    role=f"Tool {definition.name} output",
                )
                schema_bytes = len(_canonical_json({
                    "input": definition.input_model.model_json_schema(),
                    "output": definition.output_model.model_json_schema(),
                }).encode("utf-8"))
                if schema_bytes > self._limits.max_tool_schema_bytes:
                    raise PluginRegistryError(f"tool schema exceeds limit: {definition.name}")
                if definition.name in tool_names:
                    raise PluginRegistryError(f"duplicate plugin tool: {definition.name}")
                tool_names.add(definition.name)
                tool_contributions.append((plugin_id, tool))
            for instruction in contribution.instructions:
                identity = (plugin_id, instruction.instruction_id)
                if identity in instruction_ids:
                    raise PluginRegistryError(f"duplicate instruction: {plugin_id}/{instruction.instruction_id}")
                if any(name not in {tool.name for tool in contribution.tools} for name in instruction.tool_names):
                    raise PluginRegistryError(f"instruction references another plugin tool: {plugin_id}/{instruction.instruction_id}")
                instruction_ids.add(identity)
                instruction_contributions.append((plugin_id, instruction))
            contributor_ids: set[str] = set()
            for contributor in contribution.context_contributors:
                contributor_id = str(getattr(contributor, "contributor_id", ""))
                max_attachments = int(getattr(contributor, "max_attachments", 0))
                max_bytes = int(getattr(contributor, "max_bytes", 0))
                if not contributor_id or contributor_id in contributor_ids:
                    raise PluginRegistryError(f"duplicate context contributor: {plugin_id}")
                if max_attachments < 1 or max_attachments > 8 or max_bytes < 1 or max_bytes > self._limits.max_context_attachment_bytes:
                    raise PluginRegistryError(f"invalid context contributor budget: {plugin_id}/{contributor_id}")
                contributor_ids.add(contributor_id)
                contributor_contributions.append((plugin_id, contributor))
            subscriber_ids: set[str] = set()
            for subscriber in contribution.event_subscribers:
                subscription_id = str(getattr(subscriber, "subscription_id", ""))
                event_types = tuple(str(item) for item in getattr(subscriber, "event_types", ()))
                if not subscription_id or subscription_id in subscriber_ids or not event_types:
                    raise PluginRegistryError(f"invalid event subscriber: {plugin_id}")
                subscriber_ids.add(subscription_id)
                subscriber_contributions.append((plugin_id, subscriber))
            fingerprint = self._config_fingerprints[plugin_id]
            resolution = self._plugin_resolutions[plugin_id]
            snapshots.append(PluginSnapshot(
                descriptor=module.descriptor,
                config_fingerprint=fingerprint,
                resolution_hash=resolution,
                tools=tuple({"name": tool.name, "definition_hash": tool.get_definition().definition_hash,
                             "binding_hash": hashlib.sha256(f"{plugin_id}:{resolution}:{tool.get_definition().definition_hash}".encode()).hexdigest()}
                            for tool in contribution.tools),
                instructions=tuple({"id": item.instruction_id, "tool_names": item.tool_names,
                                    "sha256": hashlib.sha256(item.text.encode("utf-8")).hexdigest(),
                                    "prompt": item.audit_payload()}
                                   for item in contribution.instructions),
                context_contributors=tuple({
                    "id": str(getattr(item, "contributor_id")),
                    "max_attachments": int(getattr(item, "max_attachments")),
                    "max_bytes": int(getattr(item, "max_bytes")),
                } for item in contribution.context_contributors),
                event_subscriptions=tuple(
                    event_type
                    for item in contribution.event_subscribers
                    for event_type in tuple(str(value) for value in getattr(item, "event_types", ()))
                ),
                audit_assets=tuple(contribution.audit_assets),
            ))
        self._tools = tuple(tool_contributions)
        self._instructions = tuple(instruction_contributions)
        self._context_contributors = tuple(contributor_contributions)
        self._event_subscribers = tuple(subscriber_contributions)
        self._snapshots = tuple(snapshots)
        self._state = "frozen"
        now = datetime.now(timezone.utc)
        for plugin_id in self._order:
            self._health_by_id[plugin_id] = PluginHealth(
                status="starting",
                code="not_initialized",
                safe_summary="Plugin has not completed initialization.",
                checked_at=now,
            )
        return self

    async def initialize(self) -> None:
        if self._state == "new":
            self.configure()
        if self._state == "configured":
            self.freeze()
        if self._state not in {"frozen"}:
            if self._state == "active":
                raise PluginRegistryError("registry is already active")
            raise PluginRegistryError("registry is not frozen")
        self._state = "initializing"
        initialized: list[PluginModule] = []
        current: PluginModule | None = None
        current_plugin_id: str | None = None
        correlation_id = uuid4().hex
        try:
            for plugin_id in self._order:
                current_plugin_id = plugin_id
                current = self._modules[plugin_id]
                await asyncio.wait_for(
                    current.initialize(), timeout=self._lifecycle_timeout_seconds
                )
                initialized.append(current)
                health = await current.health()
                await self._record_health(
                    plugin_id,
                    health,
                    phase="initialize",
                    correlation_id=correlation_id,
                    force=True,
                )
                if health.status not in {"ready", "degraded"}:
                    raise PluginRegistryError(
                        f"plugin did not become operational: {plugin_id} ({health.code})"
                    )
        except BaseException as exc:
            self._state = "failed"
            if current_plugin_id is not None:
                await self._record_health(
                    current_plugin_id,
                    PluginHealth(
                        status="failed",
                        code="initialization_failed",
                        safe_summary="Plugin initialization failed.",
                        checked_at=datetime.now(timezone.utc),
                        correlation_id=correlation_id,
                    ),
                    phase="initialize",
                    correlation_id=correlation_id,
                    force=True,
                )
            cleanup = list(initialized)
            if current is not None and current not in cleanup:
                cleanup.append(current)
            for module in reversed(cleanup):
                plugin_id = module.descriptor.plugin_id
                try:
                    await asyncio.wait_for(
                        module.close(), timeout=self._lifecycle_timeout_seconds
                    )
                    await self._record_health(
                        plugin_id,
                        PluginHealth(
                            status="stopped",
                            code="initialization_rolled_back",
                            safe_summary="Plugin initialization was rolled back.",
                            checked_at=datetime.now(timezone.utc),
                            correlation_id=correlation_id,
                        ),
                        phase="close",
                        correlation_id=correlation_id,
                        force=True,
                    )
                except BaseException:
                    pass
            plugin_id = current_plugin_id or "unknown"
            raise PluginRegistryError(
                f"plugin initialization failed during initialize: {plugin_id}"
            ) from exc
        self._state = "active"

    async def close(self) -> None:
        if self._state == "stopped":
            return
        errors: list[tuple[str, BaseException]] = []
        correlation_id = uuid4().hex
        for plugin_id in reversed(self._order):
            try:
                await asyncio.wait_for(
                    self._modules[plugin_id].close(),
                    timeout=self._lifecycle_timeout_seconds,
                )
                await self._record_health(
                    plugin_id,
                    PluginHealth(
                        status="stopped",
                        code="closed",
                        safe_summary="Plugin is stopped.",
                        checked_at=datetime.now(timezone.utc),
                        correlation_id=correlation_id,
                    ),
                    phase="close",
                    correlation_id=correlation_id,
                    force=True,
                )
            except BaseException as exc:
                errors.append((plugin_id, exc))
                await self._record_health(
                    plugin_id,
                    PluginHealth(
                        status="failed",
                        code="close_failed",
                        safe_summary="Plugin shutdown failed.",
                        checked_at=datetime.now(timezone.utc),
                        correlation_id=correlation_id,
                    ),
                    phase="close",
                    correlation_id=correlation_id,
                    force=True,
                )
        self._close_errors = tuple(exc for _, exc in errors)
        self._state = "stopped"
        if errors:
            failed_ids = ", ".join(plugin_id for plugin_id, _ in errors)
            raise PluginRegistryError(
                f"plugin close failed during close: {failed_ids}"
            ) from errors[0][1]

    async def health(self) -> tuple[tuple[str, PluginHealth], ...]:
        self._require_frozen()
        if self._state == "stopped":
            return tuple((plugin_id, self._health_by_id[plugin_id]) for plugin_id in self._order)
        correlation_id = uuid4().hex
        result = []
        for plugin_id in self._order:
            try:
                health = await self._modules[plugin_id].health()
            except BaseException:
                health = PluginHealth(
                    status="failed",
                    code="health_check_failed",
                    safe_summary="Plugin health check failed.",
                    checked_at=datetime.now(timezone.utc),
                    correlation_id=correlation_id,
                )
            await self._record_health(
                plugin_id,
                health,
                phase="health",
                correlation_id=correlation_id,
            )
            result.append((plugin_id, self._health_by_id[plugin_id]))
        return tuple(result)

    def availability(self, plugin_id: str) -> PluginAvailability | None:
        health = self._health_by_id.get(plugin_id)
        if health is None:
            return None
        return PluginAvailability(
            status=health.status,
            code=health.code,
            safe_summary=health.safe_summary,
            checked_at=health.checked_at,
            correlation_id=health.correlation_id,
        )

    def inventory(self) -> tuple[PluginInventoryRecord, ...]:
        self._require_frozen()
        return tuple(
            PluginInventoryRecord(
                plugin_id=plugin_id,
                implementation_id=self._modules[plugin_id].descriptor.implementation_id,
                implementation_version=self._modules[plugin_id].descriptor.implementation_version,
                status=self._health_by_id[plugin_id].status,
                code=self._health_by_id[plugin_id].code,
                safe_summary=self._health_by_id[plugin_id].safe_summary,
                checked_at=self._health_by_id[plugin_id].checked_at,
            )
            for plugin_id in self._order
        )

    async def _record_health(
        self,
        plugin_id: str,
        health: PluginHealth,
        *,
        phase: Literal["initialize", "close", "health"],
        correlation_id: str,
        force: bool = False,
    ) -> None:
        if health.correlation_id is None:
            health = health.model_copy(update={"correlation_id": correlation_id})
        previous = self._health_by_id.get(plugin_id)
        self._health_by_id[plugin_id] = health
        changed = (
            previous is None
            or previous.status != health.status
            or previous.code != health.code
            or previous.safe_summary != health.safe_summary
        )
        if not force and not changed:
            return
        descriptor = self._modules[plugin_id].descriptor
        await self._emit_lifecycle(
            PluginLifecycleEvent(
                plugin_id=plugin_id,
                implementation_id=descriptor.implementation_id,
                implementation_version=descriptor.implementation_version,
                phase=phase,
                previous_status=previous.status if previous is not None else None,
                status=health.status,
                code=health.code,
                safe_summary=health.safe_summary,
                correlation_id=correlation_id,
                occurred_at=health.checked_at,
            )
        )

    async def _emit_lifecycle(self, event: PluginLifecycleEvent) -> None:
        if self._lifecycle_observer is None:
            return
        try:
            await self._lifecycle_observer.record(event)
        except BaseException:
            # Observability cannot interrupt resource ownership transitions.
            return

    def _require_frozen(self) -> None:
        if self._state not in {"frozen", "initializing", "active", "failed", "stopped"}:
            raise PluginRegistryError("plugin registry is not frozen")


def _descriptor_payload(descriptor: PluginDescriptor) -> dict[str, object]:
    return {
        "plugin_id": descriptor.plugin_id,
        "contract_version": descriptor.contract_version,
        "implementation_id": descriptor.implementation_id,
        "implementation_version": descriptor.implementation_version,
        "state_schema_version": descriptor.state_schema_version,
        "requires": [key.identity for key in descriptor.requires],
        "provides": [key.identity for key in descriptor.provides],
    }


def _sha256(value: object) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _core_service_bindings(
    bindings: tuple[CoreServiceBinding[object], ...]
) -> dict[tuple[str, int], CoreServiceBinding[object]]:
    result: dict[tuple[str, int], CoreServiceBinding[object]] = {}
    for binding in bindings:
        if binding.key.identity in result:
            raise PluginRegistryError(
                f"duplicate core service provider: {binding.key.name}@{binding.key.contract_version}"
            )
        result[binding.key.identity] = binding
    return result


def _require_frozen_forbid_model(
    model: type[BaseModel], *, plugin_id: str, role: str
) -> None:
    config = model.model_config
    if config.get("frozen") is not True or config.get("extra") != "forbid":
        raise PluginRegistryError(
            f"plugin {role} model must be frozen and forbid unknown fields: {plugin_id}"
        )
