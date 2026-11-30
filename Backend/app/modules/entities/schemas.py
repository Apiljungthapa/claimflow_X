import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _clean_optional(v: str | None) -> str | None:
    if v is None:
        return None
    v = v.strip()
    return v or None


class EntityCreate(BaseModel):
    name: str = Field(min_length=2, max_length=150, examples=["Acme India Pvt Ltd"])
    code: str | None = Field(
        default=None, max_length=20, pattern=r"^[A-Za-z0-9_-]+$", description="Short unique code", examples=["ACME-IN"]
    )
    description: str | None = Field(default=None, max_length=500)
    cost_center: str | None = Field(
        default=None, max_length=30, pattern=r"^[A-Za-z0-9_./-]+$", description="Default cost center", examples=["CC-200"]
    )
    legal_name: str | None = Field(default=None, max_length=200, examples=["Four Symmetrons Business Consulting Private Limited"])
    address: str | None = Field(default=None, max_length=300, examples=["Anamnagar, Kathmandu"])

    @field_validator("name", mode="before")
    @classmethod
    def strip_name(cls, v):
        return v.strip() if isinstance(v, str) else v

    @field_validator("code", mode="before")
    @classmethod
    def upper_code(cls, v):
        v = _clean_optional(v) if isinstance(v, str) or v is None else v
        return v.upper() if isinstance(v, str) else v

    @field_validator("cost_center", mode="before")
    @classmethod
    def upper_cost_center(cls, v):
        v = _clean_optional(v) if isinstance(v, str) or v is None else v
        return v.upper() if isinstance(v, str) else v

    @field_validator("description", "legal_name", "address", mode="before")
    @classmethod
    def strip_description(cls, v):
        return _clean_optional(v) if isinstance(v, str) or v is None else v


class EntityUpdate(EntityCreate):
    """PATCH: send only the fields you want to change."""

    name: str | None = Field(default=None, min_length=2, max_length=150)
    is_active: bool | None = None


class EntityBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    code: str | None = None


class EntityOut(EntityBrief):
    description: str | None = None
    cost_center: str | None = None
    legal_name: str | None = None
    address: str | None = None
    is_active: bool
    user_count: int = 0
    created_at: datetime
    updated_at: datetime
