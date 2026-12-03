"""
Employee 'new claim' flow (mobile app):

  1. GET /new-claim/categories              Choose category (my entity only)
  2. GET /new-claim/categories/{id}         Form fields as the super admin built them + tags / budgets / letterhead
  3. GET /new-claim/teams?category_id&tag_id  Teams of my entity; picking one fills the participant rows
  4. POST /expense-categories/{id}/form/evaluate   Live totals / errors while typing (existing)
  5. POST /claims                           Submit (team / member rows are checked against my entity)
"""
import uuid
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.modules.auth.models import User
from app.modules.dashboard.service import initials
from app.modules.entities.models import Entity
from app.modules.expense.models import (
    BudgetType,
    CategoryEntity,
    ExpenseCategory,
    ExpenseClaim,
    ExpenseSubcategory,
    ExpenseTag,
)
from app.modules.forms.models import FormVersion
from app.modules.forms.schemas import FieldType, FormField, FormVersionOut
from app.modules.forms.service import FormService, latest_version, tag_budget
from app.modules.new_claim.schemas import (
    CategoryCard,
    CategoryChoiceOut,
    Letterhead,
    NewClaimFormOut,
    SubcategoryChoice,
    TagChoice,
    TeamChoice,
    TeamMemberChoice,
    TeamPickerField,
)
from app.modules.teams.models import Team, TeamMember
from app.shared.exceptions import BadRequestError, ForbiddenError, NotFoundError


def _fields(version: FormVersion | None) -> list[FormField]:
    return [FormField.model_validate(f) for f in version.fields] if version else []


def _team_fields(fields: list[FormField]) -> list[TeamPickerField]:
    return [
        TeamPickerField(key=f.key, label=f.label, total_must_match_claim_amount=f.total_must_match_claim_amount,
                        duplicate_check_field=f.duplicate_check_field)
        for f in fields if f.type == FieldType.PARTICIPANT_AMOUNTS and f.team_picker
    ]


