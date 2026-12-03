"""
Participants & budgets: categories/tags, budgets, events, claims and the report.

Scenario (hand-calculated numbers)
---------------------------------
Entity FSBC
  Category "Team Bonding" (PER_PERSON)   Outstation trip 2500/person, Team dinner 1700/person, Local outing: no budget
  Category "Offsite"      (PER_EVENT)    Annual trip 10000/event
  E1 Pokhara trip   Outstation  20d ago  Samrat, Priya         claims 6000 + 1000 REJECTED   spent 6000  budget 5000
  E2 Friday dinner  Team dinner 10d ago  Samrat, Priya, Suman  3000 APPROVED + 1500 PARTIAL->900  spent 3900  budget 5100
  E3 Hike           Local outing 5d ago  Suman                 500                            spent 500   no budget
  E4 Annual offsite Annual trip 20d ago  Samrat, Priya, Suman  12000                          spent 12000 budget 10000 (3333.33 pp)
Entity SACA FSI
  Team Bonding: Outstation trip 2000/person
  F1 Chitwan trip   Outstation  10d ago  Anil, Bina            3000                           spent 3000  budget 4000

People
  Samrat / Priya : budget 2500+1700+3333.33 = 7533.33  spent 3000+1300+4000 = 8300  variance -766.67  110.2%
  Suman          : budget 1700+3333.33      = 5033.33  spent 1300+500+4000  = 5800  variance -766.67  115.2%
  Anil / Bina    : budget 2000                         spent 1500                    variance  500     75.0%
"""
import csv
import io
from types import SimpleNamespace

import pytest

from app.modules.expense.models import ClaimStatus
from tests.helpers import auth, days_ago

R = "/reports/participant-budgets"


async def build_scenario(api) -> SimpleNamespace:
    s = SimpleNamespace()
    s.A = await api.entity("FSBC", cost_center="CC-200")
    s.B = await api.entity("SACA FSI", cost_center="CC-300")
    A, B = s.A["id"], s.B["id"]

    s.admin = await api.user("Asha Admin", "SUPER_ADMIN", A)
    s.fin = await api.user("Fina Finance", "FINANCE", A)
    s.fin_b = await api.user("Ben Finance", "FINANCE", B)
    s.mgr = await api.user("Manoj Manager", "MANAGER", A)
    s.mgr_b = await api.user("Mina Manager", "MANAGER", B)
    s.samrat = await api.user("Samrat Shrestha", "EMPLOYEE", A, job_title="Developer")
    s.priya = await api.user("Priya Adhikari", "EMPLOYEE", A)
    s.suman = await api.user("Suman Lama", "EMPLOYEE", A)
    s.anil = await api.user("Anil Karki", "EMPLOYEE", B)
    s.bina = await api.user("Bina Rai", "EMPLOYEE", B)

    s.bonding = await api.category("Team Bonding", [A, B], budget_type="PER_PERSON", tags=[
        {"name": "Outstation trip", "budgets": [{"entity_id": A, "amount": 2500}, {"entity_id": B, "amount": 2000}]},
        {"name": "Team dinner", "budgets": [{"entity_id": A, "amount": 1700}]},
        {"name": "Local outing"},
    ])
    s.offsite = await api.category("Offsite", [A], budget_type="PER_EVENT", tags=[
        {"name": "Annual trip", "budgets": [{"entity_id": A, "amount": 10000}]},
    ])
    s.tag = {t["name"]: t["id"] for c in (s.bonding, s.offsite) for t in c["tags"]}

    M = s.mgr["auth"]
    s.e1 = await api.event(M, "Pokhara trip", s.tag["Outstation trip"], [s.samrat, s.priya], days_ago(20))
    s.e2 = await api.event(M, "Friday dinner", s.tag["Team dinner"], [s.samrat, s.priya, s.suman], days_ago(10))
    s.e3 = await api.event(M, "Hike", s.tag["Local outing"], [s.suman], days_ago(5))
    s.e4 = await api.event(M, "Annual offsite", s.tag["Annual trip"], [s.samrat, s.priya, s.suman], days_ago(20))
    s.f1 = await api.event(s.mgr_b["auth"], "Chitwan trip", s.tag["Outstation trip"], [s.anil, s.bina], days_ago(10))

    async def claim(user, event, amount):
        return (await api.claim(user["auth"], event_id=event["id"], amount=amount)).json()

    s.c1 = await claim(s.samrat, s.e1, 6000)
    rejected = await claim(s.priya, s.e1, 1000)
    approved = await claim(s.samrat, s.e2, 3000)
    partial = await claim(s.priya, s.e2, 1500)
    await claim(s.suman, s.e3, 500)
    await claim(s.suman, s.e4, 12000)
    await claim(s.anil, s.f1, 3000)
    await api.set_claim_status(rejected["id"], ClaimStatus.REJECTED)
    await api.set_claim_status(approved["id"], ClaimStatus.APPROVED)
    await api.set_claim_status(partial["id"], ClaimStatus.PARTIALLY_APPROVED, approved_amount=900)
    return s


