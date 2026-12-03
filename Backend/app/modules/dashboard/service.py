"""
Super admin dashboard: expense activity across the company (or one entity).

Claim status -> dashboard bucket
    SUBMITTED                        -> Pending approval      (claimed amount)
    REVISION_REQUESTED               -> Revision requested    (back with employees)
    APPROVED / PARTIALLY_APPROVED    -> Finance verification  (approved amount when set)
    PAID                             -> Posted to Tigg        (approved amount when set)
    REJECTED                         -> Rejected
Over budget = the claim form answered 'Exceeds budget?' = Yes (form key `overBudget`).

Manager rows
    team / pending  -> the manager's active direct reports and their SUBMITTED claims
    approved, rejected_or_sent_back -> decisions this manager made (claim activity log)
Finance reviewer rows
    claims of the teams whose managers are linked to the reviewer
"""
import uuid
from collections import defaultdict
from decimal import Decimal

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, selectinload

from app.modules.approval.models import FinanceReviewerLink
from app.modules.auth.models import Role, User
from app.modules.dashboard.schemas import (
    ActivityOut,
    CategorySpend,
    CountAmount,
    DashboardTiles,
    FinanceReviewerRow,
    ManagerRow,
    PersonBrief,
    SuperAdminDashboardOut,
)
from app.modules.entities.models import Entity
from app.modules.expense.models import (
    CategoryEntity,
    ClaimAction,
    ClaimActivity,
    ClaimStatus,
    ExpenseCategory,
    ExpenseClaim,
)
from app.shared.exceptions import NotFoundError
from app.shared.utils import Page, PageParams

ZERO = Decimal("0")
FINANCE_STATUSES = (ClaimStatus.APPROVED, ClaimStatus.PARTIALLY_APPROVED)
APPROVE_ACTIONS = (ClaimAction.APPROVED, ClaimAction.PARTIALLY_APPROVED)
SEND_BACK_ACTIONS = (ClaimAction.REJECTED, ClaimAction.REVISION_REQUESTED)

ACTION_LABELS: dict[ClaimAction, str] = {
    ClaimAction.SUBMITTED: "Claim submitted",
    ClaimAction.RESUBMITTED: "Claim resubmitted",
    ClaimAction.APPROVED: "Claim approved",
    ClaimAction.PARTIALLY_APPROVED: "Claim partially approved",
    ClaimAction.REVISION_REQUESTED: "Claim revision requested",
    ClaimAction.REJECTED: "Claim rejected",
    ClaimAction.FINANCE_VERIFIED: "Claim verified by finance",
    ClaimAction.POSTED_TO_TIGG: "Claim posted to Tigg",
    ClaimAction.PAID: "Claim paid",
}

# approved amount when finance has a decision to work with, otherwise what was claimed
EFFECTIVE_AMOUNT = func.coalesce(ExpenseClaim.approved_amount, ExpenseClaim.amount)


def initials(name: str) -> str:
    words = [w for w in name.split() if w[:1].isalnum()]
    return "".join(w[0] for w in words[:2]).upper() or name[:2].upper()


