"""Fixed target resolution used by local Runtime ReAct demo tools."""

from pydantic import BaseModel

from fleetops.agent_runtime.run_context import RunContext
from fleetops.agent_runtime.tools.types import ToolDefinition


class DemoTargetResolver:
    """Bind every demo Tool call to one fixed local logical target."""

    async def resolve(
        self,
        definition: ToolDefinition,
        validated_input: BaseModel,
        run: RunContext,
    ) -> tuple[str, ...]:
        del definition, validated_input, run
        return ("local-demo",)