@pytest.fixture
async def s(api):
    return await build_scenario(api)


def by(rows: list[dict], key: str) -> dict:
    return {r[key] if not isinstance(r[key], dict) else r[key]["name"]: r for r in rows}


# =============================================================== the report
class TestSummary:
    async def test_totals_all_entities(self, api, s):
        t = (await api.get(f"{R}/summary", expect=200)).json()["totals"]
        assert t == {"events": 5, "events_with_budget": 4, "people": 5, "people_over_budget": 3,
                     "budget": 24100.0, "spent": 25400.0, "variance": -1300.0, "usage_pct": 105.4}

    async def test_entity_cards(self, api, s):
        cards = by((await api.get(f"{R}/summary", expect=200)).json()["entities"], "entity")
        assert list(cards) == ["FSBC", "SACA FSI"]
        assert cards["FSBC"] | {"entity": None} == {"entity": None, "events": 4, "people": 3, "budget": 20100.0,
                                                   "spent": 22400.0, "variance": -2300.0, "usage_pct": 111.4}
        assert cards["SACA FSI"]["usage_pct"] == 75.0 and cards["SACA FSI"]["variance"] == 1000.0

    async def test_finance_sees_only_own_entity(self, api, s):
        body = (await api.get(f"{R}/summary", as_=s.fin["auth"], expect=200)).json()
        assert [c["entity"]["name"] for c in body["entities"]] == ["FSBC"]
        assert body["totals"]["events"] == 4 and body["totals"]["people"] == 3

    async def test_empty_report(self, api):
        t = (await api.get(f"{R}/summary", expect=200)).json()
        assert t["entities"] == [] and t["totals"] == {
            "events": 0, "events_with_budget": 0, "people": 0, "people_over_budget": 0,
            "budget": None, "spent": 0.0, "variance": None, "usage_pct": None}