class NewClaimService:
    def __init__(self, db: AsyncSession, user: User):
        if user.entity_id is None:
            raise ForbiddenError("Your account is not assigned to an entity")
        self.db = db
        self.user = user
        self.entity_id = user.entity_id

    # ----------------------------------------------------------- categories
    async def categories(self) -> CategoryChoiceOut:
        cats = list((await self.db.execute(
            select(ExpenseCategory)
            .join(CategoryEntity, CategoryEntity.category_id == ExpenseCategory.id)
            .where(CategoryEntity.entity_id == self.entity_id, ExpenseCategory.is_active.is_(True))
            .options(selectinload(ExpenseCategory.tags))
        )).scalars())
        last_used = dict((await self.db.execute(
            select(ExpenseClaim.category_id, func.max(ExpenseClaim.submitted_at))
            .where(ExpenseClaim.claimant_id == self.user.id).group_by(ExpenseClaim.category_id)
        )).all())
        cards = [await self._card(c, last_used.get(c.id)) for c in cats]
        # recently used first, then A-Z
        cards.sort(key=lambda c: (c.last_used_at is None, -(c.last_used_at.timestamp() if c.last_used_at else 0), c.name.lower()))
        return CategoryChoiceOut(entity=await self._letterhead(), categories=cards)

    async def _card(self, category: ExpenseCategory, last_used, version: FormVersion | None = None) -> CategoryCard:
        version = version or await latest_version(self.db, category.id)
        fields = _fields(version)
        return CategoryCard(
            id=category.id, name=category.name, initials=initials(category.name), colour=category.colour,
            description=category.description, tags=[t.name for t in category.tags if t.is_active],
            field_count=sum(1 for f in fields if f.type != FieldType.SECTION), has_form=version is not None,
            uses_teams=bool(_team_fields(fields)), last_used_at=last_used,
        )

    async def _letterhead(self) -> Letterhead:
        e = await self.db.get(Entity, self.entity_id)
        return Letterhead(id=e.id, name=e.name, legal_name=e.legal_name, address=e.address, cost_center=e.cost_center)

    async def _category(self, category_id: uuid.UUID) -> ExpenseCategory:
        category = (await self.db.execute(
            select(ExpenseCategory).where(ExpenseCategory.id == category_id)
            .options(selectinload(ExpenseCategory.tags), selectinload(ExpenseCategory.subcategories))
        )).scalar_one_or_none()
        if category is None or not category.is_active or await self.db.get(CategoryEntity, (category_id, self.entity_id)) is None:
            raise NotFoundError("Category not found")
        return category

    # ----------------------------------------------------------------- form
    async def form(self, category_id: uuid.UUID) -> NewClaimFormOut:
        category = await self._category(category_id)
        version = await latest_version(self.db, category_id)
        last_used = (await self.db.execute(
            select(func.max(ExpenseClaim.submitted_at))
            .where(ExpenseClaim.claimant_id == self.user.id, ExpenseClaim.category_id == category_id)
        )).scalar_one()
        form: FormVersionOut = await FormService(self.db, self.user).current(category_id)
        tags = [TagChoice(id=t.id, name=t.name, budget=await tag_budget(self.db, category, self.entity_id, t.id))
                for t in category.tags if t.is_active]
        return NewClaimFormOut(
            category=await self._card(category, last_used, version),
            entity=await self._letterhead(),
            budget_type=category.budget_type,
            tags=tags,
            subcategories=[SubcategoryChoice(id=s.id, name=s.name) for s in category.subcategories if s.is_active],
            document_checklist=list(category.document_checklist or []),
            bill_required_above=category.bill_required_above,
            form=form,
            team_fields=_team_fields(form.fields),
        )

    # ---------------------------------------------------------------- teams
    async def teams(self, category_id: uuid.UUID | None, tag_id: uuid.UUID | None, search: str | None) -> list[TeamChoice]:
        per_person: Decimal | None = None
        per_event: Decimal | None = None
        if tag_id:
            tag = await self.db.get(ExpenseTag, tag_id)
            if tag is None or not tag.is_active or (category_id and tag.category_id != category_id):
                raise BadRequestError("Tag does not belong to this category")
            category = await self._category(tag.category_id)
            budget = await tag_budget(self.db, category, self.entity_id, tag_id)
            if budget is not None:
                per_person = budget if category.budget_type == BudgetType.PER_PERSON else None
                per_event = budget if category.budget_type == BudgetType.PER_EVENT else None
        elif category_id:
            await self._category(category_id)

        stmt = (
            select(Team)
            .where(Team.entity_id == self.entity_id, Team.is_active.is_(True))
            .options(selectinload(Team.lead),
                     selectinload(Team.memberships.and_(TeamMember.left_on.is_(None))).selectinload(TeamMember.user))
            .order_by(func.lower(Team.name))
        )
        if search and search.strip():
            stmt = stmt.where(Team.name.ilike(f"%{search.strip()}%"))
        out = []
        for team in (await self.db.execute(stmt)).scalars():
            people = sorted((m.user for m in team.memberships if m.user.is_active),
                            key=lambda u: (u.id != team.lead_id, u.full_name.lower()))
            share = per_person
            if per_event is not None and people:
                share = (per_event / len(people)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            members = [TeamMemberChoice(user_id=u.id, name=u.full_name, job_title=u.job_title,
                                        is_lead=u.id == team.lead_id, is_me=u.id == self.user.id, amount=share)
                       for u in people]
            out.append(TeamChoice(
                id=team.id, name=team.name, lead=team.lead.full_name if team.lead else None,
                cost_center=team.cost_center, members=members,
                total=share * len(members) if share is not None else None,
            ))
        return out


async def check_participant_rows(db: AsyncSession, entity_id: uuid.UUID, fields: list[FormField], values: dict) -> list[dict]:
    """On submit: teams and people on participant rows must belong to the claimant's entity."""
    errors: list[dict] = []
    for f in fields:
        if f.type != FieldType.PARTICIPANT_AMOUNTS:
            continue
        rows = [r for r in values.get(f.key) or [] if isinstance(r, dict)]
        team_ids = {uuid.UUID(r["team_id"]) for r in rows if r.get("team_id")}
        user_ids = {uuid.UUID(r["user_id"]) for r in rows if r.get("user_id")}
        ok_teams = set((await db.execute(select(Team.id).where(
            Team.id.in_(team_ids), Team.entity_id == entity_id, Team.is_active.is_(True)))).scalars()) if team_ids else set()
        ok_users = set((await db.execute(select(User.id).where(
            User.id.in_(user_ids), User.entity_id == entity_id, User.is_active.is_(True)))).scalars()) if user_ids else set()
        for i, r in enumerate(rows, start=1):
            if r.get("team_id") and uuid.UUID(r["team_id"]) not in ok_teams:
                errors.append({"field": f.key, "message": f"Row {i}: team is not an active team of your entity"})
            if r.get("user_id") and uuid.UUID(r["user_id"]) not in ok_users:
                errors.append({"field": f.key, "message": f"Row {i}: {r.get('name') or 'person'} is not an active employee of your entity"})
    return errors
