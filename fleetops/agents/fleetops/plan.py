"""Task-level planning contracts and material-deviation checks."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
import hashlib
import json
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

class TaskPlanStatus(StrEnum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    SUPERSEDED = "superseded"
    REJECTED = "rejected"
    COMPLETED = "completed"


class TaskPlanDecision(StrEnum):
    APPROVE = "approve"
    DISCUSS = "discuss"
    REJECT = "reject"


class TaskPlanStep(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    step_id: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=500)
    operation_family: str = Field(
        min_length=1,
        max_length=128,
        description="Target tool name or its documented operation family.",
    )
    files: tuple[str, ...] = ()
    machine_ids: tuple[str, ...] = ()
    known_command: str | None = Field(default=None, max_length=4096)
    effect_class: str = Field(default="unknown", min_length=1, max_length=128)
    verification: str = Field(min_length=1, max_length=2000)
    requires_effect_approval: bool = False


class TaskPlan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    plan_id: str = Field(min_length=1, max_length=128)
    session_id: str = Field(min_length=1, max_length=128)
    revision: int = Field(ge=1)
    goal: str = Field(min_length=1, max_length=4000)
    workspace_root: str = Field(min_length=1, max_length=4096)
    machine_scope: tuple[str, ...] = ()
    steps: tuple[TaskPlanStep, ...] = Field(min_length=1, max_length=100)
    status: TaskPlanStatus = TaskPlanStatus.PROPOSED
    created_at: datetime
    decided_at: datetime | None = None

    @model_validator(mode="after")
    def validate_identity(self) -> TaskPlan:
        if len({step.step_id for step in self.steps}) != len(self.steps):
            raise ValueError("TaskPlan step IDs must be unique")
        if self.machine_scope != tuple(sorted(set(self.machine_scope))):
            raise ValueError("machine_scope must be sorted and unique")
        return self

    @property
    def content_hash(self) -> str:
        payload = self.model_dump(mode="json", exclude={"status", "decided_at"})
        canonical = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()


class PlanDeviation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    material: bool
    reasons: tuple[str, ...] = ()


def compare_plan_materials(
    plan: TaskPlan,
    *,
    workspace_root: str,
    machine_ids: tuple[str, ...],
    files: tuple[str, ...],
    operation_family: str,
    operation_aliases: tuple[str, ...] = (),
) -> PlanDeviation:
    reasons = []
    if workspace_root != plan.workspace_root:
        reasons.append("workspace_root_changed")
    if not set(machine_ids).issubset(plan.machine_scope):
        reasons.append("machine_scope_expanded")
    allowed_files = {path for step in plan.steps for path in step.files}
    if not set(files).issubset(allowed_files):
        reasons.append("file_scope_expanded")
    allowed_families = {step.operation_family for step in plan.steps}
    if not ({operation_family, *operation_aliases} & allowed_families):
        reasons.append("operation_family_changed")
    return PlanDeviation(material=bool(reasons), reasons=tuple(reasons))


class TaskPlanPresenter(Protocol):
    async def present_task_plan(
        self, plan: TaskPlan, *, source_run_id: str
    ) -> TaskPlan: ...