class TestPeople:
    async def test_rows(self, api, s):
        rows = by((await api.get(f"{R}/people", expect=200)).json()["items"], "full_name")
        assert set(rows) == {"Samrat Shrestha", "Priya Adhikari", "Suman Lama", "Anil Karki", "Bina Rai"}
        samrat = rows["Samrat Shrestha"]
        assert samrat["events"] == 3 and samrat["budget"] == 7533.33 and samrat["spent"] == 8300.0
        assert samrat["variance"] == -766.67 and samrat["usage_pct"] == 110.2 and samrat["over_budget"] is True
        assert set(samrat["tags"]) == {"Outstation trip", "Team dinner", "Annual trip"}
        assert samrat["entity"]["name"] == "FSBC" and samrat["job_title"] == "Developer"
        suman = rows["Suman Lama"]
        assert (suman["budget"], suman["spent"], suman["usage_pct"]) == (5033.33, 5800.0, 115.2)
        anil = rows["Anil Karki"]
        assert (anil["budget"], anil["spent"], anil["variance"], anil["over_budget"]) == (2000.0, 1500.0, 500.0, False)

    @pytest.mark.parametrize("sort,order,expected", [
        ("usage", "desc", ["Suman Lama", "Priya Adhikari", "Samrat Shrestha", "Anil Karki", "Bina Rai"]),
        ("usage", "asc", ["Anil Karki", "Bina Rai", "Priya Adhikari", "Samrat Shrestha", "Suman Lama"]),
        ("name", "asc", ["Anil Karki", "Bina Rai", "Priya Adhikari", "Samrat Shrestha", "Suman Lama"]),
        ("name", "desc", ["Suman Lama", "Samrat Shrestha", "Priya Adhikari", "Bina Rai", "Anil Karki"]),
        ("spent", "desc", ["Priya Adhikari", "Samrat Shrestha", "Suman Lama", "Anil Karki", "Bina Rai"]),
        ("budget", "desc", ["Priya Adhikari", "Samrat Shrestha", "Suman Lama", "Anil Karki", "Bina Rai"]),
        ("variance", "asc", ["Priya Adhikari", "Samrat Shrestha", "Suman Lama", "Anil Karki", "Bina Rai"]),
        ("events", "desc", ["Priya Adhikari", "Samrat Shrestha", "Suman Lama", "Anil Karki", "Bina Rai"]),
    ])
    async def test_sorting(self, api, s, sort, order, expected):
        items = (await api.get(f"{R}/people", params={"sort": sort, "order": order}, expect=200)).json()["items"]
        assert [r["full_name"] for r in items] == expected

    async def test_paging(self, api, s):
        page2 = (await api.get(f"{R}/people", params={"sort": "name", "order": "asc", "page": 2, "page_size": 2}, expect=200)).json()
        assert [r["full_name"] for r in page2["items"]] == ["Priya Adhikari", "Samrat Shrestha"]
        assert (page2["total"], page2["pages"], page2["page"]) == (5, 3, 2)
        beyond = (await api.get(f"{R}/people", params={"page": 9}, expect=200)).json()
        assert beyond["items"] == [] and beyond["total"] == 5

    async def test_search_by_event_name_limits_totals_to_that_event(self, api, s):
        rows = by((await api.get(f"{R}/people", params={"search": "pokhara"}, expect=200)).json()["items"], "full_name")
        assert set(rows) == {"Samrat Shrestha", "Priya Adhikari"}
        assert rows["Samrat Shrestha"]["spent"] == 3000.0 and rows["Samrat Shrestha"]["budget"] == 2500.0

    async def test_search_by_person_keeps_all_their_events(self, api, s):
        items = (await api.get(f"{R}/people", params={"search": "SUMAN"}, expect=200)).json()["items"]
        assert [(r["full_name"], r["events"], r["spent"]) for r in items] == [("Suman Lama", 3, 5800.0)]

    async def test_rows_without_budget_sort_last(self, api, s):
        lone = await api.user("Zara Solo", "EMPLOYEE", s.A["id"])
        await api.event(s.mgr["auth"], "Walk", s.tag["Local outing"], [lone])
        items = (await api.get(f"{R}/people", params={"sort": "usage", "order": "asc"}, expect=200)).json()["items"]
        assert items[-1]["full_name"] == "Zara Solo" and items[-1]["budget"] is None and items[-1]["usage_pct"] is None

    @pytest.mark.parametrize("params", [{"sort": "bogus"}, {"order": "up"}, {"page": 0}, {"page_size": 101}])
    async def test_bad_params(self, api, s, params):
        await api.get(f"{R}/people", params=params, expect=422)


class TestPersonDetail:
    async def test_events_breakdown(self, api, s):
        body = (await api.get(f"{R}/people/{s.samrat['id']}", expect=200)).json()
        assert body["person"]["spent"] == 8300.0
        events = by(body["events"], "name")
        assert set(events) == {"Pokhara trip", "Friday dinner", "Annual offsite"}
        assert (events["Pokhara trip"]["budget"], events["Pokhara trip"]["spent"]) == (2500.0, 3000.0)
        assert (events["Friday dinner"]["budget"], events["Friday dinner"]["spent"]) == (1700.0, 1300.0)
        assert (events["Annual offsite"]["budget"], events["Annual offsite"]["spent"]) == (3333.33, 4000.0)
        assert events["Annual offsite"]["participants"] == 3
        assert [e["start_date"] for e in body["events"]] == sorted((e["start_date"] for e in body["events"]), reverse=True)

    async def test_unknown_person(self, api, s):
        await api.get(f"{R}/people/{s.admin['id']}", expect=404)  # exists, attended nothing

    async def test_other_entity_person_hidden_from_finance(self, api, s):
        await api.get(f"{R}/people/{s.anil['id']}", as_=s.fin["auth"], expect=404)
        await api.get(f"{R}/people/{s.anil['id']}", as_=s.fin_b["auth"], expect=200)


