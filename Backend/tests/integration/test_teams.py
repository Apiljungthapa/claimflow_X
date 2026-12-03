"""
Teams (super admin).

  FSBC:     Ram Karki (manager), Deepak (manager), Samrat, Priya, Asha (employees), Sita (finance)
  SACA FSI: Hari Gurung (manager), Nabin (employee)
"""
import uuid
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import update

from app.modules.expense.models import ClaimStatus, ExpenseClaim
from app.modules.teams.models import TeamMember
from app.shared.database import SessionLocal

T = "/teams"


@pytest.fixture
async def s(api):
    s = SimpleNamespace()
    s.A = await api.entity("FSBC", cost_center="CC-200")
    s.B = await api.entity("SACA FSI")
    A, B = s.A["id"], s.B["id"]
    s.ram = await api.user("Ram Karki", "MANAGER", A, job_title="Sales Manager")
    s.deepak = await api.user("Deepak Shrestha", "MANAGER", A, job_title="Senior Manager")
    s.samrat = await api.user("Samrat Shrestha", "EMPLOYEE", A, reporting_manager_id=s.ram["id"])
    s.priya = await api.user("Priya Adhikari", "EMPLOYEE", A, reporting_manager_id=s.ram["id"])
    s.asha = await api.user("Asha Tamang", "EMPLOYEE", A)
    s.sita = await api.user("Sita Sharma", "FINANCE", A)
    s.hari = await api.user("Hari Gurung", "MANAGER", B, job_title="IT Head")
    s.nabin = await api.user("Nabin Magar", "EMPLOYEE", B, reporting_manager_id=s.hari["id"])
    return s


def team_body(s, **extra):
    return {"entity_id": s.A["id"], "name": "Sales Team", "lead_id": s.ram["id"], "cost_center": None,
            "member_ids": [s.ram["id"], s.samrat["id"], s.priya["id"]], **extra}


async def create(api, s, **extra):
    return (await api.post(T, json=team_body(s, **extra), expect=201)).json()


async def backdate(team_id: str, days: int) -> None:
    async with SessionLocal() as db:
        await db.execute(update(TeamMember).where(TeamMember.team_id == uuid.UUID(team_id))
                         .values(joined_on=date.today() - timedelta(days=days)))
        await db.commit()


def names(people):
    return [p["user"]["full_name"] if "user" in p else p["full_name"] for p in people]


class TestCrud:
    async def test_create_and_read(self, api, s):
        t = await create(api, s)
        assert (t["name"], t["entity"]["name"], t["lead"]["full_name"], t["member_count"]) == ("Sales Team", "FSBC", "Ram Karki", 3)
        assert t["effective_cost_center"] == "CC-200"  # entity default
        assert names(t["members"]) == ["Priya Adhikari", "Ram Karki", "Samrat Shrestha"]
        assert [m["is_lead"] for m in t["members"]] == [False, True, False]
        assert t["members"][0]["joined_on"] == date.today().isoformat()
        assert t["usage"] == {"claims": 0, "spent": 0} and t["past_members"] == []
        assert (await api.get(f"{T}/{t['id']}", expect=200)).json() == t

    async def test_list_filters_and_search(self, api, s):
        sales = await create(api, s)
        await create(api, s, name="Content Team", lead_id=s.deepak["id"], member_ids=[s.asha["id"]], cost_center="CC-100")
        await api.post(T, json={"entity_id": s.B["id"], "name": "IT Team", "member_ids": [s.nabin["id"]]}, expect=201)

        rows = (await api.get(T, expect=200)).json()
        assert [(r["entity"]["name"], r["name"]) for r in rows] == [("FSBC", "Content Team"), ("FSBC", "Sales Team"), ("SACA FSI", "IT Team")]
        assert names(rows[1]["members_preview"]) == ["Priya Adhikari", "Ram Karki", "Samrat Shrestha"]
        assert rows[0]["effective_cost_center"] == "CC-100"

        assert [r["name"] for r in (await api.get(T, params={"entity_id": s.B["id"]}, expect=200)).json()] == ["IT Team"]
        for q, expected in [("sales", ["Sales Team"]), ("deepak", ["Content Team"]), ("priya", ["Sales Team"]), ("zzz", [])]:
            assert [r["name"] for r in (await api.get(T, params={"search": q}, expect=200)).json()] == expected
        mine = (await api.get(T, params={"member_id": s.samrat["id"]}, expect=200)).json()
        assert [r["id"] for r in mine] == [sales["id"]]

    async def test_overview(self, api, s):
        await create(api, s)
        await create(api, s, name="Hidden", lead_id=None, member_ids=[s.asha["id"]], is_active=False)
        o = (await api.get(f"{T}/overview", expect=200)).json()
        assert o["total"] == 2
        assert [(e["entity"]["name"], e["teams"]) for e in o["entities"]] == [("FSBC", 2), ("SACA FSI", 0)]
        # Asha is only in a hidden team, Nabin is in none; managers are not listed
        assert names(o["employees_without_team"]) == ["Asha Tamang", "Nabin Magar"]
        a = (await api.get(f"{T}/overview", params={"entity_id": s.A["id"]}, expect=200)).json()
        assert names(a["employees_without_team"]) == ["Asha Tamang"]

    async def test_toggle_and_delete(self, api, s):
        t = await create(api, s)
        assert (await api.patch(f"{T}/{t['id']}", json={"is_active": False}, expect=200)).json()["is_active"] is False
        await api.delete(f"{T}/{t['id']}", expect=204)
        await api.get(f"{T}/{t['id']}", expect=404)


