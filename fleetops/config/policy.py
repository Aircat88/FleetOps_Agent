"""Strict versioned command-policy configuration loading."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator
import yaml

from fleetops.application.ports.policy import (
    CapabilityProtocol,
    EffectClass,
    PolicyDisposition,
)
from fleetops.application.services.policy_service import CommandPolicyRule


class PolicyRuleConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    rule_id: str = Field(min_length=1)
    disposition: PolicyDisposition
    safe_reason: str = "Exact controlled plan requires approval"
    tool_names: frozenset[str] = frozenset()
    protocols: frozenset[CapabilityProtocol] = frozenset()
    service_ids: frozenset[str] = frozenset()
    target_ids: frozenset[str] = frozenset()
    path_prefixes: tuple[str, ...] = ()
    command_patterns: tuple[str, ...] = ()
    effects: frozenset[EffectClass] = frozenset({EffectClass.WRITE})
    max_target_count: int | None = Field(default=None, gt=0)
    max_timeout_seconds: float | None = Field(default=None, gt=0)
    priority: int = 0
    grantable: bool = False

    def to_rule(self, environment_id: str, actor_ids: frozenset[str]) -> CommandPolicyRule:
        return CommandPolicyRule(
            rule_id=self.rule_id,
            disposition=self.disposition,
            safe_reason=self.safe_reason,
            environments=frozenset({environment_id}),
            actor_ids=actor_ids,
            tool_names=self.tool_names,
            protocols=self.protocols,
            service_ids=self.service_ids,
            target_ids=self.target_ids,
            path_prefixes=self.path_prefixes,
            command_patterns=self.command_patterns,
            effects=self.effects,
            max_target_count=self.max_target_count,
            max_timeout_seconds=self.max_timeout_seconds,
            priority=self.priority,
            grantable=self.grantable,
        )


class PolicyConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str = Field(min_length=1)
    environment_id: str = Field(min_length=1)
    allowed_actor_ids: frozenset[str] = Field(min_length=1)
    rules: tuple[PolicyRuleConfig, ...]

    @model_validator(mode="after")
    def unique_rules(self) -> "PolicyConfig":
        ids = tuple(rule.rule_id for rule in self.rules)
        if len(ids) != len(set(ids)):
            raise ValueError("policy rule IDs must be unique")
        return self

    def command_rules(self) -> tuple[CommandPolicyRule, ...]:
        return tuple(
            item.to_rule(self.environment_id, self.allowed_actor_ids)
            for item in self.rules
        )

    @property
    def has_write_approval_rule(self) -> bool:
        return any(
            rule.disposition is PolicyDisposition.REQUIRE_APPROVAL
            for rule in self.rules
        )


def load_policy_config(path: Path) -> PolicyConfig:
    with path.resolve().open("r", encoding="utf-8") as stream:
        value = yaml.safe_load(stream)
    if not isinstance(value, dict):
        raise ValueError("policy root must be a mapping")
    return PolicyConfig.model_validate(value)

class DenyPatternEntry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    pattern: str = Field(min_length=1)
    severity: str = Field(min_length=1)
    description: str = Field(min_length=1)


class DenyPatternsConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str = Field(min_length=1)
    description: str = ""
    local: tuple[DenyPatternEntry, ...] = ()
    remote: tuple[DenyPatternEntry, ...] = ()


def load_deny_patterns(path: Path) -> DenyPatternsConfig:
    if not path.exists():
        raise FileNotFoundError(f"deny-pattern configuration not found: {path}")
    with path.resolve().open("r", encoding="utf-8") as stream:
        value = yaml.safe_load(stream)
    if not isinstance(value, dict):
        raise ValueError("deny patterns root must be a mapping")
    return DenyPatternsConfig.model_validate(value)
