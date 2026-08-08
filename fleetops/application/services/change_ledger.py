"""Derive a durable change ledger from structured Tool results."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ChangeLedgerEntry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    call_id: str = Field(min_length=1)
    path: str = Field(min_length=1)
    operation: str = Field(min_length=1)
    before_hash: str | None = None
    after_hash: str | None = None
    lines_added: int = Field(ge=0)
    lines_deleted: int = Field(ge=0)
    diff: str


class ChangeVerification(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    call_id: str = Field(min_length=1)
    tool_name: str = Field(min_length=1)
    passed: bool
    summary: str


class ChangeLedger(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    changes: tuple[ChangeLedgerEntry, ...] = ()
    verifications: tuple[ChangeVerification, ...] = ()

    @property
    def files(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(item.path for item in self.changes))

    @property
    def lines_added(self) -> int:
        return sum(item.lines_added for item in self.changes)

    @property
    def lines_deleted(self) -> int:
        return sum(item.lines_deleted for item in self.changes)


def append_tool_result(
    ledger: ChangeLedger,
    *,
    call_id: str,
    tool_name: str,
    status: str,
    summary: str,
    data: Mapping[str, Any],
) -> ChangeLedger:
    """Append only facts represented by a Tool's validated output schema."""

    changes = (*ledger.changes, *_extract_changes(call_id, data))
    verifications = ledger.verifications
    assertions = tuple(_find_assertions(data))
    if assertions:
        verifications = (
            *verifications,
            ChangeVerification(
                call_id=call_id,
                tool_name=tool_name,
                passed=status == "success" and all(assertions),
                summary=summary,
            ),
        )
    return ChangeLedger(
        changes=_deduplicate(changes),
        verifications=_deduplicate(verifications),
    )


def _extract_changes(
    call_id: str, value: Mapping[str, Any]
) -> tuple[ChangeLedgerEntry, ...]:
    found: list[ChangeLedgerEntry] = []
    for item in _walk_mappings(value):
        if not {"path", "operation", "diff"} <= item.keys():
            continue
        path = item.get("path")
        operation = item.get("operation")
        diff = item.get("diff")
        if not isinstance(path, str) or not isinstance(operation, str) or not isinstance(diff, str):
            continue
        added, deleted = _line_counts(diff)
        found.append(
            ChangeLedgerEntry(
                call_id=call_id,
                path=path,
                operation=operation,
                before_hash=_optional_string(item.get("before_hash")),
                after_hash=_optional_string(item.get("after_hash")),
                lines_added=added,
                lines_deleted=deleted,
                diff=diff,
            )
        )
    if {
        "local_path",
        "operation",
        "local_diff",
    } <= value.keys() and isinstance(value.get("local_path"), str):
        diff = value.get("local_diff")
        operation = value.get("operation")
        if isinstance(diff, str) and isinstance(operation, str):
            added, deleted = _line_counts(diff)
            found.append(
                ChangeLedgerEntry(
                    call_id=call_id,
                    path=value["local_path"],
                    operation=operation,
                    before_hash=_optional_string(value.get("before_hash")),
                    after_hash=_optional_string(value.get("after_hash")),
                    lines_added=added,
                    lines_deleted=deleted,
                    diff=diff,
                )
            )
    if {
        "machine_id",
        "remote_path",
        "effect_status",
        "sha256",
    } <= value.keys() and value.get("effect_status") == "completed":
        machine_id = value.get("machine_id")
        remote_path = value.get("remote_path")
        if isinstance(machine_id, str) and isinstance(remote_path, str):
            found.append(
                ChangeLedgerEntry(
                    call_id=call_id,
                    path=f"{machine_id}:{remote_path}",
                    operation="upload",
                    before_hash=None,
                    after_hash=_optional_string(value.get("sha256")),
                    lines_added=0,
                    lines_deleted=0,
                    diff="",
                )
            )
    return tuple(found)


def _walk_mappings(value: Any):
    if isinstance(value, Mapping):
        yield value
        for child in value.values():
            yield from _walk_mappings(child)
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for child in value:
            yield from _walk_mappings(child)


def _find_assertions(value: Any):
    for item in _walk_mappings(value):
        assertion = item.get("assertion_passed")
        if isinstance(assertion, bool):
            yield assertion


def _line_counts(diff: str) -> tuple[int, int]:
    added = 0
    deleted = 0
    for line in diff.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            deleted += 1
    return added, deleted


def _optional_string(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _deduplicate(values: tuple[Any, ...]) -> tuple[Any, ...]:
    unique = {}
    for value in values:
        unique[value.model_dump_json()] = value
    return tuple(unique.values())
