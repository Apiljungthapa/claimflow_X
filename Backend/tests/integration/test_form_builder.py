"""Form builder APIs: palette, save/versioning, Test validation, live preview, and claims filed through forms."""
import copy
from types import SimpleNamespace

import pytest

from tests.forms_data import TEAM_BONDING_FORM, field, form_with, team_bonding_values
from tests.helpers import days_ago


@pytest.fixture
async def s(api):
    s = SimpleNamespace()
    s.A = await api.entity("FSBC", legal_name="Four Symmetrons Business Consulting Private Limited", address="Anamnagar, Kathmandu")
    s.B = await api.entity("SACA FSI")
    s.emp = await api.user("Priya Adhikari", "EMPLOYEE", s.A["id"])
    s.fin = await api.user("Fina Finance", "FINANCE", s.A["id"])
    s.mgr = await api.user("Manoj Manager", "MANAGER", s.A["id"])
    s.other = await api.user("Anil Karki", "EMPLOYEE", s.B["id"])
    s.cat = await api.category("Team Bonding", [s.A["id"]], budget_type="PER_PERSON", tags=[
        {"name": "Local outing", "budgets": [{"entity_id": s.A["id"], "amount": 1500}]}, {"name": "No budget tag"}])
    s.tag = s.cat["tags"][0]["id"]
    s.form_url = f"/expense-categories/{s.cat['id']}/form"
    return s


async def save(api, s, definition=TEAM_BONDING_FORM, expect=200):
    return (await api.put(s.form_url, json=definition, expect=expect)).json()


async def evaluate(api, s, values, as_=None, expect=200, **extra):
    body = {"values": values, "tag_id": s.tag, **extra}
    return (await api.post(f"{s.form_url}/evaluate", as_=as_ or s.emp["auth"], json=body, expect=expect)).json()


# ================================================================= palette
async def test_field_palette(api, s):
    types = (await api.get("/form-builder/field-types", as_=s.emp["auth"], expect=200)).json()
    assert [t["label"] for t in types] == [
        "Text", "Long text", "Number", "Amount (Rs.)", "Date", "Dropdown", "File upload", "Yes / No",
        "Participant count", "Participant amounts", "Calculated", "Section heading", "Expense details table",
        "Expense type checklist", "Approval signatures"]
    by_type = {t["type"]: t for t in types}
    assert by_type["participant_amounts"]["derived_variables"] == ["{key}_count", "{key}_total"]
    assert by_type["section"]["has_value"] is False and "formula" in by_type["calculated"]["settings"]
    await api.get("/form-builder/field-types", as_={}, expect=401)


