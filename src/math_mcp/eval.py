"""Expression evaluation and validation utilities.

Note: This module uses the default ThreadPoolExecutor (via asyncio.to_thread)
for timeout enforcement. ProcessPoolExecutor is intentionally avoided because
it triggers fork_exec(sys.executable) at construction, which fails on
serverless runtimes (e.g., AWS Lambda) where sys.executable may be invalid.
"""

import ast
import asyncio
import logging
import math
import re

from math_mcp.settings import (
    DANGEROUS_PATTERNS,
    EXPRESSION_TIMEOUT_SECONDS,
    MATH_CONSTANT_VALUES,
    MATH_CONSTANTS,
    MATH_FUNCTIONS_ALL,
    MATH_FUNCTIONS_SINGLE,
    TEMP_CONVERSIONS,
    TOPIC_KEYWORDS,
)


def _validate_expression_syntax(expression: str) -> None:
    """Provide specific error messages for common syntax errors."""
    clean_expr = expression.replace(" ", "").lower()

    # Check for common function syntax issues
    if "pow(" in clean_expr and "," not in clean_expr:
        raise ValueError(
            "Function 'pow()' requires two parameters: pow(base, exponent). Example: pow(2, 3)"
        )

    # Check for empty function calls (functions with no parameters)
    for func in MATH_FUNCTIONS_SINGLE:
        empty_call = f"{func}()"
        if empty_call in clean_expr:
            raise ValueError(f"Function '{func}()' requires one parameter. Example: {func}(3.14)")


def _check_expression_security(clean_expr: str, expression: str) -> None:
    """Check for dangerous patterns and unsafe characters in expression."""
    allowed_chars = set("0123456789+-*/.(),e%_")

    if any(pattern in clean_expr.lower() for pattern in DANGEROUS_PATTERNS):
        logging.warning(f"Security: Blocked unsafe expression attempt: {expression[:50]}...")
        raise ValueError(
            "Expression contains forbidden operations. Only mathematical expressions are allowed."
        )

    if not all(c in allowed_chars or c.isalpha() for c in clean_expr):
        raise ValueError(
            "Expression contains invalid characters. Use only numbers, +, -, *, /, %, //, (), and math functions."
        )


def _build_safe_expr(clean_expr: str) -> str:
    """Replace math functions with safe alternatives (prefix with math. module)."""
    safe_expr = clean_expr
    for func in MATH_FUNCTIONS_ALL:
        if func != "abs":
            # Word-boundary anchors prevent partial matches: "logical" must not
            # become "math.logical" just because it contains "log".
            safe_expr = re.sub(rf"\b{func}\b", f"math.{func}", safe_expr)
    # Constants are substituted after functions so the "e" in the already
    # rewritten "math.exp" is never re-matched. Word boundaries keep float
    # literals intact: the exponent marker in "1e5" or "1.5e-2" is not a
    # standalone word.
    for const in MATH_CONSTANTS:
        if const in MATH_CONSTANT_VALUES:
            safe_expr = re.sub(rf"\b{const}\b", repr(MATH_CONSTANT_VALUES[const]), safe_expr)
        else:
            safe_expr = re.sub(rf"\b{const}\b", f"math.{const}", safe_expr)
    return safe_expr


def _eval_in_restricted_scope(safe_expr: str) -> float:
    """Evaluate expression in restricted scope with safe globals."""
    try:
        allowed_globals = {"__builtins__": {"abs": abs}, "math": math}
        result = eval(safe_expr, allowed_globals, {})
        return float(result)
    except ZeroDivisionError:
        raise ValueError("Mathematical error: Division by zero is undefined.")
    except OverflowError:
        raise ValueError("Mathematical error: Result is too large to compute.")
    except ValueError as e:
        if "math domain error" in str(e):
            raise ValueError(
                "Mathematical error: Invalid input for function (e.g., sqrt of negative number)."
            )
        raise ValueError(f"Mathematical expression error: {str(e)}")
    except Exception as e:
        raise ValueError(f"Expression evaluation failed: {str(e)}")