class TestMembers:
    async def test_save_adds_and_ends_memberships(self, api, s):
        t = await create(api, s)
        await backdate(t["id"], 30)
        body = team_body(s, name="Sales", member_ids=[s.ram["id"], s.priya["id"], s.asha["id"]])
        t2 = (await api.put(f"{T}/{t['id']}", json=body, expect=200)).json()
        assert t2["name"] == "Sales" and names(t2["members"]) == ["Asha Tamang", "Priya Adhikari", "Ram Karki"]
        assert [(p["user"]["full_name"], p["left_on"]) for p in t2["past_members"]] == [("Samrat Shrestha", date.today().isoformat())]

        # re-adding a past member starts a new period; the old one stays in history
        body["member_ids"].append(s.samrat["id"])
        t3 = (await api.put(f"{T}/{t['id']}", json=body, expect=200)).json()
        assert t3["member_count"] == 4 and len(t3["past_members"]) == 1

    async def test_added_and_removed_same_day_leaves_no_history(self, api, s):
        t = await create(api, s)
        t2 = (await api.put(f"{T}/{t['id']}", json=team_body(s, member_ids=[s.ram["id"]]), expect=200)).json()
        assert names(t2["members"]) == ["Ram Karki"] and t2["past_members"] == []

    async def test_other_teams_shown(self, api, s):
        sales = await create(api, s)
        await create(api, s, name="Football", lead_id=None, member_ids=[s.samrat["id"]])
        t = (await api.get(f"{T}/{sales['id']}", expect=200)).json()
        assert {m["user"]["full_name"]: [x["name"] for x in m["other_teams"]] for m in t["members"]} == {
            "Priya Adhikari": [], "Ram Karki": [], "Samrat Shrestha": ["Football"]}

    async def test_eligible_people(self, api, s):
        t = await create(api, s)
        people = (await api.get(f"{T}/eligible-people", params={"entity_id": s.A["id"], "team_id": t["id"]}, expect=200)).json()
        assert names(people) == ["Asha Tamang", "Deepak Shrestha"]  # no finance, no other entity, no current members
        everyone = (await api.get(f"{T}/eligible-people", params={"entity_id": s.A["id"]}, expect=200)).json()
        assert {p["user"]["full_name"]: [x["name"] for x in p["teams"]] for p in everyone}["Samrat Shrestha"] == ["Sales Team"]
        found = (await api.get(f"{T}/eligible-people", params={"entity_id": s.A["id"], "search": "senior"}, expect=200)).json()
        assert names(found) == ["Deepak Shrestha"]

    async def test_match_people(self, api, s):
        t = await create(api, s)
        await api.user("Asha Tamang", "MANAGER", s.A["id"])  # a second "Asha Tamang"
        text = f"{s.deepak['email'].upper()}\nPriya Adhikari, asha tamang;  nobody@x.com\n{s.nabin['email']}\n{s.sita['email']}"
        r = (await api.post(f"{T}/match-people", json={"entity_id": s.A["id"], "team_id": t["id"], "text": text}, expect=200)).json()
        assert names(r["matched"]) == ["Deepak Shrestha"]
        assert names(r["already_in_team"]) == ["Priya Adhikari"]
        assert r["ambiguous"] == ["asha tamang"]
        assert r["unmatched"] == ["nobody@x.com", s.nabin["email"], s.sita["email"]]  # other entity / finance


