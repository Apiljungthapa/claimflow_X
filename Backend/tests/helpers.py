"""Small API client wrapper so tests read like the user flows they cover."""
import uuid
from datetime import date, timedelta
from typing import Any

import httpx

from app.modules.auth.models import Role, User
from app.modules.expense.models import ClaimStatus, ExpenseClaim
from app.shared.database import SessionLocal
from app.shared.security import create_access_token

P = "/api/v1"
EMAIL_DOMAIN = "claimflow-tests.com"


def days_ago(n: int) -> str:
    return (date.today() - timedelta(days=n)).isoformat()


def auth(user_id: Any, role: str) -> dict[str, str]:
    token, _ = create_access_token(str(user_id), {"role": role})
    return {"Authorization": f"Bearer {token}"}


class Api:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client
        self.sa: dict[str, str] = {}

    async def bootstrap_super_admin(self) -> None:
        async with SessionLocal() as db:
            user = User(email=f"root@{EMAIL_DOMAIN}", username="root", full_name="Root Admin",
                        hashed_password="x", role=Role.SUPER_ADMIN)
            db.add(user)
            await db.commit()
            self.sa_id = user.id
        self.sa = auth(self.sa_id, "SUPER_ADMIN")

    # ------------------------------------------------------------ raw calls
    async def request(self, method: str, url: str, *, as_: dict | None = None, expect: int | None = None, **kw) -> httpx.Response:
        r = await self.client.request(method, f"{P}{url}", headers=as_ if as_ is not None else self.sa, **kw)
        if expect is not None:
            assert r.status_code == expect, f"{method} {url} -> {r.status_code}, expected {expect}: {r.text}"
        return r

    async def get(self, url, **kw):
        return await self.request("GET", url, **kw)

    async def post(self, url, **kw):
        return await self.request("POST", url, **kw)

    async def put(self, url, **kw):
        return await self.request("PUT", url, **kw)

    async def patch(self, url, **kw):
        return await self.request("PATCH", url, **kw)

    async def delete(self, url, **kw):
        return await self.request("DELETE", url, **kw)

    # ------------------------------------------------------------- builders
    async def entity(self, name: str, **extra) -> dict:
        return (await self.post("/entities", json={"name": name, **extra}, expect=201)).json()

    async def user(self, full_name: str, role: str, entity_id: str | None, **extra) -> dict:
        email = f"{full_name.lower().replace(' ', '.')}.{uuid.uuid4().hex[:4]}@{EMAIL_DOMAIN}"
        body = {"full_name": full_name, "email": email, "role": role, "entity_id": entity_id, **extra}
        user = (await self.post("/users", json=body, expect=201)).json()["user"]
        user["auth"] = auth(user["id"], role)
        return user

    async def category(self, name: str, entity_ids: list[str], **extra) -> dict:
        body = {"name": name, "entity_ids": entity_ids, **extra}
        return (await self.post("/expense-categories", json=body, expect=201)).json()

    async def event(self, as_: dict, name: str, tag_id: str, participants: list[dict], start_date: str | None = None, **extra) -> dict:
        body = {"name": name, "tag_id": tag_id, "start_date": start_date or days_ago(0),
                "participant_ids": [p["id"] for p in participants], **extra}
        return (await self.post("/events", as_=as_, json=body, expect=201)).json()

    async def claim(self, as_: dict, expect: int | None = 201, **body) -> httpx.Response:
        body.setdefault("expense_date", days_ago(0))
        return await self.post("/claims", as_=as_, json=body, expect=expect)

    @staticmethod
    async def set_claim_status(claim_id: str, status: ClaimStatus, approved_amount: float | None = None) -> None:
        """The approval workflow isn't built yet, so tests move claims through statuses directly."""
        async with SessionLocal() as db:
            claim = await db.get(ExpenseClaim, uuid.UUID(claim_id))
            claim.status = status
            claim.approved_amount = approved_amount
            await db.commit()
