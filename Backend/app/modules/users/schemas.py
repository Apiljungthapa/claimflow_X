import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.modules.auth.models import Role
from app.modules.entities.schemas import EntityBrief


def _strip_or_none(v):
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


class UserCreateRequest(BaseModel):
    """Create-user form on the admin dashboard. A temporary password is generated server-side."""

    full_name: str = Field(min_length=1, max_length=150, examples=["Priya Sharma"])
    email: EmailStr = Field(examples=["priya.sharma@company.com"])
    job_title: str | None = Field(default=None, max_length=100, examples=["Senior Accountant"])
    role: Role = Role.EMPLOYEE
    entity_id: uuid.UUID | None = Field(
        default=None, description="Required for super admin (except when creating another SUPER_ADMIN). Ignored-or-must-match for admin."
    )
    reporting_manager_id: uuid.UUID | None = None

    @field_validator("full_name", mode="before")
    @classmethod
    def strip_name(cls, v):
        return v.strip() if isinstance(v, str) else v

    @field_validator("email", mode="before")
    @classmethod
    def lower_email(cls, v):
        return v.strip().lower() if isinstance(v, str) else v

    @field_validator("job_title", mode="before")
    @classmethod
    def clean_title(cls, v):
        return _strip_or_none(v)


class UserUpdateRequest(BaseModel):
    """PATCH: send only fields to change. Send `reporting_manager_id: null` to remove the manager."""

    full_name: str | None = Field(default=None, min_length=1, max_length=150)
    job_title: str | None = Field(default=None, max_length=100)
    role: Role | None = None
    entity_id: uuid.UUID | None = None
    reporting_manager_id: uuid.UUID | None = None
    is_active: bool | None = None

    @field_validator("full_name", mode="before")
    @classmethod
    def strip_name(cls, v):
        return v.strip() if isinstance(v, str) else v

    @field_validator("job_title", mode="before")
    @classmethod
    def clean_title(cls, v):
        return _strip_or_none(v)


class ManagerBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    full_name: str
    email: EmailStr
    job_title: str | None = None


class ManagerOption(ManagerBrief):
    role: Role


class UserDetailOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    username: str
    full_name: str
    job_title: str | None = None
    role: Role
    is_active: bool
    must_change_password: bool
    entity: EntityBrief | None = None
    reporting_manager: ManagerBrief | None = None
    last_login_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class UserListItem(BaseModel):
    """Compact row for entity user tables."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    full_name: str
    email: EmailStr
    job_title: str | None = None
    role: Role
    is_active: bool
    entity: EntityBrief | None = None
    reporting_manager: ManagerBrief | None = None


class UserCreatedResponse(BaseModel):
    user: UserDetailOut
    temporary_password: str = Field(description="Shown ONCE. Share it securely; the user must change it on first login.")


class PasswordResetResponse(BaseModel):
    temporary_password: str


class RoleOption(BaseModel):
    value: Role
    label: str