# ============================================================ save & versions
class TestSaveAndVersions:
    async def test_no_form_yet(self, api, s):
        body = (await api.get(s.form_url, expect=200)).json()
        assert (body["id"], body["version"], body["fields"]) == (None, 0, [])

    async def test_save_round_trip(self, api, s):
        v1 = await save(api, s)
        assert v1["version"] == 1 and v1["title"] == "Team Bonding expenses Details" and len(v1["fields"]) == 26
        assert v1["created_by_name"] == "Root Admin"
        assert [f["key"] for f in v1["fields"]] == [f["key"] for f in TEAM_BONDING_FORM["fields"]]  # order kept
        table = next(f for f in v1["fields"] if f["key"] == "expenseItems")
        assert [c["key"] for c in table["columns"]] == ["particulars", "invoiceNumber", "amount", "remarks"]
        over_by = next(f for f in v1["fields"] if f["key"] == "overBy")
        assert over_by["visible_if"] == {"field": "overBudget", "operator": "eq", "value": True}

    async def test_versioning(self, api, s):
        assert (await save(api, s))["version"] == 1
        assert (await save(api, s))["version"] == 1  # unchanged -> no new version
        retitled = {**TEAM_BONDING_FORM, "title": "New title"}
        assert (await save(api, s, retitled))["version"] == 2
        smaller = copy.deepcopy(retitled)
        smaller["fields"].pop()
        v3 = await save(api, s, smaller)
        assert v3["version"] == 3 and len(v3["fields"]) == 25
        assert (await api.get(s.form_url, as_=s.emp["auth"], expect=200)).json()["version"] == 3
        history = (await api.get(f"{s.form_url}/versions", as_=s.fin["auth"], expect=200)).json()
        assert [(v["version"], v["field_count"], v["claim_count"]) for v in history] == [(3, 25, 0), (2, 26, 0), (1, 26, 0)]
        old = (await api.get(f"/form-versions/{history[2]['id']}", as_=s.emp["auth"], expect=200)).json()
        assert old["version"] == 1 and old["title"] == "Team Bonding expenses Details"

    async def test_empty_form_allowed(self, api, s):
        assert (await save(api, s, {"title": None, "fields": []}))["fields"] == []

    @pytest.mark.parametrize("who,status", [("mgr", 403), ("fin", 403), ("emp", 403)])
    async def test_only_super_admin_saves(self, api, s, who, status):
        await api.put(s.form_url, as_=getattr(s, who)["auth"], json=TEAM_BONDING_FORM, expect=status)
        await api.post(f"{s.form_url}/validate", as_=getattr(s, who)["auth"], json=TEAM_BONDING_FORM, expect=status)

    async def test_unknown_category(self, api, s):
        await api.put("/expense-categories/00000000-0000-0000-0000-000000000000/form", json=TEAM_BONDING_FORM, expect=404)

    async def test_visibility(self, api, s):
        await save(api, s)
        await api.get(s.form_url, as_=s.emp["auth"], expect=200)
        await api.get(s.form_url, as_=s.other["auth"], expect=404)  # category not enabled for SACA FSI
        await api.get(f"{s.form_url}/versions", as_=s.emp["auth"], expect=403)
        await api.get(f"{s.form_url}/versions", as_=s.mgr["auth"], expect=403)
        v = (await api.get(s.form_url, expect=200)).json()
        await api.get(f"/form-versions/{v['id']}", as_=s.other["auth"], expect=404)
        await api.get("/form-versions/00000000-0000-0000-0000-000000000000", expect=404)


# ============================================================ Test validation
BAD_DEFINITIONS = [
    ("duplicate key", [field("a", "text"), field("A", "number")], "Duplicate key"),
    ("unknown formula name", [field("a", "calculated", formula="b + 1")], "Unknown name 'b'"),
    ("circular reference", [field("a", "calculated", formula="b"), field("b", "calculated", formula="a")], "Circular"),
    ("self reference", [field("a", "calculated", formula="a + 1")], "Circular"),
    ("syntax error", [field("a", "calculated", formula="1 +")], "Invalid formula"),
    ("unsafe formula", [field("a", "calculated", formula="__import__('os')")], "functions are allowed"),
    ("attribute access", [field("n", "number"), field("a", "calculated", formula="n.real")], "not allowed"),
    ("calculated without formula", [field("a", "calculated")], "need a formula"),
    ("dropdown without options", [field("d", "dropdown")], "at least one option"),
    ("duplicate options", [field("d", "dropdown", options=[{"value": "x", "label": "X"}, {"value": "x", "label": "Y"}])], "unique"),
    ("checklist without options", [field("c", "expense_type_checklist")], "at least one option"),
    ("two claim amounts", [field("a", "amount", is_claim_amount=True), field("b", "amount", is_claim_amount=True)], "Only one"),
    ("claim amount not an amount", [field("a", "number", is_claim_amount=True)], "Only an Amount"),
    ("required calculated", [field("a", "calculated", formula="1", required=True)], "can't be required"),
    ("required section", [field("s", "section", required=True)], "can't be required"),
    ("condition on unknown field", [field("a", "text", visible_if={"field": "zz", "operator": "eq", "value": 1})], "unknown field"),
    ("condition on itself", [field("a", "text", required_if={"field": "a", "operator": "empty"})], "itself"),
    ("reserved key", [field("tagBudget", "number")], "reserved"),
    ("derived name collision", [field("p", "participant_amounts"), field("p_count", "number")], "reserved for this field"),
    ("file in formula", [field("f", "file"), field("a", "calculated", formula="f + 1")], "can't be used in formulas"),
    ("table without amount column", [field("t", "expense_table", columns=[{"key": "x", "label": "X"}])], "Amount column"),
    ("duplicate table columns", [field("t", "expense_table", columns=[{"key": "x", "label": "X", "type": "amount"},
                                                                      {"key": "x", "label": "Y"}])], "unique"),
    ("min greater than max", [field("n", "number", min_value=10, max_value=1)], "greater than"),
    ("min rows greater than max", [field("t", "expense_table", min_rows=5, max_rows=2)], "greater than"),
    ("team picker on text", [field("a", "text", team_picker=True)], "only for participant amounts"),
    ("match total on number", [field("n", "number", total_must_match_claim_amount=True)], "matched to the claim amount"),
    ("duplicate check unknown", [field("p", "participant_amounts", duplicate_check_field="zz")], "unknown field"),
    ("duplicate check on number", [field("n", "number"), field("p", "participant_amounts", duplicate_check_field="n")],
     "dropdown, text or date"),
]


