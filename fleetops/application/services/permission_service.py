"""Compatibility facade for FleetOps permission services.

New code should import request analysis and policy evaluation from their owning
modules. This facade preserves the Phase 4 public imports during migration.
"""

from fleetops.application.services.capability_analysis import (
    CapabilityAnalysisError,
    FleetOpsPermissionRequestFactory,
)
from fleetops.application.services.policy_service import (
    CommandPolicyRule,
    FleetOpsPolicy,
)

__all__ = (
    "CapabilityAnalysisError",
    "CommandPolicyRule",
    "FleetOpsPermissionRequestFactory",
    "FleetOpsPolicy",
)
