import logging
import uuid
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.modules.auth.models import Role, User
from app.modules.auth.permissions import is_super_admin, scoped_entity_id
from app.modules.expense.models import BudgetType, ExpenseCategory, ExpenseClaim, ExpenseTag
from app.modules.expense.service import category_enabled_for_entity
from app.modules.forms.engine import CompiledForm, compile_form, evaluate, to_json
from app.modules.forms.models import FormVersion
from app.modules.forms.schemas import (
    DEFAULT_EXPENSE_COLUMNS,
    EvaluateRequest,
    EvaluateResponse,
    FieldType,
    FieldTypeInfo,
    FormDefinition,
    FormField,
    FormValidationResult,
    FormVersionOut,
    FormVersionSummary,
)
from app.shared.exceptions import ConflictError, ForbiddenError, FormValidationError, NotFoundError

logger = logging.getLogger(__name__)

COMMON = ["label", "key", "help_text", "visible_if"]
INPUT = COMMON + ["required", "required_if"]
FIELD_TYPES = [
    FieldTypeInfo(type=FieldType.TEXT, label="Text", icon="Aa", has_value=True, settings=INPUT + ["placeholder", "max_length"]),
    FieldTypeInfo(type=FieldType.LONG_TEXT, label="Long text", icon="¶", has_value=True, settings=INPUT + ["placeholder", "max_length"]),
    FieldTypeInfo(type=FieldType.NUMBER, label="Number", icon="123", has_value=True, settings=INPUT + ["min_value", "max_value"]),
    FieldTypeInfo(type=FieldType.AMOUNT, label="Amount (Rs.)", icon="Rs", has_value=True,
                  settings=INPUT + ["min_value", "max_value", "is_claim_amount"]),
    FieldTypeInfo(type=FieldType.DATE, label="Date", icon="Date", has_value=True, settings=INPUT),
    FieldTypeInfo(type=FieldType.DROPDOWN, label="Dropdown", icon="List", has_value=True, settings=INPUT + ["options"]),
    FieldTypeInfo(type=FieldType.FILE, label="File upload", icon="File", has_value=True, settings=INPUT + ["accept", "max_files"]),
    FieldTypeInfo(type=FieldType.YES_NO, label="Yes / No", icon="Y/N", has_value=True, settings=INPUT),
    FieldTypeInfo(type=FieldType.PARTICIPANT_COUNT, label="Participant count", icon="Ppl", has_value=True,
                  settings=INPUT + ["min_value", "max_value"]),
    FieldTypeInfo(type=FieldType.PARTICIPANT_AMOUNTS, label="Participant amounts", icon="Split", has_value=True,
                  settings=INPUT + ["team_picker", "total_must_match_claim_amount", "duplicate_check_field"],
                  derived_variables=["{key}_count", "{key}_total"]),
    FieldTypeInfo(type=FieldType.CALCULATED, label="Calculated", icon="fx", has_value=True,
                  settings=COMMON + ["formula", "result_type", "is_claim_amount"]),
    FieldTypeInfo(type=FieldType.SECTION, label="Section heading", icon="—", has_value=False, settings=COMMON + ["content"]),
    FieldTypeInfo(type=FieldType.EXPENSE_TABLE, label="Expense details table", icon="Tbl", has_value=True,
                  settings=INPUT + ["columns", "min_rows", "max_rows", "total_must_match_claim_amount"],
                  derived_variables=["{key}_count", "{key}_total"]),
    FieldTypeInfo(type=FieldType.EXPENSE_TYPE_CHECKLIST, label="Expense type checklist", icon="Chk", has_value=True,
                  settings=INPUT + ["options"], derived_variables=["{key}_count"]),
    FieldTypeInfo(type=FieldType.APPROVAL_SIGNATURES, label="Approval signatures", icon="Sign", has_value=False,
                  settings=COMMON + ["signatures"]),
]


# ------------------------------------------------- helpers used by claims too
async def latest_version(db: AsyncSession, category_id: uuid.UUID) -> FormVersion | None:
    stmt = (
        select(FormVersion)
        .where(FormVersion.category_id == category_id)
        .order_by(FormVersion.version.desc())
        .limit(1)
        .options(selectinload(FormVersion.created_by))
    )
    return (await db.execute(stmt)).scalar_one_or_none()


def compile_version(version: FormVersion) -> CompiledForm:
    return compile_form([FormField.model_validate(f) for f in version.fields])


async def tag_budget(db: AsyncSession, category: ExpenseCategory, entity_id: uuid.UUID | None, tag_id: uuid.UUID | None) -> Decimal | None:
    """Budget amount for the claimant's entity + tag ('tagBudget' in formulas)."""
    from app.modules.events.models import TagBudget  # events.models imports expense.models

    if not entity_id or not tag_id or category.budget_type == BudgetType.NONE:
        return None
    stmt = select(TagBudget.amount).where(TagBudget.entity_id == entity_id, TagBudget.tag_id == tag_id)
    return (await db.execute(stmt)).scalar_one_or_none()


def _with_defaults(fields: list[FormField]) -> list[dict]:
    """Store explicit expense-table columns so later default changes never alter saved versions."""
    out = []
    for f in fields:
        if f.type == FieldType.EXPENSE_TABLE and not f.columns:
            f = f.model_copy(update={"columns": DEFAULT_EXPENSE_COLUMNS})
        out.append(f.model_dump(mode="json", exclude_none=True, exclude_defaults=True) | {"key": f.key, "label": f.label, "type": f.type.value})
    return out