class TestValidation:
    async def test_participant_team_settings(self, api, s):
        options = [{"value": "Q1", "label": "Q1"}]
        definition = form_with(
            field("amount", "amount", is_claim_amount=True), field("quarter", "dropdown", options=options),
            field("people", "participant_amounts", team_picker=True, total_must_match_claim_amount=True,
                  duplicate_check_field="quarter"))
        assert (await api.post(f"{s.form_url}/validate", json=definition, expect=200)).json() == {"valid": True, "errors": []}
        saved = (await api.put(s.form_url, json=definition, expect=200)).json()
        people = next(f for f in saved["fields"] if f["key"] == "people")
        assert (people["team_picker"], people["duplicate_check_field"]) == (True, "quarter")

        team_id = "8f0c7f8e-1b5a-4c11-9d7e-2a0f4b1c9e11"
        body = {"values": {"amount": 300, "people": [{"name": "A", "team_id": team_id, "amount": 100},
                                                     {"name": "B", "amount": 150}]}}
        r = (await api.post(f"{s.form_url}/evaluate", as_=s.emp["auth"], json=body, expect=200)).json()
        assert r["values"]["people"][0]["team_id"] == team_id and r["values"]["people"][1]["team_id"] is None
        assert any(e["field"] == "people" and "Participant amounts (250" in e["message"] for e in r["errors"])
        body["values"]["people"][1]["amount"] = 200
        r = (await api.post(f"{s.form_url}/evaluate", as_=s.emp["auth"], json=body, expect=200)).json()
        assert not any(e["field"] == "people" for e in r["errors"])
        body["values"]["people"][1]["team_id"] = "nope"
        r = (await api.post(f"{s.form_url}/evaluate", as_=s.emp["auth"], json=body, expect=200)).json()
        assert any("invalid team_id" in e["message"] for e in r["errors"])

    async def test_valid_form(self, api, s):
        assert (await api.post(f"{s.form_url}/validate", json=TEAM_BONDING_FORM, expect=200)).json() == {"valid": True, "errors": []}

    @pytest.mark.parametrize("name,fields,message", BAD_DEFINITIONS, ids=[b[0] for b in BAD_DEFINITIONS])
    async def test_invalid_definitions(self, api, s, name, fields, message):
        result = (await api.post(f"{s.form_url}/validate", json=form_with(*fields), expect=200)).json()
        assert result["valid"] is False
        assert any(message in e["message"] for e in result["errors"]), result
        # the same definition can't be saved
        err = (await api.put(s.form_url, json=form_with(*fields), expect=422)).json()["error"]
        assert err["code"] == "FORM_INVALID" and err["details"]

    async def test_errors_point_at_the_field(self, api, s):
        broken = copy.deepcopy(TEAM_BONDING_FORM)
        next(f for f in broken["fields"] if f["key"] == "approvedBudget")["formula"] = "tagBudget * participantz"
        result = (await api.post(f"{s.form_url}/validate", json=broken, expect=200)).json()
        assert result["errors"] == [{"field": "approvedBudget", "message": "Unknown name 'participantz' in formula"}]

    @pytest.mark.parametrize("bad_field", [
        {"key": "1abc", "label": "x", "type": "text"},
        {"key": "has space", "label": "x", "type": "text"},
        {"key": "ok", "label": "", "type": "text"},
        {"key": "ok", "label": "x", "type": "rocket"},
        {"key": "ok", "label": "x", "type": "text", "unknown_setting": 1},
        {"key": "ok", "label": "x", "type": "text", "visible_if": {"field": "a", "operator": "like"}},
    ])
    async def test_schema_errors_are_422(self, api, s, bad_field):
        await api.post(f"{s.form_url}/validate", json={"fields": [bad_field]}, expect=422)

    async def test_too_many_fields(self, api, s):
        fields = [field(f"f{i}", "text") for i in range(201)]
        await api.post(f"{s.form_url}/validate", json={"fields": fields}, expect=422)


