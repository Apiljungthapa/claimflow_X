"""
End-to-end: a super admin sets up Team Bonding and Expense Claim exactly through the APIs the admin screens use,
then an employee files claims. Mirrors the prototype (superadmin.html / mobile.html).
"""
from types import SimpleNamespace

import pytest

from tests.forms_data import TEAM_BONDING_FORM
from tests.integration.test_claim_forms import EXPENSE_CLAIM_FORM, OUTSTATION_FORM, expense_values

WF = "/approval-workflows"


@pytest.fixture
async def s(api):
    s = SimpleNamespace()
    # ---- Entities (letterhead) + people
    s.A = await api.entity("FSBC", legal_name="Four Symmetrons Business Consulting Private Limited",
                           address="Anamnagar, Kathmandu", cost_center="CC-200")
    A = s.A["id"]
    s.sita = await api.user("Sita Sharma", "FINANCE", A)
    s.deepak = await api.user("Deepak Shrestha", "MANAGER", A, job_title="Senior Manager")
    s.ram = await api.user("Ram Karki", "MANAGER", A, job_title="Sales Manager")
    s.samrat = await api.user("Samrat Shrestha", "EMPLOYEE", A, reporting_manager_id=s.ram["id"])
    s.priya = await api.user("Priya Adhikari", "EMPLOYEE", A, reporting_manager_id=s.ram["id"])
    s.asha = await api.user("Asha Tamang", "EMPLOYEE", A, reporting_manager_id=s.ram["id"])
    await api.put(f"/finance-reviewers/{s.ram['id']}", json={"reviewer_id": s.sita["id"]}, expect=200)

    # ---- GL code + Team Bonding category (tags & per-person budgets, checklist, finance rules)
    s.gl = (await api.post("/gl-accounts", json={"code": "6201", "name": "Staff welfare"}, expect=201)).json()
    s.tb = (await api.post("/expense-categories", json={
        "name": "Team Bonding", "entity_ids": [A], "colour": "#7C3AED", "default_gl_account_id": s.gl["id"],
        "budget_type": "PER_PERSON", "bill_required_above": 1000,
        "accounting_notes": "Staff welfare expense. Attach signed attendee list.",
        "document_checklist": ["Original bill / VAT invoice", "Signed attendee list", "Event photos"],
        "tags": [{"name": "Local outing", "budgets": [{"entity_id": A, "amount": 1500}]},
                 {"name": "Team dinner", "budgets": [{"entity_id": A, "amount": 1200}]}],
    }, expect=201)).json()
    s.local = next(t["id"] for t in s.tb["tags"] if t["name"] == "Local outing")

    # ---- Form: the 26-field Team Bonding form + team picker and "split must match"
    form = {**TEAM_BONDING_FORM, "fields": [dict(f) for f in TEAM_BONDING_FORM["fields"]]}
    attendees = next(f for f in form["fields"] if f["key"] == "attendees")
    attendees.update(team_picker=True, total_must_match_claim_amount=True, duplicate_check_field="claimQuarter")
    s.tb_form = f"/expense-categories/{s.tb['id']}/form"
    assert (await api.post(f"{s.tb_form}/validate", json=form, expect=200)).json() == {"valid": True, "errors": []}
    await api.put(s.tb_form, json=form, expect=200)

    # ---- Team, workflow (<= 50,000 line manager, above -> Deepak), over-budget rule
    s.team = (await api.post("/teams", json={
        "entity_id": A, "name": "Sales Team", "lead_id": s.ram["id"],
        "member_ids": [s.ram["id"], s.samrat["id"], s.priya["id"], s.asha["id"]]}, expect=201)).json()
    await api.post(WF, json={"entity_id": A, "name": "Team Bonding events", "applies_to": "CATEGORY",
                             "category_id": s.tb["id"], "tiers": [
                                 {"up_to_amount": 50000, "approver": {"type": "LINE_MANAGER"}, "label": "Line manager"},
                                 {"up_to_amount": None, "approver": {"type": "USER", "user_id": s.deepak["id"]},
                                  "label": "Senior manager"}]}, expect=201)
    await api.put(f"/expense-categories/{s.tb['id']}/approval-rules?entity_id={A}", json={"rules": [{
        "label": "Senior manager approval (over budget)",
        "condition": {"field": "overBudget", "operator": "eq", "value": True},
        "approver": {"type": "USER", "user_id": s.deepak["id"]}}]}, expect=200)

    # ---- Expense Claim category + form
    s.ec = (await api.post("/expense-categories", json={"name": "Expense Claim", "entity_ids": [A]}, expect=201)).json()
    s.ec_form = f"/expense-categories/{s.ec['id']}/form"
    await api.put(s.ec_form, json=EXPENSE_CLAIM_FORM, expect=200)

    # ---- Outstation Advance Settlement + a second entity the employee must never see
    s.oa = (await api.post("/expense-categories", json={"name": "Outstation Advance Settlement", "entity_ids": [A]},
                           expect=201)).json()
    await api.put(f"/expense-categories/{s.oa['id']}/form", json=OUTSTATION_FORM, expect=200)
    s.B = await api.entity("Bright Metal")
    s.bm_only = await api.category("Bright Metal only", [s.B["id"]])
    s.bm_user = await api.user("Hari Gurung", "EMPLOYEE", s.B["id"])
    s.bm_team = (await api.post("/teams", json={"entity_id": s.B["id"], "name": "BM Team",
                                                "member_ids": [s.bm_user["id"]]}, expect=201)).json()
    return s


