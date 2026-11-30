"""
Approval workflows: workflow CRUD + tiers, category extra rules, finance reviewer links and the routing simulator.

Scenario (the 'Approval workflows' screen)
  FSBC: Samrat (employee) -> line manager Ram Karki; Deepak Shrestha (Senior Manager); Sita Sharma (finance, linked to Ram)
  Category Team Bonding with the 26-field form, 'Local outing' budget Rs. 1,500 / person
  Workflow 'Team Bonding events':  tier 1 up to 50,000 -> line manager,  tier 2 no limit -> Deepak (Senior manager)
  Extra rule: Exceeds budget = Yes -> Deepak ('Senior manager approval (over budget)')
"""
from types import SimpleNamespace

import pytest

from tests.forms_data import TEAM_BONDING_FORM, team_bonding_values

WF = "/approval-workflows"
OVER_BUDGET_RULE = {
    "label": "Senior manager approval (over budget)",
    "condition": {"field": "overBudget", "operator": "eq", "value": True},
}


@pytest.fixture
async def s(api):
    s = SimpleNamespace()
    s.A = await api.entity("FSBC")
    s.B = await api.entity("SACA FSI")
    A = s.A["id"]
    s.admin = await api.user("Asha Admin", "ADMIN", A)
    s.ram = await api.user("Ram Karki", "MANAGER", A, job_title="Team Lead")
    s.deepak = await api.user("Deepak Shrestha", "MANAGER", A, job_title="Senior Manager")
    s.sita = await api.user("Sita Sharma", "FINANCE", A)
    s.samrat = await api.user("Samrat Shrestha", "EMPLOYEE", A, reporting_manager_id=s.ram["id"])
    s.priya = await api.user("Priya Adhikari", "EMPLOYEE", A, reporting_manager_id=s.ram["id"])
    s.loner = await api.user("No Manager", "EMPLOYEE", A)
    s.other_admin = await api.user("Bina Admin", "ADMIN", s.B["id"])
    s.other_mgr = await api.user("Hari Manager", "MANAGER", s.B["id"])

    s.cat = await api.category("Team Bonding", [A], budget_type="PER_PERSON", tags=[
        {"name": "Local outing", "budgets": [{"entity_id": A, "amount": 1500}]}])
    s.tag = s.cat["tags"][0]["id"]
    await api.put(f"/expense-categories/{s.cat['id']}/form", json=TEAM_BONDING_FORM, expect=200)
    s.travel = await api.category("Travel", [A])  # no form
    s.rules_url = f"/expense-categories/{s.cat['id']}/approval-rules"
    return s


def line_manager():
    return {"type": "LINE_MANAGER"}


def person(user):
    return {"type": "USER", "user_id": user["id"]}


def team_bonding_workflow(s, **extra):
    return {
        "name": "Team Bonding events", "applies_to": "CATEGORY", "category_id": s.cat["id"],
        "tiers": [
            {"up_to_amount": 50000, "approver": line_manager(), "label": "Line manager"},
            {"up_to_amount": None, "approver": person(s.deepak), "label": "Senior manager"},
        ],
        **extra,
    }


async def setup_screen(api, s):
    """Everything saved on the screen: workflow, over-budget rule, Ram -> Sita finance link."""
    wf = (await api.post(WF, as_=s.admin["auth"], json=team_bonding_workflow(s), expect=201)).json()
    await api.put(s.rules_url, as_=s.admin["auth"], json={"rules": [{**OVER_BUDGET_RULE, "approver": person(s.deepak)}]}, expect=200)
    await api.put(f"/finance-reviewers/{s.ram['id']}", as_=s.admin["auth"], json={"reviewer_id": s.sita["id"]}, expect=200)
    return wf


async def simulate(api, s, amount, employee=None, values=None, expect=200, as_=None, **extra):
    body = {"employee_id": (employee or s.samrat)["id"], "category_id": s.cat["id"], "amount": amount,
            "tag_id": s.tag, "form_values": values, **extra}
    return (await api.post(f"{WF}/simulate", as_=as_ or s.admin["auth"], json=body, expect=expect)).json()


def route(r):
    """[(approver name, label, reason)] for compact asserts."""
    return [((st["approver"] or {}).get("full_name"), st["label"], st["reason"]) for st in r["steps"]]


