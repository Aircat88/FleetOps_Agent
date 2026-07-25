import pytest
from pydantic import ValidationError

from fleetops.tools.builtin.calculator_calculate_expression import (
    CalculatorExpressionError,
    CalculatorInput,
    CalculatorTool,
    evaluate_expression,
)


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("2 + 3 * 4", "14"),
        ("(2 + 3) * 4", "20"),
        ("sqrt(81) + 2 ^ 3", "17"),
        ("√(16) + 2 ** 4", "20"),
        ("0.1 + 0.2", "0.3"),
        ("-5 + +2", "-3"),
    ],
)
def test_evaluate_expression_supports_basic_safe_arithmetic(expression, expected):
    assert evaluate_expression(expression) == expected


@pytest.mark.parametrize(
    "expression",
    [
        "1 / 0",
        "sqrt(-1)",
        '__import__("os")',
        "unknown + 1",
        "5 % 2",
        "5 // 2",
        "2 ** 101",
    ],
)
def test_evaluate_expression_rejects_unsafe_or_unsupported_syntax(expression):
    with pytest.raises(CalculatorExpressionError):
        evaluate_expression(expression)


def test_calculator_input_rejects_extra_fields():
    with pytest.raises(ValidationError):
        CalculatorInput.model_validate({"expression": "1 + 1", "unit": "meters"})


def test_llm_spec_requires_one_call_per_expression_for_multiple_inputs():
    spec = CalculatorTool().get_llm_spec()

    assert "one calculator_calculate_expression Tool Call for each" in spec.description
    expression_schema = spec.input_schema["properties"]["expression"]
    assert "Exactly one arithmetic expression" in expression_schema["description"]
    assert expression_schema["type"] == "string"
