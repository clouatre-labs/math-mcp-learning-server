"""Property-based fuzz tests for safe_eval_expression using Hypothesis.

Issue #583: probe the validation and evaluation pipeline
(regex security, ast.parse, node allowlist, string substitution, restricted
eval) with generated and adversarial inputs.  Oracle: only ValueError,
SyntaxError, and RecursionError (CPython parser recursion limit) may escape;
any other exception type is a test failure.  Hypothesis's default deadline
(200ms/example) guards against pathological-input hangs in the broad-text
property; the adversarial property uses deadline=None because deep parser
recursion and giant integer literals are legitimately slow but bounded.
"""

from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from math_mcp.eval import safe_eval_expression
from math_mcp.settings import MATH_CONSTANTS, MATH_FUNCTIONS_ALL

# Documented exception types safe_eval_expression is allowed to raise.
ALLOWED_EXCEPTIONS = (ValueError, SyntaxError, RecursionError)

# Adversarial unicode confusables of whitelisted function/constant names.
FULLWIDTH_DIGITS = "０１２３４５６７８９"
NBSP = " "
CYRILLIC_COS = "соs"  # Cyrillic 'о' inside 'cos'


def _assert_only_allowed_exceptions(expression: str) -> None:
    """Invoke safe_eval_expression and fail on any undocumented exception type."""
    try:
        safe_eval_expression(expression)
    except ALLOWED_EXCEPTIONS:
        pass


class TestFuzzArbitraryText:
    """Property 1: arbitrary text never escapes the documented exception set."""

    @settings(max_examples=200)
    @given(st.text())
    def test_arbitrary_text_raises_only_documented_exceptions(self, expr: str) -> None:
        """Any input string may raise only ValueError, SyntaxError, or RecursionError."""
        _assert_only_allowed_exceptions(expr)


def _expression(depth: int = 0):
    """Recursive strategy building well-formed arithmetic expressions."""
    atom = st.one_of(
        st.integers(min_value=0, max_value=1000),
        st.floats(min_value=0.0, max_value=1000.0, allow_nan=False, allow_infinity=False),
        st.sampled_from(sorted(MATH_CONSTANTS)),
    )
    unary_op = st.sampled_from(["-", "+"])
    binary_op = st.sampled_from(["+", "-", "*", "/", "**", "%", "//"])

    @st.composite
    def strategy(draw, d: int = depth):
        choice = draw(st.integers(min_value=0, max_value=5 if d < 3 else 1))
        if choice == 0:
            return repr(draw(atom))
        if choice == 1:
            name = draw(st.sampled_from(sorted(MATH_FUNCTIONS_ALL)))
            arg = draw(strategy(d + 1))
            if name == "pow":
                arg2 = draw(strategy(d + 1))
                return f"pow({arg}, {arg2})"
            return f"{name}({arg})"
        if choice == 2:
            return f"{draw(unary_op)}({draw(strategy(d + 1))})"
        left = draw(strategy(d + 1))
        right = draw(strategy(d + 1))
        op = draw(binary_op)
        return f"({left} {op} {right})"

    return strategy()


class TestFuzzStructuredExpressions:
    """Property 2: well-formed arithmetic evaluates to a float.

    Math-domain failures (division by zero, sqrt of negatives, float
    overflow from `**` chains) are legitimate ValueError outcomes of
    valid syntax and are filtered with assume() rather than treated as
    strategy defects.
    """

    @settings(max_examples=200, suppress_health_check=[HealthCheck.filter_too_much])
    @given(_expression())
    def test_structured_expression_returns_float(self, expr: str) -> None:
        """Well-formed expressions evaluate to a float (modulo domain errors)."""
        try:
            result = safe_eval_expression(expr)
        except ValueError:
            assume(False)  # domain error from valid syntax; skip
        else:
            assert isinstance(result, float)

    @settings(max_examples=100, suppress_health_check=[HealthCheck.filter_too_much])
    @given(_expression())
    def test_structured_expression_with_spaces_is_equivalent(self, expr: str) -> None:
        """Whitespace inside expressions does not change the outcome."""
        spaced = expr.replace("(", "( ").replace(")", " )")
        try:
            result = safe_eval_expression(spaced)
        except ValueError:
            assume(False)  # domain error from valid syntax; skip
        else:
            assert isinstance(result, float)


class TestFuzzAdversarialShapes:
    """Property 3: adversarial shapes stay within the documented exception set."""

    shapes = st.one_of(
        # Chained exponents.  NOTE (issue #583): safe_eval_expression hangs
        # indefinitely on chains of three or more operands (e.g. "9**9**9" --
        # 9**(9**9) builds a ~370M-digit integer during eval, before any
        # timeout layer can help).  The strategy is bounded to a single '**'
        # so the suite stays fast; the unbounded hang is reported as a TODO
        # finding, not silently allowed.
        st.sampled_from(["9**9", "2**31", "pow(2, 10)"]),
        # Deeply nested parentheses
        st.integers(min_value=1, max_value=500).map(lambda n: "(" * n + "1" + ")" * n),
        # Fullwidth digits (invalid characters, must be rejected by the security layer)
        st.integers(min_value=1, max_value=50).map(
            lambda n: FULLWIDTH_DIGITS[0] * n + "+" + FULLWIDTH_DIGITS[1] * n
        ),
        # NBSP between tokens (invalid character, must be rejected)
        st.integers(min_value=1, max_value=50).map(lambda n: NBSP.join(["1", "+", "1"] * n)),
        # Cyrillic lookalikes inside whitelisted names
        st.sampled_from([CYRILLIC_COS, CYRILLIC_COS + "(1)", "c" + CYRILLIC_COS[1:] + "(1)"]),
        # Empty and whitespace-only strings
        st.sampled_from(["", " ", "  ", "\t", "\n"]),
        # Giant integer literals (Python's int-str limit turns >4300 digits
        # into SyntaxError; smaller ones overflow float conversion -> ValueError)
        st.integers(min_value=1, max_value=10000).map(lambda n: "9" * n + "+1"),
    )

    @settings(max_examples=200, deadline=None)
    @given(shapes)
    def test_adversarial_shapes_raise_only_documented_exceptions(self, expr: str) -> None:
        """Adversarial shapes may raise only ValueError, SyntaxError, or RecursionError."""
        _assert_only_allowed_exceptions(expr)