class TestEventsView:
    async def test_rows(self, api, s):
        rows = by((await api.get(f"{R}/events", expect=200)).json(), "name")
        assert len(rows) == 5
        e1, e2, e3, e4 = rows["Pokhara trip"], rows["Friday dinner"], rows["Hike"], rows["Annual offsite"]
        assert (e1["spent"], e1["budget"], e1["per_person_budget"], e1["variance"]) == (6000.0, 5000.0, 2500.0, -1000.0)
        assert (e2["spent"], e2["per_person_spent"], e2["participants"]) == (3900.0, 1300.0, 3)  # rejected + partial handled
        assert (e3["budget"], e3["variance"], e3["usage_pct"], e3["per_person_budget"]) == (None, None, None, None)
        assert (e4["budget"], e4["per_person_budget"], e4["per_person_spent"], e4["usage_pct"]) == (10000.0, 3333.33, 4000.0, 120.0)
        assert e4["category"]["name"] == "Offsite" and e4["tag"]["name"] == "Annual trip" and e4["entity"]["name"] == "FSBC"

    async def test_rejecting_a_claim_removes_its_spend(self, api, s):
        await api.set_claim_status(s.c1["id"], ClaimStatus.REJECTED)
        rows = by((await api.get(f"{R}/events", expect=200)).json(), "name")
        assert rows["Pokhara trip"]["spent"] == 0.0 and rows["Pokhara trip"]["usage_pct"] == 0.0

    async def test_cancelled_event_excluded(self, api, s):
        await api.patch(f"/events/{s.e3['id']}", as_=s.mgr["auth"], json={"is_active": False}, expect=200)
        names = {r["name"] for r in (await api.get(f"{R}/events", expect=200)).json()}
        assert "Hike" not in names and len(names) == 4

    async def test_event_with_no_participants(self, api, s):
        empty = await api.event(s.mgr["auth"], "Empty event", s.tag["Team dinner"], [])
        row = by((await api.get(f"{R}/events", expect=200)).json(), "name")["Empty event"]
        assert (row["participants"], row["budget"], row["per_person_spent"]) == (0, 0.0, 0.0)
        assert empty["participant_count"] == 0


class TestCategoriesView:
    async def test_grouping(self, api, s):
        groups = by((await api.get(f"{R}/categories", expect=200)).json(), "category")
        assert list(groups) == ["Offsite", "Team Bonding"]
        tb = groups["Team Bonding"]
        assert (tb["events"], tb["people"], tb["budget"], tb["spent"]) == (4, 5, 14100.0, 13400.0)
        tags = by(tb["tags"], "tag")
        assert list(tags) == ["Local outing", "Outstation trip", "Team dinner"]
        assert (tags["Outstation trip"]["events"], tags["Outstation trip"]["people"], tags["Outstation trip"]["budget"],
                tags["Outstation trip"]["spent"], tags["Outstation trip"]["usage_pct"]) == (2, 4, 9000.0, 9000.0, 100.0)
        assert tags["Local outing"]["budget"] is None and tags["Local outing"]["spent"] == 500.0
        off = groups["Offsite"]
        assert (off["events"], off["people"], off["budget"], off["spent"], off["variance"]) == (1, 3, 10000.0, 12000.0, -2000.0)