class FormService:
    def __init__(self, db: AsyncSession, actor: User):
        self.db = db
        self.actor = actor

    @staticmethod
    def field_types() -> list[FieldTypeInfo]:
        return FIELD_TYPES

    # ------------------------------------------------------------- reads
    async def current(self, category_id: uuid.UUID) -> FormVersionOut:
        await self._category_visible(category_id)
        version = await latest_version(self.db, category_id)
        if version is None:
            return FormVersionOut(id=None, category_id=category_id, version=0, title=None, fields=[])
        return self._out(version)

    async def versions(self, category_id: uuid.UUID) -> list[FormVersionSummary]:
        self._ensure_staff()
        await self._category_visible(category_id)
        stmt = (
            select(FormVersion, func.count(ExpenseClaim.id))
            .outerjoin(ExpenseClaim, ExpenseClaim.form_version_id == FormVersion.id)
            .where(FormVersion.category_id == category_id)
            .group_by(FormVersion.id)
            .order_by(FormVersion.version.desc())
            .options(selectinload(FormVersion.created_by))
        )
        return [
            FormVersionSummary(
                id=v.id, version=v.version, title=v.title, field_count=len(v.fields), claim_count=claims,
                created_at=v.created_at, created_by_name=v.created_by.full_name if v.created_by else None,
            )
            for v, claims in (await self.db.execute(stmt)).all()
        ]

    async def get_version(self, version_id: uuid.UUID) -> FormVersionOut:
        stmt = select(FormVersion).where(FormVersion.id == version_id).options(selectinload(FormVersion.created_by))
        version = (await self.db.execute(stmt)).scalar_one_or_none()
        if version is None:
            raise NotFoundError("Form version not found")
        await self._category_visible(version.category_id)
        return self._out(version)

    # ------------------------------------------------------------ builder
    def validate(self, definition: FormDefinition) -> FormValidationResult:
        compiled = compile_form(definition.fields)
        return FormValidationResult(valid=compiled.valid, errors=compiled.errors)

    async def save(self, category_id: uuid.UUID, definition: FormDefinition) -> FormVersionOut:
        if not is_super_admin(self.actor):
            raise ForbiddenError("Only a super admin can edit forms")
        if await self.db.get(ExpenseCategory, category_id) is None:
            raise NotFoundError("Category not found")
        compiled = compile_form(definition.fields)
        if not compiled.valid:
            raise FormValidationError("The form has errors", details=[e.model_dump() for e in compiled.errors])

        fields = _with_defaults(definition.fields)
        current = await latest_version(self.db, category_id)
        if current and current.fields == fields and current.title == definition.title:
            return self._out(current)  # nothing changed -> no new version

        version = FormVersion(
            category_id=category_id,
            version=(current.version + 1) if current else 1,
            title=definition.title,
            fields=fields,
            created_by_id=self.actor.id,
        )
        self.db.add(version)
        try:
            await self.db.commit()
        except IntegrityError as exc:  # two admins saved at the same moment
            await self.db.rollback()
            raise ConflictError("The form was just saved by someone else. Reload and try again.") from exc
        logger.info("form_saved category=%s version=%s fields=%s by=%s", category_id, version.version, len(fields), self.actor.id)
        return self._out(await latest_version(self.db, category_id))

    async def evaluate(self, category_id: uuid.UUID, req: EvaluateRequest) -> EvaluateResponse:
        category = await self._category_visible(category_id)
        if req.draft is not None:
            if not is_super_admin(self.actor):
                raise ForbiddenError("Only a super admin can preview unsaved forms")
            compiled = compile_form(req.draft.fields)
            if not compiled.valid:
                raise FormValidationError("The form has errors", details=[e.model_dump() for e in compiled.errors])
        else:
            version = await latest_version(self.db, category_id)
            if version is None:
                raise NotFoundError("This category has no form yet")
            compiled = compile_version(version)

        entity_id = req.entity_id if is_super_admin(self.actor) else scoped_entity_id(self.actor)
        tag_id = req.tag_id
        if tag_id:
            tag = await self.db.get(ExpenseTag, tag_id)
            if tag is None or tag.category_id != category_id:
                raise NotFoundError("Tag not found in this category")
        context = {"tagBudget": await tag_budget(self.db, category, entity_id, tag_id)}
        result = evaluate(compiled, req.values, context)
        return EvaluateResponse(
            valid=result.valid, values=to_json(result.values), visible=result.visible,
            required=result.required, errors=result.errors, context=to_json(context),
        )

    # ------------------------------------------------------------ helpers
    def _ensure_staff(self) -> None:
        if self.actor.role not in (Role.SUPER_ADMIN, Role.FINANCE):
            raise ForbiddenError()

    async def _category_visible(self, category_id: uuid.UUID) -> ExpenseCategory:
        category = await self.db.get(ExpenseCategory, category_id)
        if category is None:
            raise NotFoundError("Category not found")
        if not is_super_admin(self.actor) and not await category_enabled_for_entity(
            self.db, category_id, scoped_entity_id(self.actor)
        ):
            raise NotFoundError("Category not found")
        return category

    @staticmethod
    def _out(v: FormVersion) -> FormVersionOut:
        return FormVersionOut(
            id=v.id, category_id=v.category_id, version=v.version, title=v.title,
            fields=[FormField.model_validate(f) for f in v.fields], created_at=v.created_at,
            created_by_name=v.created_by.full_name if v.created_by else None,
        )
