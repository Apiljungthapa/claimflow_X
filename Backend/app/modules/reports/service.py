"""
Participants & budgets report.

  event budget   = tag budget for the entity, by the category's budget type:
                     PER_PERSON -> amount x participants, PER_EVENT -> amount, NONE -> no budget
  event spent    = sum of the event's claims, excluding REJECTED
                   (approved_amount when set, otherwise claimed amount)
  person spent   = event spent shared equally between its participants
  variance       = budget - spent   (negative = over budget)

Computed in Python from four small queries; fine for thousands of events.
"""
import csv
import io
import uuid
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.models import User
from app.modules.auth.permissions import scoped_entity_id
from app.modules.entities.models import Entity
from app.modules.entities.schemas import EntityBrief
from app.modules.events.models import Event, EventParticipant, TagBudget
from app.modules.events.schemas import Named
from app.modules.expense.models import BudgetType, ClaimStatus, ExpenseCategory, ExpenseClaim, ExpenseTag
from app.modules.reports.schemas import (
    CategoryGroup,
    EntityCard,
    EventRow,
    PeopleSort,
    PersonDetailOut,
    PersonEventRow,
    PersonRow,
    SummaryOut,
    TagRow,
    Totals,
)
from app.shared.exceptions import NotFoundError
from app.shared.utils import Page, PageParams
from app.shared.utils.money import q, usage_pct

ZERO = Decimal("0")


@dataclass(slots=True)
class Filters:
    entity_id: uuid.UUID | None = None
    category_id: uuid.UUID | None = None
    tag_id: uuid.UUID | None = None
    search: str | None = None
    date_from: date | None = None
    date_to: date | None = None


@dataclass(slots=True)
class _Person:
    id: uuid.UUID
    full_name: str
    email: str
    job_title: str | None


@dataclass(slots=True)
class _Event:
    id: uuid.UUID
    name: str
    start_date: date
    end_date: date | None
    entity: EntityBrief
    category: Named
    tag: Named
    participants: list[_Person] = field(default_factory=list)
    spent: Decimal = ZERO
    budget_type: BudgetType = BudgetType.NONE
    budget_amount: Decimal | None = None  # raw tag budget for the entity

    @property
    def n(self) -> int:
        return len(self.participants)

    @property
    def budget(self) -> Decimal | None:
        if self.budget_amount is None or self.budget_type == BudgetType.NONE:
            return None
        if self.budget_type == BudgetType.PER_EVENT:
            return self.budget_amount
        return q(self.budget_amount * self.n)

    @property
    def per_person_budget(self) -> Decimal | None:
        budget = self.budget
        if budget is None:
            return None
        if self.budget_type == BudgetType.PER_PERSON:
            return self.budget_amount
        return q(budget / self.n) if self.n else None

    @property
    def share(self) -> Decimal:
        return q(self.spent / self.n) if self.n else ZERO


@dataclass(slots=True)
class _Acc:
    """Accumulates spend/budget for any grouping (entity, tag, person...)."""

    spent: Decimal = ZERO
    budget: Decimal = ZERO
    has_budget: bool = False

    def add(self, spent: Decimal, budget: Decimal | None) -> None:
        self.spent += spent
        if budget is not None:
            self.budget += budget
            self.has_budget = True

    def figures(self) -> dict:
        budget = self.budget if self.has_budget else None
        return {
            "spent": self.spent,
            "budget": budget,
            "variance": None if budget is None else budget - self.spent,
            "usage_pct": usage_pct(self.spent, budget),
        }


