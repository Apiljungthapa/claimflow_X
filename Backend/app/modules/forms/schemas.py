import enum
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

KEY_PATTERN = r"^[a-zA-Z][a-zA-Z0-9_]{0,49}$"


class FieldType(str, enum.Enum):
    TEXT = "text"
    LONG_TEXT = "long_text"
    NUMBER = "number"
    AMOUNT = "amount"
    DATE = "date"
    DROPDOWN = "dropdown"
    FILE = "file"
    YES_NO = "yes_no"
    PARTICIPANT_COUNT = "participant_count"
    PARTICIPANT_AMOUNTS = "participant_amounts"
    CALCULATED = "calculated"
    SECTION = "section"
    EXPENSE_TABLE = "expense_table"
    EXPENSE_TYPE_CHECKLIST = "expense_type_checklist"
    APPROVAL_SIGNATURES = "approval_signatures"


Operator = Literal["eq", "neq", "gt", "gte", "lt", "lte", "empty", "not_empty", "in"]


class Condition(BaseModel):
    """e.g. {"field": "overBudget", "operator": "eq", "value": true}  ->  'If overBudget is Yes'"""

    field: str = Field(pattern=KEY_PATTERN)
    operator: Operator = "eq"
    value: Any = None


class Option(BaseModel):
    value: str = Field(min_length=1, max_length=100)
    label: str = Field(min_length=1, max_length=200)


class TableColumn(BaseModel):
    key: str = Field(pattern=KEY_PATTERN)
    label: str = Field(min_length=1, max_length=100)
    type: Literal["text", "number", "amount", "date"] = "text"
    required: bool = False


DEFAULT_EXPENSE_COLUMNS = [
    TableColumn(key="particulars", label="Particulars", type="text", required=True),
    TableColumn(key="invoiceNumber", label="Invoice Number", type="text"),
    TableColumn(key="amount", label="Amount", type="amount", required=True),
    TableColumn(key="remarks", label="Remarks", type="text"),
]


class FormField(BaseModel):
    """One field in the builder. Only the settings relevant to `type` are used."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(pattern=KEY_PATTERN, description="Used in formulas and conditions", examples=["eventName"])
    label: str = Field(min_length=1, max_length=200)
    type: FieldType
    help_text: str | None = Field(default=None, max_length=1000, description="Shown under the field")
    placeholder: str | None = Field(default=None, max_length=200)

    required: bool = False
    required_if: Condition | None = Field(default=None, description="Required only when this condition is true")
    visible_if: Condition | None = Field(default=None, description="Conditional display; null = Always")

    # text / long_text
    max_length: int | None = Field(default=None, ge=1, le=10000)
    # number / amount
    min_value: Decimal | None = None
    max_value: Decimal | None = None
    is_claim_amount: bool = Field(default=False, description="Amount field that becomes the claim amount (one per form)")
    # dropdown / expense_type_checklist
    options: list[Option] | None = Field(default=None, max_length=200)
    # calculated
    formula: str | None = Field(default=None, max_length=500, examples=["tagBudget * participants"])
    result_type: Literal["number", "amount", "boolean"] | None = Field(default=None, description="Inferred when omitted")
    # expense_table
    columns: list[TableColumn] | None = Field(default=None, max_length=20)
    min_rows: int | None = Field(default=None, ge=0, le=500)
    max_rows: int | None = Field(default=None, ge=1, le=500)
    total_must_match_claim_amount: bool = False
    # file
    accept: list[str] | None = Field(default=None, max_length=20, examples=[["image/*", "application/pdf"]])
    max_files: int | None = Field(default=None, ge=1, le=20)
    # section
    content: str | None = Field(default=None, max_length=10000, description="Instructions shown in the section (markdown)")
    # approval_signatures
    signatures: list[str] | None = Field(default=None, max_length=10, examples=[["Prepared by", "Approved by"]])

    @field_validator("label", "help_text", "placeholder", "formula", "content", mode="before")
    @classmethod
    def strip(cls, v):
        if isinstance(v, str):
            v = v.strip()
            return v or None
        return v


class FormDefinition(BaseModel):
    title: str | None = Field(default=None, max_length=200, examples=["Team Bonding expenses Details"])
    fields: list[FormField] = Field(max_length=200)


# ---------------------------------------------------------------- API I/O
class FormIssue(BaseModel):
    field: str | None = Field(description="Field key, or null for form-level issues")
    message: str


class FormValidationResult(BaseModel):
    valid: bool
    errors: list[FormIssue]


class FormVersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID | None = Field(description="null when the category has no saved form yet")
    category_id: uuid.UUID
    version: int
    title: str | None = None
    fields: list[FormField]
    created_at: datetime | None = None
    created_by_name: str | None = None


class FormVersionSummary(BaseModel):
    id: uuid.UUID
    version: int
    title: str | None = None
    field_count: int
    claim_count: int
    created_at: datetime
    created_by_name: str | None = None


class EvaluateRequest(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict, description="Field key -> entered value")
    tag_id: uuid.UUID | None = Field(default=None, description="Used for tagBudget in formulas")
    entity_id: uuid.UUID | None = Field(default=None, description="Super admin preview: whose budget to use")
    draft: FormDefinition | None = Field(default=None, description="Super admin: preview unsaved changes")


class EvaluateResponse(BaseModel):
    valid: bool
    values: dict[str, Any] = Field(description="Cleaned input + calculated values (hidden fields are null)")
    visible: dict[str, bool]
    required: dict[str, bool]
    errors: list[FormIssue]
    context: dict[str, Any] = Field(description="e.g. tagBudget")


class FieldTypeInfo(BaseModel):
    type: FieldType
    label: str
    icon: str
    has_value: bool
    settings: list[str]
    derived_variables: list[str] = Field(default_factory=list, description="Extra formula names, e.g. {key}_count")
