import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Sequence,
    String,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.modules.entities.models import Entity
from app.shared.database import Base, TimestampMixin, UUIDPrimaryKeyMixin


class GLAccount(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Chart-of-accounts entry, e.g. 6101 - Travel - Air & Bus."""

    __tablename__ = "gl_accounts"

    code: Mapped[str] = mapped_column(String(30), unique=True, index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class BudgetType(str, enum.Enum):
    NONE = "NONE"  # tags only, no budget
    PER_PERSON = "PER_PERSON"  # amount per participant; event budget = amount x participants
    PER_EVENT = "PER_EVENT"  # fixed amount per event; each participant's share = amount / participants


class ExpenseCategory(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Company-wide category, e.g. 'Team bonding'. Managed by super admin."""

    __tablename__ = "expense_categories"
    __table_args__ = (
        CheckConstraint("bill_required_above IS NULL OR bill_required_above >= 0", name="bill_threshold_non_negative"),
    )

    # Basics
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(String(500))
    default_gl_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("gl_accounts.id", ondelete="RESTRICT"), index=True
    )
    cost_center: Mapped[str | None] = mapped_column(String(30))  # NULL = employee's entity cost center
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)  # "Active on mobile app"
    colour: Mapped[str | None] = mapped_column(String(7))  # #RRGGBB

    # Tags & budgets
    budget_type: Mapped[BudgetType] = mapped_column(
        Enum(BudgetType, name="budget_type", native_enum=False, length=20),
        default=BudgetType.NONE,
        server_default=BudgetType.NONE.value,
        nullable=False,
    )

    # Finance verification
    document_checklist: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    accounting_notes: Mapped[str | None] = mapped_column(String(2000))
    bill_required_above: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))  # NULL = no threshold
    finance_can_change_gl_and_cost_center: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )

    default_gl_account: Mapped[GLAccount | None] = relationship(lazy="raise")
    tags: Mapped[list["ExpenseTag"]] = relationship(
        back_populates="category", lazy="raise", order_by="ExpenseTag.name"
    )
    subcategories: Mapped[list["ExpenseSubcategory"]] = relationship(
        back_populates="category", lazy="raise", order_by="ExpenseSubcategory.name"
    )
    entity_links: Mapped[list["CategoryEntity"]] = relationship(
        cascade="all, delete-orphan", lazy="raise"
    )


class CategoryEntity(Base):
    """Which entities may use a category. Employees only see their own entity's categories."""

    __tablename__ = "category_entities"

    category_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("expense_categories.id", ondelete="CASCADE"), primary_key=True
    )
    entity_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("entities.id", ondelete="CASCADE"), primary_key=True, index=True
    )

    entity: Mapped[Entity] = relationship(lazy="raise")


class ExpenseTag(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Budget line inside a category, e.g. 'Outstation trip'. Budgets are set per entity + tag."""

    __tablename__ = "expense_tags"

    category_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("expense_categories.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    category: Mapped[ExpenseCategory] = relationship(back_populates="tags", lazy="raise")


class ExpenseSubcategory(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Optional split of a category with its own GL code (falls back to the category GL code)."""

    __tablename__ = "expense_subcategories"

    category_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("expense_categories.id", ondelete="CASCADE"), index=True, nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    gl_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("gl_accounts.id", ondelete="RESTRICT"), index=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    category: Mapped[ExpenseCategory] = relationship(back_populates="subcategories", lazy="raise")
    gl_account: Mapped[GLAccount | None] = relationship(lazy="raise")


Index("uq_expense_categories_name_lower", func.lower(ExpenseCategory.name), unique=True)
Index("uq_expense_tags_category_name_lower", ExpenseTag.category_id, func.lower(ExpenseTag.name), unique=True)
Index(
    "uq_expense_subcategories_category_name_lower",
    ExpenseSubcategory.category_id,
    func.lower(ExpenseSubcategory.name),
    unique=True,
)


class ClaimStatus(str, enum.Enum):
    SUBMITTED = "SUBMITTED"
    APPROVED = "APPROVED"
    PARTIALLY_APPROVED = "PARTIALLY_APPROVED"
    REVISION_REQUESTED = "REVISION_REQUESTED"
    REJECTED = "REJECTED"
    PAID = "PAID"


CLAIM_NO_SEQ = Sequence("expense_claim_no_seq", start=1001)


class ExpenseClaim(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "expense_claims"
    __table_args__ = (
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("approved_amount IS NULL OR approved_amount >= 0", name="approved_amount_non_negative"),
    )

    # Human-friendly number shown as XP-1001, XP-1002, ...
    claim_no: Mapped[int] = mapped_column(
        Integer, CLAIM_NO_SEQ, server_default=CLAIM_NO_SEQ.next_value(), unique=True, nullable=False
    )
    claimant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    entity_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("entities.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    category_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("expense_categories.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    subcategory_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("expense_subcategories.id", ondelete="RESTRICT"), index=True
    )
    tag_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("expense_tags.id", ondelete="RESTRICT"), index=True
    )
    # Group events (team bonding, outstation trips...). Spend is shared by the event's participants.
    event_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id", ondelete="RESTRICT"), index=True
    )

    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(String(1000))
    expense_date: Mapped[date] = mapped_column(Date, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    approved_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    status: Mapped[ClaimStatus] = mapped_column(
        Enum(ClaimStatus, name="claim_status", native_enum=False, length=30),
        default=ClaimStatus.SUBMITTED,
        index=True,
        nullable=False,
    )
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    # Form-builder data: the version filed with, and the cleaned + calculated values
    form_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("form_versions.id", ondelete="RESTRICT"), index=True
    )
    form_values: Mapped[dict | None] = mapped_column(JSONB)

    @property
    def reference(self) -> str:
        return f"XP-{self.claim_no}"


class ClaimAction(str, enum.Enum):
    SUBMITTED = "SUBMITTED"
    RESUBMITTED = "RESUBMITTED"
    APPROVED = "APPROVED"
    PARTIALLY_APPROVED = "PARTIALLY_APPROVED"
    REVISION_REQUESTED = "REVISION_REQUESTED"
    REJECTED = "REJECTED"
    FINANCE_VERIFIED = "FINANCE_VERIFIED"
    POSTED_TO_TIGG = "POSTED_TO_TIGG"
    PAID = "PAID"


class ClaimActivity(UUIDPrimaryKeyMixin, Base):
    """Audit log: one row per thing that happened to a claim (who, what, when)."""

    __tablename__ = "claim_activities"

    claim_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("expense_claims.id", ondelete="CASCADE"), index=True, nullable=False
    )
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    action: Mapped[ClaimAction] = mapped_column(
        Enum(ClaimAction, name="claim_action", native_enum=False, length=30), nullable=False
    )
    note: Mapped[str | None] = mapped_column(String(1000))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True, nullable=False
    )

    claim: Mapped[ExpenseClaim] = relationship(lazy="raise")
    actor: Mapped["User | None"] = relationship("User", lazy="raise")  # noqa: F821
