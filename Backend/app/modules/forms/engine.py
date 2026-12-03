"""
Form engine: definition checks, a restricted formula language, and evaluation of entered values.

Formula language (no Python eval - expressions are parsed with `ast` and walked by a whitelist):
    numbers, 'strings', true/false, field keys, context names (tagBudget)
    + - * / %   > >= < <= == !=   and or not  (also && ||)   parentheses
    min(a, b, ...)  max(...)  round(x, digits)  abs(x)  if(condition, then, else)
Missing values propagate as null (e.g. no budget -> 'approvedBudget' is null -> shown as '-').
"""
import ast
import re
import uuid
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from app.modules.forms.schemas import DEFAULT_EXPENSE_COLUMNS, Condition, FieldType, FormField, FormIssue

CONTEXT_NAMES = {"tagBudget"}
FUNCTIONS = {"min", "max", "round", "abs", "iff"}
MAX_FORMULA_NODES = 200
NO_VALUE_TYPES = {FieldType.SECTION, FieldType.APPROVAL_SIGNATURES}
# value kinds usable inside formulas
NUMERIC_TYPES = {FieldType.NUMBER, FieldType.AMOUNT, FieldType.PARTICIPANT_COUNT}
FORMULA_TYPES = NUMERIC_TYPES | {FieldType.YES_NO, FieldType.CALCULATED, FieldType.DROPDOWN, FieldType.TEXT}
DERIVED = {
    FieldType.PARTICIPANT_AMOUNTS: ("count", "total"),
    FieldType.EXPENSE_TABLE: ("count", "total"),
    FieldType.EXPENSE_TYPE_CHECKLIST: ("count",),
}
CENT = Decimal("0.01")


class FormulaError(ValueError):
    pass


# ================================================================ formulas
@dataclass(slots=True)
class Formula:
    source: str
    tree: ast.Expression
    names: set[str]
    is_boolean: bool

    @classmethod
    def parse(cls, source: str) -> "Formula":
        text = source.strip().lstrip("=").strip()
        if not text:
            raise FormulaError("Formula is empty")
        text = re.sub(r"\bif\s*\(", "iff(", text, flags=re.IGNORECASE)
        text = text.replace("&&", " and ").replace("||", " or ")
        try:
            tree = ast.parse(text, mode="eval")
        except SyntaxError as exc:
            raise FormulaError(f"Invalid formula: {exc.msg}") from exc

        names: set[str] = set()
        count = 0
        for node in ast.walk(tree):
            count += 1
            if count > MAX_FORMULA_NODES:
                raise FormulaError("Formula is too long")
            if isinstance(node, ast.Call):
                if not isinstance(node.func, ast.Name) or node.func.id.lower() not in FUNCTIONS or node.keywords:
                    raise FormulaError("Only min, max, round, abs and if(...) functions are allowed")
            elif isinstance(node, ast.Name):
                if node.id.lower() not in FUNCTIONS and node.id.lower() not in ("true", "false", "null"):
                    names.add(node.id)
            elif isinstance(node, ast.Constant):
                if not isinstance(node.value, (int, float, str, bool)) and node.value is not None:
                    raise FormulaError("Unsupported value in formula")
            elif not isinstance(node, _ALLOWED_NODES):
                raise FormulaError(f"'{type(node).__name__}' is not allowed in formulas")
        body = tree.body
        is_bool = isinstance(body, (ast.Compare, ast.BoolOp)) or (
            isinstance(body, ast.UnaryOp) and isinstance(body.op, ast.Not)
        )
        return cls(source=source, tree=tree, names=names, is_boolean=is_bool)

    def evaluate(self, scope: dict[str, Any]) -> Any:
        return _eval(self.tree.body, scope)


_ALLOWED_NODES = (
    ast.Expression, ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.Name, ast.Load, ast.Constant, ast.Call,
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Mod, ast.USub, ast.UAdd, ast.Not, ast.And, ast.Or,
    ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE,
)


def _num(v: Any) -> Decimal | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, Decimal):
        return v
    if isinstance(v, (int, float)):
        return Decimal(str(v))
    return None


