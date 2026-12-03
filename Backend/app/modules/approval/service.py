"""
Approval workflows, extra approval rules, finance reviewer links and route resolution.

Route of a claim (resolve_route):
  1. Approval by amount tier of the most specific ACTIVE workflow: employee workflow, else category workflow.
     No workflow -> the employee's line manager.
  2. Extra approval rules of the category (entity specific) whose condition is true for the claim.
  3. Finance verification by the reviewer linked to the employee's line manager.
  4. Posted to Tigg.
The claimant never approves their own claim, and a person approves at most once.
"""
import logging
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.modules.approval.models import (
    ApprovalWorkflow,
    ApproverType,
    CategoryApprovalRule,
    FinanceReviewerLink,
    WorkflowScope,
    WorkflowTier,
)
from app.modules.approval.schemas import (
    Approver,
    ApproverOut,
    ConditionField,
    FinanceReviewerIn,
    FinanceReviewerOut,
    RouteOut,
    RouteStep,
    RuleOut,
    RulesIn,
    RulesOut,
    SimulateRequest,
    TargetBrief,
    TierOut,
    UserBrief,
    WorkflowIn,
    WorkflowOut,
)
from app.modules.auth.models import Role, User
from app.modules.auth.permissions import ORG_ADMIN_ROLES, is_super_admin, scoped_entity_id
from app.modules.entities.repository import EntityRepository
from app.modules.expense.models import ExpenseCategory, ExpenseTag
from app.modules.expense.service import category_enabled_for_entity
from app.modules.forms.schemas import Condition, FieldType
from app.shared.exceptions import BadRequestError, ConflictError, ForbiddenError, NotFoundError

logger = logging.getLogger(__name__)

CLAIM_AMOUNT = "claimAmount"  # always usable in rule conditions
APPROVER_ROLES = (Role.MANAGER, Role.FINANCE, Role.SUPER_ADMIN)
OPERATOR_TEXT = {"eq": "=", "neq": "≠", "gt": ">", "gte": "≥", "lt": "<", "lte": "≤"}


# ================================================================ formatting
def rs(value: Decimal) -> str:
    return f"Rs. {value:,.0f}" if value == value.to_integral_value() else f"Rs. {value:,.2f}"


def tier_range(limits: list[Decimal | None], index: int) -> str:
    up_to, prev = limits[index], limits[index - 1] if index else None
    if up_to is None:
        return f"Above {rs(prev)}" if prev is not None else "Any amount"
    return f"Up to {rs(up_to)}" if prev is None else f"Above {rs(prev)} up to {rs(up_to)}"


def approver_out(approver_type: ApproverType, user: User | None) -> ApproverOut:
    if approver_type == ApproverType.LINE_MANAGER:
        return ApproverOut(type=approver_type, display="Employee's line manager")
    display = f"{user.full_name} — {user.job_title}" if user.job_title else user.full_name
    return ApproverOut(type=approver_type, user=UserBrief.model_validate(user), display=display)


def default_label(approver_type: ApproverType, user: User | None) -> str:
    if approver_type == ApproverType.LINE_MANAGER:
        return "Line manager"
    return (user.job_title if user and user.job_title else "Approver")[:100]


def _value_text(value: Any) -> str:
    if value is True:
        return "Yes"
    if value is False:
        return "No"
    if isinstance(value, list):
        return ", ".join(_value_text(v) for v in value)
    return str(value)


def condition_text(cond: Condition, labels: dict[str, str]) -> str:
    name = labels.get(cond.field, cond.field)
    if cond.operator == "empty":
        return f"{name} is empty"
    if cond.operator == "not_empty":
        return f"{name} is filled"
    if cond.operator == "in":
        return f"{name} is one of {_value_text(cond.value)}"
    return f"{name} {OPERATOR_TEXT[cond.operator]} {_value_text(cond.value)}"


# ======================================================= form-based variables
async def condition_fields(db: AsyncSession, category_id: uuid.UUID) -> dict[str, str]:
    """key -> label of everything a rule condition may use: claimAmount + the current form's value fields."""
    from app.modules.forms.engine import DERIVED, NO_VALUE_TYPES
    from app.modules.forms.service import compile_version, latest_version

    fields = {CLAIM_AMOUNT: "Claim amount"}
    version = await latest_version(db, category_id)
    if version is not None:
        for f in compile_version(version).fields:
            if f.type in NO_VALUE_TYPES:
                continue
            fields[f.key] = f.label
            for suffix in DERIVED.get(f.type, ()):
                fields[f"{f.key}_{suffix}"] = f"{f.label} ({suffix})"
    return fields