class SuperAdminDashboard:
    def __init__(self, db: AsyncSession, entity_id: uuid.UUID | None):
        self.db = db
        self.entity_id = entity_id

    async def build(self, activity_limit: int) -> SuperAdminDashboardOut:
        if self.entity_id is not None and await self.db.get(Entity, self.entity_id) is None:
            raise NotFoundError("Entity not found")
        return SuperAdminDashboardOut(
            entity_id=self.entity_id,
            tiles=await self.tiles(),
            spend_by_category=await self.spend_by_category(),
            recent_activity=(await self._activity_rows(limit=activity_limit))[0],
            managers=await self.managers(),
            finance_reviewers=await self.finance_reviewers(),
        )

    # ------------------------------------------------------------- helpers
    def _claims(self, stmt: Select) -> Select:
        return stmt.where(ExpenseClaim.entity_id == self.entity_id) if self.entity_id else stmt

    def _users(self, role: Role) -> Select:
        stmt = select(User).where(User.role == role, User.is_active.is_(True)).order_by(User.full_name)
        return stmt.where(User.entity_id == self.entity_id) if self.entity_id else stmt

    # --------------------------------------------------------------- tiles
    async def tiles(self) -> DashboardTiles:
        rows = (await self.db.execute(self._claims(
            select(ExpenseClaim.status, func.count(), func.sum(ExpenseClaim.amount), func.sum(EFFECTIVE_AMOUNT))
            .group_by(ExpenseClaim.status)
        ))).all()
        by_status = {status: (count, claimed or ZERO, effective or ZERO) for status, count, claimed, effective in rows}

        def claimed(*statuses: ClaimStatus) -> CountAmount:
            return CountAmount(count=sum(by_status.get(s, (0, ZERO, ZERO))[0] for s in statuses),
                               amount=sum((by_status.get(s, (0, ZERO, ZERO))[1] for s in statuses), ZERO))

        def effective(*statuses: ClaimStatus) -> CountAmount:
            return CountAmount(count=sum(by_status.get(s, (0, ZERO, ZERO))[0] for s in statuses),
                               amount=sum((by_status.get(s, (0, ZERO, ZERO))[2] for s in statuses), ZERO))

        over_count, over_amount = (await self.db.execute(self._claims(
            select(func.count(), func.sum(ExpenseClaim.amount))
            .where(ExpenseClaim.form_values[("values", "overBudget")].astext == "true")
        ))).one()

        return DashboardTiles(
            total_claims=claimed(*ClaimStatus),
            pending_approval=claimed(ClaimStatus.SUBMITTED),
            revision_requested=claimed(ClaimStatus.REVISION_REQUESTED),
            finance_verification=effective(*FINANCE_STATUSES),
            posted_to_tigg=effective(ClaimStatus.PAID),
            rejected=claimed(ClaimStatus.REJECTED),
            over_budget=CountAmount(count=over_count, amount=over_amount or ZERO),
        )

    # ---------------------------------------------------- spend by category
    async def spend_by_category(self) -> list[CategorySpend]:
        spend = {
            cat_id: (count, amount or ZERO)
            for cat_id, count, amount in (await self.db.execute(self._claims(
                select(ExpenseClaim.category_id, func.count(), func.sum(EFFECTIVE_AMOUNT))
                .where(ExpenseClaim.status != ClaimStatus.REJECTED)
                .group_by(ExpenseClaim.category_id)
            ))).all()
        }
        stmt = select(ExpenseCategory)
        if self.entity_id:
            stmt = stmt.join(CategoryEntity, CategoryEntity.category_id == ExpenseCategory.id).where(
                CategoryEntity.entity_id == self.entity_id)
        categories = [c for c in (await self.db.execute(stmt)).scalars() if c.is_active or c.id in spend]
        out = [
            CategorySpend(id=c.id, name=c.name, initials=initials(c.name), colour=c.colour,
                          amount=spend.get(c.id, (0, ZERO))[1], claims=spend.get(c.id, (0, ZERO))[0])
            for c in categories
        ]
        return sorted(out, key=lambda r: (-r.amount, -r.claims, r.name.lower()))

    # ------------------------------------------------------------ activity
    async def activity(
        self, params: PageParams, *, action: ClaimAction | None = None,
        claim_id: uuid.UUID | None = None, actor_id: uuid.UUID | None = None,
    ) -> Page[ActivityOut]:
        items, total = await self._activity_rows(
            limit=params.page_size, offset=params.offset, action=action, claim_id=claim_id, actor_id=actor_id, count=True)
        return Page[ActivityOut].build(items, total, params)

    async def _activity_rows(
        self, *, limit: int, offset: int = 0, action: ClaimAction | None = None,
        claim_id: uuid.UUID | None = None, actor_id: uuid.UUID | None = None, count: bool = False,
    ) -> tuple[list[ActivityOut], int]:
        stmt = self._claims(select(ClaimActivity, ExpenseClaim).join(ExpenseClaim, ExpenseClaim.id == ClaimActivity.claim_id))
        if action:
            stmt = stmt.where(ClaimActivity.action == action)
        if claim_id:
            stmt = stmt.where(ClaimActivity.claim_id == claim_id)
        if actor_id:
            stmt = stmt.where(ClaimActivity.actor_id == actor_id)
        total = (await self.db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one() if count else 0
        stmt = (stmt.options(selectinload(ClaimActivity.actor))
                .order_by(ClaimActivity.created_at.desc(), ClaimActivity.id).offset(offset).limit(limit))
        items = [
            ActivityOut(
                id=a.id, at=a.created_at, actor=PersonBrief.model_validate(a.actor) if a.actor else None,
                action=a.action, label=ACTION_LABELS[a.action], note=a.note, claim_id=c.id,
                claim_reference=c.reference, claim_title=c.title, entity_id=c.entity_id,
            )
            for a, c in (await self.db.execute(stmt)).all()
        ]
        return items, total

    # ------------------------------------------------------------ managers
    async def managers(self) -> list[ManagerRow]:
        managers = list((await self.db.execute(self._users(Role.MANAGER))).scalars())
        if not managers:
            return []
        ids = [m.id for m in managers]

        team = dict((await self.db.execute(
            select(User.reporting_manager_id, func.count())
            .where(User.reporting_manager_id.in_(ids), User.is_active.is_(True))
            .group_by(User.reporting_manager_id)
        )).all())

        claimant = aliased(User)
        pending = {
            mgr: (n, amount or ZERO)
            for mgr, n, amount in (await self.db.execute(self._claims(
                select(claimant.reporting_manager_id, func.count(), func.sum(ExpenseClaim.amount))
                .join(claimant, claimant.id == ExpenseClaim.claimant_id)
                .where(claimant.reporting_manager_id.in_(ids), ExpenseClaim.status == ClaimStatus.SUBMITTED)
                .group_by(claimant.reporting_manager_id)
            ))).all()
        }

        decisions: dict[uuid.UUID, dict[str, int]] = defaultdict(lambda: {"approved": 0, "sent_back": 0})
        for actor_id, action, n in (await self.db.execute(self._claims(
            select(ClaimActivity.actor_id, ClaimActivity.action, func.count(func.distinct(ClaimActivity.claim_id)))
            .join(ExpenseClaim, ExpenseClaim.id == ClaimActivity.claim_id)
            .where(ClaimActivity.actor_id.in_(ids), ClaimActivity.action.in_(APPROVE_ACTIONS + SEND_BACK_ACTIONS))
            .group_by(ClaimActivity.actor_id, ClaimActivity.action)
        ))).all():
            decisions[actor_id]["approved" if action in APPROVE_ACTIONS else "sent_back"] += n

        links = {
            link.manager_id: link.reviewer
            for link in (await self.db.execute(
                select(FinanceReviewerLink).where(FinanceReviewerLink.manager_id.in_(ids))
                .options(selectinload(FinanceReviewerLink.reviewer))
            )).scalars()
        }

        return [
            ManagerRow(
                manager=PersonBrief.model_validate(m),
                finance_reviewer=PersonBrief.model_validate(links[m.id]) if m.id in links else None,
                team=team.get(m.id, 0),
                pending=pending.get(m.id, (0, ZERO))[0],
                pending_amount=pending.get(m.id, (0, ZERO))[1],
                approved=decisions[m.id]["approved"],
                rejected_or_sent_back=decisions[m.id]["sent_back"],
            )
            for m in managers
        ]

    # --------------------------------------------------- finance reviewers
    async def finance_reviewers(self) -> list[FinanceReviewerRow]:
        reviewers = list((await self.db.execute(self._users(Role.FINANCE))).scalars())
        if not reviewers:
            return []
        ids = [r.id for r in reviewers]

        linked = dict((await self.db.execute(
            select(FinanceReviewerLink.reviewer_id, func.count())
            .where(FinanceReviewerLink.reviewer_id.in_(ids))
            .group_by(FinanceReviewerLink.reviewer_id)
        )).all())

        claimant = aliased(User)
        stats: dict[uuid.UUID, dict[str, list]] = defaultdict(lambda: {"pending": [0, ZERO], "posted": [0, ZERO]})
        for reviewer_id, status, n, amount in (await self.db.execute(self._claims(
            select(FinanceReviewerLink.reviewer_id, ExpenseClaim.status, func.count(), func.sum(EFFECTIVE_AMOUNT))
            .join(claimant, claimant.id == ExpenseClaim.claimant_id)
            .join(FinanceReviewerLink, FinanceReviewerLink.manager_id == claimant.reporting_manager_id)
            .where(FinanceReviewerLink.reviewer_id.in_(ids),
                   ExpenseClaim.status.in_((*FINANCE_STATUSES, ClaimStatus.PAID)))
            .group_by(FinanceReviewerLink.reviewer_id, ExpenseClaim.status)
        ))).all():
            bucket = stats[reviewer_id]["posted" if status == ClaimStatus.PAID else "pending"]
            bucket[0] += n
            bucket[1] += amount or ZERO

        return [
            FinanceReviewerRow(
                reviewer=PersonBrief.model_validate(r),
                managers_linked=linked.get(r.id, 0),
                pending=stats[r.id]["pending"][0],
                pending_amount=stats[r.id]["pending"][1],
                posted_to_tigg=stats[r.id]["posted"][0],
                posted_amount=stats[r.id]["posted"][1],
            )
            for r in reviewers
        ]