# ================================================================ simulator
class TestRoutingSimulator:
    async def test_screen_example_rs_30000_over_budget(self, api, s):
        wf = await setup_screen(api, s)
        r = await simulate(api, s, 30000, values=team_bonding_values(30000, 4))  # budget 4 x 1500 = 6000
        assert route(r) == [
            ("Ram Karki", "Line manager", "Team Bonding events · Up to Rs. 50,000"),
            ("Deepak Shrestha", "Senior manager approval (over budget)", "Rule: Exceeds budget? = Yes"),
            ("Sita Sharma", "Finance verification", "Finance reviewer linked to Ram Karki"),
            (None, "Posted to Tigg", "Posted to Tigg after finance verification"),
        ]
        assert [st["source"] for st in r["steps"]] == ["WORKFLOW", "RULE", "FINANCE", "TIGG"]
        assert [st["kind"] for st in r["steps"]] == ["APPROVAL", "APPROVAL", "FINANCE", "POSTING"]
        assert (r["workflow"]["id"], r["tier"], r["amount"], r["complete"], r["warnings"]) == (wf["id"], 1, 30000, True, [])

    async def test_within_budget_skips_rule(self, api, s):
        await setup_screen(api, s)
        r = await simulate(api, s, 6000, values=team_bonding_values(6000, 4))
        assert [n for n, *_ in route(r)] == ["Ram Karki", "Sita Sharma", None]

    @pytest.mark.parametrize("amount, tier, first", [(50000, 1, "Ram Karki"), (50000.01, 2, "Deepak Shrestha")])
    async def test_tier_boundary(self, api, s, amount, tier, first):
        await setup_screen(api, s)
        r = await simulate(api, s, amount, values=team_bonding_values(amount, 4) | {"attendees": [
            {"name": f"P{i}", "amount": 1} for i in range(40)]})  # 40 x 1500 = 60,000 budget -> not over budget
        assert r["tier"] == tier and route(r)[0][0] == first
        assert r["warnings"] == []

    async def test_same_person_approves_once(self, api, s):
        await setup_screen(api, s)
        r = await simulate(api, s, 80000, values=team_bonding_values(80000, 4))  # tier 2 = Deepak AND over budget = Deepak
        assert route(r)[0] == ("Deepak Shrestha", "Senior manager", "Team Bonding events · Above Rs. 50,000")
        assert [n for n, *_ in route(r)] == ["Deepak Shrestha", "Sita Sharma", None]
        assert r["warnings"] == ["Skipped 'Senior manager approval (over budget)': Deepak Shrestha already approves this claim"]
        assert r["complete"] is True

    async def test_employee_workflow_beats_category_workflow(self, api, s):
        await setup_screen(api, s)
        mine = {"name": "Samrat special", "applies_to": "EMPLOYEE", "employee_id": s.samrat["id"],
                "tiers": [{"approver": person(s.deepak)}]}
        await api.post(WF, as_=s.admin["auth"], json=mine, expect=201)
        r = await simulate(api, s, 1000, values=team_bonding_values(1000, 4))
        assert route(r)[0] == ("Deepak Shrestha", "Senior Manager", "Samrat special · Any amount")  # label from job title
        other = await simulate(api, s, 1000, employee=s.priya, values=team_bonding_values(1000, 4))
        assert other["workflow"]["name"] == "Team Bonding events"

    async def test_no_workflow_goes_to_line_manager(self, api, s):
        await api.put(f"/finance-reviewers/{s.ram['id']}", as_=s.admin["auth"], json={"reviewer_id": s.sita["id"]}, expect=200)
        r = await simulate(api, s, 1000)
        assert r["workflow"] is None and r["tier"] is None
        assert route(r)[0] == ("Ram Karki", "Line manager", "No workflow matches: employee's line manager")
        assert r["steps"][0]["source"] == "DEFAULT" and r["complete"] is True

    async def test_inactive_workflow_is_ignored(self, api, s):
        await api.post(WF, as_=s.admin["auth"], json=team_bonding_workflow(s, is_active=False), expect=201)
        r = await simulate(api, s, 90000)
        assert r["workflow"] is None and route(r)[0][0] == "Ram Karki"

    async def test_missing_manager_and_finance_reviewer(self, api, s):
        await setup_screen(api, s)
        r = await simulate(api, s, 1000, employee=s.loner, values=team_bonding_values(1000, 4))
        assert [n for n, *_ in route(r)] == [None, None, None]
        assert r["complete"] is False
        assert r["warnings"] == [
            "No approver for 'Line manager': No Manager has no active line manager",
            "No finance reviewer: No Manager has no active line manager",
        ]

    async def test_manager_without_finance_link(self, api, s):
        await api.post(WF, as_=s.admin["auth"], json=team_bonding_workflow(s), expect=201)
        r = await simulate(api, s, 1000)
        assert r["steps"][1]["approver"] is None and r["complete"] is False
        assert r["warnings"] == ["No finance reviewer is linked to Ram Karki"]

    async def test_inactive_line_manager(self, api, s):
        await api.patch(f"/users/{s.ram['id']}", json={"is_active": False}, expect=200)
        r = await simulate(api, s, 1000)
        assert r["steps"][0]["approver"] is None and r["complete"] is False
        assert r["warnings"][0] == "Line manager Ram Karki is inactive"

    async def test_no_self_approval(self, api, s):
        own = {"name": "Deepak's claims", "applies_to": "EMPLOYEE", "employee_id": s.deepak["id"],
               "tiers": [{"approver": person(s.deepak)}]}
        await api.post(WF, as_=s.admin["auth"], json=own, expect=201)
        r = await simulate(api, s, 1000, employee=s.deepak)
        assert [st["kind"] for st in r["steps"]] == ["FINANCE", "POSTING"]
        assert r["complete"] is False
        assert "Skipped 'Senior Manager': Deepak Shrestha cannot approve their own claim" in r["warnings"]
        assert "Nobody approves this claim before finance verification" in r["warnings"]

    async def test_claim_amount_rule_on_category_without_form(self, api, s):
        url = f"/expense-categories/{s.travel['id']}/approval-rules"
        rule = {"label": "Director (big travel)", "condition": {"field": "claimAmount", "operator": "gt", "value": 20000},
                "approver": person(s.deepak)}
        await api.put(url, as_=s.admin["auth"], json={"rules": [rule]}, expect=200)
        body = {"employee_id": s.samrat["id"], "category_id": s.travel["id"]}
        small = (await api.post(f"{WF}/simulate", as_=s.admin["auth"], json={**body, "amount": 20000}, expect=200)).json()
        big = (await api.post(f"{WF}/simulate", as_=s.admin["auth"], json={**body, "amount": 25000}, expect=200)).json()
        assert [n for n, *_ in route(small)] == ["Ram Karki", None, None]
        assert route(big)[1] == ("Deepak Shrestha", "Director (big travel)", "Rule: Claim amount > 20000")

    async def test_simulator_input_checks(self, api, s):
        await simulate(api, s, 0, expect=422)
        await simulate(api, s, 100, employee=s.other_mgr, expect=404)  # admin can't route another entity's employee
        await simulate(api, s, 100, employee=s.other_mgr, as_=api.sa, expect=400)  # category not enabled for SACA FSI
        await simulate(api, s, 100, tag_id=s.cat["id"], expect=400)


