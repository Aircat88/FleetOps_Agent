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
    ExecuteReadOnlyCommandsInput,
    ExecuteReadOnlyCommandsOutput,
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
        ToolDefinition(
            name="linux_execute_readonly_commands",
            description=(
                "Execute a model-generated, read-only diagnostic command plan on exact "
                "Inventory host IDs. Generate commands as structured argv arrays, never "
                "as shell strings. Commands may differ by host. Do not use shell operators, "
                "interpreters, privilege escalation, file modification, process or service "
                "control, package management, external network access, or protected secret "
                "paths. Query Inventory first when targets or platform facts are unknown. "
                "Every command is validated again before AsyncSSH execution and every result "
                "returns exit status, stdout and stderr for the next reasoning step."
            ),
            input_model=ExecuteReadOnlyCommandsInput,
            output_model=ExecuteReadOnlyCommandsOutput,
            read_only=True,
            concurrency_safe=True,
            exclusive=False,
            idempotent=True,
            risk=ToolRisk.MEDIUM,
            timeout_seconds=35.0,
            max_attempts=1,
        ),
        _definition(
            "linux_host_snapshot",
            "Read current load, memory, root-disk, and uptime facts from registered hosts.",
            TargetedInput,
            HostSnapshotOutput,
        ),
        _definition(
            "linux_service_status",
            "Check whether one registered service process is currently running on its registered host IDs.",
            ServiceInput,
            ServiceStatusOutput,
        ),
        _definition(
            "linux_recent_logs",
            "Read a bounded tail of the managed log for one registered service. Use when status or symptoms require log evidence.",
            RecentLogsInput,
            RecentLogsOutput,
        ),
        _definition(
            "linux_port_check",
            "Check whether the Inventory-declared local port for one service is listening on its registered host IDs.",
            ServiceInput,
            PortStatusOutput,
        ),
        _definition(
            "linux_connectivity",
            "Check network reachability from registered source hosts to every instance of a registered destination service.",
            ConnectivityInput,
            ConnectivityOutput,
        ),
        _definition(
            "linux_config_summary",
            "Read approved non-secret configuration keys and a fingerprint for one registered service.",
            ServiceInput,
            ConfigSummaryOutput,
        ),
        _definition(
            "linux_compare_config",
            "Compare managed configuration fingerprints across two or more registered instances of one service.",
            ServiceInput,
            ConfigComparisonOutput,
        ),
    )
    handler_values = (
        handlers.execute_readonly_commands,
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
