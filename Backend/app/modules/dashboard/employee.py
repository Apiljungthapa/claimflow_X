"""
Employee home (mobile app): the logged-in user's own claims.

Status -> tab / label
    SUBMITTED                      in_review        "Pending approval"   with the current approver
    REVISION_REQUESTED             needs_changes    "Needs changes"      with the claimant
    APPROVED / PARTIALLY_APPROVED  payment_pending  "Payment pending"    with the finance reviewer
    PAID                           paid             "Paid"
    REJECTED                       rejected         "Rejected"
'Included in' = other people's claims whose participant table lists me (row user_id).

"With <person>" is worked out from the approval route (same as /approval-workflows/simulate):
the first approval step whose approver hasn't approved since the last (re)submission.
"""
import uuid
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal

from sqlalchemy import ColumnElement, Select, String, cast, func, literal, or_, select
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.modules.auth.models import User
from app.modules.dashboard.schemas import (
    CategoryBrief,
    ClaimCard,
    ClaimTab,
    CountAmount,
    EmployeeDashboardOut,
    EmployeeHeader,
    EmployeeTiles,
    EntityBrief,
    PersonBrief,
    TabCounts,
)
from app.modules.dashboard.service import EFFECTIVE_AMOUNT, FINANCE_STATUSES, initials
from app.modules.entities.models import Entity
from app.modules.expense.models import ClaimAction, ClaimActivity, ClaimStatus, ExpenseCategory, ExpenseClaim
from app.shared.utils import Page, PageParams, like_pattern

NEPAL = timezone(timedelta(hours=5, minutes=45))  # no daylight saving
ZERO = Decimal("0")
OPEN_STATUSES = (ClaimStatus.SUBMITTED, ClaimStatus.REVISION_REQUESTED, *FINANCE_STATUSES)

TAB_STATUSES: dict[ClaimTab, tuple[ClaimStatus, ...]] = {
    ClaimTab.IN_REVIEW: (ClaimStatus.SUBMITTED,),
    ClaimTab.NEEDS_CHANGES: (ClaimStatus.REVISION_REQUESTED,),
    ClaimTab.PAYMENT_PENDING: FINANCE_STATUSES,
    ClaimTab.PAID: (ClaimStatus.PAID,),
    ClaimTab.REJECTED: (ClaimStatus.REJECTED,),
}
STATUS_TAB = {status: tab for tab, statuses in TAB_STATUSES.items() for status in statuses}
STATUS_LABEL = {
    ClaimStatus.SUBMITTED: "Pending approval",
    ClaimStatus.REVISION_REQUESTED: "Needs changes",
    ClaimStatus.APPROVED: "Payment pending",
    ClaimStatus.PARTIALLY_APPROVED: "Payment pending (partly approved)",
    ClaimStatus.PAID: "Paid",
    ClaimStatus.REJECTED: "Rejected",
}
APPROVALS = (ClaimAction.APPROVED, ClaimAction.PARTIALLY_APPROVED)
SUBMISSIONS = (ClaimAction.SUBMITTED, ClaimAction.RESUBMITTED)
PAYMENTS = (ClaimAction.PAID, ClaimAction.POSTED_TO_TIGG)


def month_start(now: datetime) -> datetime:
    local = now.astimezone(NEPAL)
    return datetime.combine(local.date().replace(day=1), time(), tzinfo=NEPAL)


def includes(user_id: uuid.UUID) -> ColumnElement[bool]:
    """The claim's participant table has a row for this user."""
    return func.jsonb_path_exists(
        ExpenseClaim.form_values,
        cast(literal("$.values.*[*] ? (@.user_id == $uid)"), JSONPATH),
        cast(func.jsonb_build_object("uid", str(user_id)), JSONB),
    )