# ================================================================ live preview
class TestEvaluate:
    async def test_within_budget(self, api, s):
        await save(api, s)
        r = await evaluate(api, s, team_bonding_values(6000, 4))
        assert r["valid"] and r["errors"] == [] and r["context"] == {"tagBudget": 1500.0}
        v = r["values"]
        assert (v["participants"], v["budgetPerPerson"], v["approvedBudget"], v["actualPerPerson"]) == (4, 1500, 6000, 1500)
        assert v["overBudget"] is False and v["eligibleAmount"] == 6000 and v["overBy"] is None
        assert r["visible"]["overBy"] is False and r["required"]["justification"] is False
        assert v["budgetAvailable"] is True and len(v["expenseItems"]) == 2  # 'yes' -> true, blank row dropped
        assert v["teamBondingDetails"] is None  # sections carry no value

    async def test_over_budget_shows_and_requires_extra_fields(self, api, s):
        await save(api, s)
        r = await evaluate(api, s, team_bonding_values(7000, 4))
        assert r["values"]["overBudget"] is True and r["values"]["overBy"] == 1000 and r["visible"]["overBy"] is True
        assert r["required"]["justification"] and r["required"]["supportDocs"]
        assert {e["field"] for e in r["errors"]} == {"justification", "supportDocs"}
        fixed = {**team_bonding_values(7000, 4), "justification": "Extra bus", "supportDocs": ["f-2"]}
        assert (await evaluate(api, s, fixed))["valid"] is True

    async def test_tag_without_budget(self, api, s):
        await save(api, s)
        r = await evaluate(api, s, team_bonding_values(), tag_id=s.cat["tags"][1]["id"])
        assert r["context"] == {"tagBudget": None} and r["valid"]
        assert r["values"]["approvedBudget"] is None and r["values"]["overBudget"] is None and r["visible"]["overBy"] is False

    async def test_no_tag(self, api, s):
        await save(api, s)
        r = (await api.post(f"{s.form_url}/evaluate", as_=s.emp["auth"], json={"values": team_bonding_values()}, expect=200)).json()
        assert r["context"]["tagBudget"] is None

    async def test_empty_values_list_required_fields(self, api, s):
        await save(api, s)
        r = await evaluate(api, s, {})
        assert {"eventName", "team", "applicantName", "eventDate", "period", "attendees", "amount",
                "claimQuarter", "expenseItems", "receipt", "budgetAvailable"} == {e["field"] for e in r["errors"]}
        assert next(e for e in r["errors"] if e["field"] == "eventName")["message"] == "Event / outing name is required"

    async def test_table_total_must_match(self, api, s):
        await save(api, s)
        r = await evaluate(api, s, {**team_bonding_values(6000), "expenseItems": [{"particulars": "Bus", "amount": 100}]})
        assert any(e["field"] == "expenseItems" and "must match" in e["message"] for e in r["errors"])

    async def test_rules(self, api, s):
        await save(api, s)
        await evaluate(api, s, {}, tag_id=s.tag, draft=TEAM_BONDING_FORM, expect=403)  # employees can't preview drafts
        await evaluate(api, s, {}, as_=s.other["auth"], expect=404)  # category not enabled for their entity
        other_cat = await api.category("Travel", [s.A["id"]], tags=[{"name": "Air"}])
        await evaluate(api, s, {}, tag_id=other_cat["tags"][0]["id"], expect=404)  # tag from another category
        await api.post(f"/expense-categories/{other_cat['id']}/form/evaluate", as_=s.emp["auth"], json={"values": {}}, expect=404)

    async def test_super_admin_previews_unsaved_draft(self, api, s):
        r = await evaluate(api, s, team_bonding_values(), as_=api.sa, draft=TEAM_BONDING_FORM, entity_id=s.A["id"])
        assert r["valid"] and r["context"]["tagBudget"] == 1500.0
        assert (await api.get(s.form_url, expect=200)).json()["version"] == 0  # nothing saved
        bad = form_with(field("a", "calculated", formula="nope"))
        await evaluate(api, s, {}, as_=api.sa, draft=bad, expect=422)

    async def test_employee_cannot_borrow_other_entity_budget(self, api, s):
        await save(api, s)
        r = await evaluate(api, s, team_bonding_values(), entity_id=s.B["id"])
        assert r["context"]["tagBudget"] == 1500.0  # still their own entity's budget


