"""
Teams: groups of employees / managers inside one entity.

* A team belongs to exactly one entity; its members and lead must be in that entity.
* Members are employees or managers (finance / super admins are never members). The lead is a manager.
* Membership has a period (joined_on .. left_on). Removing someone keeps them as a past member
  (unless they were added today, then the row is simply deleted), so older claims still make sense.
* Moving a user to another entity, or giving them a role that can't be in teams, ends their memberships
  (see `detach_user`, called by the users service).
* Usage ('Claims', 'Spent on members') comes from claim form rows of participant fields that carry the
  team_id they were picked from.
"""
import logging
import re
import uuid
from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy import Select, exists, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, selectinload

from app.modules.auth.models import Role, User
from app.modules.entities.models import Entity
from app.modules.entities.schemas import EntityBrief
from app.modules.teams.models import Team, TeamMember
from app.modules.teams.schemas import (
    EligiblePerson,
    EntityCount,
    MatchPeopleIn,
    MatchPeopleOut,
    MemberOut,
    PastMemberOut,
    PersonBrief,
    TeamBrief,
    TeamDetail,
    TeamIn,
    TeamPatch,
    TeamRow,
    TeamsOverview,
    TeamUsage,
)
from app.shared.exceptions import BadRequestError, ConflictError, NotFoundError
from app.shared.utils import like_pattern

logger = logging.getLogger(__name__)

MEMBER_ROLES = (Role.EMPLOYEE, Role.MANAGER)
PREVIEW = 6

USAGE_SQL = text("""
    SELECT p->>'team_id' AS team_id, count(DISTINCT c.id) AS claims,
           coalesce(sum((p->>'amount')::numeric), 0) AS spent
    FROM expense_claims c
    CROSS JOIN LATERAL jsonb_path_query(c.form_values, 'lax $.values.*[*] ? (exists(@.team_id))') AS p
    WHERE c.form_values IS NOT NULL AND c.status <> 'REJECTED' AND p->>'team_id' = ANY(:ids)
    GROUP BY 1
""")


async def detach_user(db: AsyncSession, user: User, *, entity_id: uuid.UUID | None, role: Role) -> None:
    """Called before a user's entity / role change is committed: drop what no longer fits."""
    today = date.today()
    current = (await db.execute(
        select(TeamMember).join(Team, Team.id == TeamMember.team_id)
        .where(TeamMember.user_id == user.id, TeamMember.left_on.is_(None))
        .options(selectinload(TeamMember.team))
    )).scalars().all()
    for m in current:
        if role not in MEMBER_ROLES or m.team.entity_id != entity_id:
            if m.joined_on >= today:
                await db.delete(m)
            else:
                m.left_on = today
    led = (await db.execute(select(Team).where(Team.lead_id == user.id))).scalars().all()
    for team in led:
        if role != Role.MANAGER or team.entity_id != entity_id:
            team.lead_id = None


