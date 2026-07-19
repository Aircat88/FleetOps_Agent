from __future__ import annotations

import pytest

from examples.agents.runtime_react.calculator import (
    CalculatorExpressionError,
    CalculatorInput,
    calculator_handler,
    calculator_registration,
    evaluate_expression,
)
from fleetops.agent_runtime.tools.invoker import ToolExecutionContext


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("2+3*4", 14),
        ("(2+3)*4", 20),
        ("sqrt(16)", 4.0),
        ("sin(pi/2)", 1.0),
        ("round(10/3, 2)", 3.33),
        ("max(1, 5, 3)", 5),
        ("sum([1, 2, 3])", 6),
        ("log(8, 2)", 3.0),
    ],
)
def test_safe_calculator_evaluates_supported_expressions(expression, expected):
    result = evaluate_expression(expression)
    if isinstance(expected, float):
        assert result == pytest.approx(expected)
    else:
        assert result == expected


@pytest.mark.parametrize(
    "expression",
    [
        "__import__('os').system('whoami')",
        "(1).__class__",
        "open('secret.txt')",
        "lambda: 1",
        "2**101",
        "unknown + 1",
        "'text'",
    ],
)
def test_safe_calculator_rejects_code_and_unsupported_expressions(expression):
    with pytest.raises(CalculatorExpressionError):
        evaluate_expression(expression)


@pytest.mark.asyncio
async def test_calculation_domain_error_is_safe_structured_output():
    output = await calculator_handler(
        CalculatorInput(expression="1/0"),
        ToolExecutionContext(
            run_id="run",
            actor_id="actor",
            environment_id="demo",
            target_ids=("local-demo",),
            attempt=1,
        ),
    )

    assert output.data["ok"] is False
    assert output.data["result"] is None
    assert "zero" in output.model_text.lower()


def test_calculator_tool_exports_a_model_selectable_expression_schema():
    definition = calculator_registration().definition
    llm_spec = definition.to_llm_spec()

    assert definition.name == "calculator_evaluate"
    assert definition.read_only
    assert definition.idempotent
    assert "explicit calculations" in definition.description
    assert llm_spec.input_schema["required"] == ["expression"]
    expression = llm_spec.input_schema["properties"]["expression"]
    assert expression["maxLength"] == 256
    assert "sqrt(16)" in expression["description"]