class TestFilters:
    async def totals(self, api, **params):
        return (await api.get(f"{R}/summary", params=params, expect=200)).json()["totals"]

    async def test_entity(self, api, s):
        t = await self.totals(api, entity_id=s.B["id"])
        assert (t["events"], t["people"], t["spent"]) == (1, 2, 3000.0)

    async def test_category(self, api, s):
        t = await self.totals(api, category_id=s.offsite["id"])
        assert (t["events"], t["spent"], t["budget"]) == (1, 12000.0, 10000.0)

    async def test_tag(self, api, s):
        t = await self.totals(api, tag_id=s.tag["Outstation trip"])
        assert (t["events"], t["people"], t["spent"]) == (2, 4, 9000.0)

    async def test_date_range(self, api, s):
        recent = await self.totals(api, date_from=days_ago(12))
        assert (recent["events"], recent["spent"]) == (3, 7400.0)  # Friday dinner, Hike, Chitwan
        older = await self.totals(api, date_to=days_ago(15))
        assert (older["events"], older["spent"]) == (2, 18000.0)  # Pokhara, Annual offsite
        assert (await self.totals(api, date_from=days_ago(12), date_to=days_ago(8)))["events"] == 2

    async def test_combined_and_blank_search(self, api, s):
        t = await self.totals(api, entity_id=s.A["id"], tag_id=s.tag["Outstation trip"], search="  ")
        assert (t["events"], t["spent"]) == (1, 6000.0)

    async def test_finance_cannot_filter_other_entity(self, api, s):
        await api.get(f"{R}/summary", as_=s.fin["auth"], params={"entity_id": s.B["id"]}, expect=404)
        await api.get(f"{R}/summary", as_=s.fin["auth"], params={"entity_id": s.A["id"]}, expect=200)


class TestBudgetChangesFlowIntoReport:
    async def test_switch_category_to_no_budget(self, api, s):
        await api.patch(f"/expense-categories/{s.bonding['id']}", json={"budget_type": "NONE"}, expect=200)
        rows = by((await api.get(f"{R}/people", expect=200)).json()["items"], "full_name")
        assert rows["Samrat Shrestha"]["budget"] == 3333.33  # only the Offsite (PER_EVENT) budget remains
        assert rows["Anil Karki"]["budget"] is None and rows["Anil Karki"]["over_budget"] is False

    async def test_switch_per_person_to_per_event(self, api, s):
        await api.patch(f"/expense-categories/{s.bonding['id']}", json={"budget_type": "PER_EVENT"}, expect=200)
        e1 = by((await api.get(f"{R}/events", expect=200)).json(), "name")["Pokhara trip"]
        assert (e1["budget"], e1["per_person_budget"]) == (2500.0, 1250.0)

    async def test_update_and_delete_budget(self, api, s):
        budgets = (await api.get("/budgets", as_=s.fin["auth"], expect=200)).json()
        dinner = next(b for b in budgets if b["tag"]["name"] == "Team dinner")
        await api.put("/budgets", as_=s.fin["auth"], json={"tag_id": s.tag["Team dinner"], "amount": 2000}, expect=200)
        assert by((await api.get(f"{R}/events", expect=200)).json(), "name")["Friday dinner"]["budget"] == 6000.0
        await api.delete(f"/budgets/{dinner['id']}", as_=s.fin["auth"], expect=204)
        assert by((await api.get(f"{R}/events", expect=200)).json(), "name")["Friday dinner"]["budget"] is None


class TestExport:
    @staticmethod
    def parse(text: str) -> list[list[str]]:
        assert text.startswith("﻿")  # BOM for Excel
        return list(csv.reader(io.StringIO(text.lstrip("﻿"))))

    async def test_people_csv(self, api, s):
        r = await api.get(f"{R}/export", expect=200)
        assert r.headers["content-type"].startswith("text/csv")
        assert r.headers["content-disposition"].startswith('attachment; filename="participants-budgets-people-')
        rows = self.parse(r.text)
        assert rows[0] == ["Person", "Email", "Job title", "Entity", "Events", "Tags", "Budget", "Spent", "Variance", "Use of budget"]
        assert len(rows) == 6
        samrat = next(row for row in rows if row[0] == "Samrat Shrestha")
        assert samrat[3:5] == ["FSBC", "3"] and samrat[6:] == ["7533.33", "8300.00", "-766.67", "110.2%"]

    async def test_events_and_categories_csv(self, api, s):
        events = self.parse((await api.get(f"{R}/export", params={"view": "events"}, expect=200)).text)
        assert events[0][0] == "Event" and len(events) == 6
        hike = next(row for row in events if row[0] == "Hike")
        assert hike[7:9] == ["", ""]  # no budget -> empty cells
        cats = self.parse((await api.get(f"{R}/export", params={"view": "categories"}, expect=200)).text)
        assert cats[0] == ["Category", "Tag", "Events", "People", "Budget", "Spent", "Variance", "Use of budget"]
        assert len(cats) == 5  # 4 tags with events + header

    async def test_respects_filters(self, api, s):
        rows = self.parse((await api.get(f"{R}/export", params={"entity_id": s.B["id"]}, expect=200)).text)
        assert {r[0] for r in rows[1:]} == {"Anil Karki", "Bina Rai"}

    async def test_spreadsheet_formula_injection_neutralised(self, api, s):
        await api.event(s.mgr["auth"], '=HYPERLINK("http://evil","x")', s.tag["Team dinner"], [s.samrat])
        rows = self.parse((await api.get(f"{R}/export", params={"view": "events"}, expect=200)).text)
        assert any(r[0] == "'=HYPERLINK(\"http://evil\",\"x\")" for r in rows)

    async def test_bad_view(self, api, s):
        await api.get(f"{R}/export", params={"view": "secret"}, expect=422)


