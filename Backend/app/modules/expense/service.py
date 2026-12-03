import logging
import uuid
from collections import defaultdict
from datetime import date

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.modules.auth.models import Role, User
from app.modules.auth.permissions import is_super_admin, scoped_entity_id
from app.modules.business_rules.service import get_effective_rules
from app.modules.entities.models import Entity
from app.modules.expense.models import (
    BudgetType,
    CategoryEntity,
    ClaimAction,
    ClaimActivity,
    ClaimStatus,
    ExpenseCategory,
    ExpenseClaim,
    ExpenseSubcategory,
    ExpenseTag,
    GLAccount,
)
from app.modules.expense.schemas import (
    CategoryCreate,
    CategoryEntityOut,
    CategoryOut,
    CategoryUpdate,
    ClaimCreate,
    ClaimOut,
    GLAccountCreate,
    GLAccountOut,
    GLAccountUpdate,
    SubcategoryIn,
    SubcategoryOut,
    SubcategoryUpdate,
    TagBudgetIn,
    TagBudgetOut,
    TagIn,
    TagOut,
    TagUpdate,
)
from app.shared.exceptions import BadRequestError, ConflictError, ForbiddenError, FormValidationError, NotFoundError
from app.shared.utils import Page, PageParams

logger = logging.getLogger(__name__)


async def category_enabled_for_entity(db: AsyncSession, category_id: uuid.UUID, entity_id: uuid.UUID) -> bool:
    return await db.get(CategoryEntity, (category_id, entity_id)) is not None


def _ensure_super_admin(actor: User) -> None:
    if actor.role != Role.SUPER_ADMIN:
        raise ForbiddenError("Only a super admin can manage categories and GL codes")


async def _commit(db: AsyncSession, message: str) -> None:
    try:
        await db.commit()
    except IntegrityError as exc:  # lost a race on a unique name/code
        await db.rollback()
        raise ConflictError(message) from exc


# ======================================================================= GL
class GLAccountService:
    def __init__(self, db: AsyncSession, actor: User):
        self.db = db
        self.actor = actor

    async def list(self, include_inactive: bool) -> list[GLAccountOut]:
        stmt = select(GLAccount).order_by(GLAccount.code)
        if not include_inactive:
            stmt = stmt.where(GLAccount.is_active.is_(True))
        return [GLAccountOut.model_validate(g) for g in (await self.db.execute(stmt)).scalars()]

    async def create(self, data: GLAccountCreate) -> GLAccountOut:
        _ensure_super_admin(self.actor)
        if (await self.db.execute(select(GLAccount.id).where(GLAccount.code == data.code))).first():
            raise ConflictError("A GL account with this code already exists")
        gl = GLAccount(code=data.code, name=data.name, is_active=True)
        self.db.add(gl)
        await _commit(self.db, "A GL account with this code already exists")
        return GLAccountOut.model_validate(gl)

    async def update(self, gl_id: uuid.UUID, data: GLAccountUpdate) -> GLAccountOut:
        _ensure_super_admin(self.actor)
        gl = await self.db.get(GLAccount, gl_id)
        if gl is None:
            raise NotFoundError("GL account not found")
        for k, v in data.model_dump(exclude_unset=True).items():
            if v is not None:
                setattr(gl, k, v)
        await self.db.commit()
        return GLAccountOut.model_validate(gl)


# ================================================================ category
NULLABLE_FIELDS = {
    "description", "default_gl_account_id", "cost_center", "colour", "accounting_notes", "bill_required_above",
}
SCALAR_FIELDS = NULLABLE_FIELDS | {"name", "is_active", "budget_type", "document_checklist", "finance_can_change_gl_and_cost_center"}


