import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.modules.approval.models import ApproverType, WorkflowScope
from app.modules.forms.schemas import Condition
from app.shared.utils.money import Money


def _strip(v):
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


class Approver(BaseModel):
    """`type: LINE_MANAGER` (no user_id) or `type: USER` + user_id."""

    type: ApproverType
    user_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _user_matches_type(self):
        if self.type == ApproverType.USER and self.user_id is None:
            raise ValueError("user_id is required when the approver is a specific person")
        if self.type == ApproverType.LINE_MANAGER and self.user_id is not None:
            raise ValueError("user_id must be empty for the line manager")
        return self


class UserBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    full_name: str
    job_title: str | None = None
    is_active: bool = True


class ApproverOut(BaseModel):
    type: ApproverType
    user: UserBrief | None = Field(default=None, description="null for the line manager")
    display: str = Field(examples=["Employee's line manager", "Deepak Shrestha — Senior Manager"])


# ------------------------------------------------------------------ workflows
class TierIn(BaseModel):
    up_to_amount: Money | None = Field(
        default=None, gt=0, max_digits=12, decimal_places=2, description="null = no limit (last tier only)"
    )
    approver: Approver
    label: str | None = Field(default=None, max_length=100, description="Step label; defaults from the approver")

    @field_validator("label", mode="before")
    @classmethod
    def _label(cls, v):
        return _strip(v)


class WorkflowIn(BaseModel):
    """POST / PUT: the editor always sends the whole workflow, including every tier."""

    name: str = Field(min_length=1, max_length=100, examples=["Team Bonding events"])
    applies_to: WorkflowScope
    employee_id: uuid.UUID | None = None
    category_id: uuid.UUID | None = None
    is_active: bool = True
    tiers: list[TierIn] = Field(min_length=1, max_length=10)
    entity_id: uuid.UUID | None = Field(default=None, description="Super admin only; others use their own entity")

    @field_validator("name", mode="before")
    @classmethod
    def _name(cls, v):
        return v.strip() if isinstance(v, str) else v

    @model_validator(mode="after")
    def _check(self):
        if self.applies_to == WorkflowScope.EMPLOYEE and (self.employee_id is None or self.category_id is not None):
            raise ValueError("An employee workflow needs employee_id (and no category_id)")
        if self.applies_to == WorkflowScope.CATEGORY and (self.category_id is None or self.employee_id is not None):
            raise ValueError("A category workflow needs category_id (and no employee_id)")
        limits = [t.up_to_amount for t in self.tiers]
        if any(v is None for v in limits[:-1]):
            raise ValueError("Only the last tier can have no limit")
        bounded = [v for v in limits if v is not None]
        if any(b <= a for a, b in zip(bounded, bounded[1:])):
            raise ValueError("Each tier's 'Up to amount' must be higher than the previous tier's")
        return self


class TierOut(BaseModel):
    tier: int
    up_to_amount: Money | None
    range: str = Field(examples=["Up to Rs. 50,000", "Above Rs. 50,000"])
    approver: ApproverOut
    label: str


class TargetBrief(BaseModel):
    id: uuid.UUID
    name: str


class WorkflowOut(BaseModel):
    id: uuid.UUID
    entity_id: uuid.UUID
    name: str
    applies_to: WorkflowScope
    employee: TargetBrief | None = None
    category: TargetBrief | None = None
    is_active: bool
    tiers: list[TierOut]
    created_at: datetime
    updated_at: datetime


# ------------------------------------------------------ extra approval rules
class RuleIn(BaseModel):
    label: str = Field(min_length=1, max_length=100, examples=["Senior manager approval (over budget)"])
    condition: Condition = Field(
        description="On a form field key, or 'claimAmount'. e.g. {field: overBudget, operator: eq, value: true}"
    )
    approver: Approver
    is_active: bool = True

    @field_validator("label", mode="before")
    @classmethod
    def _label(cls, v):
        return v.strip() if isinstance(v, str) else v


class RulesIn(BaseModel):
    rules: list[RuleIn] = Field(max_length=20, description="Saved in this order; replaces the current list")


class RuleOut(BaseModel):
    id: uuid.UUID
    label: str
    condition: Condition
    condition_text: str = Field(examples=["Exceeds budget = Yes"])
    approver: ApproverOut
    is_active: bool


class ConditionField(BaseModel):
    key: str
    label: str


class RulesOut(BaseModel):
    category_id: uuid.UUID
    entity_id: uuid.UUID
    rules: list[RuleOut]
    available_fields: list[ConditionField] = Field(description="Keys usable in rule conditions")


# ------------------------------------------------------- finance reviewers
class FinanceReviewerIn(BaseModel):
    reviewer_id: uuid.UUID


class FinanceReviewerOut(BaseModel):
    manager: UserBrief
    reviewer: UserBrief
    updated_at: datetime


# ---------------------------------------------------------------- simulator
class SimulateRequest(BaseModel):
    employee_id: uuid.UUID
    category_id: uuid.UUID
    amount: Money = Field(gt=0, max_digits=12, decimal_places=2)
    tag_id: uuid.UUID | None = Field(default=None, description="Used for tagBudget in form formulas")
    form_values: dict[str, Any] | None = Field(
        default=None, description="Optional form answers, so extra rules (e.g. over budget) can be checked"
    )


StepKind = Literal["APPROVAL", "FINANCE", "POSTING"]
StepSource = Literal["WORKFLOW", "DEFAULT", "RULE", "FINANCE", "TIGG"]


class RouteStep(BaseModel):
    order: int
    kind: StepKind
    source: StepSource
    label: str = Field(examples=["Line manager"])
    approver: UserBrief | None = Field(default=None, description="null when nobody could be resolved, or for Tigg")
    reason: str = Field(examples=["Team Bonding events · Up to Rs. 50,000"])


class RouteOut(BaseModel):
    employee: UserBrief
    category: TargetBrief
    amount: Money
    workflow: TargetBrief | None = Field(default=None, description="Matched workflow; null = default line manager")
    tier: int | None = None
    steps: list[RouteStep]
    warnings: list[str] = Field(description="e.g. missing line manager or finance reviewer")
    complete: bool = Field(description="True when every approval/finance step has a person")
