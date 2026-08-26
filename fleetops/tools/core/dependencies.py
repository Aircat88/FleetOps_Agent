"""Read-only dependencies available to Tool factories."""

from dataclasses import dataclass

from fleetops.application.ports.remote_access import RemoteAccess
from fleetops.application.ports.local_execution import LocalExecutionPort
from fleetops.application.services.controlled_execution_service import ControlledExecutionService
from fleetops.application.services.deny_patterns import DenyPatternMatcher
from fleetops.application.ports.artifact import ArtifactStore
from fleetops.application.ports.workspace import WorkspacePort
from fleetops.application.ports.web import WebPort
from fleetops.application.ports.search import SearchPort
from fleetops.application.ports.lsp import LspPort
from fleetops.application.services.skill_service import SkillService
from fleetops.application.services.verification_catalog import VerificationCatalog


@dataclass(frozen=True, slots=True)
class ToolDependencies:
    inventory: object | None
    remote_access: RemoteAccess
    controlled_execution: ControlledExecutionService | None = None
    local_execution: LocalExecutionPort | None = None
    local_deny_matcher: DenyPatternMatcher | None = None
    workspace: WorkspacePort | None = None
    artifacts: ArtifactStore | None = None
    web: WebPort | None = None
    search: SearchPort | None = None
    verification_catalog: VerificationCatalog | None = None
    lsp: LspPort | None = None
    lsp_max_source_bytes: int = 1_000_000
    task_records: object | None = None
    skills: SkillService | None = None
