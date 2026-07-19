"""A governed, expression-based calculator for the Runtime ReAct example.

The reference implementation's AST approach is retained, but this version uses
FleetOps ToolDefinition/Pydantic contracts and applies explicit complexity,
operator, function, and numeric-result limits.
"""

from __future__ import annotations

import ast
from collections.abc import Callable
import math
import operator
from typing import Any, TypeAlias

from pydantic import BaseModel, ConfigDict, Field

from fleetops.agent_runtime.tools.invoker import ToolExecutionContext, ToolHandlerOutput
from fleetops.agent_runtime.tools.types import (
    ToolDefinition,
    ToolRegistration,
    ToolRisk,
)

Number: TypeAlias = int | float

_MAX_AST_NODES = 64
_MAX_INTEGER_BITS = 4096
_MAX_ABS_EXPONENT = 100

_BINARY_OPERATORS: dict[type[ast.operator], Callable[[Number, Number], Number]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPERATORS: dict[type[ast.unaryop], Callable[[Number], Number]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}
_FUNCTIONS: dict[str, Callable[..., Any]] = {
    "abs": abs,
    "round": round,
    "max": max,
    "min": min,
    "sum": sum,
    "sqrt": math.sqrt,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "log": math.log,
    "exp": math.exp,
}
_CONSTANTS: dict[str, Number] = {"pi": math.pi, "e": math.e}


class CalculatorExpressionError(ValueError):
    """Raised when an expression is outside the calculator's safe subset."""


class CalculatorInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    expression: str = Field(
        min_length=1,
        max_length=256,
        description=(
            "Mathematical expression to evaluate, for example '2+3*4', "
            "'sqrt(16)', 'sin(pi/2)', or 'round(10/3, 2)'."
        ),
    )


class CalculatorOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    expression: str
    ok: bool
    result: int | float | None
    result_text: str | None
    result_type: str | None
    error: str | None


def _checked_number(value: Any) -> Number:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CalculatorExpressionError("expression did not produce a number")
    if isinstance(value, int) and value.bit_length() > _MAX_INTEGER_BITS:
        raise CalculatorExpressionError("integer result is too large")
    if isinstance(value, float) and not math.isfinite(value):
        raise CalculatorExpressionError("floating-point result is not finite")
    return value


def _eval_node(node: ast.AST) -> Any:
    if isinstance(node, ast.Constant):
        return _checked_number(node.value)

    if isinstance(node, ast.BinOp):
        binary_operation = _BINARY_OPERATORS.get(type(node.op))
        if binary_operation is None:
            raise CalculatorExpressionError(
                f"unsupported operator: {type(node.op).__name__}"
            )
        left = _checked_number(_eval_node(node.left))
        right = _checked_number(_eval_node(node.right))
        if isinstance(node.op, ast.Pow) and abs(right) > _MAX_ABS_EXPONENT:
            raise CalculatorExpressionError("absolute exponent must not exceed 100")
        return _checked_number(binary_operation(left, right))

    if isinstance(node, ast.UnaryOp):
        unary_operation = _UNARY_OPERATORS.get(type(node.op))
        if unary_operation is None:
            raise CalculatorExpressionError(
                f"unsupported unary operator: {type(node.op).__name__}"
            )
        return _checked_number(
            unary_operation(_checked_number(_eval_node(node.operand)))
        )

    if isinstance(node, ast.Name):
        if node.id not in _CONSTANTS:
            raise CalculatorExpressionError(f"unknown constant: {node.id}")
        return _CONSTANTS[node.id]

    if isinstance(node, (ast.List, ast.Tuple)):
        return [_checked_number(_eval_node(item)) for item in node.elts]

    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _FUNCTIONS:
            raise CalculatorExpressionError("function is not allowed")
        if node.keywords:
            raise CalculatorExpressionError("keyword arguments are not supported")
        arguments = [_eval_node(argument) for argument in node.args]
        return _checked_number(_FUNCTIONS[node.func.id](*arguments))

    raise CalculatorExpressionError(
        f"unsupported expression element: {type(node).__name__}"
    )


def evaluate_expression(expression: str) -> Number:
    """Evaluate one expression using the calculator's restricted AST subset."""

    try:
        parsed = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise CalculatorExpressionError("invalid expression syntax") from exc
    if sum(1 for _ in ast.walk(parsed)) > _MAX_AST_NODES:
        raise CalculatorExpressionError("expression is too complex")
    return _checked_number(_eval_node(parsed.body))


async def calculator_handler(
    request: BaseModel, execution: ToolExecutionContext
) -> ToolHandlerOutput:
    del execution
    parsed = CalculatorInput.model_validate(request)
    expression = parsed.expression.strip()
    try:
        result = evaluate_expression(expression)
    except (CalculatorExpressionError, ArithmeticError, TypeError, ValueError) as exc:
        error = str(exc) or "calculation failed"
        message = f"Calculation failed: {error}."
        output = CalculatorOutput(
            expression=expression,
            ok=False,
            result=None,
            result_text=None,
            result_type=None,
            error=error,
        )
    else:
        result_text = str(result)
        message = f"Calculation result: {result_text}."
        output = CalculatorOutput(
            expression=expression,
            ok=True,
            result=result,
            result_text=result_text,
            result_type=type(result).__name__,
            error=None,
        )
    return ToolHandlerOutput(
        data=output.model_dump(mode="json"),
        model_text=message,
    )


def calculator_registration() -> ToolRegistration:
    definition = ToolDefinition(
        name="calculator_evaluate",
        description=(
            "Evaluate arithmetic and mathematical expressions accurately. "
            "Use this tool for explicit calculations instead of mental arithmetic. "
            "Supports +, -, *, /, %, **, parentheses, pi, e, abs, round, max, "
            "min, sum, sqrt, sin, cos, tan, log, and exp."
        ),
        input_model=CalculatorInput,
        output_model=CalculatorOutput,
        read_only=True,
        concurrency_safe=True,
        exclusive=False,
        idempotent=True,
        risk=ToolRisk.LOW,
        timeout_seconds=2.0,
    )
    return ToolRegistration(definition, calculator_handler)
