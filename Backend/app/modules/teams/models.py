import uuid
from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.modules.auth.models import User
from app.modules.entities.models import Entity
from app.shared.database import Base, TimestampMixin, UUIDPrimaryKeyMixin


class Team(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A group of people inside one entity. Employees pick a team on team claims (e.g. Team Bonding)."""

    __tablename__ = "teams"

    entity_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("entities.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    lead_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    cost_center: Mapped[str | None] = mapped_column(String(30))  # NULL = entity default
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)  # shown to employees

    entity: Mapped[Entity] = relationship(lazy="raise")
    lead: Mapped[User | None] = relationship(foreign_keys=[lead_id], lazy="raise")
    memberships: Mapped[list["TeamMember"]] = relationship(
        back_populates="team", cascade="all, delete-orphan", lazy="raise", order_by="TeamMember.joined_on"
    )


# Team names are unique per entity, regardless of case
Index("uq_teams_entity_name_lower", Team.entity_id, func.lower(Team.name), unique=True)


class TeamMember(UUIDPrimaryKeyMixin, Base):
    """Membership period. left_on NULL = current member; past members stay for history and old claims."""

    __tablename__ = "team_members"
    __table_args__ = (
        Index("uq_team_members_current", "team_id", "user_id", unique=True, postgresql_where=text("left_on IS NULL")),
    )

    team_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("teams.id", ondelete="CASCADE"), index=True, nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    joined_on: Mapped[date] = mapped_column(Date, server_default=func.current_date(), nullable=False)
    left_on: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    team: Mapped[Team] = relationship(back_populates="memberships", lazy="raise")
    user: Mapped[User] = relationship(lazy="raise")