def team_bonding_claim(s, amount, people_amounts):
    """What the mobile app sends after the employee picks 'Sales Team' and unticks who didn't come."""
    members = {m["user"]["full_name"]: m["user"]["id"] for m in s.team["members"]}
    return {
        "eventName": "Nagarkot outing", "team": "Sales Team", "applicantName": "Samrat Shrestha",
        "eventDate": "2026-11-20", "period": "10-12 Kartik 2083", "amount": amount, "claimQuarter": "Q2",
        "attendees": [{"name": n, "user_id": members[n], "team_id": s.team["id"], "amount": a} for n, a in people_amounts],
        "expenseItems": [{"particulars": "Bus", "invoiceNumber": "INV-1", "amount": amount}],
        "receipt": ["file-123"], "budgetAvailable": "yes",
    }


class TestTeamBonding:
    async def test_employee_sees_category_form_and_budget(self, api, s):
        cats = (await api.get("/expense-categories", as_=s.samrat["auth"], expect=200)).json()
        assert "Team Bonding" in [c["name"] for c in (cats["items"] if isinstance(cats, dict) else cats)]
        form = (await api.get(s.tb_form, as_=s.samrat["auth"], expect=200)).json()
        assert next(f for f in form["fields"] if f["key"] == "attendees")["team_picker"] is True
        entity = (await api.get(f"/entities/{s.A['id']}", expect=200)).json()
        assert entity["legal_name"].startswith("Four Symmetrons")

        values = team_bonding_claim(s, 4500, [("Samrat Shrestha", 1500), ("Priya Adhikari", 1500), ("Ram Karki", 1500)])
        r = (await api.post(f"{s.tb_form}/evaluate", as_=s.samrat["auth"],
                            json={"values": values, "tag_id": s.local}, expect=200)).json()
        assert r["errors"] == []
        v = r["values"]
        assert (v["participants"], v["budgetPerPerson"], v["approvedBudget"], v["overBudget"]) == (3, 1500, 4500, False)

    async def test_within_budget_claim(self, api, s):
        values = team_bonding_claim(s, 4500, [("Samrat Shrestha", 1500), ("Priya Adhikari", 1500), ("Ram Karki", 1500)])
        claim = (await api.claim(s.samrat["auth"], category_id=s.tb["id"], tag_id=s.local, form_values=values)).json()
        assert (claim["reference"], claim["amount"], claim["status"]) == ("XP-1001", 4500, "SUBMITTED")

        route = (await api.post(f"{WF}/simulate", json={"employee_id": s.samrat["id"], "category_id": s.tb["id"],
                                                         "amount": 4500, "tag_id": s.local, "form_values": values},
                                expect=200)).json()
        assert [st["approver"]["full_name"] if st["approver"] else None for st in route["steps"]] == [
            "Ram Karki", "Sita Sharma", None]

        team = (await api.get(f"/teams/{s.team['id']}", expect=200)).json()
        assert team["usage"] == {"claims": 1, "spent": 4500}
        dash = (await api.get("/dashboard/super-admin", expect=200)).json()
        assert dash["tiles"]["pending_approval"] == {"count": 1, "amount": 4500}

    async def test_over_budget_claim(self, api, s):
        # 2 people x 1,500 = 3,000 budget, claimed 8,000
        values = team_bonding_claim(s, 8000, [("Samrat Shrestha", 4000), ("Asha Tamang", 4000)])
        r = (await api.post(f"{s.tb_form}/evaluate", as_=s.samrat["auth"],
                            json={"values": values, "tag_id": s.local}, expect=200)).json()
        assert (r["values"]["overBudget"], r["values"]["overBy"]) == (True, 5000)
        assert {e["field"] for e in r["errors"]} == {"justification", "supportDocs"}  # now required

        values.update(justification="Long trip, transport cost was higher than planned.", supportDocs=["approval.pdf"])
        claim = (await api.claim(s.samrat["auth"], category_id=s.tb["id"], tag_id=s.local, form_values=values)).json()
        assert claim["form_values"]["values"]["overBudget"] is True
        route = (await api.post(f"{WF}/simulate", json={"employee_id": s.samrat["id"], "category_id": s.tb["id"],
                                                         "amount": 8000, "tag_id": s.local, "form_values": values},
                                expect=200)).json()
        assert [st["label"] for st in route["steps"]][:2] == ["Line manager", "Senior manager approval (over budget)"]
        dash = (await api.get("/dashboard/super-admin", expect=200)).json()
        assert dash["tiles"]["over_budget"]["count"] == 1

    async def test_split_must_match_claim_amount(self, api, s):
        values = team_bonding_claim(s, 4500, [("Samrat Shrestha", 1500), ("Priya Adhikari", 1000)])
        r = await api.claim(s.samrat["auth"], expect=422, category_id=s.tb["id"], tag_id=s.local, form_values=values)
        assert any(d["field"] == "attendees" for d in r.json()["error"]["details"])