# ================================================ every field type's input rules
ALL_TYPES = form_with(
    field("txt", "text", max_length=5),
    field("long", "long_text"),
    field("num", "number", min_value=1, max_value=10),
    field("amt", "amount", is_claim_amount=True),
    field("day", "date"),
    field("pick", "dropdown", options=[{"value": "a", "label": "A"}, {"value": "b", "label": "B"}]),
    field("docs", "file", max_files=2),
    field("yn", "yes_no"),
    field("ppl", "participant_count"),
    field("split", "participant_amounts"),
    field("table", "expense_table", min_rows=1),
    field("types", "expense_type_checklist", options=[{"value": "food", "label": "Food"}, {"value": "bus", "label": "Bus"}]),
    field("sig", "approval_signatures", signatures=["Prepared by", "Approved by"]),
    field("head", "section", content="Read me"),
    field("splitTotal", "calculated", formula="split_total", result_type="amount"),
    field("rows", "calculated", formula="table_count + types_count"),
)


class TestFieldTypes:
    @pytest.fixture(autouse=True)
    async def _form(self, api, s):
        await save(api, s, ALL_TYPES)

    async def check(self, api, s, values):
        return await evaluate(api, s, values)

    @pytest.mark.parametrize("key,value,expected", [
        ("txt", "  hi  ", "hi"),
        ("num", "7", 7),
        ("amt", "1,250.50", 1250.5),
        ("day", "2026-11-20", "2026-11-20"),
        ("pick", "b", "b"),
        ("docs", "single-ref", ["single-ref"]),
        ("yn", "No", False),
        ("yn", True, True),
        ("ppl", 12, 12),
        ("types", ["food", "food", "bus"], ["food", "bus"]),
    ])
    async def test_valid_inputs_are_cleaned(self, api, s, key, value, expected):
        r = await self.check(api, s, {key: value})
        assert r["values"][key] == expected
        assert not any(e["field"] == key for e in r["errors"]), r["errors"]

    @pytest.mark.parametrize("key,value,message", [
        ("txt", "toolong", "at most 5 characters"),
        ("num", 0, "at least 1"),
        ("num", 11, "at most 10"),
        ("num", "seven", "Invalid value"),
        ("amt", -5, "cannot be negative"),
        ("amt", "1.234", "2 decimal places"),
        ("day", "20/11/2026", "Invalid value"),
        ("pick", "c", "listed options"),
        ("docs", ["a", "b", "c"], "At most 2 files"),
        ("yn", "maybe", "Yes or No"),
        ("ppl", 2.5, "whole number"),
        ("types", ["food", "taxi"], "Unknown option"),
        ("split", "not a list", "list of people"),
        ("split", [{"name": "A", "amount": "x"}], "invalid amount"),
        ("split", [{"user_id": "not-a-uuid", "name": "A", "amount": 1}], "invalid user_id"),
        ("table", "nope", "list of rows"),
        ("table", [{"particulars": "Bus"}], "Amount is required"),
        ("table", [{"amount": 5}], "Particulars is required"),
        ("table", [{"particulars": "Bus", "amount": "x"}], "invalid Amount"),
    ])
    async def test_invalid_inputs(self, api, s, key, value, message):
        r = await self.check(api, s, {key: value})
        assert any(e["field"] == key and message in e["message"] for e in r["errors"]), r["errors"]

    async def test_participant_and_table_totals(self, api, s):
        r = await self.check(api, s, {
            "split": [{"name": "A", "amount": 100.5}, {"name": "B", "amount": 200}, {"name": "", "amount": 9}],
            "table": [{"particulars": "x", "amount": 10}, {}, {"particulars": "y", "amount": 5}],
            "types": ["food"],
        })
        assert len(r["values"]["split"]) == 2 and r["values"]["splitTotal"] == 300.5
        assert r["values"]["rows"] == 3  # 2 table rows + 1 checklist item

    async def test_min_rows(self, api, s):
        r = await self.check(api, s, {"table": [{}]})  # only a blank row
        assert any(e["field"] == "table" for e in r["errors"])

    async def test_display_only_fields_have_no_value(self, api, s):
        r = await self.check(api, s, {"sig": "ignored", "head": "ignored"})
        assert r["values"]["sig"] is None and r["values"]["head"] is None


