"""Read-only dependencies available to Tool factories."""

from dataclasses import dataclass

from fleetops.application.ports.remote_access import RemoteAccess
from fleetops.application.ports.local_execution import LocalExecutionPort
from fleetops.application.ports.local_system_inspection import LocalSystemInspectionPort
from fleetops.application.services.inventory_service import InventoryService
from fleetops.application.services.controlled_execution_service import ControlledExecutionService
from fleetops.application.services.deny_patterns import DenyPatternMatcher
from fleetops.application.ports.artifact import ArtifactStore
from fleetops.application.ports.workspace import WorkspacePort
from fleetops.application.ports.web import WebPort


@dataclass(frozen=True, slots=True)
class ToolDependencies:
    inventory: InventoryService
    remote_access: RemoteAccess
    controlled_execution: ControlledExecutionService | None = None
    local_execution: LocalExecutionPort | None = None
    local_system_inspection: LocalSystemInspectionPort | None = None
    local_deny_matcher: DenyPatternMatcher | None = None
    workspace: WorkspacePort | None = None
    artifacts: ArtifactStore | None = None
    web: WebPort | None = None
    task_records: object | None = None