def _eval(node: ast.AST, scope: dict[str, Any]) -> Any:
    if isinstance(node, ast.Constant):
        return _num(node.value) if isinstance(node.value, (int, float)) and not isinstance(node.value, bool) else node.value
    if isinstance(node, ast.Name):
        low = node.id.lower()
        if low in ("true", "false"):
            return low == "true"
        if low == "null":
            return None
        return scope.get(node.id)
    if isinstance(node, ast.UnaryOp):
        val = _eval(node.operand, scope)
        if isinstance(node.op, ast.Not):
            return not bool(val)
        n = _num(val)
        if n is None:
            return None
        return -n if isinstance(node.op, ast.USub) else n
    if isinstance(node, ast.BinOp):
        a, b = _num(_eval(node.left, scope)), _num(_eval(node.right, scope))
        if a is None or b is None:
            return None
        try:
            if isinstance(node.op, ast.Add):
                return a + b
            if isinstance(node.op, ast.Sub):
                return a - b
            if isinstance(node.op, ast.Mult):
                return a * b
            if isinstance(node.op, ast.Div):
                return None if b == 0 else a / b
            if isinstance(node.op, ast.Mod):
                return None if b == 0 else a % b
        except InvalidOperation:
            return None
    if isinstance(node, ast.BoolOp):
        vals = [bool(_eval(v, scope)) for v in node.values]
        return all(vals) if isinstance(node.op, ast.And) else any(vals)
    if isinstance(node, ast.Compare):
        left = _eval(node.left, scope)
        for op, comp in zip(node.ops, node.comparators):
            right = _eval(comp, scope)
            result = _compare(op, left, right)
            if result is None:
                return None
            if not result:
                return False
            left = right
        return True
    if isinstance(node, ast.Call):
        fn = node.func.id.lower()
        if fn == "iff":
            if len(node.args) != 3:
                return None
            return _eval(node.args[1] if _eval(node.args[0], scope) else node.args[2], scope)
        args = [_num(_eval(a, scope)) for a in node.args]
        if not args or any(a is None for a in args):
            return None
        if fn == "min":
            return min(args)
        if fn == "max":
            return max(args)
        if fn == "abs":
            return abs(args[0])
        if fn == "round":
            digits = int(args[1]) if len(args) > 1 else 0
            return args[0].quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    return None


def _compare(op: ast.cmpop, a: Any, b: Any) -> bool | None:
    if isinstance(op, (ast.Eq, ast.NotEq)):
        na, nb = _num(a), _num(b)
        equal = (na == nb) if (na is not None and nb is not None) else (a == b)
        return equal if isinstance(op, ast.Eq) else not equal
    na, nb = _num(a), _num(b)
    if na is None or nb is None:
        return None
    if isinstance(op, ast.Lt):
        return na < nb
    if isinstance(op, ast.LtE):
        return na <= nb
    if isinstance(op, ast.Gt):
        return na > nb
    return na >= nb


# ========================================================== compiled form
@dataclass
class CompiledForm:
    fields: list[FormField]
    by_key: dict[str, FormField]
    formulas: dict[str, Formula]
    order: list[str]  # evaluation order (dependencies first)
    claim_amount_key: str | None
    errors: list[FormIssue] = field(default_factory=list)

    @property
    def valid(self) -> bool:
        return not self.errors


def _owner(name: str, by_key: dict[str, FormField]) -> str | None:
    """Maps a formula/condition name to the field it comes from (attendees_count -> attendees)."""
    if name in by_key:
        return name
    base, _, suffix = name.rpartition("_")
    f = by_key.get(base)
    if f and suffix in DERIVED.get(f.type, ()):
        return base
    return None