# ================================================================ workflows
class TestWorkflowCrud:
    async def test_create_get_list_update_delete(self, api, s):
        wf = (await api.post(WF, as_=s.admin["auth"], json=team_bonding_workflow(s), expect=201)).json()
        assert wf["entity_id"] == s.A["id"] and wf["category"] == {"id": s.cat["id"], "name": "Team Bonding"}
        assert [(t["tier"], t["range"], t["approver"]["display"], t["label"]) for t in wf["tiers"]] == [
            (1, "Up to Rs. 50,000", "Employee's line manager", "Line manager"),
            (2, "Above Rs. 50,000", "Deepak Shrestha — Senior Manager", "Senior manager"),
        ]
        assert (await api.get(f"{WF}/{wf['id']}", as_=s.admin["auth"], expect=200)).json() == wf
        assert [w["id"] for w in (await api.get(WF, as_=s.admin["auth"], expect=200)).json()] == [wf["id"]]

        update = team_bonding_workflow(s, name="Team Bonding (3 tiers)")
        update["tiers"].insert(1, {"up_to_amount": 100000, "approver": person(s.ram)})
        new = (await api.put(f"{WF}/{wf['id']}", as_=s.admin["auth"], json=update, expect=200)).json()
        assert new["name"] == "Team Bonding (3 tiers)"
        assert [t["range"] for t in new["tiers"]] == ["Up to Rs. 50,000", "Above Rs. 50,000 up to Rs. 100,000", "Above Rs. 100,000"]
        assert new["tiers"][1]["label"] == "Team Lead"

        await api.delete(f"{WF}/{wf['id']}", as_=s.admin["auth"], expect=204)
        await api.get(f"{WF}/{wf['id']}", as_=s.admin["auth"], expect=404)

    async def test_one_active_workflow_per_target(self, api, s):
        await api.post(WF, as_=s.admin["auth"], json=team_bonding_workflow(s), expect=201)
        r = await api.post(WF, as_=s.admin["auth"], json=team_bonding_workflow(s, name="Copy"), expect=409)
        assert "already has an active workflow: 'Team Bonding events'" in r.json()["error"]["message"]
        draft = (await api.post(WF, as_=s.admin["auth"], json=team_bonding_workflow(s, name="Draft", is_active=False), expect=201)).json()
        await api.put(f"{WF}/{draft['id']}", as_=s.admin["auth"], json=team_bonding_workflow(s, name="Draft"), expect=409)

    @pytest.mark.parametrize("tiers", [
        [],
        [{"up_to_amount": None, "approver": {"type": "LINE_MANAGER"}}, {"up_to_amount": 5, "approver": {"type": "LINE_MANAGER"}}],
        [{"up_to_amount": 500, "approver": {"type": "LINE_MANAGER"}}, {"up_to_amount": 500, "approver": {"type": "LINE_MANAGER"}}],
        [{"up_to_amount": 0, "approver": {"type": "LINE_MANAGER"}}],
        [{"approver": {"type": "USER"}}],
        [{"approver": {"type": "LINE_MANAGER", "user_id": "00000000-0000-0000-0000-000000000001"}}],
    ], ids=["no tiers", "no-limit not last", "not increasing", "zero limit", "user missing", "user on line manager"])
    async def test_invalid_tiers(self, api, s, tiers):
        await api.post(WF, as_=s.admin["auth"], json=team_bonding_workflow(s, tiers=tiers), expect=422)

    async def test_invalid_targets_and_approvers(self, api, s):
        bad = [
            ({"applies_to": "EMPLOYEE", "category_id": s.cat["id"]}, 422),
            ({"category_id": s.travel["id"], "employee_id": s.samrat["id"]}, 422),
            ({"applies_to": "EMPLOYEE", "category_id": None, "employee_id": s.other_mgr["id"]}, 400),
            ({"tiers": [{"approver": person(s.samrat)}]}, 400),  # employees can't approve
            ({"tiers": [{"approver": person(s.other_mgr)}]}, 400),  # other entity
        ]
        for change, code in bad:
            await api.post(WF, as_=s.admin["auth"], json=team_bonding_workflow(s, **change), expect=code)
        other_cat = await api.category("SACA only", [s.B["id"]])
        await api.post(WF, as_=s.admin["auth"], json=team_bonding_workflow(s, category_id=other_cat["id"]), expect=400)

    async def test_permissions_and_entity_scope(self, api, s):
        wf = (await api.post(WF, as_=s.admin["auth"], json=team_bonding_workflow(s), expect=201)).json()
        for who in (s.samrat, s.ram, s.sita):
            await api.get(WF, as_=who["auth"], expect=403)
            await api.post(f"{WF}/simulate", as_=who["auth"], json={}, expect=403)
        await api.get(f"{WF}/{wf['id']}", as_=s.other_admin["auth"], expect=404)
        assert (await api.get(WF, as_=s.other_admin["auth"], expect=200)).json() == []

        await api.post(WF, json=team_bonding_workflow(s, name="SA"), expect=400)  # super admin must pick entity
        body = team_bonding_workflow(s, is_active=False, entity_id=s.A["id"])
        await api.post(WF, json=body, expect=201)
        assert len((await api.get(WF, expect=200)).json()) == 2
        assert len((await api.get(WF, params={"entity_id": s.B["id"]}, expect=200)).json()) == 0
        await api.put(f"{WF}/{wf['id']}", json={**body, "entity_id": s.B["id"]}, expect=400)


