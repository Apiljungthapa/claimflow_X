import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.approval.schemas import (
    FinanceReviewerIn,
    FinanceReviewerOut,
    RouteOut,
    RulesIn,
    RulesOut,
    SimulateRequest,
    WorkflowIn,
    WorkflowOut,
)
from app.modules.approval.service import ApprovalService
from app.modules.auth.dependencies import require_roles
from app.modules.auth.models import User
from app.modules.auth.permissions import ORG_ADMIN_ROLES
from app.shared.database import get_db

router = APIRouter(tags=["Approval Workflows"])
DbSession = Annotated[AsyncSession, Depends(get_db)]
OrgAdmin = Annotated[User, Depends(require_roles(*ORG_ADMIN_ROLES))]
EntityParam = Annotated[uuid.UUID | None, Query(description="Super admin only; admins always use their own entity")]


def service(actor: OrgAdmin, db: DbSession) -> ApprovalService:
    return ApprovalService(db, actor)


Svc = Annotated[ApprovalService, Depends(service)]
WF = "/approval-workflows"


# ------------------------------------------------------------- workflows
@router.get(WF, response_model=list[WorkflowOut], summary="Workflows (admin: own entity, super admin: all or ?entity_id)")
async def list_workflows(svc: Svc, entity_id: EntityParam = None):
    return await svc.list_workflows(entity_id)


@router.post(WF, response_model=WorkflowOut, status_code=status.HTTP_201_CREATED, summary="＋ New workflow")
async def create_workflow(body: WorkflowIn, svc: Svc):
    return await svc.create_workflow(body)


@router.post(f"{WF}/simulate", response_model=RouteOut, summary="Routing simulator (uses saved settings)")
async def simulate_route(body: SimulateRequest, svc: Svc):
    return await svc.simulate(body)


@router.get(f"{WF}/{{workflow_id}}", response_model=WorkflowOut, summary="One workflow")
async def get_workflow(workflow_id: uuid.UUID, svc: Svc):
    return await svc.get_workflow(workflow_id)


@router.put(f"{WF}/{{workflow_id}}", response_model=WorkflowOut, summary="Save workflow (whole workflow incl. tiers)")
async def update_workflow(workflow_id: uuid.UUID, body: WorkflowIn, svc: Svc):
    return await svc.update_workflow(workflow_id, body)


@router.delete(f"{WF}/{{workflow_id}}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete workflow")
async def delete_workflow(workflow_id: uuid.UUID, svc: Svc):
    await svc.delete_workflow(workflow_id)


# ------------------------------------------------- category extra rules
RULES = "/expense-categories/{category_id}/approval-rules"


@router.get(RULES, response_model=RulesOut, summary="Extra approval rules of a category (+ fields usable in conditions)")
async def get_rules(category_id: uuid.UUID, svc: Svc, entity_id: EntityParam = None):
    return await svc.get_rules(category_id, entity_id)


@router.put(RULES, response_model=RulesOut, summary="Save extra approval rules (replaces the list, order kept)")
async def save_rules(category_id: uuid.UUID, body: RulesIn, svc: Svc, entity_id: EntityParam = None):
    return await svc.save_rules(category_id, entity_id, body)


# ------------------------------------------------- finance reviewer links
FR = "/finance-reviewers"


@router.get(FR, response_model=list[FinanceReviewerOut], summary="Manager -> finance reviewer links")
async def list_finance_reviewers(svc: Svc, entity_id: EntityParam = None):
    return await svc.list_finance_reviewers(entity_id)


@router.put(f"{FR}/{{manager_id}}", response_model=FinanceReviewerOut, summary="Link a finance reviewer to a manager")
async def set_finance_reviewer(manager_id: uuid.UUID, body: FinanceReviewerIn, svc: Svc):
    return await svc.set_finance_reviewer(manager_id, body)


@router.delete(f"{FR}/{{manager_id}}", status_code=status.HTTP_204_NO_CONTENT, summary="Remove a manager's finance reviewer")
async def remove_finance_reviewer(manager_id: uuid.UUID, svc: Svc):
    await svc.remove_finance_reviewer(manager_id)