def compile_form(fields: list[FormField]) -> CompiledForm:
    errors: list[FormIssue] = []
    by_key: dict[str, FormField] = {}
    lowered: set[str] = set()

    for f in fields:
        if f.key.lower() in lowered:
            errors.append(FormIssue(field=f.key, message=f"Duplicate key '{f.key}'"))
            continue
        if f.key in CONTEXT_NAMES or f.key.lower() in FUNCTIONS | {"if", "true", "false", "null", "and", "or", "not"}:
            errors.append(FormIssue(field=f.key, message=f"'{f.key}' is a reserved name"))
        lowered.add(f.key.lower())
        by_key[f.key] = f
    # derived names must not collide with real keys
    for f in fields:
        for suffix in DERIVED.get(f.type, ()):
            if f"{f.key}_{suffix}" in by_key:
                errors.append(FormIssue(field=f.key, message=f"Key '{f.key}_{suffix}' is reserved for this field's {suffix}"))

    claim_amount = [f for f in fields if f.is_claim_amount]
    if len(claim_amount) > 1:
        errors.append(FormIssue(field=None, message="Only one field can be the claim amount"))

    formulas: dict[str, Formula] = {}
    deps: dict[str, set[str]] = {f.key: set() for f in by_key.values()}
    for f in by_key.values():
        errors.extend(_check_field(f))
        if f.type == FieldType.CALCULATED and f.formula:
            try:
                formula = Formula.parse(f.formula)
            except FormulaError as exc:
                errors.append(FormIssue(field=f.key, message=str(exc)))
                continue
            for name in formula.names:
                if name in CONTEXT_NAMES:
                    continue
                owner = _owner(name, by_key)
                if owner is None:
                    errors.append(FormIssue(field=f.key, message=f"Unknown name '{name}' in formula"))
                elif owner == name and by_key[owner].type not in FORMULA_TYPES:
                    errors.append(FormIssue(field=f.key, message=f"'{name}' ({by_key[owner].type.value}) can't be used in formulas"))
                else:
                    deps[f.key].add(owner)
            formulas[f.key] = formula
        for cond_name, cond in (("visible_if", f.visible_if), ("required_if", f.required_if)):
            if cond is None:
                continue
            owner = _owner(cond.field, by_key)
            if owner is None:
                errors.append(FormIssue(field=f.key, message=f"{cond_name} refers to unknown field '{cond.field}'"))
            elif owner == f.key:
                errors.append(FormIssue(field=f.key, message=f"{cond_name} cannot refer to the field itself"))
            elif cond_name == "visible_if":
                deps[f.key].add(owner)
        if f.duplicate_check_field:
            other = by_key.get(f.duplicate_check_field)
            if other is None or other.key == f.key:
                errors.append(FormIssue(field=f.key, message=f"duplicate_check_field refers to unknown field '{f.duplicate_check_field}'"))
            elif other.type not in (FieldType.DROPDOWN, FieldType.TEXT, FieldType.DATE):
                errors.append(FormIssue(field=f.key, message="duplicate_check_field must be a dropdown, text or date field"))

    order, cycle = _topo_sort(deps)
    if cycle:
        errors.append(FormIssue(field=cycle[0], message="Circular reference: " + " -> ".join(cycle)))
        order = list(by_key)
    return CompiledForm(
        fields=list(by_key.values()), by_key=by_key, formulas=formulas, order=order,
        claim_amount_key=claim_amount[0].key if len(claim_amount) == 1 else None, errors=errors,
    )


def _check_field(f: FormField) -> list[FormIssue]:
    errs = []

    def err(msg: str) -> None:
        errs.append(FormIssue(field=f.key, message=msg))

    if f.type in NO_VALUE_TYPES | {FieldType.CALCULATED} and (f.required or f.required_if):
        err(f"A {f.type.value.replace('_', ' ')} field can't be required")
    if f.is_claim_amount and not (
        f.type == FieldType.AMOUNT or (f.type == FieldType.CALCULATED and f.result_type == "amount")
    ):
        err("Only an Amount field or a Calculated field with result_type 'amount' can be the claim amount")
    if f.type == FieldType.DROPDOWN or f.type == FieldType.EXPENSE_TYPE_CHECKLIST:
        if not f.options:
            err("Add at least one option")
        elif len({o.value for o in f.options}) != len(f.options):
            err("Option values must be unique")
    if f.type == FieldType.CALCULATED and not f.formula:
        err("Calculated fields need a formula")
    if f.min_value is not None and f.max_value is not None and f.min_value > f.max_value:
        err("min_value is greater than max_value")
    if f.total_must_match_claim_amount and f.type not in (FieldType.EXPENSE_TABLE, FieldType.PARTICIPANT_AMOUNTS):
        err("Only an expense table or participant amounts field can be matched to the claim amount")
    if (f.team_picker or f.duplicate_check_field) and f.type != FieldType.PARTICIPANT_AMOUNTS:
        err("Team picking and duplicate checks are only for participant amounts fields")
    if f.type == FieldType.EXPENSE_TABLE:
        cols = f.columns or DEFAULT_EXPENSE_COLUMNS
        if len({c.key for c in cols}) != len(cols):
            err("Column keys must be unique")
        if not any(c.type == "amount" for c in cols):
            err("The expense table needs an Amount column")
        for c in cols:
            if c.type == "dropdown":
                if not c.options:
                    err(f"Column '{c.label}': add at least one option")
                elif len({o.value for o in c.options}) != len(c.options):
                    err(f"Column '{c.label}': option values must be unique")
            elif c.options:
                err(f"Column '{c.label}': options are only for dropdown columns")
            if c.type != "file" and (c.accept or c.max_files):
                err(f"Column '{c.label}': accept / max_files are only for file columns")
        if f.min_rows is not None and f.max_rows is not None and f.min_rows > f.max_rows:
            err("min_rows is greater than max_rows")
    return errs