async def _rule_scope(
    db: AsyncSession, category: ExpenseCategory, entity_id: uuid.UUID, amount: Decimal,
    tag_id: uuid.UUID | None, form_values: dict[str, Any] | None,
) -> dict[str, Any]:
    """Values the extra-rule conditions are checked against (form answers + calculated fields)."""
    from app.modules.forms.engine import _derived, evaluate
    from app.modules.forms.service import compile_version, latest_version, tag_budget

    context = {"tagBudget": await tag_budget(db, category, entity_id, tag_id)}
    scope: dict[str, Any] = {**context, CLAIM_AMOUNT: amount}
    version = await latest_version(db, category.id)
    if version is None:
        return scope
    compiled = compile_version(version)
    raw = dict(form_values or {})
    if compiled.claim_amount_key:
        raw[compiled.claim_amount_key] = amount  # the simulated / claimed amount always wins
    result = evaluate(compiled, raw, context)  # validation errors don't matter for routing
    for f in compiled.fields:
        value = result.values.get(f.key)
        scope[f.key] = value
        for suffix, derived in _derived(f, value).items():
            scope[f"{f.key}_{suffix}"] = derived
    if compiled.claim_amount_key:
        scope[compiled.claim_amount_key] = amount  # also when the claim amount is a calculated field
    return scope


# ============================================================ route resolution
@dataclass
class _Step:
    kind: str
    source: str
    label: str
    user: User | None
    reason: str
    missing: str | None = None  # warning when nobody could be resolved


async def _matching_workflow(db: AsyncSession, employee: User, category_id: uuid.UUID) -> ApprovalWorkflow | None:
    base = (
        select(ApprovalWorkflow)
        .where(ApprovalWorkflow.entity_id == employee.entity_id, ApprovalWorkflow.is_active.is_(True))
        .options(selectinload(ApprovalWorkflow.tiers).selectinload(WorkflowTier.approver))
    )
    for stmt in (
        base.where(ApprovalWorkflow.applies_to == WorkflowScope.EMPLOYEE, ApprovalWorkflow.employee_id == employee.id),
        base.where(ApprovalWorkflow.applies_to == WorkflowScope.CATEGORY, ApprovalWorkflow.category_id == category_id),
    ):
        wf = (await db.execute(stmt)).scalar_one_or_none()
        if wf is not None:
            return wf
    return None


