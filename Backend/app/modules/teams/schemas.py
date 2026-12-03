import uuid
from decimal import Decimal
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.modules.auth.models import Role
from app.modules.entities.schemas import EntityBrief
from app.shared.utils.money import Money


class PersonBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    full_name: str
    job_title: str | None = None


class TeamBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str


# ------------------------------------------------------------------- input
class TeamIn(BaseModel):
    """Whole team as saved from the editor ('Save changes')."""

    entity_id: uuid.UUID
    name: str = Field(min_length=1, max_length=100, examples=["Content Management Team"])
    lead_id: uuid.UUID | None = Field(default=None, description="An active manager of the same entity")
    cost_center: str | None = Field(default=None, max_length=30, description="null = entity default", examples=["CC-100"])
    is_active: bool = Field(default=True, description="Show this team to employees")
    member_ids: list[uuid.UUID] = Field(
        default_factory=list, max_length=1000,
        description="Current members (employees / managers of the entity). People left out are moved to past members.",
    )

    @field_validator("name", "cost_center", mode="before")
    @classmethod
    def _strip(cls, v):
        if isinstance(v, str):
            v = v.strip()
            return v or None
        return v


class TeamPatch(BaseModel):
    """Quick changes from the list (e.g. the Active toggle)."""

    is_active: bool


class MatchPeopleIn(BaseModel):
    entity_id: uuid.UUID
    text: str = Field(min_length=1, max_length=20000, description="Emails or full names, one per line or comma separated",
                      examples=["asha@company.com\nBibek Poudel, rojan@company.com"])
    team_id: uuid.UUID | None = Field(default=None, description="Report people already in this team separately")


# ------------------------------------------------------------------ output
class TeamUsage(BaseModel):
    claims: int = Field(default=0, description="Claims (not rejected) where people were picked from this team")
    spent: Money = Field(default=Decimal(0), description="Amount on those claims for this team's people")


class TeamRow(BaseModel):
    id: uuid.UUID
    name: str
    entity: EntityBrief
    lead: PersonBrief | None = None
    cost_center: str | None = None
    effective_cost_center: str | None = Field(default=None, description="Team cost center, else the entity's")
    is_active: bool
    member_count: int
    members_preview: list[PersonBrief] = Field(description="First 6 members, for the avatar stack")
    usage: TeamUsage


class MemberOut(BaseModel):
    user: PersonBrief
    email: str
    role: Role
    is_active: bool
    is_lead: bool
    joined_on: date
    other_teams: list[TeamBrief] = Field(description="'Also in'")


class PastMemberOut(BaseModel):
    user: PersonBrief
    joined_on: date
    left_on: date


class TeamDetail(TeamRow):
    members: list[MemberOut]
    past_members: list[PastMemberOut]
    created_at: datetime
    updated_at: datetime


class EntityCount(BaseModel):
    entity: EntityBrief
    teams: int


class TeamsOverview(BaseModel):
    total: int = Field(description="'All entities' tab")
    entities: list[EntityCount] = Field(description="One tab per entity")
    employees_without_team: list[PersonBrief] = Field(description="Warning: employees not in any active team")


class EligiblePerson(BaseModel):
    user: PersonBrief
    email: str
    role: Role
    teams: list[TeamBrief] = Field(description="Teams they are already in")


class MatchPeopleOut(BaseModel):
    matched: list[EligiblePerson] = Field(description="Add these to the draft")
    already_in_team: list[PersonBrief] = []
    unmatched: list[str] = Field(default=[], description="Not found in the entity (or not an employee / manager)")
    ambiguous: list[str] = Field(default=[], description="Name matches more than one person; use the email instead")
