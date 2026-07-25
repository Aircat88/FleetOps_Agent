from __future__ import annotations

import pytest
from pydantic import BaseModel

from fleetops.agent_runtime.tools.catalog import DuplicateToolError, ToolCatalog
from fleetops.agent_runtime.tools.types import (
    ToolDefinition,
    ToolErrorCategory,
    ToolErrorInfo,
    ToolResult,
    ToolRisk,
    ToolStatus,
)


class Input(BaseModel):
    target_id: str


class Output(BaseModel):
    active: bool


def definition(name="linux_service_status", **overrides):
    values = dict(
        name=name,
        description="status",
        input_model=Input,
        output_model=Output,
        read_only=True,
        concurrency_safe=True,
        exclusive=False,
        idempotent=True,
        risk=ToolRisk.LOW,
        timeout_seconds=1.0,
        max_attempts=1,
    )
    values.update(overrides)
    return ToolDefinition(**values)


@pytest.mark.parametrize(
    "name", ["A", "ab", "bad name", "bad.name", "bad-name", "_hidden"]
)
def test_tool_definition_rejects_invalid_names(name):
    with pytest.raises(ValueError):
        definition(name)


def test_tool_definition_uses_pydantic_as_schema_source():
    spec = definition().to_llm_spec()
    assert spec.input_schema == Input.model_json_schema()
    assert "target_id" in spec.input_schema["properties"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"timeout_seconds": 0},
        {"max_attempts": 4},
        {"max_attempts": 2, "idempotent": False},
        {
            "read_only": False,
            "concurrency_safe": True,
            "exclusive": True,
        },
        {
            "read_only": False,
            "concurrency_safe": False,
            "exclusive": False,
        },
    ],
)
def test_tool_definition_rejects_unsafe_retry_and_write_combinations(overrides):
    with pytest.raises(ValueError):
        definition(**overrides)


def test_tool_result_factories_enforce_status_invariants():
    error = ToolErrorInfo(
        "failed", ToolErrorCategory.INTERNAL, "failed safely", False
    )
    assert ToolResult.success("ok", data={"active": False}).status is ToolStatus.SUCCESS
    assert ToolResult.partial("some", error=error).status is ToolStatus.PARTIAL
    assert ToolResult.failed(error).status is ToolStatus.FAILED
    assert ToolResult.denied(error).status is ToolStatus.DENIED
    with pytest.raises(ValueError):
        ToolResult(
            status=ToolStatus.SUCCESS,
            summary="bad",
            data={},
            error=error,
            timing=ToolResult.success("ok").timing,
        )


def test_business_negative_fact_is_still_success():
    result = ToolResult.success("service inactive", data={"active": False})
    assert result.status is ToolStatus.SUCCESS
    assert result.data["active"] is False


def test_catalog_rejects_duplicates_and_returns_stable_snapshot():
    with pytest.raises(DuplicateToolError, match="linux_service_status"):
        ToolCatalog((definition(), definition()))
    catalog = ToolCatalog((definition("zoo_tool"), definition("abc_tool")))
    assert catalog.snapshot().names == ("abc_tool", "zoo_tool")
    assert catalog.definitions() == catalog.snapshot().definitions
    assert not hasattr(catalog, "handler")
    assert not hasattr(catalog, "register")