class TeamService:
    def __init__(self, db: AsyncSession, actor: User):
        self.db = db
        self.actor = actor

    # ------------------------------------------------------------- reads
    async def list(
        self, *, entity_id: uuid.UUID | None, search: str | None, is_active: bool | None, member_id: uuid.UUID | None,
    ) -> list[TeamRow]:
        stmt = self._base().join(Entity, Entity.id == Team.entity_id).order_by(Entity.name, func.lower(Team.name))
        if entity_id:
            stmt = stmt.where(Team.entity_id == entity_id)
        if is_active is not None:
            stmt = stmt.where(Team.is_active.is_(is_active))
        if member_id:
            stmt = stmt.where(exists().where(
                TeamMember.team_id == Team.id, TeamMember.user_id == member_id, TeamMember.left_on.is_(None)))
        if search and search.strip():
            pattern = like_pattern(search.strip())
            lead, person = aliased(User), aliased(User)
            stmt = stmt.where(or_(
                Team.name.ilike(pattern, escape="\\"),
                exists().where(lead.id == Team.lead_id, lead.full_name.ilike(pattern, escape="\\")),
                exists().where(
                    TeamMember.team_id == Team.id, TeamMember.left_on.is_(None), person.id == TeamMember.user_id,
                    or_(person.full_name.ilike(pattern, escape="\\"), person.email.ilike(pattern, escape="\\")),
                ),
            ))
        teams = list((await self.db.execute(stmt)).scalars().unique())
        usage = await self._usage([t.id for t in teams])
        return [self._row(t, usage) for t in teams]

    async def overview(self, entity_id: uuid.UUID | None) -> TeamsOverview:
        entities = (await self.db.execute(select(Entity).order_by(Entity.name))).scalars().all()
        counts = dict((await self.db.execute(select(Team.entity_id, func.count()).group_by(Team.entity_id))).all())
        in_team = exists().where(
            TeamMember.user_id == User.id, TeamMember.left_on.is_(None),
            Team.id == TeamMember.team_id, Team.is_active.is_(True))
        stmt = (select(User).where(User.role == Role.EMPLOYEE, User.is_active.is_(True), ~in_team)
                .order_by(User.full_name))
        if entity_id:
            stmt = stmt.where(User.entity_id == entity_id)
        loners = (await self.db.execute(stmt)).scalars().all()
        return TeamsOverview(
            total=sum(counts.values()),
            entities=[EntityCount(entity=EntityBrief.model_validate(e), teams=counts.get(e.id, 0)) for e in entities],
            employees_without_team=[PersonBrief.model_validate(u) for u in loners],
        )

    async def get(self, team_id: uuid.UUID) -> TeamDetail:
        team = await self._load(team_id)
        usage = await self._usage([team.id])
        current = sorted((m for m in team.memberships if m.left_on is None), key=lambda m: m.user.full_name.lower())
        past = sorted((m for m in team.memberships if m.left_on is not None), key=lambda m: m.left_on, reverse=True)

        other: dict[uuid.UUID, list[TeamBrief]] = defaultdict(list)
        if current:
            for user_id, tid, tname in (await self.db.execute(
                select(TeamMember.user_id, Team.id, Team.name).join(Team, Team.id == TeamMember.team_id)
                .where(TeamMember.user_id.in_([m.user_id for m in current]), TeamMember.left_on.is_(None),
                       Team.id != team.id)
                .order_by(Team.name)
            )).all():
                other[user_id].append(TeamBrief(id=tid, name=tname))

        return TeamDetail(
            **self._row(team, usage).model_dump(),
            members=[
                MemberOut(user=PersonBrief.model_validate(m.user), email=m.user.email, role=m.user.role,
                          is_active=m.user.is_active, is_lead=m.user_id == team.lead_id, joined_on=m.joined_on,
                          other_teams=other.get(m.user_id, []))
                for m in current
            ],
            past_members=[PastMemberOut(user=PersonBrief.model_validate(m.user), joined_on=m.joined_on, left_on=m.left_on)
                          for m in past],
            created_at=team.created_at, updated_at=team.updated_at,
        )

    async def eligible(self, entity_id: uuid.UUID, *, team_id: uuid.UUID | None, search: str | None) -> list[EligiblePerson]:
        """'Add people': active employees / managers of the entity who are not current members."""
        await self._entity(entity_id)
        stmt = select(User).where(User.entity_id == entity_id, User.is_active.is_(True), User.role.in_(MEMBER_ROLES))
        if team_id:
            stmt = stmt.where(~exists().where(
                TeamMember.team_id == team_id, TeamMember.user_id == User.id, TeamMember.left_on.is_(None)))
        if search and search.strip():
            pattern = like_pattern(search.strip())
            stmt = stmt.where(or_(User.full_name.ilike(pattern, escape="\\"), User.email.ilike(pattern, escape="\\"),
                                  User.job_title.ilike(pattern, escape="\\")))
        users = list((await self.db.execute(stmt.order_by(User.full_name))).scalars())
        teams = await self._teams_of([u.id for u in users])
        return [EligiblePerson(user=PersonBrief.model_validate(u), email=u.email, role=u.role, teams=teams.get(u.id, []))
                for u in users]

    async def match_people(self, data: MatchPeopleIn) -> MatchPeopleOut:
        """'Bulk import': match pasted emails / full names to people of the entity. Nothing is saved."""
        await self._entity(data.entity_id)
        tokens = list(dict.fromkeys(t.strip() for t in re.split(r"[\n,;]+", data.text) if t.strip()))
        people = list((await self.db.execute(
            select(User).where(User.entity_id == data.entity_id, User.is_active.is_(True), User.role.in_(MEMBER_ROLES))
        )).scalars())
        by_email = {u.email.lower(): u for u in people}
        by_name: dict[str, list[User]] = defaultdict(list)
        for u in people:
            by_name[" ".join(u.full_name.lower().split())].append(u)
        current: set[uuid.UUID] = set()
        if data.team_id:
            current = set((await self.db.execute(select(TeamMember.user_id).where(
                TeamMember.team_id == data.team_id, TeamMember.left_on.is_(None)))).scalars())

        found: dict[uuid.UUID, User] = {}
        out = MatchPeopleOut(matched=[])
        for token in tokens:
            key = token.lower()
            candidates = [by_email[key]] if key in by_email else by_name.get(" ".join(key.split()), [])
            if len(candidates) > 1:
                out.ambiguous.append(token)
            elif not candidates:
                out.unmatched.append(token)
            else:
                found[candidates[0].id] = candidates[0]
        teams = await self._teams_of(list(found))
        for u in sorted(found.values(), key=lambda u: u.full_name.lower()):
            if u.id in current:
                out.already_in_team.append(PersonBrief.model_validate(u))
            else:
                out.matched.append(EligiblePerson(user=PersonBrief.model_validate(u), email=u.email, role=u.role,
                                                  teams=teams.get(u.id, [])))
        return out

    # ------------------------------------------------------------ writes
    async def create(self, data: TeamIn) -> TeamDetail:
        await self._validate(data, team_id=None)
        team = Team(entity_id=data.entity_id, name=data.name, lead_id=data.lead_id,
                    cost_center=data.cost_center, is_active=data.is_active)
        team.memberships = [TeamMember(user_id=uid) for uid in dict.fromkeys(data.member_ids)]
        self.db.add(team)
        await self.db.commit()
        logger.info("team_created id=%s entity=%s members=%s by=%s", team.id, team.entity_id, len(team.memberships), self.actor.id)
        return await self.get(team.id)

    async def update(self, team_id: uuid.UUID, data: TeamIn) -> TeamDetail:
        team = await self._load(team_id)
        await self._validate(data, team_id=team.id)
        team.entity_id, team.name, team.lead_id = data.entity_id, data.name, data.lead_id
        team.cost_center, team.is_active = data.cost_center, data.is_active

        today = date.today()
        wanted = list(dict.fromkeys(data.member_ids))
        current = {m.user_id: m for m in team.memberships if m.left_on is None}
        for user_id, m in current.items():
            if user_id not in wanted:
                if m.joined_on >= today:
                    team.memberships.remove(m)  # added today, removed today: no history needed
                else:
                    m.left_on = today
        team.memberships.extend(TeamMember(user_id=uid) for uid in wanted if uid not in current)
        await self.db.commit()
        logger.info("team_saved id=%s members=%s by=%s", team.id, len(wanted), self.actor.id)
        self.db.expire_all()
        return await self.get(team_id)

    async def patch(self, team_id: uuid.UUID, data: TeamPatch) -> TeamDetail:
        team = await self._load(team_id)
        team.is_active = data.is_active
        await self.db.commit()
        return await self.get(team.id)

    async def delete(self, team_id: uuid.UUID) -> None:
        team = await self._load(team_id)
        if (await self._usage([team.id])).get(team.id, TeamUsage()).claims:
            raise ConflictError("This team was used on claims; deactivate it instead")
        await self.db.delete(team)
        await self.db.commit()
        logger.info("team_deleted id=%s by=%s", team_id, self.actor.id)

    # ----------------------------------------------------------- helpers
    def _base(self) -> Select:
        return select(Team).options(
            selectinload(Team.entity), selectinload(Team.lead),
            selectinload(Team.memberships).selectinload(TeamMember.user),
        )

    async def _load(self, team_id: uuid.UUID) -> Team:
        team = (await self.db.execute(self._base().where(Team.id == team_id))).scalar_one_or_none()
        if team is None:
            raise NotFoundError("Team not found")
        return team

    async def _entity(self, entity_id: uuid.UUID) -> Entity:
        entity = await self.db.get(Entity, entity_id)
        if entity is None:
            raise NotFoundError("Entity not found")
        return entity

    async def _validate(self, data: TeamIn, *, team_id: uuid.UUID | None) -> None:
        if not data.name:
            raise BadRequestError("Team name is required")
        entity = await self._entity(data.entity_id)
        if not entity.is_active:
            raise BadRequestError("Entity is inactive")

        clash = select(Team.id).where(Team.entity_id == data.entity_id, func.lower(Team.name) == data.name.lower())
        if team_id:
            clash = clash.where(Team.id != team_id)
        if (await self.db.execute(clash)).first():
            raise ConflictError(f"{entity.name} already has a team named '{data.name}'")

        if data.lead_id:
            lead = await self.db.get(User, data.lead_id)
            if lead is None or lead.entity_id != data.entity_id or lead.role != Role.MANAGER or not lead.is_active:
                raise BadRequestError("Team lead must be an active manager of the team's entity")

        ids = list(dict.fromkeys(data.member_ids))
        if ids:
            users = {u.id: u for u in (await self.db.execute(select(User).where(User.id.in_(ids)))).scalars()}
            bad = [users[i].full_name if i in users else str(i) for i in ids
                   if i not in users or users[i].entity_id != data.entity_id or users[i].role not in MEMBER_ROLES
                   or not users[i].is_active]
            if bad:
                raise BadRequestError(
                    f"Not active employees / managers of {entity.name}: {', '.join(bad[:10])}"
                    + (f" and {len(bad) - 10} more" if len(bad) > 10 else ""))

    async def _teams_of(self, user_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[TeamBrief]]:
        out: dict[uuid.UUID, list[TeamBrief]] = defaultdict(list)
        if user_ids:
            for user_id, tid, tname in (await self.db.execute(
                select(TeamMember.user_id, Team.id, Team.name).join(Team, Team.id == TeamMember.team_id)
                .where(TeamMember.user_id.in_(user_ids), TeamMember.left_on.is_(None)).order_by(Team.name)
            )).all():
                out[user_id].append(TeamBrief(id=tid, name=tname))
        return out

    async def _usage(self, team_ids: list[uuid.UUID]) -> dict[uuid.UUID, TeamUsage]:
        if not team_ids:
            return {}
        rows = (await self.db.execute(USAGE_SQL, {"ids": [str(i) for i in team_ids]})).all()
        return {uuid.UUID(tid): TeamUsage(claims=claims, spent=spent or Decimal(0)) for tid, claims, spent in rows}

    @staticmethod
    def _row(team: Team, usage: dict[uuid.UUID, TeamUsage]) -> TeamRow:
        current = sorted((m for m in team.memberships if m.left_on is None), key=lambda m: m.user.full_name.lower())
        return TeamRow(
            id=team.id, name=team.name, entity=EntityBrief.model_validate(team.entity),
            lead=PersonBrief.model_validate(team.lead) if team.lead else None,
            cost_center=team.cost_center, effective_cost_center=team.cost_center or team.entity.cost_center,
            is_active=team.is_active, member_count=len(current),
            members_preview=[PersonBrief.model_validate(m.user) for m in current[:PREVIEW]],
            usage=usage.get(team.id, TeamUsage()),
        )