class TestReportAccess:
    ENDPOINTS = ["/summary", "/people", "/people/{person}", "/events", "/categories", "/export"]

    @pytest.mark.parametrize("path", ENDPOINTS)
    @pytest.mark.parametrize("who,status", [("sa", 200), ("admin", 200), ("fin", 200), ("mgr", 403), ("samrat", 403), (None, 401)])
    async def test_role_matrix(self, api, s, path, who, status):
        headers = {} if who is None else (api.sa if who == "sa" else getattr(s, who)["auth"])
        await api.get(R + path.format(person=s.samrat["id"]), as_=headers, expect=status)

    async def test_user_without_entity_is_refused(self, api, s, client):
        from app.modules.auth.models import Role, User
        from app.shared.database import SessionLocal

        async with SessionLocal() as db:
            orphan = User(email="orphan@claimflow-tests.com", username="orphan", full_name="Orphan",
                          hashed_password="x", role=Role.FINANCE)
            db.add(orphan)
            await db.commit()
        await api.get(f"{R}/summary", as_=auth(orphan.id, "FINANCE"), expect=403)


# ======================================================= data behind the report
class TestBudgetsApi:
    async def test_list_scoped_to_entity(self, api, s):
        a = (await api.get("/budgets", as_=s.fin["auth"], expect=200)).json()
        assert {(b["tag"]["name"], b["amount"], b["budget_type"]) for b in a} == {
            ("Outstation trip", 2500.0, "PER_PERSON"), ("Team dinner", 1700.0, "PER_PERSON"), ("Annual trip", 10000.0, "PER_EVENT")}
        b = (await api.get("/budgets", as_=s.fin_b["auth"], expect=200)).json()
        assert [(x["tag"]["name"], x["amount"]) for x in b] == [("Outstation trip", 2000.0)]
        assert len((await api.get("/budgets", expect=200)).json()) == 4
        filtered = (await api.get("/budgets", params={"category_id": s.offsite["id"]}, expect=200)).json()
        assert [x["tag"]["name"] for x in filtered] == ["Annual trip"]

    async def test_upsert_updates_same_row(self, api, s):
        first = (await api.put("/budgets", as_=s.fin["auth"], json={"tag_id": s.tag["Local outing"], "amount": 800}, expect=200)).json()
        again = (await api.put("/budgets", as_=s.fin["auth"], json={"tag_id": s.tag["Local outing"], "amount": 900}, expect=200)).json()
        assert first["id"] == again["id"] and again["amount"] == 900.0

    async def test_super_admin_must_name_entity(self, api, s):
        await api.put("/budgets", json={"tag_id": s.tag["Local outing"], "amount": 1}, expect=400)
        await api.put("/budgets", json={"tag_id": s.tag["Local outing"], "amount": 1, "entity_id": s.B["id"]}, expect=200)

    @pytest.mark.parametrize("body,status", [
        ({"amount": -1}, 422), ({"amount": 1.234}, 422), ({"amount": "abc"}, 422),
    ])
    async def test_invalid_amounts(self, api, s, body, status):
        await api.put("/budgets", as_=s.fin["auth"], json={"tag_id": s.tag["Local outing"], **body}, expect=status)

    async def test_rules(self, api, s):
        none_cat = await api.category("Snacks", [s.A["id"]], tags=[{"name": "Tea"}])
        await api.put("/budgets", as_=s.fin["auth"], json={"tag_id": none_cat["tags"][0]["id"], "amount": 5}, expect=400)
        # Offsite is not enabled for SACA FSI
        await api.put("/budgets", as_=s.fin_b["auth"], json={"tag_id": s.tag["Annual trip"], "amount": 5}, expect=400)
        await api.put("/budgets", as_=s.mgr["auth"], json={"tag_id": s.tag["Local outing"], "amount": 5}, expect=403)
        await api.get("/budgets", as_=s.samrat["auth"], expect=403)
        await api.put("/budgets", as_=s.fin["auth"], json={"tag_id": s.tag["Local outing"], "amount": 5, "entity_id": s.B["id"]}, expect=404)

    async def test_delete_scoped(self, api, s):
        b_budget = (await api.get("/budgets", as_=s.fin_b["auth"], expect=200)).json()[0]
        await api.delete(f"/budgets/{b_budget['id']}", as_=s.fin["auth"], expect=404)
        await api.delete(f"/budgets/{b_budget['id']}", as_=s.fin_b["auth"], expect=204)
        await api.delete(f"/budgets/{b_budget['id']}", as_=s.fin_b["auth"], expect=404)


