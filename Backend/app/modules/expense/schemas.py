import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator

from app.modules.expense.models import BudgetType, ClaimStatus
from app.shared.utils.money import Money, MoneyIn

HEX_COLOUR = r"^#[0-9A-Fa-f]{6}$"
DEFAULT_CHECKLIST = ["Bill or receipt"]


def _strip(v):
    return v.strip() if isinstance(v, str) else v


def _strip_or_none(v):
    if isinstance(v, str):
        return v.strip() or None
    return v


def _clean_list(items: list[str], *, max_len: int) -> list[str]:
    """Strip, drop blanks, case-insensitive dedupe (keeps first spelling + order)."""
    seen, out = set(), []
    for raw in items:
        item = raw.strip()
        if not item:
            continue
        if len(item) > max_len:
            raise ValueError(f"'{item[:20]}...' is longer than {max_len} characters")
        if item.lower() not in seen:
            seen.add(item.lower())
            out.append(item)
    return out


# ------------------------------------------------------------------ GL
class GLAccountCreate(BaseModel):
    code: str = Field(min_length=1, max_length=30, pattern=r"^[A-Za-z0-9_.-]+$", examples=["6101"])
    name: str = Field(min_length=1, max_length=150, examples=["Travel - Air & Bus"])

    _c = field_validator("code", "name", mode="before")(_strip)


class GLAccountUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=150)
    is_active: bool | None = None

    _n = field_validator("name", mode="before")(_strip)


class GLAccountOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str
    is_active: bool = True

    @computed_field  # dropdown text, e.g. "6101 - Travel - Air & Bus"
    @property
    def label(self) -> str:
        return f"{self.code} - {self.name}"


# ------------------------------------------------------- nested inputs
class TagBudgetIn(BaseModel):
    entity_id: uuid.UUID
    amount: MoneyIn = Field(examples=[2500])


class TagIn(BaseModel):
    name: str = Field(min_length=1, max_length=100, examples=["Outstation trip"])
    budgets: list[TagBudgetIn] = Field(
        default_factory=list, max_length=200, description="Per-entity budget for this tag (needs a budget type)"
    )

    _s = field_validator("name", mode="before")(_strip)


class SubcategoryIn(BaseModel):
    name: str = Field(min_length=1, max_length=100, examples=["Air ticket"])
    gl_account_id: uuid.UUID | None = Field(default=None, description="null = use the category GL code")

    _s = field_validator("name", mode="before")(_strip)


class SubcategoryUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    gl_account_id: uuid.UUID | None = None
    is_active: bool | None = None

    _s = field_validator("name", mode="before")(_strip)


class TagUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    is_active: bool | None = None

    _s = field_validator("name", mode="before")(_strip)


# ------------------------------------------------------------ category
class _CategorySettings(BaseModel):
    description: str | None = Field(default=None, max_length=500)
    default_gl_account_id: uuid.UUID | None = None
    cost_center: str | None = Field(
        default=None, max_length=30, pattern=r"^[A-Za-z0-9_./-]+$",
        description="null = employee's entity cost center (default)",
    )
    colour: str | None = Field(default=None, pattern=HEX_COLOUR, examples=["#4F46E5"])
    accounting_notes: str | None = Field(default=None, max_length=2000, description="Shown to finance during verification")
    bill_required_above: MoneyIn | None = Field(
        default=None, description="null = no threshold; 0 = bill required for any positive claim"
    )

    _d = field_validator("description", "accounting_notes", mode="before")(_strip_or_none)

    @field_validator("cost_center", mode="before")
    @classmethod
    def upper_cc(cls, v):
        v = _strip_or_none(v)
        return v.upper() if isinstance(v, str) else v

    @field_validator("colour", mode="before")
    @classmethod
    def upper_colour(cls, v):
        v = _strip_or_none(v)
        return v.upper() if isinstance(v, str) else v


