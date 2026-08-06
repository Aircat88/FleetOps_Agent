"""Read-only dependencies available to Tool factories."""

from dataclasses import dataclass

from fleetops.application.ports.remote_access import RemoteAccess
from fleetops.application.services.inventory_service import InventoryService
from fleetops.application.services.controlled_execution_service import ControlledExecutionService
from fleetops.application.services.deny_patterns import DenyPatternMatcher
from fleetops.infrastructure.local.process_executor import LocalProcessExecutor


@dataclass(frozen=True, slots=True)
class ToolDependencies:
    inventory: InventoryService
    remote_access: RemoteAccess
    controlled_execution: ControlledExecutionService | None = None
    local_executor: LocalProcessExecutor | None = None
    local_deny_matcher: DenyPatternMatcher | None = None