class CategoryService:
    """Everyone reads the categories of their own entity; only super admin creates or changes them."""

    def __init__(self, db: AsyncSession, actor: User):
        self.db = db
        self.actor = actor

    # ------------------------------------------------------------- reads
    async def list(self, *, include_inactive: bool) -> list[CategoryOut]:
        include_inactive = include_inactive and self.actor.role in (Role.SUPER_ADMIN, Role.FINANCE)
        stmt = select(ExpenseCategory.id).order_by(ExpenseCategory.name)
        if not is_super_admin(self.actor):
            stmt = stmt.join(CategoryEntity, CategoryEntity.category_id == ExpenseCategory.id).where(
                CategoryEntity.entity_id == scoped_entity_id(self.actor)
            )
        if not include_inactive:
            stmt = stmt.where(ExpenseCategory.is_active.is_(True))
        ids = list((await self.db.execute(stmt)).scalars())
        return await self._build(ids, include_inactive=include_inactive)

    async def get(self, category_id: uuid.UUID) -> CategoryOut:
        if not is_super_admin(self.actor) and not await category_enabled_for_entity(
            self.db, category_id, scoped_entity_id(self.actor)
        ):
            raise NotFoundError("Category not found")
        out = await self._build([category_id], include_inactive=True)
        if not out:
            raise NotFoundError("Category not found")
        return out[0]

    # ------------------------------------------------------------ writes
    async def create(self, data: CategoryCreate) -> CategoryOut:
        _ensure_super_admin(self.actor)
        if await self._name_taken(data.name):
            raise ConflictError("A category with this name already exists")
        await self._ensure_entities(data.entity_ids)
        await self._ensure_gl(data.default_gl_account_id)
        self._ensure_unique_names([t.name for t in data.tags], "tag")
        self._ensure_unique_names([s.name for s in data.subcategories], "subcategory")
        for t in data.tags:
            self._check_budgets(data.budget_type, t.budgets, set(data.entity_ids))
        for s in data.subcategories:
            await self._ensure_gl(s.gl_account_id)

        category = ExpenseCategory(
            **data.model_dump(include=SCALAR_FIELDS),
            entity_links=[CategoryEntity(entity_id=eid) for eid in data.entity_ids],
        )
        self.db.add(category)
        await self.db.flush()
        for t in data.tags:
            await self._add_tag(category.id, t)
        for s in data.subcategories:
            self.db.add(ExpenseSubcategory(category_id=category.id, name=s.name, gl_account_id=s.gl_account_id, is_active=True))
        await _commit(self.db, "A category, tag or subcategory with this name already exists")
        logger.info("category_created id=%s name=%s by=%s", category.id, category.name, self.actor.id)
        return await self.get(category.id)

    async def update(self, category_id: uuid.UUID, data: CategoryUpdate) -> CategoryOut:
        _ensure_super_admin(self.actor)
        category = await self._get_model(category_id)
        changes = data.model_dump(exclude_unset=True)
        changes = {k: v for k, v in changes.items() if v is not None or k in NULLABLE_FIELDS}

        if "name" in changes and await self._name_taken(changes["name"], exclude_id=category.id):
            raise ConflictError("A category with this name already exists")
        if "default_gl_account_id" in changes:
            await self._ensure_gl(changes["default_gl_account_id"])

        if "entity_ids" in changes:
            new_ids = changes.pop("entity_ids")
            await self._ensure_entities(new_ids)
            await self._replace_entities(category, set(new_ids))

        for k, v in changes.items():
            setattr(category, k, v)
        await _commit(self.db, "A category with this name already exists")
        logger.info("category_updated id=%s by=%s fields=%s", category.id, self.actor.id, sorted(changes))
        return await self.get(category.id)

    async def create_tag(self, category_id: uuid.UUID, data: TagIn) -> TagOut:
        _ensure_super_admin(self.actor)
        category = await self._get_model(category_id)
        if await self._child_name_taken(ExpenseTag, category_id, data.name):
            raise ConflictError("This category already has a tag with this name")
        self._check_budgets(category.budget_type, data.budgets, await self._entity_ids(category_id))
        tag = await self._add_tag(category_id, data)
        await _commit(self.db, "This category already has a tag with this name")
        return await self._tag_out(category_id, tag.id)

    async def update_tag(self, tag_id: uuid.UUID, data: TagUpdate) -> TagOut:
        _ensure_super_admin(self.actor)
        tag = await self.db.get(ExpenseTag, tag_id)
        if tag is None:
            raise NotFoundError("Tag not found")
        changes = {k: v for k, v in data.model_dump(exclude_unset=True).items() if v is not None}
        if "name" in changes and await self._child_name_taken(ExpenseTag, tag.category_id, changes["name"], tag.id):
            raise ConflictError("This category already has a tag with this name")
        for k, v in changes.items():
            setattr(tag, k, v)
        await _commit(self.db, "This category already has a tag with this name")
        return await self._tag_out(tag.category_id, tag.id)

    async def create_subcategory(self, category_id: uuid.UUID, data: SubcategoryIn) -> SubcategoryOut:
        _ensure_super_admin(self.actor)
        await self._get_model(category_id)
        if await self._child_name_taken(ExpenseSubcategory, category_id, data.name):
            raise ConflictError("This category already has a subcategory with this name")
        await self._ensure_gl(data.gl_account_id)
        sub = ExpenseSubcategory(category_id=category_id, name=data.name, gl_account_id=data.gl_account_id, is_active=True)
        self.db.add(sub)
        await _commit(self.db, "This category already has a subcategory with this name")
        return await self._subcategory_out(sub.id)

    async def update_subcategory(self, sub_id: uuid.UUID, data: SubcategoryUpdate) -> SubcategoryOut:
        _ensure_super_admin(self.actor)
        sub = await self.db.get(ExpenseSubcategory, sub_id)
        if sub is None:
            raise NotFoundError("Subcategory not found")
        changes = data.model_dump(exclude_unset=True)
        changes = {k: v for k, v in changes.items() if v is not None or k == "gl_account_id"}
        if "name" in changes and await self._child_name_taken(ExpenseSubcategory, sub.category_id, changes["name"], sub.id):
            raise ConflictError("This category already has a subcategory with this name")
        if "gl_account_id" in changes:
            await self._ensure_gl(changes["gl_account_id"])
        for k, v in changes.items():
            setattr(sub, k, v)
        await _commit(self.db, "This category already has a subcategory with this name")
        return await self._subcategory_out(sub.id)

    # ------------------------------------------------------- validation
    async def _ensure_entities(self, entity_ids: list[uuid.UUID]) -> None:
        found = set((await self.db.execute(select(Entity.id).where(Entity.id.in_(entity_ids)))).scalars())
        missing = [str(e) for e in entity_ids if e not in found]
        if missing:
            raise NotFoundError(f"Entity not found: {', '.join(missing[:5])}")

    async def _ensure_gl(self, gl_id: uuid.UUID | None) -> None:
        if gl_id is None:
            return
        gl = await self.db.get(GLAccount, gl_id)
        if gl is None or not gl.is_active:
            raise NotFoundError("GL account not found")

    @staticmethod
    def _ensure_unique_names(names: list[str], kind: str) -> None:
        lowered = [n.lower() for n in names]
        if len(set(lowered)) != len(lowered):
            raise BadRequestError(f"Duplicate {kind} names")

    @staticmethod
    def _check_budgets(budget_type: BudgetType, budgets: list[TagBudgetIn], allowed_entities: set[uuid.UUID]) -> None:
        if not budgets:
            return
        if budget_type == BudgetType.NONE:
            raise BadRequestError("Choose a budget type before adding tag budgets")
        ids = [b.entity_id for b in budgets]
        if len(set(ids)) != len(ids):
            raise BadRequestError("A tag can have only one budget per entity")
        if not set(ids) <= allowed_entities:
            raise BadRequestError("Tag budgets can only be set for entities that use this category")

    # ---------------------------------------------------------- helpers
    async def _add_tag(self, category_id: uuid.UUID, data: TagIn) -> ExpenseTag:
        from app.modules.events.models import TagBudget  # events.models imports this module's models

        tag = ExpenseTag(category_id=category_id, name=data.name, is_active=True)
        self.db.add(tag)
        await self.db.flush()
        for b in data.budgets:
            self.db.add(TagBudget(entity_id=b.entity_id, tag_id=tag.id, amount=b.amount, updated_by_id=self.actor.id))
        return tag

    async def _replace_entities(self, category: ExpenseCategory, new_ids: set[uuid.UUID]) -> None:
        from app.modules.events.models import TagBudget

        current = await self._entity_ids(category.id)
        removed = current - new_ids
        if removed:
            await self.db.execute(
                delete(CategoryEntity).where(CategoryEntity.category_id == category.id, CategoryEntity.entity_id.in_(removed))
            )
            # budgets for entities that can no longer use the category are meaningless
            tag_ids = select(ExpenseTag.id).where(ExpenseTag.category_id == category.id)
            await self.db.execute(delete(TagBudget).where(TagBudget.entity_id.in_(removed), TagBudget.tag_id.in_(tag_ids)))
        self.db.add_all(CategoryEntity(category_id=category.id, entity_id=eid) for eid in new_ids - current)

    async def _entity_ids(self, category_id: uuid.UUID) -> set[uuid.UUID]:
        stmt = select(CategoryEntity.entity_id).where(CategoryEntity.category_id == category_id)
        return set((await self.db.execute(stmt)).scalars())

    async def _get_model(self, category_id: uuid.UUID) -> ExpenseCategory:
        category = await self.db.get(ExpenseCategory, category_id)
        if category is None:
            raise NotFoundError("Category not found")
        return category

    async def _name_taken(self, name: str, *, exclude_id: uuid.UUID | None = None) -> bool:
        stmt = select(ExpenseCategory.id).where(func.lower(ExpenseCategory.name) == name.lower())
        if exclude_id:
            stmt = stmt.where(ExpenseCategory.id != exclude_id)
        return (await self.db.execute(stmt.limit(1))).first() is not None

    async def _child_name_taken(self, model, category_id: uuid.UUID, name: str, exclude_id: uuid.UUID | None = None) -> bool:
        stmt = select(model.id).where(model.category_id == category_id, func.lower(model.name) == name.lower())
        if exclude_id:
            stmt = stmt.where(model.id != exclude_id)
        return (await self.db.execute(stmt.limit(1))).first() is not None

    async def _tag_out(self, category_id: uuid.UUID, tag_id: uuid.UUID) -> TagOut:
        category = (await self._build([category_id], include_inactive=True))[0]
        return next(t for t in category.tags if t.id == tag_id)

    async def _subcategory_out(self, sub_id: uuid.UUID) -> SubcategoryOut:
        stmt = (
            select(ExpenseSubcategory)
            .where(ExpenseSubcategory.id == sub_id)
            .options(selectinload(ExpenseSubcategory.gl_account))
            .execution_options(populate_existing=True)
        )
        sub = (await self.db.execute(stmt)).scalar_one()
        return SubcategoryOut(
            id=sub.id, name=sub.name, is_active=sub.is_active,
            gl_account=GLAccountOut.model_validate(sub.gl_account) if sub.gl_account else None,
        )

    async def _build(self, ids: list[uuid.UUID], *, include_inactive: bool) -> list[CategoryOut]:
        """Assemble full category payloads with a fixed number of queries."""
        from app.modules.events.models import TagBudget

        if not ids:
            return []
        stmt = (
            select(ExpenseCategory)
            .where(ExpenseCategory.id.in_(ids))
            .options(
                selectinload(ExpenseCategory.default_gl_account),
                selectinload(ExpenseCategory.tags),
                selectinload(ExpenseCategory.subcategories).selectinload(ExpenseSubcategory.gl_account),
                selectinload(ExpenseCategory.entity_links).selectinload(CategoryEntity.entity),
            )
            .execution_options(populate_existing=True)
        )
        categories = {c.id: c for c in (await self.db.execute(stmt)).scalars()}

        # Non-super-admins only see their own entity's column
        own_entity = None if is_super_admin(self.actor) else scoped_entity_id(self.actor)
        entity_ids = {link.entity_id for c in categories.values() for link in c.entity_links}
        tag_ids = [t.id for c in categories.values() for t in c.tags]

        emp_counts = dict(
            (await self.db.execute(
                select(User.entity_id, func.count())
                .where(User.entity_id.in_(entity_ids), User.is_active.is_(True))
                .group_by(User.entity_id)
            )).all()
        ) if entity_ids else {}
        claim_counts = dict(
            (await self.db.execute(
                select(ExpenseClaim.tag_id, func.count()).where(ExpenseClaim.tag_id.in_(tag_ids)).group_by(ExpenseClaim.tag_id)
            )).all()
        ) if tag_ids else {}
        budgets: dict[uuid.UUID, list[TagBudgetOut]] = defaultdict(list)
        if tag_ids:
            rows = await self.db.execute(
                select(TagBudget.tag_id, TagBudget.entity_id, Entity.name, TagBudget.amount)
                .join(Entity, Entity.id == TagBudget.entity_id)
                .where(TagBudget.tag_id.in_(tag_ids))
                .order_by(Entity.name)
            )
            for tag_id, ent_id, ent_name, amount in rows.all():
                if own_entity is None or ent_id == own_entity:
                    budgets[tag_id].append(TagBudgetOut(entity_id=ent_id, entity_name=ent_name, amount=amount))

        out = []
        for cid in ids:
            c = categories.get(cid)
            if c is None:
                continue
            entities = sorted(
                (
                    CategoryEntityOut(
                        id=link.entity.id, name=link.entity.name, code=link.entity.code,
                        cost_center=link.entity.cost_center, employee_count=emp_counts.get(link.entity_id, 0),
                    )
                    for link in c.entity_links
                    if own_entity is None or link.entity_id == own_entity
                ),
                key=lambda e: e.name.lower(),
            )
            out.append(
                CategoryOut(
                    id=c.id, name=c.name, description=c.description,
                    default_gl_account=GLAccountOut.model_validate(c.default_gl_account) if c.default_gl_account else None,
                    cost_center=c.cost_center, is_active=c.is_active, colour=c.colour, entities=entities,
                    budget_type=c.budget_type,
                    tags=[
                        TagOut(id=t.id, category_id=c.id, name=t.name, is_active=t.is_active,
                               claim_count=claim_counts.get(t.id, 0), budgets=budgets.get(t.id, []))
                        for t in c.tags if include_inactive or t.is_active
                    ],
                    subcategories=[
                        SubcategoryOut(
                            id=s.id, name=s.name, is_active=s.is_active,
                            gl_account=GLAccountOut.model_validate(s.gl_account) if s.gl_account else None,
                        )
                        for s in c.subcategories if include_inactive or s.is_active
                    ],
                    document_checklist=c.document_checklist, accounting_notes=c.accounting_notes,
                    bill_required_above=c.bill_required_above,
                    finance_can_change_gl_and_cost_center=c.finance_can_change_gl_and_cost_center,
                    created_at=c.created_at, updated_at=c.updated_at,
                )
            )
        return out