# ========================================================= condition operators
@pytest.mark.parametrize("operator,target,value,shown", [
    ("eq", 5, 5, True), ("eq", 5, 6, False),
    ("neq", 5, 6, True), ("neq", 5, 5, False),
    ("gt", 5, 6, True), ("gt", 5, 5, False),
    ("gte", 5, 5, True), ("gte", 5, 4, False),
    ("lt", 5, 4, True), ("lt", 5, 5, False),
    ("lte", 5, 5, True), ("lte", 5, 6, False),
    ("empty", None, None, True), ("empty", None, 3, False),
    ("not_empty", None, 3, True), ("not_empty", None, None, False),
    ("in", [1, 2, 3], 2, True), ("in", [1, 2, 3], 9, False),
    ("gt", 5, None, False),
])
async def test_condition_operators(api, s, operator, target, value, shown):
    await save(api, s, form_with(
        field("n", "number"),
        field("extra", "text", visible_if={"field": "n", "operator": operator, "value": target}, required=True),
    ))
    r = await evaluate(api, s, {"n": value, "extra": "hello"})
    assert r["visible"]["extra"] is shown
    assert r["values"]["extra"] == ("hello" if shown else None)  # hidden fields are cleared
    assert r["required"]["extra"] is shown  # hidden fields are never required


async def test_dropdown_string_condition_and_formula(api, s):
    await save(api, s, form_with(
        field("q", "dropdown", options=[{"value": "Q1", "label": "Q1"}, {"value": "Q4", "label": "Q4"}]),
        field("isQ4", "calculated", formula="q == 'Q4'"),
        field("note", "long_text", required_if={"field": "isQ4", "operator": "eq", "value": True}),
    ))
    assert (await evaluate(api, s, {"q": "Q1"}))["valid"] is True
    r = await evaluate(api, s, {"q": "Q4"})
    assert r["values"]["isQ4"] is True and [e["field"] for e in r["errors"]] == ["note"]