class TestEventsApi:
    async def test_create_rules(self, api, s):
        tag, M = s.tag["Team dinner"], s.mgr["auth"]
        await api.post("/events", as_=s.samrat["auth"], json={"name": "x", "tag_id": tag, "start_date": days_ago(0)}, expect=403)
        await api.post("/events", as_=M, json={"name": "x", "tag_id": tag, "start_date": days_ago(0), "participant_ids": [s.anil["id"]]}, expect=400)
        await api.post("/events", as_=M, json={"name": "x", "tag_id": tag, "start_date": days_ago(0), "end_date": days_ago(1)}, expect=422)
        await api.post("/events", as_=s.mgr_b["auth"], json={"name": "x", "tag_id": s.tag["Annual trip"], "start_date": days_ago(0)}, expect=404)
        await api.post("/events", json={"name": "x", "tag_id": tag, "start_date": days_ago(0)}, expect=400)  # SA needs entity
        ok = await api.event(M, "Dup people", tag, [s.samrat, s.samrat, s.priya])
        assert ok["participant_count"] == 2 and ok["created_by"]["name"] == "Manoj Manager"

    async def test_inactive_user_cannot_join(self, api, s):
        await api.patch(f"/users/{s.priya['id']}", as_=s.admin["auth"], json={"is_active": False}, expect=200)
        await api.post("/events", as_=s.mgr["auth"], json={"name": "x", "tag_id": s.tag["Team dinner"],
                                                           "start_date": days_ago(0), "participant_ids": [s.priya["id"]]}, expect=400)

    async def test_listing_and_filters(self, api, s):
        all_a = (await api.get("/events", as_=s.fin["auth"], expect=200)).json()
        assert all_a["total"] == 4
        assert (await api.get("/events", as_=s.samrat["auth"], expect=200)).json()["total"] == 3  # only events he attends
        assert (await api.get("/events", as_=s.fin["auth"], params={"category_id": s.offsite["id"]}, expect=200)).json()["total"] == 1
        assert (await api.get("/events", as_=s.fin["auth"], params={"tag_id": s.tag["Team dinner"]}, expect=200)).json()["total"] == 1
        assert (await api.get("/events", as_=s.fin["auth"], params={"search": "trip"}, expect=200)).json()["total"] == 1
        assert (await api.get("/events", expect=200)).json()["total"] == 5
        await api.get("/events", as_=s.fin["auth"], params={"entity_id": s.B["id"]}, expect=404)

    async def test_detail_visibility(self, api, s):
        detail = (await api.get(f"/events/{s.e2['id']}", as_=s.suman["auth"], expect=200)).json()
        assert [p["full_name"] for p in detail["participants"]] == ["Priya Adhikari", "Samrat Shrestha", "Suman Lama"]
        await api.get(f"/events/{s.e1['id']}", as_=s.suman["auth"], expect=404)
        await api.get(f"/events/{s.f1['id']}", as_=s.fin["auth"], expect=404)

    async def test_edit_permissions(self, api, s):
        other_mgr = await api.user("Other Manager", "MANAGER", s.A["id"])
        await api.patch(f"/events/{s.e3['id']}", as_=other_mgr["auth"], json={"name": "Nope"}, expect=403)
        await api.patch(f"/events/{s.e3['id']}", as_=s.admin["auth"], json={"name": "Hike 2"}, expect=200)
        await api.patch(f"/events/{s.e3['id']}", as_=s.mgr["auth"], json={"end_date": days_ago(10)}, expect=400)

    async def test_participants_replace(self, api, s):
        body = (await api.put(f"/events/{s.e3['id']}/participants", as_=s.mgr["auth"],
                              json={"user_ids": [s.samrat["id"], s.priya["id"]]}, expect=200)).json()
        assert {p["full_name"] for p in body["participants"]} == {"Samrat Shrestha", "Priya Adhikari"}
        rows = by((await api.get(f"{R}/people", params={"search": "hike"}, expect=200)).json()["items"], "full_name")
        assert set(rows) == {"Samrat Shrestha", "Priya Adhikari"} and rows["Samrat Shrestha"]["spent"] == 250.0

    async def test_tag_locked_once_claims_exist(self, api, s):
        await api.patch(f"/events/{s.e1['id']}", as_=s.mgr["auth"], json={"tag_id": s.tag["Team dinner"]}, expect=409)
        fresh = await api.event(s.mgr["auth"], "Fresh", s.tag["Team dinner"], [s.samrat])
        await api.patch(f"/events/{fresh['id']}", as_=s.mgr["auth"], json={"tag_id": s.tag["Local outing"]}, expect=200)


