"""Managed, actor-scoped attachment storage for FleetOps."""

from fleetops.infrastructure.attachments.models import (
    AttachmentAvailability,
    AttachmentRef,
    AttachmentState,
)
from fleetops.infrastructure.attachments.resolver import (
    AttachmentHandler,
    AttachmentPlan,
    AttachmentResolver,
    PreparedAttachment,
    PreparationLimits,
    wrap_untrusted_text,
)
from fleetops.infrastructure.attachments.service import (
    AttachmentError,
    AttachmentService,
)

__all__ = [
    "AttachmentError", "AttachmentRef", "AttachmentService", "AttachmentState", "AttachmentAvailability",
    "AttachmentHandler", "AttachmentPlan", "AttachmentResolver", "PreparedAttachment",
    "PreparationLimits", "wrap_untrusted_text",
]
