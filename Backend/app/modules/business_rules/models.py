import uuid

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Integer
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.modules.auth.models import User
from app.shared.database import Base, TimestampMixin

# Used when an entity has never saved its rules
DEFAULT_RULES = {
    "claim_within_days": 30,
    "block_future_dates": True,
    "allow_partial_approval": False,
    "require_comment_for_partial_revision_reject": True,
}


class BusinessRules(TimestampMixin, Base):
    """Submission + approval rules. One row per entity (company)."""

    __tablename__ = "business_rules"
    __table_args__ = (
        CheckConstraint(
            "claim_within_days IS NULL OR claim_within_days > 0", name="claim_within_days_positive"
        ),
    )

    entity_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("entities.id", ondelete="CASCADE"), primary_key=True
    )

    # Submission rules
    claim_within_days: Mapped[int | None] = mapped_column(Integer)  # NULL = no limit
    block_future_dates: Mapped[bool] = mapped_column(Boolean, nullable=False)

    # Approval rules
    allow_partial_approval: Mapped[bool] = mapped_column(Boolean, nullable=False)
    require_comment_for_partial_revision_reject: Mapped[bool] = mapped_column(Boolean, nullable=False)

    updated_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    updated_by: Mapped[User | None] = relationship(lazy="raise")
