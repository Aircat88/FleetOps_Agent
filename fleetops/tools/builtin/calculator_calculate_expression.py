"""Safe arithmetic calculator for model-supplied expressions."""

from __future__ import annotations

import ast
from decimal import Decimal, DecimalException, localcontext
import re

from pydantic import BaseModel, ConfigDict, Field, field_validator

from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.types import (
    ToolDefinition,
    ToolConvergenceGroup,
    ToolDirective,
    ToolExecutionContext,
    ToolHandlerOutcome,
    ToolHandlerOutput,
    ToolRisk,
    ToolEffectKind,
    ToolProgressKind,
    ToolStatus,
    ToolTargetKind,
)

TOOL_NAME = "calculator_calculate_expression"
TOOL_DESCRIPTION = (
    "Calculate exactly one user-supplied basic arithmetic expression. Use this Tool "
    "when the user asks to calculate supported arithmetic, and you must use it when "
    "the user explicitly asks to use a calculator. If the user supplies "
    "multiple expressions, emit one calculator_calculate_expression Tool Call for each "
    "expression in the same assistant response and preserve the user's original order. "
    "Never combine multiple expressions into one argument with newlines, commas, "
    "semicolons or equals signs. Accept decimal numbers, parentheses, unary plus/minus, "
    "+, -, *, /, ^ or ** for powers, and sqrt(x) or √(x) for square roots. Supply only "
    "the expression, without an equals sign, units, variables, assignments or prose. "
    "This Tool never executes code and does not support functions other than square root."
)

_MAX_AST_NODES = 64
_MAX_ABS_EXPONENT = 100
_MAX_ABS_VALUE = Decimal("1e100")
_NUMBER_PATTERN = re.compile(
    r"^(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$"
)


class CalculatorExpressionError(ValueError):
    pass


class CalculatorInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    expression: str = Field(
        min_length=1,
        max_length=200,
        description=(
            "Exactly one arithmetic expression. For multiple expressions, create one "
            "Tool Call per expression in the same assistant response, in original order."
        ),
    )

    @field_validator("expression")
    @classmethod
    def validate_expression(cls, value: str) -> str:
        expression = value.strip()
        if not expression:
            raise ValueError("expression must not be blank")
        evaluate_expression(expression)
        return expression


class CalculatorOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    expression: str
    result: str


class CalculatorTool(FleetOpsTool):
    name = TOOL_NAME
    description = TOOL_DESCRIPTION
    input_model = CalculatorInput
    output_model = CalculatorOutput

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name,
            description=self.description,
            input_model=self.input_model,
            output_model=self.output_model,
            read_only=True,
            concurrency_safe=True,
            exclusive=False,
            idempotent=True,
            risk=ToolRisk.LOW,
            timeout_seconds=2.0,
            effect_kind=ToolEffectKind.NONE,
            progress_kind=ToolProgressKind.CALCULATION,
            convergence_group=ToolConvergenceGroup.CALCULATION,
            target_kind=ToolTargetKind.NONE,
            allowed_directives=frozenset({ToolDirective.CONTINUE_REASONING}),
        )

    async def execute(
        self,
        request: BaseModel,
        context: ToolExecutionContext,
    ) -> ToolHandlerOutcome:
        del context
        assert isinstance(request, CalculatorInput)
        result = evaluate_expression(request.expression)
        output = CalculatorOutput(expression=request.expression, result=result)
        return ToolHandlerOutcome(
            output=ToolHandlerOutput(
                data=output.model_dump(mode="json"),
                model_text=f"Calculated {request.expression} = {result}.",
                status=ToolStatus.SUCCESS,
            ),
            directive=ToolDirective.CONTINUE_REASONING,
        )


def evaluate_expression(expression: str) -> str:
    normalized = re.sub(r"√\s*\(", "sqrt(", expression.strip()).replace("^", "**")
    try:
        tree = ast.parse(normalized, mode="eval")
    except SyntaxError as exc:
        raise CalculatorExpressionError("expression syntax is invalid") from exc
    if sum(1 for _ in ast.walk(tree)) > _MAX_AST_NODES:
        raise CalculatorExpressionError("expression is too complex")

    try:
        with localcontext() as context:
            context.prec = 34
            context.Emax = 999
            context.Emin = -999
            result = _evaluate_node(tree.body, normalized)
    except CalculatorExpressionError:
        raise
    except (DecimalException, OverflowError, ZeroDivisionError) as exc:
        raise CalculatorExpressionError("expression cannot be calculated") from exc
    return _format_decimal(_bounded(result))


def _evaluate_node(node: ast.AST, source: str) -> Decimal:
    if isinstance(node, ast.Constant):
        if type(node.value) not in (int, float):
            raise CalculatorExpressionError("only decimal numbers are supported")
        literal = ast.get_source_segment(source, node)
        if literal is None or not _NUMBER_PATTERN.fullmatch(literal):
            raise CalculatorExpressionError("number literal is invalid")
        return _bounded(Decimal(literal))

    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        value = _evaluate_node(node.operand, source)
        return _bounded(value if isinstance(node.op, ast.UAdd) else -value)

    if isinstance(node, ast.BinOp):
        left = _evaluate_node(node.left, source)
        right = _evaluate_node(node.right, source)
        if isinstance(node.op, ast.Add):
            return _bounded(left + right)
        if isinstance(node.op, ast.Sub):
            return _bounded(left - right)
        if isinstance(node.op, ast.Mult):
            return _bounded(left * right)
        if isinstance(node.op, ast.Div):
            if right == 0:
                raise CalculatorExpressionError("division by zero is not allowed")
            return _bounded(left / right)
        if isinstance(node.op, ast.Pow):
            integral = right.to_integral_value()
            if right != integral or abs(integral) > _MAX_ABS_EXPONENT:
                raise CalculatorExpressionError(
                    "power exponent must be an integer between -100 and 100"
                )
            return _bounded(left ** int(integral))
        raise CalculatorExpressionError("operator is not supported")

    if isinstance(node, ast.Call):
        if (
            not isinstance(node.func, ast.Name)
            or node.func.id != "sqrt"
            or len(node.args) != 1
            or node.keywords
        ):
            raise CalculatorExpressionError("only sqrt(x) is supported")
        value = _evaluate_node(node.args[0], source)
        if value < 0:
            raise CalculatorExpressionError("square root requires a non-negative value")
        return _bounded(value.sqrt())

    raise CalculatorExpressionError("expression contains unsupported syntax")


def _bounded(value: Decimal) -> Decimal:
    if not value.is_finite() or abs(value) > _MAX_ABS_VALUE:
        raise CalculatorExpressionError("calculation result is outside the supported range")
    return value


def _format_decimal(value: Decimal) -> str:
    if value == 0:
        return "0"
    rendered = format(value, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    del dependencies
    return CalculatorTool()
