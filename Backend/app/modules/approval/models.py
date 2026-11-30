"""
Approval routing configuration.

    ApprovalWorkflow      - amount tiers for an employee or a category (most specific match wins)
    CategoryApprovalRule  - extra steps added when a condition on the claim's form values is true
    FinanceReviewerLink   - which finance reviewer verifies claims of a manager's team

Route of a claim:  workflow tier (or line manager)  ->  extra rules  ->  finance reviewer  ->  Tigg.
See service.resolve_route().
"""
import enum
import uuid
from decimal import Decimal

from sqlalchemy import Boolean, CheckConstraint, Enum, ForeignKey, Index, Integer, Numeric, String, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.modules.auth.models import User
from app.shared.database import Base, TimestampMixin, UUIDPrimaryKeyMixin


class WorkflowScope(str, enum.Enum):
    EMPLOYEE = "EMPLOYEE"
    CATEGORY = "CATEGORY"


class ApproverType(str, enum.Enum):
    LINE_MANAGER = "LINE_MANAGER"  # the claimant's reporting manager
    USER = "USER"  # a specific person


def _enum(cls, name: str):
    return Enum(cls, name=name, native_enum=False, length=20)


class ApprovalWorkflow(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "approval_workflows"
    __table_args__ = (
        CheckConstraint(
            "(applies_to = 'EMPLOYEE' AND employee_id IS NOT NULL AND category_id IS NULL) OR "
            "(applies_to = 'CATEGORY' AND category_id IS NOT NULL AND employee_id IS NULL)",
            name="target_matches_scope",
        ),
    )

    entity_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("entities.id", ondelete="CASCADE"), index=True, nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    applies_to: Mapped[WorkflowScope] = mapped_column(_enum(WorkflowScope, "workflow_scope"), nullable=False)
    employee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    category_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("expense_categories.id", ondelete="CASCADE"), index=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    tiers: Mapped[list["WorkflowTier"]] = relationship(
        cascade="all, delete-orphan", lazy="raise", order_by="WorkflowTier.position"
    )
    employee: Mapped[User | None] = relationship(foreign_keys=[employee_id], lazy="raise")


# At most one ACTIVE workflow per target, so "most specific match" is never ambiguous
Index(
    "uq_approval_workflows_active_employee", ApprovalWorkflow.employee_id, unique=True,
    postgresql_where=text("is_active AND applies_to = 'EMPLOYEE'"),
)
Index(
    "uq_approval_workflows_active_category", ApprovalWorkflow.entity_id, ApprovalWorkflow.category_id, unique=True,
    postgresql_where=text("is_active AND applies_to = 'CATEGORY'"),
)


class WorkflowTier(UUIDPrimaryKeyMixin, Base):
    """Tier 1 covers 0..up_to_amount, tier 2 covers (previous up_to)..its up_to, NULL = no limit."""

    __tablename__ = "approval_workflow_tiers"
    __table_args__ = (
        CheckConstraint("up_to_amount IS NULL OR up_to_amount > 0", name="up_to_positive"),
        CheckConstraint(
            "(approver_type = 'USER') = (approver_id IS NOT NULL)", name="approver_matches_type"
        ),
    )

    workflow_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("approval_workflows.id", ondelete="CASCADE"), index=True, nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    up_to_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    approver_type: Mapped[ApproverType] = mapped_column(_enum(ApproverType, "approver_type"), nullable=False)
    approver_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    label: Mapped[str] = mapped_column(String(100), nullable=False)

    approver: Mapped[User | None] = relationship(lazy="raise")


class CategoryApprovalRule(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """'Categories -> Extra approval rules', e.g. overBudget is Yes -> Senior manager."""

    __tablename__ = "category_approval_rules"
    __table_args__ = (
        CheckConstraint("(approver_type = 'USER') = (approver_id IS NOT NULL)", name="approver_matches_type"),
    )

    entity_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("entities.id", ondelete="CASCADE"), index=True, nullable=False
    )
    category_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("expense_categories.id", ondelete="CASCADE"), index=True, nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    label: Mapped[str] = mapped_column(String(100), nullable=False)
    condition: Mapped[dict] = mapped_column(JSONB, nullable=False)  # forms.schemas.Condition
    approver_type: Mapped[ApproverType] = mapped_column(_enum(ApproverType, "approver_type"), nullable=False)
    approver_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    approver: Mapped[User | None] = relationship(lazy="raise")


class FinanceReviewerLink(TimestampMixin, Base):
    """After approval, claims of this manager's team go to this finance reviewer."""

    __tablename__ = "finance_reviewer_links"

    manager_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    reviewer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), index=True, nullable=False
    )

    manager: Mapped[User] = relationship(foreign_keys=[manager_id], lazy="raise")
    reviewer: Mapped[User] = relationship(foreign_keys=[reviewer_id], lazy="raise")