def _topo_sort(deps: dict[str, set[str]]) -> tuple[list[str], list[str] | None]:
    order: list[str] = []
    state: dict[str, int] = {}  # 1 = visiting, 2 = done
    stack: list[str] = []

    def visit(node: str) -> list[str] | None:
        if state.get(node) == 2:
            return None
        if state.get(node) == 1:
            return stack[stack.index(node):] + [node]
        state[node] = 1
        stack.append(node)
        for d in sorted(deps.get(node, ())):
            cycle = visit(d)
            if cycle:
                return cycle
        stack.pop()
        state[node] = 2
        order.append(node)
        return None

    for n in deps:
        cycle = visit(n)
        if cycle:
            return order, cycle
    return order, None


# ============================================================== evaluation
@dataclass
class Evaluation:
    values: dict[str, Any]
    visible: dict[str, bool]
    required: dict[str, bool]
    errors: list[FormIssue]

    @property
    def valid(self) -> bool:
        return not self.errors


def _empty(v: Any) -> bool:
    return v is None or v == "" or v == [] or v == {}


def _check(cond: Condition, scope: dict[str, Any]) -> bool:
    v = scope.get(cond.field)
    op, target = cond.operator, cond.value
    if op == "empty":
        return _empty(v)
    if op == "not_empty":
        return not _empty(v)
    if op == "in":
        return isinstance(target, list) and v in target
    result = _compare({"eq": ast.Eq(), "neq": ast.NotEq(), "gt": ast.Gt(), "gte": ast.GtE(),
                       "lt": ast.Lt(), "lte": ast.LtE()}[op], v, target)
    return bool(result)


def evaluate(form: CompiledForm, raw: dict[str, Any], context: dict[str, Any]) -> Evaluation:
    """Clean inputs, compute formulas in dependency order, apply conditions, then validate."""
    errors: list[FormIssue] = []
    scope: dict[str, Any] = {k: v for k, v in context.items()}
    values: dict[str, Any] = {}
    visible: dict[str, bool] = {}

    for key in form.order:
        f = form.by_key[key]
        is_visible = _check(f.visible_if, scope) if f.visible_if else True
        visible[key] = is_visible
        value: Any = None
        if is_visible and f.type == FieldType.CALCULATED:
            value = form.formulas[key].evaluate(scope) if key in form.formulas else None
            value = _shape_result(f, form.formulas.get(key), value)
        elif is_visible and f.type not in NO_VALUE_TYPES:
            value, problems = _clean(f, raw.get(key))
            errors.extend(FormIssue(field=key, message=m) for m in problems)
        values[key] = value
        scope[key] = value
        for suffix, derived in _derived(f, value).items():
            scope[f"{key}_{suffix}"] = derived

    required: dict[str, bool] = {}
    for f in form.fields:
        req = bool(_check(f.required_if, scope)) if f.required_if else f.required or f.is_claim_amount
        required[f.key] = req and visible[f.key]
        if required[f.key] and _empty(values[f.key]) and not any(e.field == f.key for e in errors):
            errors.append(FormIssue(field=f.key, message=f"{f.label} is required"))

    # the claim amount (typed or calculated) must be positive
    claim_amount = values.get(form.claim_amount_key) if form.claim_amount_key else None
    if (form.claim_amount_key and visible[form.claim_amount_key] and claim_amount is not None
            and not isinstance(claim_amount, bool) and claim_amount <= 0
            and not any(e.field == form.claim_amount_key for e in errors)):
        f = form.by_key[form.claim_amount_key]
        errors.append(FormIssue(field=f.key, message=f"{f.label} must be greater than 0"))

    # cross-field: expense table grand total = claimed amount
    for f in form.fields:
        if f.type in (FieldType.EXPENSE_TABLE, FieldType.PARTICIPANT_AMOUNTS) and f.total_must_match_claim_amount and visible[f.key]:
            total = scope.get(f"{f.key}_total")
            if claim_amount is not None and values[f.key] and total != claim_amount:
                what = "Grand total" if f.type == FieldType.EXPENSE_TABLE else "Participant amounts"
                errors.append(FormIssue(field=f.key, message=f"{what} ({total}) must match the claimed amount ({claim_amount})"))

    return Evaluation(values=values, visible=visible, required=required, errors=errors)


