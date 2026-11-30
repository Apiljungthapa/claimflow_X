import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.modules.entities.schemas import EntityBrief
from app.modules.expense.models import BudgetType
from app.shared.utils.money import Money, MoneyIn


def _strip_or_none(v):
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


class Named(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str


class ParticipantOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    full_name: str
    email: EmailStr
    job_title: str | None = None


# ------------------------------------------------------------------ events
class EventCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200, examples=["Pokhara offsite"])
    description: str | None = Field(default=None, max_length=1000)
    tag_id: uuid.UUID = Field(description="Tag (and therefore category) of the event, e.g. 'Outstation trip'")
    start_date: date
    end_date: date | None = None
    entity_id: uuid.UUID | None = Field(default=None, description="Required for super admin")
    participant_ids: list[uuid.UUID] = Field(default_factory=list, max_length=1000)

    _s = field_validator("name", mode="before")(lambda v: v.strip() if isinstance(v, str) else v)
    _d = field_validator("description", mode="before")(_strip_or_none)

    @model_validator(mode="after")
    def check_dates(self):
        if self.end_date and self.end_date < self.start_date:
            raise ValueError("end_date cannot be before start_date")
        self.participant_ids = list(dict.fromkeys(self.participant_ids))
        return self


class EventUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=1000)
    tag_id: uuid.UUID | None = None
    start_date: date | None = None
    end_date: date | None = None
    is_active: bool | None = None

    _s = field_validator("name", mode="before")(lambda v: v.strip() if isinstance(v, str) else v)
    _d = field_validator("description", mode="before")(_strip_or_none)


class ParticipantsSet(BaseModel):
    user_ids: list[uuid.UUID] = Field(max_length=1000, description="Replaces the whole participant list")

    @field_validator("user_ids")
    @classmethod
    def dedupe(cls, v):
        return list(dict.fromkeys(v))


class EventOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None = None
    entity: EntityBrief
    category: Named
    tag: Named
    start_date: date
    end_date: date | None = None
    is_active: bool
    participant_count: int
    created_by: Named | None = None
    created_at: datetime


class EventDetailOut(EventOut):
    participants: list[ParticipantOut]


# ----------------------------------------------------------------- budgets
class TagBudgetUpsert(BaseModel):
    tag_id: uuid.UUID
    amount: MoneyIn = Field(examples=[2500], description="Per person or per event, depending on the category's budget type")
    entity_id: uuid.UUID | None = Field(default=None, description="Required for super admin")


class TagBudgetOut(BaseModel):
    id: uuid.UUID
    entity_id: uuid.UUID
    category: Named
    tag: Named
    budget_type: BudgetType
    amount: Money
    updated_at: datetime
