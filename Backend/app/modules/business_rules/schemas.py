import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class BusinessRulesBase(BaseModel):
    # Submission rules
    claim_within_days: int | None = Field(
        ge=1, le=3650, description="Max days between expense date and submission. null = no limit.", examples=[30]
    )
    block_future_dates: bool = Field(description="Expense dates cannot be after today")

    # Approval rules
    allow_partial_approval: bool = Field(description="Managers can approve a lower amount than claimed")
    require_comment_for_partial_revision_reject: bool = Field(
        description="A comment is mandatory for partial approval, revision request and rejection"
    )


class BusinessRulesUpdate(BusinessRulesBase):
    """PUT: the settings form always sends every field. Send claim_within_days: null for no limit."""


class UpdatedBy(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    full_name: str


class BusinessRulesOut(BusinessRulesBase):
    entity_id: uuid.UUID
    is_default: bool = Field(description="True when the entity has never saved its rules")
    updated_at: datetime | None = None
    updated_by: UpdatedBy | None = None