class TestClaimsApi:
    async def test_event_claim_rules(self, api, s):
        r = await api.claim(s.samrat["auth"], event_id=s.e2["id"], amount=10)
        assert r.json()["tag_id"] == s.tag["Team dinner"] and r.json()["category_id"] == s.bonding["id"]
        await api.claim(s.anil["auth"], expect=404, event_id=s.e2["id"], amount=10)  # other entity
        await api.claim(s.suman["auth"], expect=403, event_id=s.e1["id"], amount=10)  # not a participant
        await api.claim(s.mgr["auth"], event_id=s.e1["id"], amount=10)  # organiser may claim
        await api.claim(s.samrat["auth"], expect=400, event_id=s.e2["id"], tag_id=s.tag["Local outing"], amount=10)

    async def test_business_rules(self, api, s):
        base = {"event_id": s.e2["id"], "amount": 10}
        await api.claim(s.samrat["auth"], expect=400, expense_date=days_ago(-1), **base)
        await api.claim(s.samrat["auth"], expect=400, expense_date=days_ago(31), **base)
        await api.claim(s.samrat["auth"], expense_date=days_ago(30), **base)
        await api.put("/business-rules", as_=s.admin["auth"], params={"entity_id": s.A["id"]}, json={
            "claim_within_days": None, "block_future_dates": False,
            "allow_partial_approval": True, "require_comment_for_partial_revision_reject": True}, expect=200)
        await api.claim(s.samrat["auth"], expense_date=days_ago(400), **base)
        await api.claim(s.samrat["auth"], expense_date=days_ago(-3), **base)

    @pytest.mark.parametrize("amount", [0, -5, 1.234])
    async def test_invalid_amount(self, api, s, amount):
        await api.claim(s.samrat["auth"], expect=422, event_id=s.e2["id"], amount=amount)

    async def test_mine_and_detail_access(self, api, s):
        mine = (await api.get("/claims/mine", as_=s.samrat["auth"], expect=200)).json()
        assert mine["total"] == 2
        rejected = (await api.get("/claims/mine", as_=s.priya["auth"], params={"status": "REJECTED"}, expect=200)).json()
        assert rejected["total"] == 1 and rejected["items"][0]["amount"] == 1000.0
        cid = s.c1["id"]
        await api.get(f"/claims/{cid}", as_=s.samrat["auth"], expect=200)
        await api.get(f"/claims/{cid}", as_=s.fin["auth"], expect=200)
        await api.get(f"/claims/{cid}", as_=s.priya["auth"], expect=404)
        await api.get(f"/claims/{cid}", as_=s.mgr["auth"], expect=404)
        await api.get(f"/claims/{cid}", as_=s.fin_b["auth"], expect=404)
