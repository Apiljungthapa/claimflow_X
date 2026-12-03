"""
Login tells the app which home screen to open; the employee home mirrors mobile.html.

  FSBC: Samrat -> manager Ram (finance reviewer Sita); Deepak approves every Team Bonding claim
  XP-1001 Samrat  Team Bonding  52,500  SUBMITTED, 32 days ago    -> "With Deepak Shrestha · 32 days"
  XP-1002 Samrat  Travel         1,000  SUBMITTED                 -> with Ram (no workflow: line manager)
  XP-1003 Samrat  Travel         2,000  APPROVED -> 1,800         -> with Sita (finance)
  XP-1004 Samrat  Travel           700  REVISION_REQUESTED        -> with you
  XP-1005 Samrat  Travel           400  PAID this month
  XP-1006 Samrat  Travel           300  REJECTED
  XP-1007 Priya   Team Bonding   3,000  lists Samrat (1,500) as a participant -> 'Included in'
"""
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.modules.auth.models import User
from app.modules.expense.models import ClaimActivity, ClaimStatus, ExpenseClaim
from app.shared.database import SessionLocal
from sqlalchemy import update

from app.shared.security import hash_password

P = "/api/v1"


async def create(api, name, role, entity_id, **extra):
    body = {"full_name": name, "email": f"{name.split()[0].lower()}@claimflow-tests.com", "role": role,
            "entity_id": entity_id, **extra}
    user = (await api.post("/users", json=body, expect=201)).json()["user"]
    async with SessionLocal() as db:  # tests stub out hashing on user creation; set a real password to log in with
        (await db.get(User, uuid.UUID(user["id"]))).hashed_password = hash_password("Secret-pass-1")
        await db.commit()
    return user, "Secret-pass-1"