# ====================================================== extra approval rules
class TestExtraRules:
    async def test_save_and_read(self, api, s):
        rules = {"rules": [
            {**OVER_BUDGET_RULE, "approver": person(s.deepak)},
            {"label": "Line manager re-check", "condition": {"field": "claimQuarter", "operator": "in", "value": ["Q3", "Q4"]},
             "approver": line_manager(), "is_active": False},
        ]}
        out = (await api.put(s.rules_url, as_=s.admin["auth"], json=rules, expect=200)).json()
        assert [(r["label"], r["condition_text"], r["approver"]["display"], r["is_active"]) for r in out["rules"]] == [
            ("Senior manager approval (over budget)", "Exceeds budget? = Yes", "Deepak Shrestha — Senior Manager", True),
            ("Line manager re-check", "Claim For Quarter is one of Q3, Q4", "Employee's line manager", False),
        ]
        keys = {f["key"] for f in out["available_fields"]}
        assert {"claimAmount", "overBudget", "attendees_count", "expenseItems_total"} <= keys
        assert "teamBondingDetails" not in keys  # sections have no value
        assert (await api.get(s.rules_url, as_=s.admin["auth"], expect=200)).json() == out

        cleared = (await api.put(s.rules_url, as_=s.admin["auth"], json={"rules": []}, expect=200)).json()
        assert cleared["rules"] == []

    async def test_invalid_rules(self, api, s):
        unknown = {"label": "x", "condition": {"field": "nope", "operator": "eq", "value": 1}, "approver": line_manager()}
        r = await api.put(s.rules_url, as_=s.admin["auth"], json={"rules": [unknown]}, expect=400)
        assert "'nope' is not a field" in r.json()["error"]["message"]
        bad_approver = {**OVER_BUDGET_RULE, "approver": person(s.samrat)}
        await api.put(s.rules_url, as_=s.admin["auth"], json={"rules": [bad_approver]}, expect=400)
        await api.put(s.rules_url, as_=s.admin["auth"], json={"rules": [{**OVER_BUDGET_RULE}]}, expect=422)
        await api.get(s.rules_url, as_=s.other_admin["auth"], expect=404)  # category not enabled for SACA FSI
        await api.get(s.rules_url, as_=s.samrat["auth"], expect=403)
        await api.get(s.rules_url, expect=400)  # super admin must pick entity

    async def test_rules_are_per_entity(self, api, s):
        await api.patch(f"/expense-categories/{s.cat['id']}", json={"entity_ids": [s.A["id"], s.B["id"]]}, expect=200)
        await api.put(s.rules_url, as_=s.admin["auth"], json={"rules": [{**OVER_BUDGET_RULE, "approver": person(s.deepak)}]}, expect=200)
        assert (await api.get(s.rules_url, as_=s.other_admin["auth"], expect=200)).json()["rules"] == []

    async def test_rule_on_removed_form_field_is_skipped(self, api, s):
        await setup_screen(api, s)
        trimmed = {**TEAM_BONDING_FORM, "fields": [f for f in TEAM_BONDING_FORM["fields"]
                                                   if f["key"] not in ("overBudget", "overBy", "justification", "supportDocs")]}
        await api.put(f"/expense-categories/{s.cat['id']}/form", json=trimmed, expect=200)
        r = await simulate(api, s, 30000, values=team_bonding_values(30000, 4))
        assert [n for n, *_ in route(r)] == ["Ram Karki", "Sita Sharma", None]
        assert r["warnings"] == [
            "Rule 'Senior manager approval (over budget)' uses 'overBudget', which is no longer on the form; rule skipped"]


