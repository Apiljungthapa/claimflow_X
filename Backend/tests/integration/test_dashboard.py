"""
Super admin dashboard.

Scenario
  FSBC:     Ram Karki (Sales Manager) -> Samrat, Priya;  Deepak (no team);  Sita Sharma (finance, linked to Ram)
  SACA FSI: Hari Gurung (IT Head) -> Nabin;  Bikash Thapa (finance, linked to Hari)
  Categories: Team Bonding, Travel (both entities), Outstation Advance Settlement (no claims)

  XP-1001 Samrat  Team Bonding  1000  SUBMITTED
  XP-1002 Priya   Team Bonding  2000  SUBMITTED  (form said over budget)
  XP-1003 Samrat  Travel         500  REVISION_REQUESTED   by Ram
  XP-1004 Priya   Team Bonding  3000  APPROVED -> 2500     by Ram
  XP-1005 Samrat  Travel         400  PAID                 approved by Ram, verified by Sita
  XP-1006 Priya   Team Bonding   700  REJECTED             by Ram
  XP-1007 Nabin   Travel         900  SUBMITTED            (SACA FSI)
"""
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.modules.expense.models import ClaimAction, ClaimActivity, ClaimStatus, ExpenseClaim
from app.shared.database import SessionLocal

D = "/dashboard/super-admin"
T0 = datetime(2026, 11, 2, 9, 0, tzinfo=timezone.utc)


async def log(claim: dict, actor: dict, action: ClaimAction, minutes: int) -> None:
    async with SessionLocal() as db:
        db.add(ClaimActivity(claim_id=uuid.UUID(claim["id"]), actor_id=uuid.UUID(actor["id"]), action=action,
                             created_at=T0 + timedelta(minutes=minutes)))
        await db.commit()


async def mark_over_budget(claim: dict) -> None:
    async with SessionLocal() as db:
        c = await db.get(ExpenseClaim, uuid.UUID(claim["id"]))
        c.form_values = {"values": {"overBudget": True}, "context": {}}
        await db.commit()


@pytest.fixture
async def s(api):
    s = SimpleNamespace()
    s.A = await api.entity("FSBC")
    s.B = await api.entity("SACA FSI")
    A, B = s.A["id"], s.B["id"]
    s.ram = await api.user("Ram Karki", "MANAGER", A, job_title="Sales Manager")
    s.deepak = await api.user("Deepak Shrestha", "MANAGER", A, job_title="Senior Manager")
    s.sita = await api.user("Sita Sharma", "FINANCE", A)
    s.samrat = await api.user("Samrat Shrestha", "EMPLOYEE", A, reporting_manager_id=s.ram["id"])
    s.priya = await api.user("Priya Adhikari", "EMPLOYEE", A, reporting_manager_id=s.ram["id"])
    s.hari = await api.user("Hari Gurung", "MANAGER", B, job_title="IT Head")
    s.bikash = await api.user("Bikash Thapa", "FINANCE", B)
    s.nabin = await api.user("Nabin Magar", "EMPLOYEE", B, reporting_manager_id=s.hari["id"])
    await api.put(f"/finance-reviewers/{s.ram['id']}", json={"reviewer_id": s.sita["id"]}, expect=200)
    await api.put(f"/finance-reviewers/{s.hari['id']}", json={"reviewer_id": s.bikash["id"]}, expect=200)

    s.tb = await api.category("Team Bonding", [A], colour="#7C3AED")
    s.travel = await api.category("Travel", [A, B])
    s.oa = await api.category("Outstation Advance Settlement", [A])

    async def claim(who, cat, amount):
        return (await api.claim(who["auth"], category_id=cat["id"], amount=amount)).json()

    s.c1 = await claim(s.samrat, s.tb, 1000)
    s.c2 = await claim(s.priya, s.tb, 2000)
    s.c3 = await claim(s.samrat, s.travel, 500)
    s.c4 = await claim(s.priya, s.tb, 3000)
    s.c5 = await claim(s.samrat, s.travel, 400)
    s.c6 = await claim(s.priya, s.tb, 700)
    s.c7 = await claim(s.nabin, s.travel, 900)
    await mark_over_budget(s.c2)

    await api.set_claim_status(s.c3["id"], ClaimStatus.REVISION_REQUESTED)
    await log(s.c3, s.ram, ClaimAction.REVISION_REQUESTED, 10)
    await api.set_claim_status(s.c4["id"], ClaimStatus.APPROVED, approved_amount=2500)
    await log(s.c4, s.ram, ClaimAction.APPROVED, 20)
    await api.set_claim_status(s.c5["id"], ClaimStatus.PAID)
    await log(s.c5, s.ram, ClaimAction.APPROVED, 30)
    await log(s.c5, s.sita, ClaimAction.FINANCE_VERIFIED, 40)
    await log(s.c5, s.sita, ClaimAction.PAID, 50)
    await api.set_claim_status(s.c6["id"], ClaimStatus.REJECTED)
    await log(s.c6, s.ram, ClaimAction.REJECTED, 60)
    return s


def tile(d, name):
    return d["tiles"][name]["count"], d["tiles"][name]["amount"]


class TestClaims:
    async def test_claim_numbers_and_submit_is_logged(self, api, s):
        assert [c["reference"] for c in (s.c1, s.c2, s.c7)] == ["XP-1001", "XP-1002", "XP-1007"]
        assert s.c1["claim_no"] == 1001
        log_ = (await api.get(f"{D}/activity", params={"claim_id": s.c1["id"]}, expect=200)).json()
        assert [(a["action"], a["label"], a["actor"]["full_name"]) for a in log_["items"]] == [
            ("SUBMITTED", "Claim submitted", "Samrat Shrestha")]


