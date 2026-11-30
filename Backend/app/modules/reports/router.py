import uuid
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.dependencies import require_roles
from app.modules.auth.models import Role, User
from app.modules.reports.schemas import (
    CategoryGroup,
    EventRow,
    PeopleSort,
    PersonDetailOut,
    PersonRow,
    SummaryOut,
)
from app.modules.reports.service import Filters, ParticipantBudgetReport
from app.shared.database import get_db
from app.shared.utils import Page, PageParamsDep

router = APIRouter(prefix="/reports/participant-budgets", tags=["Report: Participants & Budgets"])

# Super admin: every entity (or ?entity_id=). Admin / finance: their own entity only.
ReportViewer = Annotated[User, Depends(require_roles(Role.SUPER_ADMIN, Role.ADMIN, Role.FINANCE))]
DbSession = Annotated[AsyncSession, Depends(get_db)]


def get_filters(
    entity_id: uuid.UUID | None = Query(default=None, description="'All entities' = omit"),
    category_id: uuid.UUID | None = Query(default=None, description="'All categories' = omit"),
    tag_id: uuid.UUID | None = None,
    search: str | None = Query(default=None, max_length=100, description="Person or event name"),
    date_from: date | None = Query(default=None, description="Event start date from (inclusive)"),
    date_to: date | None = Query(default=None, description="Event start date to (inclusive)"),
) -> Filters:
    return Filters(entity_id, category_id, tag_id, (search or "").strip() or None, date_from, date_to)


FiltersDep = Annotated[Filters, Depends(get_filters)]


@router.get("/summary", response_model=SummaryOut, summary="Entity cards + Events / People / Budget / Spent / Variance tiles")
async def summary(actor: ReportViewer, db: DbSession, f: FiltersDep):
    return await ParticipantBudgetReport(db, actor).summary(f)


@router.get("/people", response_model=Page[PersonRow], summary="'People' tab: spend per person against budget")
async def people(
    actor: ReportViewer,
    db: DbSession,
    f: FiltersDep,
    params: PageParamsDep,
    sort: PeopleSort = "usage",
    order: Literal["asc", "desc"] = "desc",
):
    return await ParticipantBudgetReport(db, actor).people(f, params, sort, order == "desc")


@router.get("/people/{user_id}", response_model=PersonDetailOut, summary="One person's events (row click)")
async def person_detail(user_id: uuid.UUID, actor: ReportViewer, db: DbSession, f: FiltersDep):
    return await ParticipantBudgetReport(db, actor).person_detail(user_id, f)


@router.get("/events", response_model=list[EventRow], summary="'Events' tab: budget vs spend per event")
async def events(actor: ReportViewer, db: DbSession, f: FiltersDep):
    return await ParticipantBudgetReport(db, actor).events(f)


@router.get(
    "/categories", response_model=list[CategoryGroup],
    summary="'By category & tag' tab (row click -> /events?tag_id=...)",
)
async def by_category(actor: ReportViewer, db: DbSession, f: FiltersDep):
    return await ParticipantBudgetReport(db, actor).by_category(f)


@router.get("/export", summary="Export CSV of the current view", response_class=Response)
async def export_csv(
    actor: ReportViewer, db: DbSession, f: FiltersDep, view: Literal["people", "events", "categories"] = "people"
):
    content = await ParticipantBudgetReport(db, actor).export_csv(f, view)
    filename = f"participants-budgets-{view}-{date.today():%Y%m%d}.csv"
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"},
    )
