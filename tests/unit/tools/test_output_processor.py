import json

import pytest

from fleetops.testing.fake_ports import FakeRedactor, MemoryArtifactStore
from fleetops.tools.core.execution import OutputProcessor
from fleetops.tools.core.types import (
    ToolCallIntent,
    ToolHandlerOutput,
    ToolStatus,
    ToolTiming,
)
from tests.conftest import make_context


@pytest.mark.asyncio
async def test_large_structured_data_has_one_canonical_artifact_and_bounded_preview():
    artifacts = MemoryArtifactStore()
    processor = OutputProcessor(artifacts, FakeRedactor(), max_inline_bytes=512)

    result = await processor.build_result(
        ToolCallIntent("large-call", "large_result", "{}"),
        (),
        ToolHandlerOutput(
            data={"records": ["x" * 2000]},
            model_text="large result",
            status=ToolStatus.SUCCESS,
        ),
        ToolTiming(1),
        make_context(run_id="large-output")[0],
    )

    assert result.status is ToolStatus.SUCCESS
    assert result.truncated is True
    assert result.data["truncated"] is True
    assert result.data["original_bytes"] > 2000
    assert len(artifacts.entries) == 1
    assert result.artifact_refs == (artifacts.entries[0]["ref"],)
    canonical = json.loads(artifacts.entries[0]["content"])
    assert canonical["data"]["records"] == ["x" * 2000]
    assert canonical["raw_output"] is None