async def login(client, email, password):
    r = await client.post(f"{P}/auth/login", json={"identifier": email, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize("role,dashboard", [
    ("EMPLOYEE", "employee"), ("MANAGER", "employee"), ("FINANCE", "employee"), ("SUPER_ADMIN", "super_admin"),
])
async def test_login_says_which_dashboard(api, client, role, dashboard):
    entity = await api.entity("FSBC")
    user, pw = await create(api, "Samrat Shrestha", role, entity["id"] if role != "SUPER_ADMIN" else None)
    body = await login(client, user["email"], pw)
    assert body["user"]["role"] == role
    assert body["user"]["dashboard"] == dashboard

    me = await client.get(f"{P}/auth/me", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.json()["dashboard"] == dashboard


D = "/dashboard/employee"


async def backdate(claim: dict, days: int) -> None:
    at = datetime.now(timezone.utc) - timedelta(days=days)
    async with SessionLocal() as db:
        await db.execute(update(ExpenseClaim).where(ExpenseClaim.id == uuid.UUID(claim["id"])).values(submitted_at=at))
        await db.execute(update(ClaimActivity).where(ClaimActivity.claim_id == uuid.UUID(claim["id"])).values(created_at=at))
        await db.commit()


async def list_participants(claim: dict, rows: list[dict]) -> None:
    async with SessionLocal() as db:
        c = await db.get(ExpenseClaim, uuid.UUID(claim["id"]))
        c.form_values = {"values": {"attendees": rows}, "context": {}}
        await db.commit()


@pytest.fixture
async def s(api, client):
    s = SimpleNamespace()
    A = (await api.entity("FSBC"))["id"]
    s.A = A
    s.sita = await api.user("Sita Sharma", "FINANCE", A)
    s.ram = await api.user("Ram Karki", "MANAGER", A, job_title="Sales Manager")
    s.deepak = await api.user("Deepak Shrestha", "MANAGER", A, job_title="Senior Manager")
    s.samrat, pw = await create(api, "Samrat Shrestha", "EMPLOYEE", A, reporting_manager_id=s.ram["id"])
    s.priya = await api.user("Priya Adhikari", "EMPLOYEE", A, reporting_manager_id=s.ram["id"])
    await api.put(f"/finance-reviewers/{s.ram['id']}", json={"reviewer_id": s.sita["id"]}, expect=200)
    s.tb = await api.category("Team Bonding", [A], colour="#7C3AED")
    s.travel = await api.category("Travel", [A])
    await api.post("/approval-workflows", json={
        "entity_id": A, "name": "Team Bonding", "applies_to": "CATEGORY", "category_id": s.tb["id"],
        "tiers": [{"up_to_amount": None, "approver": {"type": "USER", "user_id": s.deepak["id"]}}]}, expect=201)

    s.me = {"Authorization": f"Bearer {(await login(client, s.samrat['email'], pw))['access_token']}"}
    claim = lambda cat, amount, title, who=None: api.claim(who or s.me, category_id=cat["id"], amount=amount, title=title)
    s.c1 = (await claim(s.tb, 52500, "Symmetrons team bonding – Dhulikhel retreat")).json()
    await backdate(s.c1, 32)
    s.c2 = (await claim(s.travel, 1000, "Bus to Pokhara")).json()
    s.c3 = (await claim(s.travel, 2000, "Hotel")).json()
    s.c4 = (await claim(s.travel, 700, "Taxi")).json()
    s.c5 = (await claim(s.travel, 400, "Lunch")).json()
    s.c6 = (await claim(s.travel, 300, "Snacks")).json()
    await api.set_claim_status(s.c3["id"], ClaimStatus.APPROVED, approved_amount=1800)
    await api.set_claim_status(s.c4["id"], ClaimStatus.REVISION_REQUESTED)
    await api.set_claim_status(s.c5["id"], ClaimStatus.PAID)
    await api.set_claim_status(s.c6["id"], ClaimStatus.REJECTED)
    s.c7 = (await claim(s.tb, 3000, "Team lunch", s.priya["auth"])).json()
    await list_participants(s.c7, [{"name": "Priya Adhikari", "user_id": s.priya["id"], "amount": 1500},
                                   {"name": "Samrat Shrestha", "user_id": s.samrat["id"], "amount": 1500}])
    return s


async def test_home(api, s):
    d = (await api.get(D, as_=s.me, expect=200)).json()
    u = d["user"]
    assert (u["first_name"], u["initials"], u["entity"]["name"], u["manager"]["full_name"]) == (
        "Samrat", "SS", "FSBC", "Ram Karki")
    assert d["tiles"] == {
        "in_progress": 52500 + 1000 + 1800 + 700, "open_claims": 4, "reimbursed_all_time": 400,
        "submitted_this_month": {"count": 5, "amount": 1000 + 2000 + 700 + 400 + 300},  # XP-1001 was last month
        "paid_this_month": 400,
    }
    assert d["tab_counts"] == {"all": 6, "in_review": 2, "needs_changes": 1, "payment_pending": 1,
                               "paid": 1, "rejected": 1, "included_in": 1}


async def claims(api, s, **params):
    return (await api.get(f"{D}/claims", as_=s.me, params=params, expect=200)).json()


async def test_claim_cards(api, s):
    page = await claims(api, s)
    assert page["total"] == 6
    by_ref = {c["reference"]: c for c in page["items"]}
    assert page["items"][-1]["reference"] == "XP-1001"  # oldest last

    tb = by_ref["XP-1001"]
    assert (tb["category"]["initials"], tb["category"]["name"], tb["amount"], tb["status_label"]) == (
        "TB", "Team Bonding", 52500, "Pending approval")
    assert (tb["with_person"]["full_name"], tb["waiting_days"], tb["tab"]) == ("Deepak Shrestha", 32, "in_review")

    assert by_ref["XP-1002"]["with_person"]["full_name"] == "Ram Karki"
    assert (by_ref["XP-1003"]["with_person"]["full_name"], by_ref["XP-1003"]["status_label"]) == (
        "Sita Sharma", "Payment pending")
    assert by_ref["XP-1004"]["with_you"] is True
    assert by_ref["XP-1005"]["with_person"] is None and by_ref["XP-1006"]["tab"] == "rejected"


async def test_approved_step_moves_on(api, s):
    async with SessionLocal() as db:
        db.add(ClaimActivity(claim_id=uuid.UUID(s.c2["id"]), actor_id=uuid.UUID(s.ram["id"]), action="APPROVED"))
        await db.commit()
    card = next(c for c in (await claims(api, s, tab="in_review"))["items"] if c["reference"] == "XP-1002")
    assert card["with_person"] is None  # Ram was the only approver; the status change comes with the approval API


@pytest.mark.parametrize("params,refs", [
    ({"tab": "in_review"}, ["XP-1002", "XP-1001"]),
    ({"tab": "needs_changes"}, ["XP-1004"]),
    ({"tab": "payment_pending"}, ["XP-1003"]),
    ({"tab": "paid"}, ["XP-1005"]),
    ({"tab": "rejected"}, ["XP-1006"]),
    ({"search": "xp-1001"}, ["XP-1001"]),
    ({"search": "dhulikhel"}, ["XP-1001"]),
    ({"search": "1003"}, ["XP-1003"]),
])
async def test_filters(api, s, params, refs):
    assert [c["reference"] for c in (await claims(api, s, **params))["items"]] == refs


async def test_category_filter_and_included_in(api, s):
    assert [c["reference"] for c in (await claims(api, s, category_id=s.tb["id"]))["items"]] == ["XP-1001"]
    inc = (await claims(api, s, tab="included_in"))["items"]
    assert len(inc) == 1
    assert (inc[0]["reference"], inc[0]["claimant"]["full_name"], inc[0]["my_share"]) == (
        "XP-1007", "Priya Adhikari", 1500)
    assert inc[0]["with_person"]["full_name"] == "Deepak Shrestha"
    # Priya does not see her own claim under 'Included in'
    priya = (await api.get(f"{D}/claims", as_=s.priya["auth"], params={"tab": "included_in"}, expect=200)).json()
    assert priya["total"] == 0


async def test_dashboard_needs_login(client):
    assert (await client.get(f"{P}{D}")).status_code == 401
