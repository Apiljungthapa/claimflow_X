import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.dependencies import CurrentUser, require_roles
from app.modules.auth.models import Role, User
from app.modules.dashboard.employee import EmployeeDashboard
from app.modules.dashboard.schemas import ActivityOut, ClaimCard, ClaimTab, EmployeeDashboardOut, SuperAdminDashboardOut
from app.modules.dashboard.service import SuperAdminDashboard
from app.modules.expense.models import ClaimAction
from app.shared.database import get_db
from app.shared.utils import Page, PageParamsDep

router = APIRouter(prefix="/dashboard", tags=["Dashboard: Super Admin"])

SuperAdmin = Annotated[User, Depends(require_roles(Role.SUPER_ADMIN))]
DbSession = Annotated[AsyncSession, Depends(get_db)]
EntityFilter = Annotated[uuid.UUID | None, Query(description="One entity; omit for the whole company")]


@router.get(
    "/super-admin",
    response_model=SuperAdminDashboardOut,
    summary="Super admin dashboard: tiles, spend by category, recent activity, managers, finance reviewers",
)
async def super_admin_dashboard(
    _actor: SuperAdmin,
    db: DbSession,
    entity_id: EntityFilter = None,
    activity_limit: Annotated[int, Query(ge=1, le=50, description="Rows in 'Recent activity'")] = 7,
):
    return await SuperAdminDashboard(db, entity_id).build(activity_limit)


@router.get(
    "/super-admin/activity",
    response_model=Page[ActivityOut],
    summary="Full audit log (newest first)",
)
async def super_admin_activity(
    _actor: SuperAdmin,
    db: DbSession,
    params: PageParamsDep,
    entity_id: EntityFilter = None,
    action: ClaimAction | None = None,
    claim_id: uuid.UUID | None = None,
    actor_id: uuid.UUID | None = Query(default=None, description="Only what this user did"),
):
    return await SuperAdminDashboard(db, entity_id).activity(params, action=action, claim_id=claim_id, actor_id=actor_id)



# ===================================================================== employee
employee_router = APIRouter(prefix="/dashboard/employee", tags=["Dashboard: Employee"])


@employee_router.get(
    "",
    response_model=EmployeeDashboardOut,
    summary="Employee home: greeting, manager, tiles and tab badges (open when login says dashboard = 'employee')",
)
async def employee_dashboard(user: CurrentUser, db: DbSession):
    return await EmployeeDashboard(db, user).build()


@employee_router.get(
    "/claims",
    response_model=Page[ClaimCard],
    summary="'My claims' list: tabs, category filter, search by title or XP number",
)
async def employee_claims(
    user: CurrentUser,
    db: DbSession,
    params: PageParamsDep,
    tab: ClaimTab = ClaimTab.ALL,
    category_id: Annotated[uuid.UUID | None, Query(description="'All categories' = omit")] = None,
    search: Annotated[str | None, Query(max_length=100, description="Title, 'XP-1001' or '1001'")] = None,
):
    return await EmployeeDashboard(db, user).claims(params, tab=tab, category_id=category_id, search=search)