class TestValidation:
    async def test_invalid_teams(self, api, s):
        await create(api, s)
        r = await api.post(T, json=team_body(s, name="sales team", member_ids=[]), expect=409)
        assert "already has a team named" in r.json()["error"]["message"]
        await api.post(T, json={"entity_id": s.B["id"], "name": "Sales Team"}, expect=201)  # same name, other entity is fine

        await api.post(T, json=team_body(s, name="X", lead_id=s.samrat["id"]), expect=400)  # lead must be a manager
        await api.post(T, json=team_body(s, name="X", lead_id=s.hari["id"]), expect=400)  # ...of this entity
        r = await api.post(T, json=team_body(s, name="X", member_ids=[s.sita["id"], s.nabin["id"]]), expect=400)
        assert "Sita Sharma, Nabin Magar" in r.json()["error"]["message"]
        await api.post(T, json=team_body(s, name="X", member_ids=[str(uuid.uuid4())]), expect=400)
        await api.post(T, json=team_body(s, name="  "), expect=422)
        await api.post(T, json=team_body(s, name="X", entity_id=str(uuid.uuid4())), expect=404)

    async def test_moving_team_to_other_entity_needs_matching_members(self, api, s):
        t = await create(api, s)
        await api.put(f"{T}/{t['id']}", json=team_body(s, entity_id=s.B["id"]), expect=400)
        moved = (await api.put(f"{T}/{t['id']}", json=team_body(s, entity_id=s.B["id"], lead_id=s.hari["id"],
                                                                member_ids=[s.nabin["id"]]), expect=200)).json()
        assert (moved["entity"]["name"], names(moved["members"])) == ("SACA FSI", ["Nabin Magar"])

    @pytest.mark.parametrize("who", ["ram", "sita", "samrat"])
    async def test_only_super_admin(self, api, s, who):
        await api.get(T, as_=getattr(s, who)["auth"], expect=403)
        await api.post(T, as_=getattr(s, who)["auth"], json=team_body(s), expect=403)


class TestUserChanges:
    async def test_moving_user_to_other_entity_ends_memberships_and_lead(self, api, s):
        t = await create(api, s)
        await backdate(t["id"], 10)
        await api.patch(f"/users/{s.samrat['id']}", json={"entity_id": s.B["id"]}, expect=200)
        await api.patch(f"/users/{s.priya['id']}", json={"reporting_manager_id": None}, expect=200)
        # Ram leads the team; move his reports first, then him
        await api.patch(f"/users/{s.ram['id']}", json={"entity_id": s.B["id"]}, expect=200)
        t2 = (await api.get(f"{T}/{t['id']}", expect=200)).json()
        assert names(t2["members"]) == ["Priya Adhikari"] and t2["lead"] is None
        assert sorted(names(t2["past_members"])) == ["Ram Karki", "Samrat Shrestha"]

    async def test_role_change_to_finance_ends_membership(self, api, s):
        t = await create(api, s)
        await api.patch(f"/users/{s.priya['id']}", json={"role": "FINANCE"}, expect=200)
        t2 = (await api.get(f"{T}/{t['id']}", expect=200)).json()
        assert names(t2["members"]) == ["Ram Karki", "Samrat Shrestha"]
        assert t2["past_members"] == []  # joined today -> no history row


class TestUsage:
    async def test_claims_and_spent_from_participant_rows(self, api, s):
        t = await create(api, s)
        other = await create(api, s, name="Other", lead_id=None, member_ids=[s.asha["id"]])
        cat = await api.category("Team Bonding", [s.A["id"]])
        rows = [{"name": "Samrat", "user_id": s.samrat["id"], "team_id": t["id"], "amount": 500},
                {"name": "Priya", "user_id": s.priya["id"], "team_id": t["id"], "amount": 700},
                {"name": "Asha", "user_id": s.asha["id"], "team_id": other["id"], "amount": 300},
                {"name": "Guest", "amount": 100}]
        ids = []
        for _ in range(3):
            c = (await api.claim(s.samrat["auth"], category_id=cat["id"], amount=1600)).json()
            ids.append(c["id"])
        async with SessionLocal() as db:
            for cid in ids:
                claim = await db.get(ExpenseClaim, uuid.UUID(cid))
                claim.form_values = {"values": {"attendees": rows, "eventName": "Hike"}, "context": {}}
            await db.commit()
        await api.set_claim_status(ids[2], ClaimStatus.REJECTED)  # rejected claims don't count

        by_name = {r["name"]: r["usage"] for r in (await api.get(T, expect=200)).json()}
        assert by_name == {"Other": {"claims": 2, "spent": 600}, "Sales Team": {"claims": 2, "spent": 2400}}
        await api.delete(f"{T}/{t['id']}", expect=409)  # used on claims -> deactivate instead