# ====================================================== claims through the form
class TestClaimsWithForms:
    async def test_full_flow(self, api, s):
        v1 = await save(api, s)
        base = {"category_id": s.cat["id"], "tag_id": s.tag}

        r = await api.claim(s.emp["auth"], expect=422, **base, form_values={**team_bonding_values(), "receipt": []})
        assert r.json()["error"]["details"] == [{"field": "receipt", "message": "PAN/VAT invoice or bill is required"}]
        await api.claim(s.emp["auth"], expect=400, **base, amount=999, form_values=team_bonding_values(6000))
        await api.claim(s.emp["auth"], expect=422, **base)  # form values missing entirely

        claim = (await api.claim(s.emp["auth"], **base, form_values=team_bonding_values(6000, 4))).json()
        assert claim["amount"] == 6000 and claim["title"] == "Team Bonding" and claim["form_version_id"] == v1["id"]
        stored = claim["form_values"]
        assert stored["context"] == {"tagBudget": 1500.0}
        assert stored["values"]["approvedBudget"] == 6000 and stored["values"]["overBudget"] is False
        same = (await api.claim(s.emp["auth"], **base, amount=6000, form_values=team_bonding_values(6000))).json()
        assert same["amount"] == 6000  # explicit amount equal to the form's is fine

        # editing the form later never changes filed claims
        v2_def = copy.deepcopy(TEAM_BONDING_FORM)
        v2_def["fields"] = [f for f in v2_def["fields"] if f["key"] != "lastClaimQuarter"]
        v2 = await save(api, s, v2_def)
        filed = (await api.get(f"/claims/{claim['id']}", as_=s.fin["auth"], expect=200)).json()
        assert filed["form_version_id"] == v1["id"] and filed["form_values"] == stored
        new = (await api.claim(s.emp["auth"], **base, form_values=team_bonding_values(6000))).json()
        assert new["form_version_id"] == v2["id"]
        history = {v["version"]: v["claim_count"] for v in (await api.get(f"{s.form_url}/versions", expect=200)).json()}
        assert history == {1: 2, 2: 1}

    async def test_over_budget_claim_needs_justification(self, api, s):
        await save(api, s)
        base = {"category_id": s.cat["id"], "tag_id": s.tag}
        r = await api.claim(s.emp["auth"], expect=422, **base, form_values=team_bonding_values(9000, 4))
        assert {d["field"] for d in r.json()["error"]["details"]} == {"justification", "supportDocs"}
        ok = {**team_bonding_values(9000, 4), "justification": "Bigger venue", "supportDocs": ["doc-1"]}
        claim = (await api.claim(s.emp["auth"], **base, form_values=ok)).json()
        assert claim["form_values"]["values"]["overBy"] == 3000

    async def test_category_without_form_needs_amount(self, api, s):
        await api.claim(s.emp["auth"], expect=400, category_id=s.cat["id"])
        claim = (await api.claim(s.emp["auth"], category_id=s.cat["id"], amount=50, title="Snacks")).json()
        assert claim["form_version_id"] is None and claim["form_values"] is None and claim["title"] == "Snacks"

    async def test_form_without_claim_amount_field_uses_amount(self, api, s):
        await save(api, s, form_with(field("why", "text", required=True)))
        await api.claim(s.emp["auth"], expect=400, category_id=s.cat["id"], form_values={"why": "x"})
        claim = (await api.claim(s.emp["auth"], category_id=s.cat["id"], amount=75, form_values={"why": "x"})).json()
        assert claim["amount"] == 75 and claim["form_values"]["values"] == {"why": "x"}

    async def test_zero_claim_amount_rejected(self, api, s):
        await save(api, s, form_with(field("amt", "amount", is_claim_amount=True)))
        r = await api.claim(s.emp["auth"], expect=422, category_id=s.cat["id"], form_values={"amt": 0})
        assert r.json()["error"]["details"] == [{"field": "amt", "message": "amt must be greater than 0"}]

    async def test_entity_letterhead_available(self, api, s):
        entity = (await api.get(f"/entities/{s.A['id']}", expect=200)).json()
        assert entity["legal_name"] == "Four Symmetrons Business Consulting Private Limited"
        assert entity["address"] == "Anamnagar, Kathmandu"
