import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.modules.auth.models import User
from app.shared.database import Base, UUIDPrimaryKeyMixin


class FormVersion(UUIDPrimaryKeyMixin, Base):
    """
    Immutable snapshot of a category's form. Saving the builder creates a new version;
    the latest version applies to new claims, submitted claims keep the version they used.
    """

    __tablename__ = "form_versions"
    __table_args__ = (UniqueConstraint("category_id", "version"),)

    category_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("expense_categories.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str | None] = mapped_column(String(200))
    fields: Mapped[list[dict]] = mapped_column(JSONB, nullable=False)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    created_by: Mapped[User | None] = relationship(lazy="raise")