async def resolve_route(
    db: AsyncSession, employee: User, category: ExpenseCategory, amount: Decimal, *,
    tag_id: uuid.UUID | None = None, form_values: dict[str, Any] | None = None,
) -> RouteOut:
    """Who approves a claim, in order. `employee.reporting_manager` must be loaded."""
    warnings: list[str] = []
    steps: list[_Step] = []
    manager = employee.reporting_manager
    if manager is not None and not manager.is_active:
        warnings.append(f"Line manager {manager.full_name} is inactive")
        manager = None
    no_manager = None if manager else f"{employee.full_name} has no active line manager"

    def person(approver_type: ApproverType, user: User | None) -> tuple[User | None, str | None]:
        if approver_type == ApproverType.LINE_MANAGER:
            return manager, no_manager
        if user is None:
            return None, "the approver no longer exists"
        if not user.is_active:
            return None, f"approver {user.full_name} is inactive"
        return user, None

    # 1. workflow tier, or the line manager
    workflow = await _matching_workflow(db, employee, category.id)
    tier_no = None
    if workflow is not None:
        limits = [t.up_to_amount for t in workflow.tiers]
        index = next((i for i, v in enumerate(limits) if v is None or amount <= v), None)
        if index is None:
            index = len(limits) - 1
            warnings.append(f"{rs(amount)} is above every tier of '{workflow.name}'; its last tier is used")
        tier, tier_no = workflow.tiers[index], index + 1
        user, missing = person(tier.approver_type, tier.approver)
        steps.append(_Step("APPROVAL", "WORKFLOW", tier.label, user, f"{workflow.name} · {tier_range(limits, index)}", missing))
    else:
        steps.append(_Step("APPROVAL", "DEFAULT", "Line manager", manager, "No workflow matches: employee's line manager", no_manager))

    # 2. extra approval rules of the category
    rules = await _rules(db, employee.entity_id, category.id, active_only=True)
    if rules:
        scope = await _rule_scope(db, category, employee.entity_id, amount, tag_id, form_values)
        labels = await condition_fields(db, category.id)
        from app.modules.forms.engine import _check

        for rule in rules:
            cond = Condition.model_validate(rule.condition)
            if cond.field not in scope:
                warnings.append(f"Rule '{rule.label}' uses '{cond.field}', which is no longer on the form; rule skipped")
                continue
            if _check(cond, scope):
                user, missing = person(rule.approver_type, rule.approver)
                steps.append(_Step("APPROVAL", "RULE", rule.label, user, f"Rule: {condition_text(cond, labels)}", missing))

    # 3. finance reviewer linked to the employee's manager, 4. Tigg
    reviewer, missing, reason = None, None, "Finance reviewer linked to the employee's line manager"
    if manager is None:
        missing = f"No finance reviewer: {employee.full_name} has no active line manager"
    else:
        reason = f"Finance reviewer linked to {manager.full_name}"
        link = await db.get(FinanceReviewerLink, manager.id, options=[selectinload(FinanceReviewerLink.reviewer)])
        if link is None:
            missing = f"No finance reviewer is linked to {manager.full_name}"
        elif not link.reviewer.is_active:
            missing = f"Finance reviewer {link.reviewer.full_name} is inactive"
        elif link.reviewer.id == employee.id:
            missing = f"{employee.full_name} is the linked finance reviewer and cannot verify their own claim"
        else:
            reviewer = link.reviewer
    steps.append(_Step("FINANCE", "FINANCE", "Finance verification", reviewer, reason, missing))
    steps.append(_Step("POSTING", "TIGG", "Posted to Tigg", None, "Posted to Tigg after finance verification"))

    # no self-approval, nobody approves twice
    final: list[_Step] = []
    approved_by: set[uuid.UUID] = set()
    for step in steps:
        if step.kind == "APPROVAL" and step.user is not None:
            if step.user.id == employee.id:
                warnings.append(f"Skipped '{step.label}': {employee.full_name} cannot approve their own claim")
                continue
            if step.user.id in approved_by:
                warnings.append(f"Skipped '{step.label}': {step.user.full_name} already approves this claim")
                continue
            approved_by.add(step.user.id)
        if step.missing:
            warnings.append(step.missing if step.kind == "FINANCE" else f"No approver for '{step.label}': {step.missing}")
        final.append(step)
    if not any(s.kind == "APPROVAL" for s in final):
        warnings.append("Nobody approves this claim before finance verification")

    return RouteOut(
        employee=UserBrief.model_validate(employee),
        category=TargetBrief(id=category.id, name=category.name),
        amount=amount,
        workflow=TargetBrief(id=workflow.id, name=workflow.name) if workflow else None,
        tier=tier_no,
        steps=[
            RouteStep(order=i, kind=s.kind, source=s.source, label=s.label, reason=s.reason,
                      approver=UserBrief.model_validate(s.user) if s.user else None)
            for i, s in enumerate(final, start=1)
        ],
        warnings=warnings,
        complete=any(s.kind == "APPROVAL" for s in final)
        and all(s.user is not None for s in final if s.kind in ("APPROVAL", "FINANCE")),
    )


async def _rules(db: AsyncSession, entity_id: uuid.UUID, category_id: uuid.UUID, *, active_only: bool) -> list[CategoryApprovalRule]:
    stmt = (
        select(CategoryApprovalRule)
        .where(CategoryApprovalRule.entity_id == entity_id, CategoryApprovalRule.category_id == category_id)
        .order_by(CategoryApprovalRule.position)
        .options(selectinload(CategoryApprovalRule.approver))
    )
    if active_only:
        stmt = stmt.where(CategoryApprovalRule.is_active.is_(True))
    return list((await db.execute(stmt)).scalars())