class _ASTValidator(ast.NodeVisitor):
    """AST visitor that rejects any node type outside the explicit allowlist.

    This is the first defense layer: before eval() is reached, the parsed AST
    is walked to ensure every node type is in the allowlist.  Non-whitelisted
    node types (Attribute, Subscript, Compare, BoolOp, IfExp, Lambda, etc.)
    raise ValueError immediately.
    """

    _ALLOWED_NODES: frozenset[type[ast.AST]] = frozenset(
        {
            ast.Expression,
            ast.BinOp,
            ast.UnaryOp,
            ast.Call,
            ast.Constant,
            ast.Name,
            ast.Load,
            ast.Add,
            ast.Sub,
            ast.Mult,
            ast.Div,
            ast.Pow,
            ast.Mod,
            ast.FloorDiv,
            ast.USub,
            ast.UAdd,
        }
    )

    _MAX_EXPONENT = 1000

    def visit_Constant(self, node: ast.Constant) -> None:
        """Reject non-numeric constants; allow only int or float."""
        if isinstance(node.value, bool):
            raise ValueError("Expression contains disallowed construct: boolean constant")
        if not isinstance(node.value, (int, float)):
            raise ValueError("Expression contains disallowed construct: non-numeric constant")

    def visit_Name(self, node: ast.Name) -> None:
        """Reject non-whitelisted identifiers or non-Load contexts."""
        if not isinstance(node.ctx, ast.Load):
            raise ValueError("Expression contains disallowed construct: non-load name context")
        if node.id not in MATH_FUNCTIONS_ALL | MATH_CONSTANTS | {"abs"}:
            raise ValueError(f"Expression contains disallowed construct: identifier '{node.id}'")

    def generic_visit(self, node: ast.AST) -> None:
        """Reject any node type not in the explicit allowlist."""
        # Bound exponentiation to prevent chained-power DoS (issue #586):
        # the right operand of '**' must be a small (optionally signed)
        # integer literal, so a huge exponent cannot be built inside eval()
        # before the async timeout layer can fire. Checked here (not in a
        # dedicated visit_BinOp) to avoid adding per-node recursion frames.
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow):
            self._validate_exponent(node.right)
        if type(node) not in self._ALLOWED_NODES:
            raise ValueError("Expression contains disallowed construct")
        super().generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        """Reject calls where the callee is not a whitelisted name."""
        if not isinstance(node.func, ast.Name):
            raise ValueError("Expression contains disallowed construct: non-name function call")
        if node.func.id not in MATH_FUNCTIONS_ALL | {"abs"}:
            raise ValueError(f"Expression contains disallowed construct: function '{node.func.id}'")
        # pow(a, b) desugars to '**' via _build_safe_expr; apply the same bound
        # to a literal second argument. Non-literal exponents are left to the
        # BinOp check when reached as '**' operands.
        if node.func.id == "pow" and len(node.args) == 2:
            self._validate_exponent(node.args[1])
        self.generic_visit(node)

    def _validate_exponent(self, node: ast.AST) -> None:
        """Require an exponent operand to be a small (optionally signed) int literal."""
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            node = node.operand
        if (
            not isinstance(node, ast.Constant)
            or isinstance(node.value, bool)
            or not isinstance(node.value, int)
        ):
            raise ValueError(
                "Exponent must be an integer literal (e.g. 2**10); "
                "computed or non-integer exponents are not allowed"
            )
        if abs(node.value) > self._MAX_EXPONENT:
            raise ValueError(
                f"Exponent magnitude exceeds the limit of {self._MAX_EXPONENT} "
                "(prevents unbounded exponentiation)"
            )

    def visit_Load(self, node: ast.Load) -> None:
        """Explicitly allow Load context (no-op)."""