def _shape_result(f: FormField, formula: Formula | None, value: Any) -> Any:
    kind = f.result_type or ("boolean" if formula and formula.is_boolean else "number")
    if value is None:
        return None
    if kind == "boolean":
        return bool(value)
    n = _num(value)
    if n is None:
        return None
    return n.quantize(CENT, rounding=ROUND_HALF_UP) if kind == "amount" else n.quantize(Decimal("0.0001")).normalize()


def _derived(f: FormField, value: Any) -> dict[str, Any]:
    if f.type == FieldType.PARTICIPANT_AMOUNTS:
        rows = value or []
        return {"count": Decimal(len(rows)), "total": sum((r["amount"] or Decimal(0) for r in rows), Decimal(0))}
    if f.type == FieldType.EXPENSE_TABLE:
        rows = value or []
        amount_col = next(c.key for c in (f.columns or DEFAULT_EXPENSE_COLUMNS) if c.type == "amount")
        return {"count": Decimal(len(rows)), "total": sum((r.get(amount_col) or Decimal(0) for r in rows), Decimal(0))}
    if f.type == FieldType.EXPENSE_TYPE_CHECKLIST:
        return {"count": Decimal(len(value or []))}
    return {}


# ------------------------------------------------------------- input cleaning
def _to_decimal(v: Any) -> Decimal:
    if isinstance(v, bool):
        raise ValueError
    d = Decimal(str(v).replace(",", "").strip())
    if not d.is_finite():
        raise ValueError
    return d


def _clean(f: FormField, v: Any) -> tuple[Any, list[str]]:
    """Returns (clean value, problems). Empty input -> None (required-ness checked later)."""
    t = f.type
    if _empty(v) or (isinstance(v, str) and not v.strip()):
        return None, []
    try:
        if t in (FieldType.TEXT, FieldType.LONG_TEXT):
            s = str(v).strip()
            limit = f.max_length or (200 if t == FieldType.TEXT else 5000)
            return s, [f"Must be at most {limit} characters"] if len(s) > limit else []
        if t in (FieldType.NUMBER, FieldType.AMOUNT, FieldType.PARTICIPANT_COUNT):
            d = _to_decimal(v)
            problems = []
            if t == FieldType.AMOUNT:
                if d < 0:
                    problems.append("Amount cannot be negative")
                if d.as_tuple().exponent < -2:
                    problems.append("Amount can have at most 2 decimal places")
                d = d.quantize(CENT)
            if t == FieldType.PARTICIPANT_COUNT and (d < 0 or d != d.to_integral_value()):
                problems.append("Must be a whole number")
            if f.min_value is not None and d < f.min_value:
                problems.append(f"Must be at least {f.min_value}")
            if f.max_value is not None and d > f.max_value:
                problems.append(f"Must be at most {f.max_value}")
            return d, problems
        if t == FieldType.DATE:
            return date.fromisoformat(str(v)[:10]).isoformat(), []
        if t == FieldType.YES_NO:
            if isinstance(v, bool):
                return v, []
            s = str(v).strip().lower()
            if s in ("yes", "true", "1", "y"):
                return True, []
            if s in ("no", "false", "0", "n"):
                return False, []
            return None, ["Choose Yes or No"]
        if t == FieldType.DROPDOWN:
            allowed = {o.value for o in f.options or []}
            return (str(v), []) if str(v) in allowed else (None, ["Choose one of the listed options"])
        if t == FieldType.EXPENSE_TYPE_CHECKLIST:
            items = v if isinstance(v, list) else [v]
            allowed = {o.value for o in f.options or []}
            bad = [str(i) for i in items if str(i) not in allowed]
            return list(dict.fromkeys(str(i) for i in items if str(i) in allowed)), [f"Unknown option(s): {', '.join(bad)}"] if bad else []
        if t == FieldType.FILE:
            items = v if isinstance(v, list) else [v]
            refs = [str(i).strip() for i in items if str(i).strip()]
            limit = f.max_files or 5
            return refs, [f"At most {limit} files"] if len(refs) > limit else []
        if t == FieldType.PARTICIPANT_AMOUNTS:
            return _clean_participants(v)
        if t == FieldType.EXPENSE_TABLE:
            return _clean_table(f, v)
    except (ValueError, InvalidOperation, TypeError):
        return None, [f"Invalid value for {f.label}"]
    return None, []