# =================================================================== claims
class ClaimService:
    """Claim submission. Approval / payment workflow belongs to the approval & finance modules."""

    def __init__(self, db: AsyncSession, actor: User):
        self.db = db
        self.actor = actor

    async def submit(self, data: ClaimCreate) -> ClaimOut:
        from app.modules.events.models import Event, EventParticipant  # events.models imports expense.models

        entity_id = scoped_entity_id(self.actor)
        if entity_id is None:
            raise ForbiddenError("Super admins without an entity cannot submit claims")

        category_id, tag_id = data.category_id, data.tag_id
        if data.event_id:
            event = await self.db.get(Event, data.event_id)
            if event is None or event.entity_id != entity_id or not event.is_active:
                raise NotFoundError("Event not found")
            is_participant = await self.db.get(EventParticipant, (event.id, self.actor.id)) is not None
            if not is_participant and event.created_by_id != self.actor.id:
                raise ForbiddenError("Only participants or the organiser can claim for this event")
            if tag_id and tag_id != event.tag_id:
                raise BadRequestError("tag_id must match the event's tag")
            tag_id = event.tag_id

        tag = await self.db.get(ExpenseTag, tag_id) if tag_id else None
        if tag_id and (tag is None or not tag.is_active):
            raise NotFoundError("Tag not found")
        if tag:
            if category_id and category_id != tag.category_id:
                raise BadRequestError("Tag does not belong to this category")
            category_id = tag.category_id
        if category_id is None:
            raise BadRequestError("category_id is required")
        category = await self.db.get(ExpenseCategory, category_id)
        if category is None or not category.is_active or not await category_enabled_for_entity(self.db, category_id, entity_id):
            raise NotFoundError("Category not found")
        if data.subcategory_id:
            sub = await self.db.get(ExpenseSubcategory, data.subcategory_id)
            if sub is None or sub.category_id != category_id or not sub.is_active:
                raise BadRequestError("Subcategory does not belong to this category")

        await self._apply_submission_rules(entity_id, data.expense_date)
        amount, form_version_id, form_values = await self._apply_form(category, entity_id, tag_id, data)

        claim = ExpenseClaim(
            claimant_id=self.actor.id,
            entity_id=entity_id,
            category_id=category_id,
            subcategory_id=data.subcategory_id,
            tag_id=tag_id,
            event_id=data.event_id,
            title=data.title or category.name,
            description=data.description,
            expense_date=data.expense_date,
            amount=amount,
            status=ClaimStatus.SUBMITTED,
            form_version_id=form_version_id,
            form_values=form_values,
        )
        self.db.add(claim)
        await self.db.flush()
        self.db.add(ClaimActivity(claim_id=claim.id, actor_id=self.actor.id, action=ClaimAction.SUBMITTED))
        await self.db.commit()
        await self.db.refresh(claim)
        logger.info("claim_submitted id=%s by=%s amount=%s event=%s", claim.id, self.actor.id, claim.amount, claim.event_id)
        return ClaimOut.model_validate(claim)

    async def get(self, claim_id: uuid.UUID) -> ClaimOut:
        claim = await self.db.get(ExpenseClaim, claim_id)
        if claim is None:
            raise NotFoundError("Claim not found")
        if claim.claimant_id != self.actor.id:
            staff = self.actor.role in (Role.SUPER_ADMIN, Role.FINANCE)
            if not staff or (not is_super_admin(self.actor) and claim.entity_id != scoped_entity_id(self.actor)):
                raise NotFoundError("Claim not found")
        return ClaimOut.model_validate(claim)

    async def _apply_form(self, category: ExpenseCategory, entity_id: uuid.UUID, tag_id: uuid.UUID | None, data: ClaimCreate):
        """Validate form values against the category's latest form. Returns (amount, version id, stored values)."""
        from app.modules.forms.engine import evaluate, to_json  # forms imports expense
        from app.modules.forms.service import compile_version, latest_version, tag_budget

        version = await latest_version(self.db, category.id)
        if version is None:
            if data.amount is None:
                raise BadRequestError("amount is required")
            return data.amount, None, None

        compiled = compile_version(version)
        context = {"tagBudget": await tag_budget(self.db, category, entity_id, tag_id)}
        result = evaluate(compiled, data.form_values or {}, context)
        if not result.valid:
            raise FormValidationError(details=[e.model_dump() for e in result.errors])
        from app.modules.new_claim.service import check_participant_rows  # new_claim imports expense

        team_errors = await check_participant_rows(self.db, entity_id, compiled.fields, result.values)
        if team_errors:
            raise FormValidationError(details=team_errors)

        amount = data.amount
        if compiled.claim_amount_key:
            form_amount = result.values[compiled.claim_amount_key]
            if amount is not None and amount != form_amount:
                raise BadRequestError("amount does not match the form's claimed amount")
            amount = form_amount
        if amount is None or amount <= 0:
            raise BadRequestError("amount is required and must be greater than 0")
        return amount, version.id, to_json({"values": result.values, "context": context})

    async def list_mine(self, params: PageParams, *, status: ClaimStatus | None) -> Page[ClaimOut]:
        stmt = select(ExpenseClaim).where(ExpenseClaim.claimant_id == self.actor.id)
        if status:
            stmt = stmt.where(ExpenseClaim.status == status)
        total = (await self.db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
        stmt = stmt.order_by(ExpenseClaim.submitted_at.desc()).offset(params.offset).limit(params.page_size)
        items = [ClaimOut.model_validate(c) for c in (await self.db.execute(stmt)).scalars()]
        return Page[ClaimOut].build(items, total, params)

    async def _apply_submission_rules(self, entity_id: uuid.UUID, expense_date: date) -> None:
        rules = await get_effective_rules(self.db, entity_id)
        today = date.today()
        if rules.block_future_dates and expense_date > today:
            raise BadRequestError("Expense date cannot be in the future")
        if rules.claim_within_days and (today - expense_date).days > rules.claim_within_days:
            raise BadRequestError(f"Claims must be submitted within {rules.claim_within_days} days of the expense date")
