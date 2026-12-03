import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.modules.expense.models import ClaimAction, ClaimStatus
from app.shared.utils.money import Money


class PersonBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    full_name: str
    job_title: str | None = None


# ------------------------------------------------------------------ tiles
class CountAmount(BaseModel):
    count: int = 0
    amount: Money = Decimal(0)


class DashboardTiles(BaseModel):
    total_claims: CountAmount = Field(description="All claims · amount claimed")
    pending_approval: CountAmount = Field(description="SUBMITTED: waiting for approvers")
    revision_requested: CountAmount = Field(description="Back with employees")
    finance_verification: CountAmount = Field(description="Approved / partially approved, waiting for finance")
    posted_to_tigg: CountAmount = Field(description="PAID: posted to Tigg")
    rejected: CountAmount
    over_budget: CountAmount = Field(description="Form said 'Exceeds budget? = Yes' (needed extra checks)")


# ------------------------------------------------------- spend by category
class CategorySpend(BaseModel):
    id: uuid.UUID
    name: str
    initials: str = Field(examples=["TB"])
    colour: str | None = None
    amount: Money = Field(description="Excludes rejected claims; approved amount when set")
    claims: int


# --------------------------------------------------------- recent activity
class ActivityOut(BaseModel):
    id: uuid.UUID
    at: datetime
    actor: PersonBrief | None = Field(default=None, description="null when the user was deleted")
    action: ClaimAction
    label: str = Field(examples=["Claim approved"])
    note: str | None = None
    claim_id: uuid.UUID
    claim_reference: str = Field(examples=["XP-1021"])
    claim_title: str
    entity_id: uuid.UUID


# ------------------------------------------------------------- manager rows
class ManagerRow(BaseModel):
    manager: PersonBrief
    finance_reviewer: PersonBrief | None = None
    team: int = Field(description="Active direct reports")
    pending: int = Field(description="Team claims waiting for approval")
    pending_amount: Money
    approved: int = Field(description="Claims this manager approved")
    rejected_or_sent_back: int = Field(description="Claims this manager rejected or sent back for revision")


class FinanceReviewerRow(BaseModel):
    reviewer: PersonBrief
    managers_linked: int
    pending: int = Field(description="Approved claims of linked teams waiting for finance verification")
    pending_amount: Money
    posted_to_tigg: int
    posted_amount: Money


# -------------------------------------------------------------- full page
class SuperAdminDashboardOut(BaseModel):
    entity_id: uuid.UUID | None = Field(default=None, description="null = all entities")
    tiles: DashboardTiles
    spend_by_category: list[CategorySpend]
    recent_activity: list[ActivityOut]
    managers: list[ManagerRow]
    finance_reviewers: list[FinanceReviewerRow]


# ================================================================ employee
class ClaimTab(str, enum.Enum):
    """Tabs on 'My claims'."""

    ALL = "all"
    IN_REVIEW = "in_review"              # SUBMITTED
    NEEDS_CHANGES = "needs_changes"      # REVISION_REQUESTED
    PAYMENT_PENDING = "payment_pending"  # APPROVED / PARTIALLY_APPROVED (with finance)
    PAID = "paid"
    REJECTED = "rejected"
    INCLUDED_IN = "included_in"          # someone else's claim that lists me as a participant


class EntityBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str = Field(examples=["FSBC"])


class EmployeeHeader(BaseModel):
    id: uuid.UUID
    full_name: str = Field(examples=["Samrat Shrestha"])
    first_name: str = Field(examples=["Samrat"], description="'Hello, Samrat'")
    initials: str = Field(examples=["SS"])
    job_title: str | None = None
    role: str
    entity: EntityBrief | None = None
    manager: PersonBrief | None = Field(default=None, description="'Manager: Ram Karki'")


class EmployeeTiles(BaseModel):
    in_progress: Money = Field(description="Open claims (not paid / rejected), approved amount when set")
    open_claims: int = Field(description="Pending approval + needs changes + payment pending")
    reimbursed_all_time: Money = Field(description="Paid claims, approved amount when set")
    submitted_this_month: CountAmount = Field(description="Claims submitted this calendar month (Nepal time)")
    paid_this_month: Money = Field(description="Claims paid this calendar month (Nepal time)")


class TabCounts(BaseModel):
    all: int
    in_review: int
    needs_changes: int
    payment_pending: int
    paid: int
    rejected: int
    included_in: int


class EmployeeDashboardOut(BaseModel):
    user: EmployeeHeader
    tiles: EmployeeTiles
    tab_counts: TabCounts = Field(description="Badges on the tabs of 'My claims' (ignore search / category filter)")


class CategoryBrief(BaseModel):
    id: uuid.UUID
    name: str
    initials: str = Field(examples=["TB"])
    colour: str | None = None


class ClaimCard(BaseModel):
    id: uuid.UUID
    reference: str = Field(examples=["XP-1001"])
    title: str = Field(examples=["Symmetrons team bonding – Dhulikhel retreat"])
    category: CategoryBrief
    amount: Money = Field(description="Amount claimed")
    approved_amount: Money | None = None
    status: ClaimStatus
    status_label: str = Field(examples=["Pending approval"])
    tab: ClaimTab = Field(description="Which tab the claim belongs to (by status)")
    expense_date: date
    submitted_at: datetime
    with_person: PersonBrief | None = Field(
        default=None, description="Who has the claim now: 'With Deepak Shrestha'. null when paid / rejected / nobody resolved")
    with_you: bool = Field(default=False, description="Needs changes: the claim is back with the claimant")
    current_step: str | None = Field(default=None, examples=["Senior manager approval (over budget)"])
    waiting_days: int = Field(description="Days since the claim last moved: '32 days'")
    # only for 'Included in'
    claimant: PersonBrief | None = Field(default=None, description="Set when it is someone else's claim")
    my_share: Money | None = Field(default=None, description="My amount on someone else's claim")