def _clean_participants(v: Any) -> tuple[list[dict], list[str]]:
    if not isinstance(v, list):
        return [], ["Must be a list of people"]
    rows, problems = [], []
    for i, raw in enumerate(v, start=1):
        if not isinstance(raw, dict):
            problems.append(f"Row {i}: invalid")
            continue
        name = str(raw.get("name") or "").strip()
        user_id = raw.get("user_id")
        if user_id:
            try:
                user_id = str(uuid.UUID(str(user_id)))
            except ValueError:
                problems.append(f"Row {i}: invalid user_id")
                user_id = None
        team_id = raw.get("team_id")
        if team_id:
            try:
                team_id = str(uuid.UUID(str(team_id)))
            except ValueError:
                problems.append(f"Row {i}: invalid team_id")
                team_id = None
        if not name and not user_id:
            continue  # blank row
        try:
            amount = _to_decimal(raw.get("amount") or 0).quantize(CENT)
            if amount < 0:
                raise ValueError
        except (ValueError, InvalidOperation):
            problems.append(f"Row {i}: invalid amount")
            amount = None
        rows.append({"name": name[:150], "user_id": user_id, "team_id": team_id or None, "amount": amount})
    if len(rows) > 500:
        problems.append("At most 500 people")
    return rows, problems


def _clean_table(f: FormField, v: Any) -> tuple[list[dict], list[str]]:
    if not isinstance(v, list):
        return [], ["Must be a list of rows"]
    cols = f.columns or DEFAULT_EXPENSE_COLUMNS
    rows, problems = [], []
    for i, raw in enumerate(v, start=1):
        if not isinstance(raw, dict) or all(_empty(raw.get(c.key)) or str(raw.get(c.key)).strip() == "" for c in cols):
            continue  # skip blank rows (the UI shows empty lines)
        row = {}
        for c in cols:
            cell = raw.get(c.key)
            if c.type == "file" and isinstance(cell, list):
                cell = [str(x).strip() for x in cell if str(x).strip()]
            if _empty(cell) or str(cell).strip() == "":
                if c.required:
                    problems.append(f"Row {i}: {c.label} is required")
                row[c.key] = None
                continue
            try:
                if c.type in ("number", "amount"):
                    d = _to_decimal(cell)
                    row[c.key] = d.quantize(CENT) if c.type == "amount" else d
                    if c.type == "amount" and d < 0:
                        problems.append(f"Row {i}: {c.label} cannot be negative")
                elif c.type == "date":
                    row[c.key] = date.fromisoformat(str(cell)[:10]).isoformat()
                elif c.type == "dropdown":
                    value = str(cell).strip()
                    if value not in {o.value for o in c.options or []}:
                        problems.append(f"Row {i}: {c.label} must be one of the listed options")
                        value = None
                    row[c.key] = value
                elif c.type == "file":
                    refs = cell if isinstance(cell, list) else [str(cell).strip()]
                    limit = c.max_files or 5
                    if len(refs) > limit:
                        problems.append(f"Row {i}: at most {limit} files for {c.label}")
                    row[c.key] = refs[:limit]
                else:
                    row[c.key] = str(cell).strip()[:500]
            except (ValueError, InvalidOperation):
                problems.append(f"Row {i}: invalid {c.label}")
                row[c.key] = None
        rows.append(row)
    if f.min_rows and len(rows) < f.min_rows:
        problems.append(f"Add at least {f.min_rows} row(s)")
    if f.max_rows and len(rows) > f.max_rows:
        problems.append(f"At most {f.max_rows} rows")
    return rows, problems


def to_json(value: Any) -> Any:
    """Decimal -> float for JSON responses / JSONB storage."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {k: to_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [to_json(v) for v in value]
    return value