class EmployeeDashboard:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user = user
        self.now = datetime.now(timezone.utc)

    def _mine(self) -> ColumnElement[bool]:
        return ExpenseClaim.claimant_id == self.user.id

    def _included(self) -> ColumnElement[bool]:
        return (ExpenseClaim.claimant_id != self.user.id) & includes(self.user.id)

    # ------------------------------------------------------------- summary
    async def build(self) -> EmployeeDashboardOut:
        return EmployeeDashboardOut(user=await self.header(), **(await self.tiles_and_counts()))

    async def header(self) -> EmployeeHeader:
        u = (await self.db.execute(
            select(User).where(User.id == self.user.id).options(selectinload(User.reporting_manager))
        )).scalar_one()
        entity = await self.db.get(Entity, u.entity_id) if u.entity_id else None
        return EmployeeHeader(
            id=u.id, full_name=u.full_name, first_name=u.full_name.split()[0], initials=initials(u.full_name),
            job_title=u.job_title, role=u.role.value,
            entity=EntityBrief.model_validate(entity) if entity else None,
            manager=PersonBrief.model_validate(u.reporting_manager) if u.reporting_manager else None,
        )

    async def tiles_and_counts(self) -> dict:
        rows = (await self.db.execute(
            select(ExpenseClaim.status, func.count(), func.sum(EFFECTIVE_AMOUNT))
            .where(self._mine()).group_by(ExpenseClaim.status)
        )).all()
        count = {s: n for s, n, _ in rows}
        amount = {s: a or ZERO for s, _, a in rows}

        start = month_start(self.now)
        sub_count, sub_amount = (await self.db.execute(
            select(func.count(), func.sum(ExpenseClaim.amount)).where(self._mine(), ExpenseClaim.submitted_at >= start)
        )).one()
        paid_at = (
            select(func.max(ClaimActivity.created_at))
            .where(ClaimActivity.claim_id == ExpenseClaim.id, ClaimActivity.action.in_(PAYMENTS))
            .scalar_subquery()
        )
        paid_month = (await self.db.execute(
            select(func.sum(EFFECTIVE_AMOUNT)).where(
                self._mine(), ExpenseClaim.status == ClaimStatus.PAID,
                func.coalesce(paid_at, ExpenseClaim.updated_at) >= start)
        )).scalar_one()
        included = (await self.db.execute(select(func.count()).where(self._included()))).scalar_one()

        def n(tab: ClaimTab) -> int:
            return sum(count.get(s, 0) for s in TAB_STATUSES[tab])

        return {
            "tiles": EmployeeTiles(
                in_progress=sum((amount.get(s, ZERO) for s in OPEN_STATUSES), ZERO),
                open_claims=sum(count.get(s, 0) for s in OPEN_STATUSES),
                reimbursed_all_time=amount.get(ClaimStatus.PAID, ZERO),
                submitted_this_month=CountAmount(count=sub_count, amount=sub_amount or ZERO),
                paid_this_month=paid_month or ZERO,
            ),
            "tab_counts": TabCounts(
                all=sum(count.values()), in_review=n(ClaimTab.IN_REVIEW), needs_changes=n(ClaimTab.NEEDS_CHANGES),
                payment_pending=n(ClaimTab.PAYMENT_PENDING), paid=n(ClaimTab.PAID), rejected=n(ClaimTab.REJECTED),
                included_in=included,
            ),
        }

    # ------------------------------------------------------------ my claims
    async def claims(
        self, params: PageParams, *, tab: ClaimTab = ClaimTab.ALL,
        category_id: uuid.UUID | None = None, search: str | None = None,
    ) -> Page[ClaimCard]:
        stmt: Select = select(ExpenseClaim)
        if tab == ClaimTab.INCLUDED_IN:
            stmt = stmt.where(self._included())
        else:
            stmt = stmt.where(self._mine())
            if tab != ClaimTab.ALL:
                stmt = stmt.where(ExpenseClaim.status.in_(TAB_STATUSES[tab]))
        if category_id:
            stmt = stmt.where(ExpenseClaim.category_id == category_id)
        if search and search.strip():
            term = search.strip()
            number = term.upper().removeprefix("XP-").removeprefix("XP")
            conds = [ExpenseClaim.title.ilike(like_pattern(term), escape="\\"),
                     cast(ExpenseClaim.claim_no, String).like(like_pattern(number), escape="\\")]
            stmt = stmt.where(or_(*conds))

        total = (await self.db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
        claims = list((await self.db.execute(
            stmt.order_by(ExpenseClaim.submitted_at.desc(), ExpenseClaim.claim_no.desc())
            .offset(params.offset).limit(params.page_size)
        )).scalars())
        return Page[ClaimCard].build(await self._cards(claims), total, params)

    async def _cards(self, claims: list[ExpenseClaim]) -> list[ClaimCard]:
        if not claims:
            return []
        ids = [c.id for c in claims]
        categories = {c.id: c for c in (await self.db.execute(
            select(ExpenseCategory).where(ExpenseCategory.id.in_({c.category_id for c in claims})))).scalars()}
        claimants = {u.id: u for u in (await self.db.execute(
            select(User).where(User.id.in_({c.claimant_id for c in claims}))
            .options(selectinload(User.reporting_manager)))).scalars()}
        activity: dict[uuid.UUID, list[ClaimActivity]] = {i: [] for i in ids}
        for a in (await self.db.execute(
            select(ClaimActivity).where(ClaimActivity.claim_id.in_(ids)).order_by(ClaimActivity.created_at)
        )).scalars():
            activity[a.claim_id].append(a)

        cards = []
        for c in claims:
            cat = categories[c.category_id]
            log = activity[c.id]
            since = log[-1].created_at if log else c.submitted_at
            step, person = await self._holder(c, cat, claimants[c.claimant_id], log)
            mine = c.claimant_id == self.user.id
            cards.append(ClaimCard(
                id=c.id, reference=c.reference, title=c.title,
                category=CategoryBrief(id=cat.id, name=cat.name, initials=initials(cat.name), colour=cat.colour),
                amount=c.amount, approved_amount=c.approved_amount, status=c.status,
                status_label=STATUS_LABEL[c.status], tab=STATUS_TAB[c.status],
                expense_date=c.expense_date, submitted_at=c.submitted_at,
                with_person=person, with_you=c.status == ClaimStatus.REVISION_REQUESTED and mine,
                current_step=step, waiting_days=max((self.now - since).days, 0),
                claimant=None if mine else PersonBrief.model_validate(claimants[c.claimant_id]),
                my_share=None if mine else self._my_share(c),
            ))
        return cards

    async def _holder(
        self, claim: ExpenseClaim, category: ExpenseCategory, claimant: User, log: list[ClaimActivity],
    ) -> tuple[str | None, PersonBrief | None]:
        """(current step label, person) for claims waiting on an approver or finance."""
        if claim.status == ClaimStatus.REVISION_REQUESTED:
            return "Needs changes", PersonBrief.model_validate(claimant)
        if claim.status not in (ClaimStatus.SUBMITTED, *FINANCE_STATUSES):
            return None, None
        from app.modules.approval.service import resolve_route

        values = (claim.form_values or {}).get("values")
        route = await resolve_route(self.db, claimant, category, claim.amount, tag_id=claim.tag_id, form_values=values)
        if claim.status == ClaimStatus.SUBMITTED:
            last_submit = max((i for i, a in enumerate(log) if a.action in SUBMISSIONS), default=-1)
            approved = {a.actor_id for a in log[last_submit + 1:] if a.action in APPROVALS}
            steps = [s for s in route.steps if s.kind == "APPROVAL"
                     and not (s.approver and s.approver.id in approved)]
        else:
            steps = [s for s in route.steps if s.kind == "FINANCE"]
        if not steps:
            return None, None
        step = steps[0]
        person = PersonBrief(id=step.approver.id, full_name=step.approver.full_name,
                             job_title=step.approver.job_title) if step.approver else None
        return step.label, person

    def _my_share(self, claim: ExpenseClaim) -> Decimal | None:
        me = str(self.user.id)
        for value in ((claim.form_values or {}).get("values") or {}).values():
            if isinstance(value, list):
                for row in value:
                    if isinstance(row, dict) and row.get("user_id") == me and row.get("amount") is not None:
                        return Decimal(str(row["amount"]))
        return None