class CategoryCreate(_CategorySettings):
    """The 'New category' form, all sections in one request."""

    # Basics
    name: str = Field(min_length=1, max_length=100, examples=["Team bonding"])
    is_active: bool = Field(default=True, description="Active on mobile app")
    # Entities
    entity_ids: list[uuid.UUID] = Field(min_length=1, max_length=500, description="Entities that can use this category")
    # Tags & budgets
    budget_type: BudgetType = BudgetType.NONE
    tags: list[TagIn] = Field(default_factory=list, max_length=100)
    # Subcategories
    subcategories: list[SubcategoryIn] = Field(default_factory=list, max_length=100)
    # Document checklist
    document_checklist: list[str] = Field(default_factory=lambda: list(DEFAULT_CHECKLIST), max_length=30)
    # Finance rules
    finance_can_change_gl_and_cost_center: bool = False

    _s = field_validator("name", mode="before")(_strip)

    @field_validator("entity_ids")
    @classmethod
    def dedupe_entities(cls, v):
        return list(dict.fromkeys(v))

    @field_validator("document_checklist")
    @classmethod
    def clean_checklist(cls, v):
        return _clean_list(v, max_len=100)


class CategoryUpdate(_CategorySettings):
    """PATCH: only sent fields change. entity_ids / document_checklist replace the whole list.
    Tags and subcategories have their own endpoints."""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    is_active: bool | None = None
    entity_ids: list[uuid.UUID] | None = Field(default=None, min_length=1, max_length=500)
    budget_type: BudgetType | None = None
    document_checklist: list[str] | None = Field(default=None, max_length=30)
    finance_can_change_gl_and_cost_center: bool | None = None

    _s = field_validator("name", mode="before")(_strip)

    @field_validator("entity_ids")
    @classmethod
    def dedupe_entities(cls, v):
        return None if v is None else list(dict.fromkeys(v))

    @field_validator("document_checklist")
    @classmethod
    def clean_checklist(cls, v):
        return None if v is None else _clean_list(v, max_len=100)


# ------------------------------------------------------------- outputs
class CategoryEntityOut(BaseModel):
    id: uuid.UUID
    name: str
    code: str | None = None
    cost_center: str | None = None
    employee_count: int


class TagBudgetOut(BaseModel):
    entity_id: uuid.UUID
    entity_name: str
    amount: Money


class TagOut(BaseModel):
    id: uuid.UUID
    category_id: uuid.UUID
    name: str
    is_active: bool
    claim_count: int = 0
    budgets: list[TagBudgetOut] = []


class SubcategoryOut(BaseModel):
    id: uuid.UUID
    name: str
    is_active: bool
    gl_account: GLAccountOut | None = Field(default=None, description="null = category GL code is used")


class CategoryOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None = None
    default_gl_account: GLAccountOut | None = None
    cost_center: str | None = Field(default=None, description="null = employee's entity cost center")
    is_active: bool
    colour: str | None = None
    entities: list[CategoryEntityOut]
    budget_type: BudgetType
    tags: list[TagOut]
    subcategories: list[SubcategoryOut]
    document_checklist: list[str]
    accounting_notes: str | None = None
    bill_required_above: Money | None = None
    finance_can_change_gl_and_cost_center: bool
    created_at: datetime
    updated_at: datetime


# ----------------------------------------------------------------- claims
class ClaimCreate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200, description="Defaults to the category name")
    description: str | None = Field(default=None, max_length=1000)
    category_id: uuid.UUID | None = Field(default=None, description="Optional when event_id is given")
    subcategory_id: uuid.UUID | None = None
    tag_id: uuid.UUID | None = None
    event_id: uuid.UUID | None = Field(default=None, description="Group event this spend belongs to")
    expense_date: date
    amount: Decimal | None = Field(
        default=None, gt=0, max_digits=12, decimal_places=2,
        description="Required unless the category form has a claim-amount field (then taken from the form)",
    )
    form_values: dict[str, Any] | None = Field(default=None, description="Field key -> value for the category's form")

    _s = field_validator("title", mode="before")(_strip_or_none)
    _d = field_validator("description", mode="before")(_strip_or_none)


class ClaimOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    claim_no: int
    reference: str = Field(examples=["XP-1021"])
    title: str
    description: str | None = None
    entity_id: uuid.UUID
    category_id: uuid.UUID
    subcategory_id: uuid.UUID | None = None
    tag_id: uuid.UUID | None = None
    event_id: uuid.UUID | None = None
    expense_date: date
    amount: Money
    approved_amount: Money | None = None
    status: ClaimStatus
    submitted_at: datetime
    form_version_id: uuid.UUID | None = None
    form_values: dict[str, Any] | None = None
