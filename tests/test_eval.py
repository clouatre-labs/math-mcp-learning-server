"""Isolated unit tests for the AST-based expression validation layer.

Tests cover the _ASTValidator node allowlist and the _validate_ast function
added to eval.py as defense-in-depth.  Existing coverage in test_math_operations.py
is preserved; these tests verify the new AST layer only (behaviors not already
covered by existing tests).
"""

import math

import pytest

from math_mcp.eval import safe_eval_expression

# =============================================================================
# Happy path: AST layer accepts valid mathematical expressions
# =============================================================================


class TestHappyPathAST:
    """Verify that legitimate arithmetic and math-function expressions pass."""

    @pytest.mark.parametrize(
        "expr, expected",
        [
            ("10 % 3", 1.0),
            ("15 // 4", 3.0),
            ("2 + 3 % 4", 5.0),
            ("10 - 5 // 2", 8.0),
        ],
    )
    def test_mod_and_floordiv(self, expr: str, expected: float) -> None:
        """Mod and FloorDiv operators are accepted by the AST layer."""
        assert safe_eval_expression(expr) == expected

    @pytest.mark.parametrize(
        "expr, expected",
        [
            ("cos(0)", 1.0),
            ("log(1)", 0.0),
            ("exp(0)", 1.0),
            ("pow(2, 3)", 8.0),
        ],
    )
    def test_whitelisted_math_functions(self, expr: str, expected: float) -> None:
        """Whitelisted math functions (cos, log, exp, pow) are accepted."""
        import math

        assert abs(safe_eval_expression(expr) - expected) < 1e-10

    @pytest.mark.parametrize(
        "expr, expected",
        [
            ("-1", -1.0),
            ("-3.14", -3.14),
            ("--5", 5.0),
            ("-0.5", -0.5),
        ],
    )
    def test_negative_constants(self, expr: str, expected: float) -> None:
        """Negative constant expressions via UnaryOp USub are accepted."""
        assert safe_eval_expression(expr) == expected


# =============================================================================
# Edge case: AST layer rejects non-whitelisted AST node types
# =============================================================================