# ==================================================================== service
class ApprovalService:
    def __init__(self, db: AsyncSession, actor: User):
        self.db = db
        self.actor = actor
        if actor.role not in ORG_ADMIN_ROLES:
            raise ForbiddenError("Only super admins can manage approval workflows")

    # ---------------------------------------------------------- workflows
    async def list_workflows(self, entity_id: uuid.UUID | None) -> list[WorkflowOut]:
        stmt = select(ApprovalWorkflow).order_by(ApprovalWorkflow.name).options(*self._wf_options())
        scope = await self._entity(entity_id, required=False)
        if scope is not None:
            stmt = stmt.where(ApprovalWorkflow.entity_id == scope)
        return [await self._wf_out(w) for w in (await self.db.execute(stmt)).scalars()]

    async def get_workflow(self, workflow_id: uuid.UUID) -> WorkflowOut:
        return await self._wf_out(await self._wf(workflow_id))

    async def create_workflow(self, data: WorkflowIn) -> WorkflowOut:
        entity_id = await self._entity(data.entity_id)
        workflow = ApprovalWorkflow(entity_id=entity_id)
        await self._apply(workflow, data)
        self.db.add(workflow)
        await self._commit_workflow(workflow, data)
        logger.info("workflow_created id=%s entity=%s by=%s", workflow.id, entity_id, self.actor.id)
        return await self.get_workflow(workflow.id)

    async def update_workflow(self, workflow_id: uuid.UUID, data: WorkflowIn) -> WorkflowOut:
        workflow = await self._wf(workflow_id)
        if data.entity_id is not None and data.entity_id != workflow.entity_id:
            raise BadRequestError("A workflow cannot be moved to another entity")
        await self._apply(workflow, data)
        await self._commit_workflow(workflow, data)
        logger.info("workflow_updated id=%s by=%s", workflow.id, self.actor.id)
        return await self.get_workflow(workflow.id)

    async def delete_workflow(self, workflow_id: uuid.UUID) -> None:
        workflow = await self._wf(workflow_id)
        await self.db.delete(workflow)
        await self.db.commit()
        logger.info("workflow_deleted id=%s by=%s", workflow_id, self.actor.id)

    async def _apply(self, workflow: ApprovalWorkflow, data: WorkflowIn) -> None:
        entity_id = workflow.entity_id
        if data.applies_to == WorkflowScope.EMPLOYEE:
            employee = await self.db.get(User, data.employee_id)
            if employee is None or employee.entity_id != entity_id:
                raise BadRequestError("Employee not found in this entity")
        else:
            if await self.db.get(ExpenseCategory, data.category_id) is None or not await category_enabled_for_entity(
                self.db, data.category_id, entity_id
            ):
                raise BadRequestError("Category not found or not enabled for this entity")

        if data.is_active:
            clash = select(ApprovalWorkflow.name).where(
                ApprovalWorkflow.entity_id == entity_id, ApprovalWorkflow.is_active.is_(True),
                ApprovalWorkflow.applies_to == data.applies_to,
                (ApprovalWorkflow.employee_id == data.employee_id) if data.employee_id
                else (ApprovalWorkflow.category_id == data.category_id),
            )
            if workflow.id is not None:
                clash = clash.where(ApprovalWorkflow.id != workflow.id)
            if (name := (await self.db.execute(clash)).scalar_one_or_none()) is not None:
                target = "employee" if data.applies_to == WorkflowScope.EMPLOYEE else "category"
                raise ConflictError(f"This {target} already has an active workflow: '{name}'")

        tiers = []
        for i, t in enumerate(data.tiers):
            user = await self._approver(t.approver, entity_id)
            tiers.append(WorkflowTier(
                position=i, up_to_amount=t.up_to_amount, approver_type=t.approver.type,
                approver_id=t.approver.user_id, label=t.label or default_label(t.approver.type, user),
            ))
        workflow.name = data.name
        workflow.applies_to = data.applies_to
        workflow.employee_id = data.employee_id
        workflow.category_id = data.category_id
        workflow.is_active = data.is_active
        workflow.tiers = tiers  # delete-orphan removes the old tiers

    async def _commit_workflow(self, workflow: ApprovalWorkflow, data: WorkflowIn) -> None:
        try:
            await self.db.commit()
        except IntegrityError as exc:  # two admins activated a workflow for the same target at once
            await self.db.rollback()
            raise ConflictError("Another active workflow already covers this target") from exc

    async def _wf(self, workflow_id: uuid.UUID) -> ApprovalWorkflow:
        stmt = select(ApprovalWorkflow).where(ApprovalWorkflow.id == workflow_id).options(*self._wf_options())
        workflow = (await self.db.execute(stmt.execution_options(populate_existing=True))).scalar_one_or_none()
        scope = scoped_entity_id(self.actor)
        if workflow is None or (scope is not None and workflow.entity_id != scope):
            raise NotFoundError("Workflow not found")
        return workflow

    @staticmethod
    def _wf_options():
        return (
            selectinload(ApprovalWorkflow.tiers).selectinload(WorkflowTier.approver),
            selectinload(ApprovalWorkflow.employee),
        )

    async def _wf_out(self, w: ApprovalWorkflow) -> WorkflowOut:
        category = await self.db.get(ExpenseCategory, w.category_id) if w.category_id else None
        limits = [t.up_to_amount for t in w.tiers]
        return WorkflowOut(
            id=w.id, entity_id=w.entity_id, name=w.name, applies_to=w.applies_to, is_active=w.is_active,
            employee=TargetBrief(id=w.employee.id, name=w.employee.full_name) if w.employee else None,
            category=TargetBrief(id=category.id, name=category.name) if category else None,
            tiers=[
                TierOut(tier=i + 1, up_to_amount=t.up_to_amount, range=tier_range(limits, i),
                        approver=approver_out(t.approver_type, t.approver), label=t.label)
                for i, t in enumerate(w.tiers)
            ],
            created_at=w.created_at, updated_at=w.updated_at,
        )

    # ------------------------------------------------------ extra rules
    async def get_rules(self, category_id: uuid.UUID, entity_id: uuid.UUID | None) -> RulesOut:
        entity_id = await self._entity(entity_id)
        await self._category(category_id, entity_id)
        return await self._rules_out(category_id, entity_id)

    async def save_rules(self, category_id: uuid.UUID, entity_id: uuid.UUID | None, data: RulesIn) -> RulesOut:
        entity_id = await self._entity(entity_id)
        await self._category(category_id, entity_id)
        fields = await condition_fields(self.db, category_id)
        rows = []
        for i, r in enumerate(data.rules):
            if r.condition.field not in fields:
                raise BadRequestError(
                    f"Rule {i + 1}: '{r.condition.field}' is not a field of this category's form (or claimAmount)"
                )
            await self._approver(r.approver, entity_id)
            rows.append(CategoryApprovalRule(
                entity_id=entity_id, category_id=category_id, position=i, label=r.label,
                condition=r.condition.model_dump(mode="json"), approver_type=r.approver.type,
                approver_id=r.approver.user_id, is_active=r.is_active,
            ))
        await self.db.execute(delete(CategoryApprovalRule).where(
            CategoryApprovalRule.entity_id == entity_id, CategoryApprovalRule.category_id == category_id))
        self.db.add_all(rows)
        await self.db.commit()
        logger.info("approval_rules_saved category=%s entity=%s count=%s by=%s", category_id, entity_id, len(rows), self.actor.id)
        return await self._rules_out(category_id, entity_id)

    async def _rules_out(self, category_id: uuid.UUID, entity_id: uuid.UUID) -> RulesOut:
        labels = await condition_fields(self.db, category_id)
        rules = await _rules(self.db, entity_id, category_id, active_only=False)
        return RulesOut(
            category_id=category_id, entity_id=entity_id,
            available_fields=[ConditionField(key=k, label=v) for k, v in labels.items()],
            rules=[
                RuleOut(id=r.id, label=r.label, condition=(c := Condition.model_validate(r.condition)),
                        condition_text=condition_text(c, labels), approver=approver_out(r.approver_type, r.approver),
                        is_active=r.is_active)
                for r in rules
            ],
        )

    # ----------------------------------------------- finance reviewer links
    async def list_finance_reviewers(self, entity_id: uuid.UUID | None) -> list[FinanceReviewerOut]:
        scope = await self._entity(entity_id, required=False)
        stmt = (
            select(FinanceReviewerLink)
            .join(User, User.id == FinanceReviewerLink.manager_id)
            .order_by(User.full_name)
            .options(selectinload(FinanceReviewerLink.manager), selectinload(FinanceReviewerLink.reviewer))
        )
        if scope is not None:
            stmt = stmt.where(User.entity_id == scope)
        return [self._link_out(link) for link in (await self.db.execute(stmt)).scalars()]

    async def set_finance_reviewer(self, manager_id: uuid.UUID, data: FinanceReviewerIn) -> FinanceReviewerOut:
        manager = await self._entity_user(manager_id, "Manager")
        reviewer = await self.db.get(User, data.reviewer_id)
        if reviewer is None or reviewer.entity_id != manager.entity_id:
            raise BadRequestError("Finance reviewer not found in the manager's entity")
        if reviewer.role != Role.FINANCE or not reviewer.is_active:
            raise BadRequestError("The finance reviewer must be an active user with the FINANCE role")
        if reviewer.id == manager.id:
            raise BadRequestError("A manager cannot be their own finance reviewer")
        link = await self.db.get(FinanceReviewerLink, manager_id)
        if link is None:
            self.db.add(FinanceReviewerLink(manager_id=manager_id, reviewer_id=reviewer.id))
        else:
            link.reviewer_id = reviewer.id
        await self.db.commit()
        logger.info("finance_reviewer_linked manager=%s reviewer=%s by=%s", manager_id, reviewer.id, self.actor.id)
        link = await self.db.get(
            FinanceReviewerLink, manager_id, populate_existing=True,
            options=[selectinload(FinanceReviewerLink.manager), selectinload(FinanceReviewerLink.reviewer)],
        )
        return self._link_out(link)

    async def remove_finance_reviewer(self, manager_id: uuid.UUID) -> None:
        await self._entity_user(manager_id, "Manager")
        link = await self.db.get(FinanceReviewerLink, manager_id)
        if link is None:
            raise NotFoundError("No finance reviewer is linked to this manager")
        await self.db.delete(link)
        await self.db.commit()

    @staticmethod
    def _link_out(link: FinanceReviewerLink) -> FinanceReviewerOut:
        return FinanceReviewerOut(
            manager=UserBrief.model_validate(link.manager), reviewer=UserBrief.model_validate(link.reviewer),
            updated_at=link.updated_at,
        )

    # ------------------------------------------------------- simulator
    async def simulate(self, req: SimulateRequest) -> RouteOut:
        employee = await self._entity_user(req.employee_id, "Employee", load_manager=True)
        category = await self.db.get(ExpenseCategory, req.category_id)
        if category is None or not await category_enabled_for_entity(self.db, category.id, employee.entity_id):
            raise BadRequestError("Category not found or not enabled for the employee's entity")
        if req.tag_id:
            tag = await self.db.get(ExpenseTag, req.tag_id)
            if tag is None or tag.category_id != category.id:
                raise BadRequestError("Tag not found in this category")
        return await resolve_route(
            self.db, employee, category, req.amount, tag_id=req.tag_id, form_values=req.form_values
        )

    # ------------------------------------------------------------- helpers
    async def _entity(self, requested: uuid.UUID | None, *, required: bool = True) -> uuid.UUID | None:
        scope = scoped_entity_id(self.actor)
        if scope is not None:
            if requested is not None and requested != scope:
                raise NotFoundError("Entity not found")
            return scope
        if requested is None:
            if required:
                raise BadRequestError("entity_id is required")
            return None
        if await EntityRepository(self.db).get(requested) is None:
            raise NotFoundError("Entity not found")
        return requested

    async def _entity_user(self, user_id: uuid.UUID, what: str, *, load_manager: bool = False) -> User:
        options = [selectinload(User.reporting_manager)] if load_manager else []
        user = await self.db.get(User, user_id, options=options)
        scope = scoped_entity_id(self.actor)
        if user is None or user.entity_id is None or (scope is not None and user.entity_id != scope):
            raise NotFoundError(f"{what} not found")
        return user

    async def _category(self, category_id: uuid.UUID, entity_id: uuid.UUID) -> ExpenseCategory:
        category = await self.db.get(ExpenseCategory, category_id)
        if category is None or not await category_enabled_for_entity(self.db, category_id, entity_id):
            raise NotFoundError("Category not found")
        return category

    async def _approver(self, approver: Approver, entity_id: uuid.UUID) -> User | None:
        if approver.type == ApproverType.LINE_MANAGER:
            return None
        user = await self.db.get(User, approver.user_id)
        if user is None or (user.entity_id != entity_id and not is_super_admin(user)):
            raise BadRequestError("Approver not found in this entity")
        if not user.is_active or user.role not in APPROVER_ROLES:
            raise BadRequestError(f"{user.full_name} cannot approve claims (must be an active manager, finance or super admin user)")
        return user