class TestExpenseClaim:
    async def test_claim(self, api, s):
        claim = (await api.claim(s.priya["auth"], category_id=s.ec["id"], form_values=expense_values(1000, [2500, 3700]))).json()
        assert (claim["amount"], claim["form_values"]["values"]["remainingAmount"]) == (5200, 6200)
        await api.claim(s.priya["auth"], expect=422, category_id=s.ec["id"], form_values=expense_values(9000, [2500]))


class TestNewClaimFlow:
    """Employee: Choose category -> open it -> pick a team -> submit."""

    async def test_choose_category(self, api, s):
        await api.claim(s.samrat["auth"], category_id=s.ec["id"], form_values=expense_values(0, [500]))
        r = (await api.get("/new-claim/categories", as_=s.samrat["auth"], expect=200)).json()
        assert r["entity"]["name"] == "FSBC"
        cards = r["categories"]
        assert [c["name"] for c in cards] == ["Expense Claim", "Outstation Advance Settlement", "Team Bonding"]
        ec, oa, tb = cards
        assert ec["last_used_at"] is not None and oa["last_used_at"] is None
        assert (tb["initials"], tb["tags"], tb["uses_teams"]) == ("TB", ["Local outing", "Team dinner"], True)
        assert (oa["initials"], oa["field_count"], oa["uses_teams"]) == ("OA", 9, False)  # 10 fields - 1 section
        assert ec["initials"] == "EC" and ec["field_count"] == len(EXPENSE_CLAIM_FORM["fields"])

    async def test_open_category(self, api, s):
        r = (await api.get(f"/new-claim/categories/{s.tb['id']}", as_=s.samrat["auth"], expect=200)).json()
        assert r["entity"]["legal_name"].startswith("Four Symmetrons")
        assert r["budget_type"] == "PER_PERSON"
        assert {t["name"]: t["budget"] for t in r["tags"]} == {"Local outing": 1500, "Team dinner": 1200}
        assert r["document_checklist"][0] == "Original bill / VAT invoice" and r["bill_required_above"] == 1000
        assert len(r["form"]["fields"]) == len(TEAM_BONDING_FORM["fields"])
        assert r["team_fields"] == [{"key": "attendees", "label": next(
            f["label"] for f in TEAM_BONDING_FORM["fields"] if f["key"] == "attendees"),
            "total_must_match_claim_amount": True, "duplicate_check_field": "claimQuarter"}]

        oa = (await api.get(f"/new-claim/categories/{s.oa['id']}", as_=s.samrat["auth"], expect=200)).json()
        cols = next(f for f in oa["form"]["fields"] if f["key"] == "outstationExpenses")["columns"]
        assert {c["type"] for c in cols} >= {"dropdown", "file"} and oa["team_fields"] == []

    async def test_other_entity_category_is_hidden(self, api, s):
        await api.get(f"/new-claim/categories/{s.bm_only['id']}", as_=s.samrat["auth"], expect=404)
        names = [c["name"] for c in (await api.get("/new-claim/categories", as_=s.bm_user["auth"], expect=200)).json()["categories"]]
        assert names == ["Bright Metal only"]

    async def test_pick_team_prefills_amounts(self, api, s):
        teams = (await api.get("/new-claim/teams", as_=s.samrat["auth"],
                               params={"category_id": s.tb["id"], "tag_id": s.local}, expect=200)).json()
        assert [t["name"] for t in teams] == ["Sales Team"]  # not Bright Metal's team
        team = teams[0]
        assert team["members"][0]["name"] == "Ram Karki" and team["members"][0]["is_lead"] is True
        assert [m["amount"] for m in team["members"]] == [1500] * 4 and team["total"] == 6000
        assert next(m for m in team["members"] if m["name"] == "Samrat Shrestha")["is_me"] is True

        plain = (await api.get("/new-claim/teams", as_=s.samrat["auth"], expect=200)).json()
        assert plain[0]["members"][0]["amount"] is None and plain[0]["total"] is None

    async def test_submit_with_picked_team(self, api, s):
        team = (await api.get("/new-claim/teams", as_=s.samrat["auth"],
                              params={"category_id": s.tb["id"], "tag_id": s.local}, expect=200)).json()[0]
        rows = [{"name": m["name"], "user_id": m["user_id"], "team_id": team["id"], "amount": m["amount"]}
                for m in team["members"] if m["name"] != "Asha Tamang"]  # Asha didn't come
        values = {**team_bonding_claim(s, 4500, []), "attendees": rows}
        claim = (await api.claim(s.samrat["auth"], category_id=s.tb["id"], tag_id=s.local, form_values=values)).json()
        assert claim["amount"] == 4500 and claim["form_values"]["values"]["participants"] == 3

    async def test_submit_rejects_other_entity_team_or_person(self, api, s):
        values = team_bonding_claim(s, 3000, [("Samrat Shrestha", 1500), ("Priya Adhikari", 1500)])
        values["attendees"][1].update(team_id=s.bm_team["id"])
        r = await api.claim(s.samrat["auth"], expect=422, category_id=s.tb["id"], tag_id=s.local, form_values=values)
        assert r.json()["error"]["details"] == [
            {"field": "attendees", "message": "Row 2: team is not an active team of your entity"}]

        values = team_bonding_claim(s, 3000, [("Samrat Shrestha", 1500), ("Priya Adhikari", 1500)])
        values["attendees"][1].update(user_id=s.bm_user["id"], name="Hari Gurung")
        r = await api.claim(s.samrat["auth"], expect=422, category_id=s.tb["id"], tag_id=s.local, form_values=values)
        assert "Hari Gurung is not an active employee of your entity" in r.json()["error"]["details"][0]["message"]