def _validate_ast(expression: str) -> None:
    """Parse and validate the expression AST against the node allowlist.

    Raises:
        SyntaxError: If the expression cannot be parsed (propagated to caller).
        ValueError: If any AST node type is outside the allowlist.
    """
    tree = ast.parse(expression, mode="eval")
    _ASTValidator().visit(tree)


def safe_eval_expression(expression: str) -> float:
    """Safely evaluate mathematical expressions with restricted scope."""
    _validate_expression_syntax(expression)
    clean_expr = expression.replace(" ", "")
    _check_expression_security(clean_expr, expression)
    _validate_ast(expression)
    safe_expr = _build_safe_expr(clean_expr)
    return _eval_in_restricted_scope(safe_expr)


def validate_variable_name(name: str) -> str:
    """Validate variable name for filesystem safety (alphanumeric + underscore/hyphen only)."""
    if not name.strip():
        raise ValueError("Variable name cannot be empty")
    if not name.replace("_", "").replace("-", "").isalnum():
        raise ValueError(
            "Variable name must contain only letters, numbers, underscores, and hyphens"
        )
    return name


def convert_temperature(value: float, from_unit: str, to_unit: str) -> float:
    """Convert temperature between Celsius, Fahrenheit, and Kelvin."""
    from_lower = from_unit.lower()
    to_lower = to_unit.lower()

    # Direct conversion if same unit
    if from_lower == to_lower:
        return value

    # Convert to Celsius first if not already
    if from_lower == "c":
        celsius = value
    elif from_lower in TEMP_CONVERSIONS:
        celsius = TEMP_CONVERSIONS[from_lower]["c"](value)
    else:
        raise ValueError(f"Unknown temperature unit '{from_unit}'")

    # Convert from Celsius to target
    if to_lower == "c":
        return celsius
    elif to_lower in TEMP_CONVERSIONS["c"]:
        return TEMP_CONVERSIONS["c"][to_lower](celsius)
    else:
        raise ValueError(f"Unknown temperature unit '{to_unit}'")


def _classify_expression_difficulty(expression: str) -> str:
    """Classify mathematical expression difficulty for educational annotations."""
    clean_expr = expression.replace(" ", "").lower()

    # Count complexity indicators
    has_functions = any(func in clean_expr for func in MATH_FUNCTIONS_ALL)
    has_parentheses = "(" in clean_expr
    has_exponents = "**" in clean_expr
    operator_count = sum(clean_expr.count(op) for op in "+-*/")

    if has_functions or has_exponents:
        return "advanced"
    elif has_parentheses or operator_count > 2:
        return "intermediate"
    else:
        return "basic"


def _classify_expression_topic(expression: str) -> str:
    """Enhanced topic classification for educational metadata."""
    clean_expr = expression.lower()

    for topic, keywords in TOPIC_KEYWORDS.items():
        if any(word in clean_expr for word in keywords):
            return topic

    return "arithmetic"


async def evaluate_with_timeout(expression: str) -> float:
    """
    Safely evaluate mathematical expression with execution timeout.

    Prevents denial-of-service by ensuring expression evaluation completes
    within EXPRESSION_TIMEOUT_SECONDS. Wraps synchronous safe_eval_expression()
    in the default ThreadPoolExecutor to allow timeout enforcement.

    This is an educational example of wrapping synchronous operations
    in async context using asyncio.wait_for() and asyncio.to_thread().

    Args:
        expression: Mathematical expression string to evaluate.

    Returns:
        float: Result of the expression evaluation.

    Raises:
        ValueError: If expression evaluation exceeds timeout or is invalid.
    """
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(safe_eval_expression, expression),
            timeout=EXPRESSION_TIMEOUT_SECONDS,
        )
    except TimeoutError as e:
        raise ValueError(
            f"Expression evaluation exceeded {EXPRESSION_TIMEOUT_SECONDS}s timeout. "
            f"Try simplifying the expression or breaking it into smaller parts."
        ) from e
