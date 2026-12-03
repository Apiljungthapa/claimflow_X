import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.modules.expense.models import BudgetType
from app.modules.forms.schemas import FormVersionOut
from app.shared.utils.money import Money


class Letterhead(BaseModel):
    id: uuid.UUID
    name: str = Field(examples=["FSBC"])
    legal_name: str | None = Field(default=None, examples=["Four Symmetrons Business Consulting Private Limited"])
    address: str | None = None
    cost_center: str | None = None


class TagChoice(BaseModel):
    id: uuid.UUID
    name: str = Field(examples=["Local outing"])
    budget: Money | None = Field(default=None, description="My entity's budget for this tag (per person / per event / none)")


class SubcategoryChoice(BaseModel):
    id: uuid.UUID
    name: str


class CategoryCard(BaseModel):
    """One tile on 'Choose category'."""

    id: uuid.UUID
    name: str = Field(examples=["Team Bonding"])
    initials: str = Field(examples=["TB"])
    colour: str | None = None
    description: str | None = None
    tags: list[str] = Field(description="'Local outing · Outstation trip · Team dinner'")
    field_count: int = Field(description="'13 fields' (sections not counted)")
    has_form: bool
    uses_teams: bool = Field(description="The form has a participant table with the team picker on")
    last_used_at: datetime | None = Field(default=None, description="'Last used 1 Nov 2026': my latest claim in it")


class CategoryChoiceOut(BaseModel):
    entity: Letterhead
    categories: list[CategoryCard]


class TeamPickerField(BaseModel):
    key: str = Field(examples=["attendees"])
    label: str
    total_must_match_claim_amount: bool
    duplicate_check_field: str | None = None


class NewClaimFormOut(BaseModel):
    """Everything the 'new claim' screen of one category needs."""

    category: CategoryCard
    entity: Letterhead
    budget_type: BudgetType
    tags: list[TagChoice]
    subcategories: list[SubcategoryChoice]
    document_checklist: list[str]
    bill_required_above: Money | None = None
    form: FormVersionOut = Field(description="Fields exactly as the super admin built them (latest version)")
    team_fields: list[TeamPickerField] = Field(description="Participant tables that offer 'Pick a team'")


class TeamMemberChoice(BaseModel):
    user_id: uuid.UUID
    name: str
    job_title: str | None = None
    is_lead: bool
    is_me: bool
    amount: Money | None = Field(
        default=None,
        description="Pre-filled amount: per-person budget (PER_PERSON) or event budget / members (PER_EVENT); null without a tag budget",
    )


class TeamChoice(BaseModel):
    id: uuid.UUID
    name: str = Field(examples=["Sales Team"])
    lead: str | None = None
    cost_center: str | None = None
    members: list[TeamMemberChoice]
    total: Money | None = Field(default=None, description="Sum of the pre-filled amounts")
