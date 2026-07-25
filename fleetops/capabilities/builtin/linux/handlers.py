"""Trusted Linux handlers backed only by RemoteAccess and Inventory."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import hashlib
import json
from typing import Any

from fleetops.agent_runtime.tools.invoker import ToolExecutionContext, ToolHandlerOutput
from fleetops.agent_runtime.tools.types import (
    TargetResult,
    ToolErrorCategory,
    ToolErrorInfo,
    ToolStatus,
)
from fleetops.application.ports.remote_access import (
    RemoteAccess,
    RemoteAccessError,
    RemoteCommand,
)
from fleetops.application.services.inventory_service import InventoryService
from fleetops.capabilities.builtin.linux import command_catalog
from fleetops.capabilities.builtin.linux.schemas import (
    ConfigComparisonOutput,
    ConfigSummary,
    ConfigSummaryOutput,
    ConnectivityInput,
    ConnectivityOutput,
    ConnectivityStatus,
    ExecuteReadOnlyCommandsInput,
    ExecuteReadOnlyCommandsOutput,
    HostSnapshot,
    HostSnapshotOutput,
    LogTail,
    PortStatus,
    PortStatusOutput,
    RecentLogsInput,
    RecentLogsOutput,
    ReadOnlyCommandSpec,
    ReadOnlyCommandResult,
    ServiceInput,
    ServiceStatus,
    ServiceStatusOutput,
    TargetedInput,
)


class LinuxHandlers:
    def __init__(self, remote: RemoteAccess, inventory: InventoryService) -> None:
        self._remote = remote
        self._inventory = inventory

    async def execute_readonly_commands(
        self,
        request: ExecuteReadOnlyCommandsInput,
        execution: ToolExecutionContext,
    ) -> ToolHandlerOutput:
        del execution
        jobs = tuple(
            (command, target_id)
            for command in request.commands
            for target_id in command.target_ids
        )
        results = tuple(
            await asyncio.gather(
                *(self._execute_generated(command, target_id) for command, target_id in jobs)
            )
        )
        target_results: list[TargetResult] = []
        for target_id in request.target_ids:
            target_commands = tuple(
                item for item in results if item.target_id == target_id
            )
            failures = tuple(
                item for item in target_commands if item.status == "failed"
            )
            if not failures:
                status = ToolStatus.SUCCESS
                error = None
            elif len(failures) < len(target_commands):
                status = ToolStatus.PARTIAL
                error = ToolErrorInfo(
                    "partial_commands",
                    ToolErrorCategory.TRANSPORT,
                    "Some generated commands could not be executed",
                    False,
                )
            else:
                status = ToolStatus.FAILED
                error = ToolErrorInfo(
                    "all_commands_failed",
                    ToolErrorCategory.TRANSPORT,
                    "Generated commands could not be executed on this target",
                    False,
                )
            target_results.append(
                TargetResult(
                    target_id=target_id,
                    status=status,
                    data={
                        "command_count": len(target_commands),
                        "failed_count": len(failures),
                    },
                    error=error,
                )
            )
        output = ExecuteReadOnlyCommandsOutput(results=results)
        return self._output(
            output,
            tuple(target_results),
            "model-generated read-only commands",
        )

    async def _execute_generated(
        self,
        command: ReadOnlyCommandSpec,
        target_id: str,
    ) -> ReadOnlyCommandResult:
        try:
            result = await self._remote.run(
                target_id,
                RemoteCommand(
                    command_id=f"linux_generated_{command.command_id}",
                    argv=command.argv,
                ),
                timeout_seconds=command.timeout_seconds,
            )
        except RemoteAccessError as exc:
            return ReadOnlyCommandResult(
                target_id=target_id,
                command_id=command.command_id,
                purpose=command.purpose,
                argv=command.argv,
                status="failed",
                duration_ms=0,
                error_code=exc.code,
            )
        stdout, stdout_truncated = _bounded_output(result.stdout)
        stderr, stderr_truncated = _bounded_output(result.stderr)
        return ReadOnlyCommandResult(
            target_id=target_id,
            command_id=command.command_id,
            purpose=command.purpose,
            argv=command.argv,
            status="completed",
            exit_status=result.exit_status,
            stdout=stdout,
            stderr=stderr,
            duration_ms=result.duration_ms,
            stdout_truncated=stdout_truncated,
            stderr_truncated=stderr_truncated,
        )

    async def host_snapshot(
        self, request: TargetedInput, execution: ToolExecutionContext
    ) -> ToolHandlerOutput:
        async def collect(host_id: str) -> HostSnapshot:
            load, memory, disk, up = await asyncio.gather(
                self._remote.run(host_id, command_catalog.load_average()),
                self._remote.run(host_id, command_catalog.memory_info()),
                self._remote.run(host_id, command_catalog.root_disk()),
                self._remote.run(host_id, command_catalog.uptime()),
            )
            for result in (load, memory, disk, up):
                self._require_success(result.exit_status)
            memory_values = _key_values(memory.stdout)
            disk_fields = disk.stdout.strip().splitlines()[-1].split()
            return HostSnapshot(
                host_id=host_id,
                load_1m=float(load.stdout.split()[0]),
                memory_total_kb=int(memory_values["MemTotal"].split()[0]),
                memory_available_kb=int(memory_values["MemAvailable"].split()[0]),
                root_total_kb=int(disk_fields[1]),
                root_available_kb=int(disk_fields[3]),
                uptime_seconds=float(up.stdout.split()[0]),
            )

        return await self._collect(
            request.target_ids, collect, HostSnapshotOutput, "host snapshots"
        )

    async def service_status(
        self, request: ServiceInput, execution: ToolExecutionContext
    ) -> ToolHandlerOutput:
        service = self._inventory.service(request.service_id)
        if service.process_pattern is None:
            raise ValueError("service has no managed process pattern")
        self._require_service_targets(request.service_id, request.target_ids)

        async def collect(host_id: str) -> ServiceStatus:
            result = await self._remote.run(
                host_id, command_catalog.process_status(service.process_pattern)
            )
            if result.exit_status not in (0, 1):
                self._require_success(result.exit_status)
            return ServiceStatus(
                host_id=host_id,
                service_id=request.service_id,
                running=result.exit_status == 0,
                matching_processes=tuple(
                    line for line in result.stdout.splitlines() if line.strip()
                ),
            )

        return await self._collect(
            request.target_ids, collect, ServiceStatusOutput, "service statuses"
        )

    async def recent_logs(
        self, request: RecentLogsInput, execution: ToolExecutionContext
    ) -> ToolHandlerOutput:
        service = self._inventory.service(request.service_id)
        if service.log_path is None:
            raise ValueError("service has no managed log path")
        self._require_service_targets(request.service_id, request.target_ids)

        async def collect(host_id: str) -> LogTail:
            result = await self._remote.run(
                host_id, command_catalog.recent_logs(service.log_path, request.lines)
            )
            self._require_success(result.exit_status)
            return LogTail(
                host_id=host_id,
                service_id=request.service_id,
                content=result.stdout,
                lines_requested=request.lines,
            )

        return await self._collect(
            request.target_ids, collect, RecentLogsOutput, "recent logs"
        )

    async def port_check(
        self, request: ServiceInput, execution: ToolExecutionContext
    ) -> ToolHandlerOutput:
        self._require_service_targets(request.service_id, request.target_ids)
        instances = {
            item.host_id: item.port
            for item in self._inventory.service(request.service_id).instances
        }

        async def collect(host_id: str) -> PortStatus:
            port = instances[host_id]
            result = await self._remote.run(host_id, command_catalog.local_port(port))
            if result.exit_status not in (0, 1):
                self._require_success(result.exit_status)
            return PortStatus(
                host_id=host_id,
                service_id=request.service_id,
                port=port,
                listening=result.exit_status == 0,
            )

        return await self._collect(
            request.target_ids, collect, PortStatusOutput, "port checks"
        )

    async def connectivity(
        self, request: ConnectivityInput, execution: ToolExecutionContext
    ) -> ToolHandlerOutput:
        destinations = self._inventory.service(request.destination_service_id).instances

        async def collect(source_id: str) -> dict[str, Any]:
            checks: list[ConnectivityStatus] = []
            for destination in destinations:
                host = self._inventory.host(destination.host_id)
                address = host.network_address or host.address
                result = await self._remote.run(
                    source_id, command_catalog.connectivity(address, destination.port)
                )
                if result.exit_status not in (0, 1):
                    self._require_success(result.exit_status)
                checks.append(
                    ConnectivityStatus(
                        source_host_id=source_id,
                        destination_host_id=destination.host_id,
                        destination_service_id=request.destination_service_id,
                        port=destination.port,
                        reachable=result.exit_status == 0,
                    )
                )
            return {"checks": checks}

        records, target_results = await self._collect_values(request.target_ids, collect)
        flattened = tuple(
            check for item in records for check in item["checks"]
        )
        output = ConnectivityOutput(results=flattened)
        return self._output(output, target_results, "connectivity checks")

    async def config_summary(
        self, request: ServiceInput, execution: ToolExecutionContext
    ) -> ToolHandlerOutput:
        self._require_service_targets(request.service_id, request.target_ids)
        return await self._config_output(request, comparison=False)

    async def compare_config(
        self, request: ServiceInput, execution: ToolExecutionContext
    ) -> ToolHandlerOutput:
        if len(request.target_ids) < 2:
            raise ValueError("config comparison requires at least two targets")
        self._require_service_targets(request.service_id, request.target_ids)
        return await self._config_output(request, comparison=True)

    async def _config_output(
        self, request: ServiceInput, *, comparison: bool
    ) -> ToolHandlerOutput:
        service = self._inventory.service(request.service_id)
        if service.config_path is None:
            raise ValueError("service has no managed config path")
        if not service.config_summary_keys:
            raise ValueError("service has no managed configuration summary keys")

        async def collect(host_id: str) -> ConfigSummary:
            result = await self._remote.run(
                host_id, command_catalog.config_content(service.config_path)
            )
            self._require_success(result.exit_status)
            parsed = _config_values(result.stdout)
            values = {
                key: parsed[key]
                for key in service.config_summary_keys
                if key in parsed
            }
            if set(values) != set(service.config_summary_keys):
                raise ValueError("managed configuration summary field is missing")
            digest = hashlib.sha256(
                json.dumps(
                    values, sort_keys=True, separators=(",", ":")
                ).encode("utf-8")
            ).hexdigest()
            return ConfigSummary(
                host_id=host_id,
                service_id=request.service_id,
                path=service.config_path,
                sha256=digest,
                values=values,
            )

        records, target_results = await self._collect_values(request.target_ids, collect)
        summaries = tuple(records)
        if comparison:
            digests = {item.host_id: item.sha256 for item in summaries}
            output: Any = ConfigComparisonOutput(
                service_id=request.service_id,
                consistent=len(set(digests.values())) <= 1,
                digests_by_host=digests,
            )
        else:
            output = ConfigSummaryOutput(results=summaries)
        return self._output(output, target_results, "configuration summaries")

    async def _collect(
        self,
        target_ids: tuple[str, ...],
        collector: Callable[[str], Awaitable[Any]],
        output_model,
        label: str,
    ) -> ToolHandlerOutput:
        records, target_results = await self._collect_values(target_ids, collector)
        return self._output(output_model(results=tuple(records)), target_results, label)

    async def _collect_values(
        self,
        target_ids: tuple[str, ...],
        collector: Callable[[str], Awaitable[Any]],
    ) -> tuple[list[Any], tuple[TargetResult, ...]]:
        outcomes = await asyncio.gather(
            *(self._one_target(target_id, collector) for target_id in target_ids)
        )
        records = [record for record, _ in outcomes if record is not None]
        return records, tuple(result for _, result in outcomes)

    async def _one_target(
        self,
        target_id: str,
        collector: Callable[[str], Awaitable[Any]],
    ) -> tuple[Any | None, TargetResult]:
        try:
            record = await collector(target_id)
            data = (
                record.model_dump(mode="json")
                if hasattr(record, "model_dump")
                else {
                    "checks": [item.model_dump(mode="json") for item in record["checks"]]
                }
            )
            return record, TargetResult(target_id, ToolStatus.SUCCESS, data)
        except asyncio.CancelledError:
            raise
        except RemoteAccessError as exc:
            error = ToolErrorInfo(
                exc.code, ToolErrorCategory.TRANSPORT, exc.safe_message, exc.retryable
            )
        except (KeyError, ValueError, IndexError):
            error = ToolErrorInfo(
                "remote_output_invalid",
                ToolErrorCategory.REMOTE_EXECUTION,
                "Remote output could not be parsed",
                False,
            )
        return None, TargetResult(target_id, ToolStatus.FAILED, error=error)

    @staticmethod
    def _output(output, target_results: tuple[TargetResult, ...], label: str):
        data = output.model_dump(mode="json")
        raw = json.dumps(data, ensure_ascii=False, sort_keys=True)
        return ToolHandlerOutput(
            data=data,
            model_text=f"Collected {label} for {len(target_results)} target(s).",
            raw_output=raw,
            target_results=target_results,
        )

    def _require_service_targets(
        self, service_id: str, target_ids: tuple[str, ...]
    ) -> None:
        allowed = set(self._inventory.host_ids_for_service(service_id))
        if not set(target_ids) <= allowed:
            raise ValueError("target is not an instance of the requested service")

    @staticmethod
    def _require_success(exit_status: int) -> None:
        if exit_status != 0:
            raise ValueError("remote command failed")


def _key_values(content: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in content.splitlines():
        key, separator, value = line.partition(":")
        if separator:
            values[key] = value.strip()
    return values


def _config_values(content: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in content.splitlines():
        key, separator, value = line.partition("=")
        if separator and key:
            values[key.strip()] = value.strip()
    return values


def _bounded_output(content: str, max_chars: int = 64_000) -> tuple[str, bool]:
    if len(content) <= max_chars:
        return content, False
    return content[:max_chars] + "\n...[truncated by FleetOps]", True
