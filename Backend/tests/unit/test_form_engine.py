"""Formula language and form engine (no database)."""
from decimal import Decimal

import pytest

from app.modules.forms.engine import Formula, FormulaError, compile_form, evaluate, to_json
from app.modules.forms.schemas import FormDefinition
from tests.forms_data import TEAM_BONDING_FORM, field, team_bonding_values

D = Decimal


def run(src: str, **scope):
    return Formula.parse(src).evaluate({k: D(str(v)) if isinstance(v, (int, float)) and not isinstance(v, bool) else v
                                        for k, v in scope.items()})


@pytest.mark.parametrize("src,scope,expected", [
    ("1 + 2 * 3", {}, D(7)),
    ("(1 + 2) * 3", {}, D(9)),
    ("10 / 4", {}, D("2.5")),
    ("10 % 4", {}, D(2)),
    ("-a + 1", {"a": 5}, D(-4)),
    ("= a * b", {"a": 1500, "b": 4}, D(6000)),
    ("a > b", {"a": 2, "b": 1}, True),
    ("1 < a <= 3", {"a": 3}, True),
    ("1 < a <= 3", {"a": 4}, False),
    ("a == 5", {"a": 5}, True),
    ("a != 5", {"a": 5}, False),
    ("q == 'Q4'", {"q": "Q4"}, True),
    ("a and b", {"a": True, "b": False}, False),
    ("a && b || c", {"a": True, "b": False, "c": True}, True),
    ("not a", {"a": False}, True),
    ("true and not false", {}, True),
    ("min(3, a, 9)", {"a": 1}, D(1)),
    ("MAX(3, a)", {"a": 10}, D(10)),
    ("abs(a)", {"a": -4}, D(4)),
    ("round(10 / 3, 2)", {}, D("3.33")),
    ("round(2.5)", {}, D(3)),
    ("if(a > 5, 'big', 'small')", {"a": 9}, "big"),
    ("IF(a > 5, 1, 2)", {"a": 1}, D(2)),
])
def test_formula_results(src, scope, expected):
    assert run(src, **scope) == expected


@pytest.mark.parametrize("src,scope", [
    ("a + 1", {}),                 # missing value
    ("a * b", {"a": 1, "b": None}),
    ("a / 0", {"a": 5}),           # division by zero
    ("a % 0", {"a": 5}),
    ("a > b", {"a": 1, "b": None}),
    ("min(a, 1)", {"a": None}),
    ("a + 1", {"a": True}),        # booleans aren't numbers
    ("a + 1", {"a": "text"}),
])
def test_missing_or_invalid_values_become_null(src, scope):
    assert run(src, **scope) is None


@pytest.mark.parametrize("src", [
    "__import__('os').system('dir')", "open('x')", "eval('1')", "a.b", "a[0]", "[1, 2]", "{1: 2}",
    "lambda: 1", "x if y else z", "(1).real", "a := 1", "f'{a}'", "min(a, key=b)", "1 +", "", "   =  ",
    "a ** 2", "a // 2", "~a", "a << 1", "+" * 300 + "1",
])
def test_unsafe_or_invalid_formulas_rejected(src):
    with pytest.raises(FormulaError):
        Formula.parse(src)


def test_formula_names_and_type():
    f = Formula.parse("= IF(amount > approvedBudget, amount - approvedBudget, 0) + tagBudget")
    assert f.names == {"amount", "approvedBudget", "tagBudget"} and f.is_boolean is False
    assert Formula.parse("amount > approvedBudget").is_boolean is True
    assert Formula.parse("not overBudget").is_boolean is True


def test_compile_orders_dependencies():
    form = compile_form(FormDefinition.model_validate(TEAM_BONDING_FORM).fields)
    assert form.valid, form.errors
    order = form.order
    assert order.index("attendees") < order.index("participants") < order.index("approvedBudget")
    assert order.index("approvedBudget") < order.index("overBudget") < order.index("overBy")
    assert form.claim_amount_key == "amount"


def test_evaluate_team_bonding():
    form = compile_form(FormDefinition.model_validate(TEAM_BONDING_FORM).fields)
    ev = evaluate(form, team_bonding_values(7000, 4), {"tagBudget": D(1500)})
    assert ev.values["overBy"] == D("1000.00") and ev.values["actualPerPerson"] == D("1750.00")
    assert {e.field for e in ev.errors} == {"justification", "supportDocs"}
    assert to_json(ev.values)["overBy"] == 1000.0


def test_amount_results_are_rounded_to_paise():
    form = compile_form(FormDefinition.model_validate({"fields": [
        field("a", "amount"), field("third", "calculated", formula="a / 3", result_type="amount"),
        field("ratio", "calculated", formula="a / 3")]}).fields)
    ev = evaluate(form, {"a": 100}, {})
    assert ev.values["third"] == D("33.33") and ev.values["ratio"] == D("33.3333")


def test_chained_visibility():
    """A field hidden by its condition is null, which can hide fields that depend on it."""
    form = compile_form(FormDefinition.model_validate({"fields": [
        field("yn", "yes_no"),
        field("a", "text", visible_if={"field": "yn", "operator": "eq", "value": True}),
        field("b", "text", visible_if={"field": "a", "operator": "not_empty"}),
    ]}).fields)
    shown = evaluate(form, {"yn": True, "a": "x", "b": "y"}, {})
    assert shown.visible == {"yn": True, "a": True, "b": True}
    hidden = evaluate(form, {"yn": False, "a": "x", "b": "y"}, {})
    assert hidden.visible == {"yn": True, "a": False, "b": False} and hidden.values["b"] is None


def test_to_json_converts_nested_decimals():
    assert to_json({"a": [D("1.50"), {"b": D(2)}], "c": "x"}) == {"a": [1.5, {"b": 2.0}], "c": "x"}