class ParticipantBudgetReport:
    def __init__(self, db: AsyncSession, actor: User):
        self.db = db
        self.actor = actor

    # ----------------------------------------------------------- public views
    async def summary(self, f: Filters) -> SummaryOut:
        events = await self._events(f)
        people = self._people(events, f.search)

        per_entity: dict[uuid.UUID, tuple[EntityBrief, _Acc, list]] = {}
        for e in events:
            _, acc, evs = per_entity.setdefault(e.entity.id, (e.entity, _Acc(), []))
            acc.add(e.spent, e.budget)
            evs.append(e)
        people_by_entity: dict[uuid.UUID, int] = defaultdict(int)
        for p in people:
            people_by_entity[p.entity.id] += 1

        cards = [
            EntityCard(entity=ent, events=len(evs), people=people_by_entity[eid], **acc.figures())
            for eid, (ent, acc, evs) in per_entity.items()
        ]
        cards.sort(key=lambda c: c.entity.name.lower())

        total = _Acc()
        for e in events:
            total.add(e.spent, e.budget)
        # "Budget" on the page = events with a budget; "Spent" = everything
        totals = Totals(
            events=len(events),
            events_with_budget=sum(1 for e in events if e.budget is not None),
            people=len(people),
            people_over_budget=sum(1 for p in people if p.over_budget),
            **total.figures(),
        )
        return SummaryOut(entities=cards, totals=totals)

    async def people(self, f: Filters, params: PageParams, sort: PeopleSort, desc: bool) -> Page[PersonRow]:
        rows = self._people(await self._events(f), f.search)
        rows = _sort_people(rows, sort, desc)
        return Page[PersonRow].build(rows[params.offset : params.offset + params.page_size], len(rows), params)

    async def all_people(self, f: Filters, sort: PeopleSort = "usage", desc: bool = True) -> list[PersonRow]:
        return _sort_people(self._people(await self._events(f), f.search), sort, desc)

    async def person_detail(self, user_id: uuid.UUID, f: Filters) -> PersonDetailOut:
        f = replace(f, search=None)
        events = [e for e in await self._events(f) if any(p.id == user_id for p in e.participants)]
        rows = self._people(events, None)
        row = next((r for r in rows if r.user_id == user_id), None)
        if row is None:
            raise NotFoundError("No events found for this person")
        detail = [
            PersonEventRow(
                event_id=e.id, name=e.name, start_date=e.start_date, end_date=e.end_date,
                category=e.category, tag=e.tag, participants=e.n, **_one(e.share, e.per_person_budget).figures(),
            )
            for e in sorted(events, key=lambda e: e.start_date, reverse=True)
            if e.entity.id == row.entity.id
        ]
        return PersonDetailOut(person=row, events=detail)

    async def events(self, f: Filters) -> list[EventRow]:
        return [
            EventRow(
                id=e.id, name=e.name, entity=e.entity, category=e.category, tag=e.tag,
                start_date=e.start_date, end_date=e.end_date, participants=e.n,
                per_person_budget=e.per_person_budget, per_person_spent=e.share, **_one(e.spent, e.budget).figures(),
            )
            for e in await self._events(f)
        ]

    async def by_category(self, f: Filters) -> list[CategoryGroup]:
        events = await self._events(f)
        cats: dict[uuid.UUID, dict] = {}
        for e in events:
            c = cats.setdefault(e.category.id, {"cat": e.category, "acc": _Acc(), "events": 0, "people": set(), "tags": {}})
            t = c["tags"].setdefault(e.tag.id, {"tag": e.tag, "acc": _Acc(), "events": 0, "people": set()})
            keys = {(p.id, e.entity.id) for p in e.participants}
            for bucket in (c, t):
                bucket["acc"].add(e.spent, e.budget)
                bucket["events"] += 1
                bucket["people"] |= keys

        out = []
        for c in sorted(cats.values(), key=lambda c: c["cat"].name.lower()):
            tags = [
                TagRow(tag=t["tag"], events=t["events"], people=len(t["people"]), **t["acc"].figures())
                for t in sorted(c["tags"].values(), key=lambda t: t["tag"].name.lower())
            ]
            out.append(CategoryGroup(category=c["cat"], events=c["events"], people=len(c["people"]), tags=tags, **c["acc"].figures()))
        return out

    # ------------------------------------------------------------------ CSV
    async def export_csv(self, f: Filters, view: str) -> str:
        buf = io.StringIO()
        w = csv.writer(buf)
        money = lambda v: "" if v is None else f"{v:.2f}"  # noqa: E731
        pct = lambda v: "" if v is None else f"{v}%"  # noqa: E731

        if view == "events":
            w.writerow(["Event", "Entity", "Category", "Tag", "Start date", "End date", "Participants",
                        "Per-person budget", "Budget", "Spent", "Per-person spent", "Variance", "Use of budget"])
            for r in await self.events(f):
                w.writerow([_safe(r.name), _safe(r.entity.name), _safe(r.category.name), _safe(r.tag.name),
                            r.start_date, r.end_date or "", r.participants, money(r.per_person_budget),
                            money(r.budget), money(r.spent), money(r.per_person_spent), money(r.variance), pct(r.usage_pct)])
        elif view == "categories":
            w.writerow(["Category", "Tag", "Events", "People", "Budget", "Spent", "Variance", "Use of budget"])
            for c in await self.by_category(f):
                for t in c.tags:
                    w.writerow([_safe(c.category.name), _safe(t.tag.name), t.events, t.people,
                                money(t.budget), money(t.spent), money(t.variance), pct(t.usage_pct)])
        else:
            w.writerow(["Person", "Email", "Job title", "Entity", "Events", "Tags", "Budget", "Spent", "Variance", "Use of budget"])
            for r in await self.all_people(f):
                w.writerow([_safe(r.full_name), _safe(r.email), _safe(r.job_title or ""), _safe(r.entity.name), r.events,
                            _safe(", ".join(r.tags)), money(r.budget), money(r.spent), money(r.variance), pct(r.usage_pct)])
        return "﻿" + buf.getvalue()  # BOM so Excel reads UTF-8 names correctly

    # ------------------------------------------------------------- loading
    async def _events(self, f: Filters) -> list[_Event]:
        scope = scoped_entity_id(self.actor)
        if scope is not None and f.entity_id is not None and f.entity_id != scope:
            raise NotFoundError("Entity not found")
        entity_id = scope or f.entity_id

        stmt = (
            select(
                Event.id, Event.name, Event.start_date, Event.end_date,
                Entity.id, Entity.name, Entity.code,
                ExpenseTag.id, ExpenseTag.name, ExpenseCategory.id, ExpenseCategory.name, ExpenseCategory.budget_type,
            )
            .join(Entity, Entity.id == Event.entity_id)
            .join(ExpenseTag, ExpenseTag.id == Event.tag_id)
            .join(ExpenseCategory, ExpenseCategory.id == ExpenseTag.category_id)
            .where(Event.is_active.is_(True))
        )
        if entity_id:
            stmt = stmt.where(Event.entity_id == entity_id)
        if f.category_id:
            stmt = stmt.where(ExpenseTag.category_id == f.category_id)
        if f.tag_id:
            stmt = stmt.where(Event.tag_id == f.tag_id)
        if f.date_from:
            stmt = stmt.where(Event.start_date >= f.date_from)
        if f.date_to:
            stmt = stmt.where(Event.start_date <= f.date_to)

        events: dict[uuid.UUID, _Event] = {}
        for eid, name, start, end, ent_id, ent_name, ent_code, tag_id, tag_name, cat_id, cat_name, btype in (
            await self.db.execute(stmt.order_by(Event.start_date.desc(), Event.name))
        ).all():
            events[eid] = _Event(
                id=eid, name=name, start_date=start, end_date=end,
                entity=EntityBrief(id=ent_id, name=ent_name, code=ent_code),
                category=Named(id=cat_id, name=cat_name), tag=Named(id=tag_id, name=tag_name),
                budget_type=btype,
            )
        if not events:
            return []
        ids = list(events)

        part_stmt = (
            select(EventParticipant.event_id, User.id, User.full_name, User.email, User.job_title)
            .join(User, User.id == EventParticipant.user_id)
            .where(EventParticipant.event_id.in_(ids))
            .order_by(User.full_name)
        )
        for eid, uid, full_name, email, title in (await self.db.execute(part_stmt)).all():
            events[eid].participants.append(_Person(uid, full_name, email, title))

        spent_stmt = (
            select(ExpenseClaim.event_id, func.sum(func.coalesce(ExpenseClaim.approved_amount, ExpenseClaim.amount)))
            .where(ExpenseClaim.event_id.in_(ids), ExpenseClaim.status != ClaimStatus.REJECTED)
            .group_by(ExpenseClaim.event_id)
        )
        for eid, total in (await self.db.execute(spent_stmt)).all():
            events[eid].spent = total or ZERO

        entity_ids = {e.entity.id for e in events.values()}
        budget_stmt = select(TagBudget.entity_id, TagBudget.tag_id, TagBudget.amount).where(
            TagBudget.entity_id.in_(entity_ids)
        )
        budgets = {(ent, tag): amt for ent, tag, amt in (await self.db.execute(budget_stmt)).all()}
        for e in events.values():
            e.budget_amount = budgets.get((e.entity.id, e.tag.id))

        result = list(events.values())
        if f.search:
            term = f.search.strip().lower()
            result = [
                e for e in result
                if term in e.name.lower() or any(term in p.full_name.lower() for p in e.participants)
            ]
        return result

    @staticmethod
    def _people(events: list[_Event], search: str | None) -> list[PersonRow]:
        acc: dict[tuple[uuid.UUID, uuid.UUID], dict] = {}
        for e in events:
            for p in e.participants:
                row = acc.setdefault(
                    (p.id, e.entity.id),
                    {"p": p, "entity": e.entity, "acc": _Acc(), "events": [], "tags": {}},
                )
                row["acc"].add(e.share, e.per_person_budget)
                row["events"].append(e)
                row["tags"].setdefault(e.tag.id, e.tag.name)

        term = search.strip().lower() if search else None
        rows = []
        for r in acc.values():
            p = r["p"]
            if term and term not in p.full_name.lower() and not any(term in e.name.lower() for e in r["events"]):
                continue
            figs = r["acc"].figures()
            rows.append(
                PersonRow(
                    user_id=p.id, full_name=p.full_name, email=p.email, job_title=p.job_title,
                    entity=r["entity"], events=len(r["events"]), tags=list(r["tags"].values()),
                    over_budget=figs["budget"] is not None and figs["spent"] > figs["budget"],
                    **figs,
                )
            )
        return rows


# ---------------------------------------------------------------- helpers
def _one(spent: Decimal, budget: Decimal | None) -> _Acc:
    a = _Acc()
    a.add(spent, budget)
    return a


def _sort_people(rows: list[PersonRow], sort: PeopleSort, desc: bool) -> list[PersonRow]:
    if sort == "name":
        return sorted(rows, key=lambda r: r.full_name.lower(), reverse=desc)
    attr = {"events": "events", "budget": "budget", "spent": "spent", "variance": "variance", "usage": "usage_pct"}[sort]
    with_value = [r for r in rows if getattr(r, attr) is not None]
    without = [r for r in rows if getattr(r, attr) is None]  # rows without a budget always go last
    # Ties are always A->Z by name: sort by name first, then a stable sort by the value
    with_value.sort(key=lambda r: r.full_name.lower())
    with_value.sort(key=lambda r: getattr(r, attr), reverse=desc)
    return with_value + sorted(without, key=lambda r: r.full_name.lower())


def _safe(value: str) -> str:
    """Neutralise spreadsheet formula injection in exported text cells."""
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value