# ===================================================== finance reviewer links
class TestFinanceReviewers:
    async def test_link_relink_list_remove(self, api, s):
        url = f"/finance-reviewers/{s.ram['id']}"
        out = (await api.put(url, as_=s.admin["auth"], json={"reviewer_id": s.sita["id"]}, expect=200)).json()
        assert (out["manager"]["full_name"], out["reviewer"]["full_name"]) == ("Ram Karki", "Sita Sharma")
        sita2 = await api.user("Sita Two", "FINANCE", s.A["id"])
        out = (await api.put(url, as_=s.admin["auth"], json={"reviewer_id": sita2["id"]}, expect=200)).json()
        assert out["reviewer"]["full_name"] == "Sita Two"
        listed = (await api.get("/finance-reviewers", as_=s.admin["auth"], expect=200)).json()
        assert [(x["manager"]["full_name"], x["reviewer"]["full_name"]) for x in listed] == [("Ram Karki", "Sita Two")]
        assert (await api.get("/finance-reviewers", as_=s.other_admin["auth"], expect=200)).json() == []

        await api.delete(url, as_=s.admin["auth"], expect=204)
        await api.delete(url, as_=s.admin["auth"], expect=404)

    async def test_invalid_links(self, api, s):
        url = f"/finance-reviewers/{s.ram['id']}"
        await api.put(url, as_=s.admin["auth"], json={"reviewer_id": s.deepak["id"]}, expect=400)  # not FINANCE
        other_fin = await api.user("Other Fin", "FINANCE", s.B["id"])
        await api.put(url, as_=s.admin["auth"], json={"reviewer_id": other_fin["id"]}, expect=400)  # other entity
        await api.put(f"/finance-reviewers/{s.other_mgr['id']}", as_=s.admin["auth"],
                      json={"reviewer_id": s.sita["id"]}, expect=404)  # manager in other entity
        await api.put(url, as_=s.samrat["auth"], json={"reviewer_id": s.sita["id"]}, expect=403)
