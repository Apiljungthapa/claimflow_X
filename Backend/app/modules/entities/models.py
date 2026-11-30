from sqlalchemy import Boolean, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.database import Base, TimestampMixin, UUIDPrimaryKeyMixin


class Entity(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A company / legal entity / business unit that users belong to."""

    __tablename__ = "entities"

    name: Mapped[str] = mapped_column(String(150), nullable=False)
    code: Mapped[str | None] = mapped_column(String(20), unique=True, index=True)
    description: Mapped[str | None] = mapped_column(String(500))
    cost_center: Mapped[str | None] = mapped_column(String(30))  # e.g. CC-200
    # Letterhead on printed / previewed claim forms
    legal_name: Mapped[str | None] = mapped_column(String(200))
    address: Mapped[str | None] = mapped_column(String(300))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


# Entity names are unique regardless of case ("Acme" == "ACME")
Index("uq_entities_name_lower", func.lower(Entity.name), unique=True)
