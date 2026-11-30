import uuid
from datetime import date
from typing import Literal

from pydantic import BaseModel, EmailStr

from app.modules.entities.schemas import EntityBrief
from app.modules.events.schemas import Named
from app.shared.utils.money import Money

PeopleSort = Literal["name", "events", "budget", "spent", "variance", "usage"]


class Figures(BaseModel):
    """budget/variance/usage are null when nothing in the row has a budget. variance = budget - spent (negative = over)."""

    budget: Money | None = None
    spent: Money
    variance: Money | None = None
    usage_pct: float | None = None


class EntityCard(Figures):
    entity: EntityBrief
    events: int
    people: int


class Totals(Figures):
    events: int
    events_with_budget: int
    people: int
    people_over_budget: int


class SummaryOut(BaseModel):
    entities: list[EntityCard]
    totals: Totals


class PersonRow(Figures):
    user_id: uuid.UUID
    full_name: str
    email: EmailStr
    job_title: str | None = None
    entity: EntityBrief
    events: int
    tags: list[str]
    over_budget: bool


class PersonEventRow(Figures):
    event_id: uuid.UUID
    name: str
    start_date: date
    end_date: date | None = None
    category: Named
    tag: Named
    participants: int


class PersonDetailOut(BaseModel):
    person: PersonRow
    events: list[PersonEventRow]


class EventRow(Figures):
    id: uuid.UUID
    name: str
    entity: EntityBrief
    category: Named
    tag: Named
    start_date: date
    end_date: date | None = None
    participants: int
    per_person_budget: Money | None = None
    per_person_spent: Money


class TagRow(Figures):
    tag: Named
    events: int
    people: int


class CategoryGroup(Figures):
    category: Named
    events: int
    people: int
    tags: list[TagRow]