class TestDashboard:
    async def test_tiles(self, api, s):
        d = (await api.get(D, expect=200)).json()
        assert d["entity_id"] is None
        assert tile(d, "total_claims") == (7, 8500)
        assert tile(d, "pending_approval") == (3, 3900)
        assert tile(d, "revision_requested") == (1, 500)
        assert tile(d, "finance_verification") == (1, 2500)  # approved amount
        assert tile(d, "posted_to_tigg") == (1, 400)
        assert tile(d, "rejected") == (1, 700)
        assert tile(d, "over_budget") == (1, 2000)

    async def test_spend_by_category(self, api, s):
        d = (await api.get(D, expect=200)).json()
        assert [(c["initials"], c["name"], c["amount"], c["claims"]) for c in d["spend_by_category"]] == [
            ("TB", "Team Bonding", 5500, 3),  # 1000 + 2000 + 2500 approved; rejected 700 excluded
            ("T", "Travel", 1800, 3),
            ("OA", "Outstation Advance Settlement", 0, 0),
        ]
        assert d["spend_by_category"][0]["colour"] == "#7C3AED"

    async def test_recent_activity(self, api, s):
        d = (await api.get(D, params={"activity_limit": 3}, expect=200)).json()
        assert [(a["actor"]["full_name"], a["label"], a["claim_reference"]) for a in d["recent_activity"]][:1] == [
            ("Nabin Magar", "Claim submitted", "XP-1007")]  # submissions happened 'now', after the T0 decisions
        decisions = (await api.get(f"{D}/activity", params={"actor_id": s.sita["id"]}, expect=200)).json()
        assert [(a["label"], a["claim_reference"]) for a in decisions["items"]] == [
            ("Claim paid", "XP-1005"), ("Claim verified by finance", "XP-1005")]

    async def test_managers(self, api, s):
        d = (await api.get(D, expect=200)).json()
        rows = [(m["manager"]["full_name"], m["manager"]["job_title"], (m["finance_reviewer"] or {}).get("full_name"),
                 m["team"], m["pending"], m["pending_amount"], m["approved"], m["rejected_or_sent_back"])
                for m in d["managers"]]
        assert rows == [
            ("Deepak Shrestha", "Senior Manager", None, 0, 0, 0, 0, 0),
            ("Hari Gurung", "IT Head", "Bikash Thapa", 1, 1, 900, 0, 0),
            ("Ram Karki", "Sales Manager", "Sita Sharma", 2, 2, 3000, 2, 2),
        ]

    async def test_finance_reviewers(self, api, s):
        d = (await api.get(D, expect=200)).json()
        rows = [(r["reviewer"]["full_name"], r["managers_linked"], r["pending"], r["pending_amount"],
                 r["posted_to_tigg"], r["posted_amount"]) for r in d["finance_reviewers"]]
        assert rows == [("Bikash Thapa", 1, 0, 0, 0, 0), ("Sita Sharma", 1, 1, 2500, 1, 400)]

    async def test_entity_filter(self, api, s):
        d = (await api.get(D, params={"entity_id": s.A["id"]}, expect=200)).json()
        assert d["entity_id"] == s.A["id"]
        assert tile(d, "total_claims") == (6, 7600)
        assert tile(d, "pending_approval") == (2, 3000)
        assert [(c["name"], c["amount"]) for c in d["spend_by_category"]] == [
            ("Team Bonding", 5500), ("Travel", 900), ("Outstation Advance Settlement", 0)]
        assert [m["manager"]["full_name"] for m in d["managers"]] == ["Deepak Shrestha", "Ram Karki"]
        assert [r["reviewer"]["full_name"] for r in d["finance_reviewers"]] == ["Sita Sharma"]
        assert "XP-1007" not in [a["claim_reference"] for a in d["recent_activity"]]

        b = (await api.get(D, params={"entity_id": s.B["id"]}, expect=200)).json()
        assert tile(b, "total_claims") == (1, 900)
        assert [(c["name"], c["claims"]) for c in b["spend_by_category"]] == [("Travel", 1)]

    async def test_empty_company(self, api):
        d = (await api.get(D, expect=200)).json()
        assert all(t == {"count": 0, "amount": 0} for t in d["tiles"].values())
        assert (d["spend_by_category"], d["recent_activity"], d["managers"], d["finance_reviewers"]) == ([], [], [], [])


class TestAuditLog:
    async def test_paging_and_filters(self, api, s):
        page = (await api.get(f"{D}/activity", params={"page_size": 5}, expect=200)).json()
        assert (page["total"], page["pages"], len(page["items"])) == (13, 3, 5)  # 7 submits + 6 decisions
        times = [a["at"] for a in page["items"]]
        assert times == sorted(times, reverse=True)

        rejected = (await api.get(f"{D}/activity", params={"action": "REJECTED"}, expect=200)).json()
        assert [(a["actor"]["full_name"], a["claim_reference"]) for a in rejected["items"]] == [("Ram Karki", "XP-1006")]
        b = (await api.get(f"{D}/activity", params={"entity_id": s.B["id"]}, expect=200)).json()
        assert b["total"] == 1


class TestAccess:
    @pytest.mark.parametrize("who", ["ram", "sita", "samrat"])
    async def test_only_super_admin(self, api, s, who):
        await api.get(D, as_=getattr(s, who)["auth"], expect=403)
        await api.get(f"{D}/activity", as_=getattr(s, who)["auth"], expect=403)
        await api.get(D, as_={}, expect=401)

    async def test_unknown_entity(self, api, s):
        await api.get(D, params={"entity_id": str(uuid.uuid4())}, expect=404)
        await api.get(D, params={"activity_limit": 0}, expect=422)
