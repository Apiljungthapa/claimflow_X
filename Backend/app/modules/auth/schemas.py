import uuid
from datetime import datetime

from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, computed_field, field_validator, model_validator

from app.modules.auth.models import Role


class LoginRequest(BaseModel):
    identifier: str = Field(
        min_length=3, max_length=255, description="Email or username", examples=["john@company.com"]
    )
    password: str = Field(min_length=1, max_length=128)

    @field_validator("identifier")
    @classmethod
    def normalize(cls, v: str) -> str:
        return v.strip().lower()


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    username: str
    full_name: str
    role: Role
    is_active: bool
    job_title: str | None = None
    entity_id: uuid.UUID | None = None
    reporting_manager_id: uuid.UUID | None = None
    must_change_password: bool = False
    last_login_at: datetime | None = None

    @computed_field(
        description="Which home screen the app opens after login: SUPER_ADMIN -> super_admin "
        "(GET /dashboard/super-admin); everyone else -> employee (GET /dashboard/employee)"
    )
    @property
    def dashboard(self) -> Literal["super_admin", "employee"]:
        return "super_admin" if self.role == Role.SUPER_ADMIN else "employee"


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int = Field(description="Access token lifetime in seconds")


class LoginResponse(TokenResponse):
    user: UserOut


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)

    @model_validator(mode="after")
    def different(self) -> "ChangePasswordRequest":
        if self.current_password == self.new_password:
            raise ValueError("New password must be different from the current password")
        return self


class UserCreate(BaseModel):
    """Used by admin/CLI to create users (no public sign-up)."""

    email: EmailStr
    username: str = Field(min_length=3, max_length=50, pattern=r"^[a-zA-Z0-9_.-]+$")
    full_name: str = Field(min_length=1, max_length=150)
    password: str = Field(min_length=8, max_length=128)
    role: Role = Role.EMPLOYEE

    @field_validator("email", "username")
    @classmethod
    def lower(cls, v: str) -> str:
        return v.strip().lower()