class TestEdgeCaseAST:
    """Verify that the AST layer rejects disallowed node types.

    Note: Many of these expressions are caught by the security layer
    (_check_expression_security) before reaching the AST validator.  The
    tests just verify that a ValueError is raised -- the specific error
    message depends on which layer catches it first.
    """

    @pytest.mark.parametrize(
        "expr",
        [
            "math.__class__",
            "math.__class__.__name__",
        ],
    )
    def test_rejects_attribute(self, expr: str) -> None:
        """ast.Attribute expression (math.__class__) is rejected."""
        with pytest.raises(ValueError):
            safe_eval_expression(expr)

    @pytest.mark.parametrize(
        "expr, desc",
        [
            ("x[0]", "Subscript"),
        ],
    )
    def test_rejects_subscript(self, expr: str, desc: str) -> None:
        """ast.Subscript expression is rejected."""
        with pytest.raises(ValueError):
            safe_eval_expression(expr)

    @pytest.mark.parametrize(
        "expr, desc",
        [
            ("True", "bool constant"),
            ("False", "bool constant"),
            ('"hello"', "str literal"),
            ("None", "None constant"),
        ],
    )
    def test_rejects_non_numeric_constant(self, expr: str, desc: str) -> None:
        """Non-numeric constants (bool, str, None) are rejected."""
        with pytest.raises(ValueError):
            safe_eval_expression(expr)

    @pytest.mark.parametrize(
        "expr, desc",
        [
            ("1 < 2", "Compare"),
            ("1 == 2", "Compare"),
        ],
    )
    def test_rejects_compare(self, expr: str, desc: str) -> None:
        """ast.Compare expression is rejected."""
        with pytest.raises(ValueError):
            safe_eval_expression(expr)

    @pytest.mark.parametrize(
        "expr, desc",
        [
            ("1 and 0", "BoolOp"),
            ("1 or 0", "BoolOp"),
        ],
    )
    def test_rejects_boolop(self, expr: str, desc: str) -> None:
        """ast.BoolOp expression is rejected."""
        with pytest.raises(ValueError):
            safe_eval_expression(expr)

    @pytest.mark.parametrize(
        "expr, desc",
        [
            ("1 if True else 2", "IfExp ternary"),
        ],
    )
    def test_rejects_ifexp(self, expr: str, desc: str) -> None:
        """ast.IfExp ternary expression is rejected."""
        with pytest.raises(ValueError):
            safe_eval_expression(expr)

    @pytest.mark.parametrize(
        "expr, desc",
        [
            ("lambda x: x + 1", "Lambda"),
        ],
    )
    def test_rejects_lambda(self, expr: str, desc: str) -> None:
        """ast.Lambda expression is rejected."""
        with pytest.raises(ValueError):
            safe_eval_expression(expr)

    @pytest.mark.parametrize(
        "expr, desc",
        [
            ("[1, 2, 3]", "list literal"),
            ("{1, 2, 3}", "set literal"),
            ("(1, 2)", "tuple literal"),
            ('{"a": 1}', "dict literal"),
        ],
    )
    def test_rejects_collection_literals(self, expr: str, desc: str) -> None:
        """Collection literals (list, set, tuple, dict) are rejected."""
        with pytest.raises(ValueError):
            safe_eval_expression(expr)

    @pytest.mark.parametrize(
        "expr, desc",
        [
            ("(x := 1)", "NamedExpr walrus"),
        ],
    )
    def test_rejects_namedexpr(self, expr: str, desc: str) -> None:
        """ast.NamedExpr walrus operator is rejected."""
        with pytest.raises(ValueError):
            safe_eval_expression(expr)

    @pytest.mark.parametrize(
        "expr, desc",
        [
            ('f"{1+1}"', "f-string JoinedStr"),
        ],
    )
    def test_rejects_fstring(self, expr: str, desc: str) -> None:
        """f-string (JoinedStr) expression is rejected."""
        with pytest.raises(ValueError):
            safe_eval_expression(expr)

    @pytest.mark.parametrize(
        "expr, desc",
        [
            ("~1", "Invert operator"),
            ("not True", "Not operator"),
        ],
    )
    def test_rejects_unary_operators(self, expr: str, desc: str) -> None:
        """ast.Invert and ast.Not operators are rejected."""
        with pytest.raises(ValueError):
            safe_eval_expression(expr)

    @pytest.mark.parametrize(
        "expr, desc",
        [
            ("x", "unknown identifier"),
            ("foo", "unknown identifier"),
            ("abc", "unknown identifier"),
        ],
    )
    def test_rejects_non_whitelisted_name(self, expr: str, desc: str) -> None:
        """Non-whitelisted Name identifiers are rejected."""
        with pytest.raises(ValueError, match="disallowed construct"):
            safe_eval_expression(expr)

    @pytest.mark.parametrize(
        "expr, desc, expected",
        [
            ("pi", "pi constant", math.pi),
            ("e", "e constant", math.e),
            ("tau", "tau constant", math.tau),
            ("golden_ratio", "golden ratio constant", (1 + math.sqrt(5)) / 2),
            ("euler_gamma * 2", "Euler-Mascheroni constant", 0.5772156649015329 * 2),
            ("sqrt2 * 2", "square root of 2 constant", math.sqrt(2) * 2),
            ("cos(pi)", "cosine of pi", -1.0),
            ("2 * sin(pi/4) + sqrt(16)", "tool docstring example", 2 * math.sin(math.pi / 4) + 4),
        ],
    )
    def test_accepts_math_constants(self, expr: str, desc: str, expected: float) -> None:
        """Regression: math constants (pi, e, tau) evaluate to their values."""
        assert safe_eval_expression(expr) == pytest.approx(expected)

    @pytest.mark.parametrize(
        "expr, desc",
        [
            ("pie", "lookalike identifier"),
            ("eta", "lookalike identifier"),
            ("tau2", "suffixed identifier"),
            ("PI", "case-sensitive identifier"),
            ("E", "case-sensitive identifier"),
            ("sqrt22", "suffixed constant lookalike"),
            ("foo_bar", "underscore identifier not whitelisted"),
        ],
    )
    def test_rejects_constant_lookalikes(self, expr: str, desc: str) -> None:
        """Lookalike identifiers around constants stay rejected."""
        with pytest.raises(ValueError, match="disallowed construct"):
            safe_eval_expression(expr)

    @pytest.mark.parametrize(
        "expr, expected",
        [
            ("1e5", 100000.0),
            ("2E3", 2000.0),
            ("1.5e-2", 0.015),
            ("exp(1)", math.e),
        ],
        ids=["lower-exp", "upper-exp", "neg-exp", "exp-function"],
    )
    def test_scientific_notation_unaffected_by_constant_substitution(
        self, expr: str, expected: float
    ) -> None:
        """Float exponent markers are not mangled by constant substitution."""
        assert safe_eval_expression(expr) == pytest.approx(expected)

    @pytest.mark.parametrize(
        "expr, desc",
        [
            ("math.__class__()", "Attribute-based call"),
            ("math.__name__", "Attribute access"),
        ],
    )
    def test_rejects_attribute_based_call(self, expr: str, desc: str) -> None:
        """Attribute-based calls (math.__class__()) are rejected."""
        with pytest.raises(ValueError):
            safe_eval_expression(expr)

    def test_rejects_caret_operator(self) -> None:
        """Regression: '^' is not a supported operator; only '**' is."""
        with pytest.raises(ValueError, match="invalid characters"):
            safe_eval_expression("2^3")


class TestExponentBound:
    """Verify the exponent bound on '**' and literal pow() (issue #586)."""

    @pytest.mark.parametrize(
        "expr, expected",
        [
            ("2**10", 1024.0),
            ("pow(2, 10)", 1024.0),
            ("2**-1", 0.5),
        ],
    )
    def test_bounded_exponents_accepted(self, expr: str, expected: float) -> None:
        """Small integer (or signed) exponents are accepted."""
        assert safe_eval_expression(expr) == expected

    def test_max_exponent_overflow_is_valueerror(self) -> None:
        """At the bound, float conversion overflows into ValueError, not OverflowError."""
        with pytest.raises(ValueError, match="too large"):
            safe_eval_expression("10**1000")

    @pytest.mark.parametrize(
        "expr",
        [
            "9**9**9",
            "2**3**4",
            "9**1001",
            "pow(2, 1001)",
        ],
    )
    def test_unbounded_exponents_rejected(self, expr: str) -> None:
        """Chained or oversized exponents raise ValueError promptly."""
        with pytest.raises(ValueError, match="[Ee]xponent"):
            safe_eval_expression(expr)
