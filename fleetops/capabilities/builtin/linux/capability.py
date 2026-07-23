"""Static ToolRegistration assembly for the trusted linux-base capability."""

from fleetops.agent_runtime.tools.types import (
    ToolDefinition,
    ToolRegistration,
    ToolRisk,
)
from fleetops.application.ports.remote_access import RemoteAccess
from fleetops.application.services.inventory_service import InventoryService
from fleetops.capabilities.builtin.linux.handlers import LinuxHandlers
from fleetops.capabilities.builtin.linux.schemas import (
    ConfigComparisonOutput,
    ConfigSummaryOutput,
    ConnectivityInput,
    ConnectivityOutput,
    HostSnapshotOutput,
    PortStatusOutput,
    RecentLogsInput,
    RecentLogsOutput,
    ServiceInput,
    ServiceStatusOutput,
    TargetedInput,
)


def linux_registrations(
    remote: RemoteAccess, inventory: InventoryService
) -> tuple[ToolRegistration, ...]:
    handlers = LinuxHandlers(remote, inventory)
    definitions = (
        _definition(
            "linux.host_snapshot",
            "Read current load, memory, root-disk, and uptime facts from registered hosts.",
            TargetedInput,
            HostSnapshotOutput,
        ),
        _definition(
            "linux.service_status",
            "Check whether one registered service process is currently running on its registered host IDs.",
            ServiceInput,
            ServiceStatusOutput,
        ),
        _definition(
            "linux.recent_logs",
            "Read a bounded tail of the managed log for one registered service. Use when status or symptoms require log evidence.",
            RecentLogsInput,
            RecentLogsOutput,
        ),
        _definition(
            "linux.port_check",
            "Check whether the Inventory-declared local port for one service is listening on its registered host IDs.",
            ServiceInput,
            PortStatusOutput,
        ),
        _definition(
            "linux.connectivity",
            "Check network reachability from registered source hosts to every instance of a registered destination service.",
            ConnectivityInput,
            ConnectivityOutput,
        ),
        _definition(
            "linux.config_summary",
            "Read approved non-secret configuration keys and a fingerprint for one registered service.",
            ServiceInput,
            ConfigSummaryOutput,
        ),
        _definition(
            "linux.compare_config",
            "Compare managed configuration fingerprints across two or more registered instances of one service.",
            ServiceInput,
            ConfigComparisonOutput,
        ),
    )
    handler_values = (
        handlers.host_snapshot,
        handlers.service_status,
        handlers.recent_logs,
        handlers.port_check,
        handlers.connectivity,
        handlers.config_summary,
        handlers.compare_config,
    )
    return tuple(
        ToolRegistration(definition, handler)
        for definition, handler in zip(definitions, handler_values, strict=True)
    )


def _definition(name, description, input_model, output_model) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        description=description,
        input_model=input_model,
        output_model=output_model,
        read_only=True,
        concurrency_safe=True,
        exclusive=False,
        idempotent=True,
        risk=ToolRisk.LOW,
        timeout_seconds=15.0,
        max_attempts=1,
    )
