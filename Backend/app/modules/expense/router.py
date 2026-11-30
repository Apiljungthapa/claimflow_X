import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.dependencies import CurrentUser, require_roles
from app.modules.auth.models import Role, User
from app.modules.expense.models import ClaimStatus
from app.modules.expense.schemas import (
    CategoryCreate,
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
    TagIn,
    TagOut,
    TagUpdate,
)
from app.modules.expense.service import CategoryService, ClaimService, GLAccountService
from app.shared.database import get_db
from app.shared.utils import Page, PageParamsDep

DbSession = Annotated[AsyncSession, Depends(get_db)]
SuperAdmin = Annotated[User, Depends(require_roles(Role.SUPER_ADMIN))]
FinanceViewer = Annotated[User, Depends(require_roles(Role.SUPER_ADMIN, Role.ADMIN, Role.FINANCE))]

gl_router = APIRouter(prefix="/gl-accounts", tags=["GL Accounts"])
categories_router = APIRouter(tags=["Categories, Tags & Subcategories"])
claims_router = APIRouter(prefix="/claims", tags=["Claims"])


# ------------------------------------------------------------------ GL codes
@gl_router.get("", response_model=list[GLAccountOut], summary="GL codes (feeds 'Default GL code' dropdown)")
async def list_gl_accounts(actor: FinanceViewer, db: DbSession, include_inactive: bool = False):
    return await GLAccountService(db, actor).list(include_inactive)


@gl_router.post("", response_model=GLAccountOut, status_code=status.HTTP_201_CREATED, summary="Add GL code (super admin)")
async def create_gl_account(body: GLAccountCreate, actor: SuperAdmin, db: DbSession):
    return await GLAccountService(db, actor).create(body)


@gl_router.patch("/{gl_id}", response_model=GLAccountOut, summary="Rename / deactivate GL code (super admin)")
async def update_gl_account(gl_id: uuid.UUID, body: GLAccountUpdate, actor: SuperAdmin, db: DbSession):
    return await GLAccountService(db, actor).update(gl_id, body)


# ---------------------------------------------------------------- categories
@categories_router.get(
    "/expense-categories", response_model=list[CategoryOut],
    summary="Categories (employees/admins: only their entity's)",
)
async def list_categories(user: CurrentUser, db: DbSession, include_inactive: bool = False):
    return await CategoryService(db, user).list(include_inactive=include_inactive)


@categories_router.post(
    "/expense-categories", response_model=CategoryOut, status_code=status.HTTP_201_CREATED,
    summary="Create category: basics, entities, tags & budgets, subcategories, checklist, finance rules (super admin)",
)
async def create_category(body: CategoryCreate, actor: SuperAdmin, db: DbSession):
    return await CategoryService(db, actor).create(body)


@categories_router.get("/expense-categories/{category_id}", response_model=CategoryOut, summary="Category details (edit form)")
async def get_category(category_id: uuid.UUID, user: CurrentUser, db: DbSession):
    return await CategoryService(db, user).get(category_id)


@categories_router.patch(
    "/expense-categories/{category_id}", response_model=CategoryOut,
    summary="Update category settings / entities / checklist (super admin)",
)
async def update_category(category_id: uuid.UUID, body: CategoryUpdate, actor: SuperAdmin, db: DbSession):
    return await CategoryService(db, actor).update(category_id, body)


@categories_router.post(
    "/expense-categories/{category_id}/tags", response_model=TagOut, status_code=status.HTTP_201_CREATED,
    summary="Add tag (with per-entity budgets) to a category (super admin)",
)
async def create_tag(category_id: uuid.UUID, body: TagIn, actor: SuperAdmin, db: DbSession):
    return await CategoryService(db, actor).create_tag(category_id, body)


@categories_router.patch("/expense-tags/{tag_id}", response_model=TagOut, summary="Rename / deactivate tag (super admin)")
async def update_tag(tag_id: uuid.UUID, body: TagUpdate, actor: SuperAdmin, db: DbSession):
    return await CategoryService(db, actor).update_tag(tag_id, body)


@categories_router.post(
    "/expense-categories/{category_id}/subcategories", response_model=SubcategoryOut,
    status_code=status.HTTP_201_CREATED, summary="Add subcategory with optional own GL code (super admin)",
)
async def create_subcategory(category_id: uuid.UUID, body: SubcategoryIn, actor: SuperAdmin, db: DbSession):
    return await CategoryService(db, actor).create_subcategory(category_id, body)


@categories_router.patch(
    "/expense-subcategories/{subcategory_id}", response_model=SubcategoryOut,
    summary="Rename / change GL / deactivate subcategory (super admin)",
)
async def update_subcategory(subcategory_id: uuid.UUID, body: SubcategoryUpdate, actor: SuperAdmin, db: DbSession):
    return await CategoryService(db, actor).update_subcategory(subcategory_id, body)


# -------------------------------------------------------------------- claims
@claims_router.post(
    "", response_model=ClaimOut, status_code=status.HTTP_201_CREATED,
    summary="Submit a claim (checks business rules: claim window, future dates)",
)
async def submit_claim(body: ClaimCreate, user: CurrentUser, db: DbSession):
    return await ClaimService(db, user).submit(body)


@claims_router.get("/mine", response_model=Page[ClaimOut], summary="My claims")
async def my_claims(user: CurrentUser, db: DbSession, params: PageParamsDep, status: ClaimStatus | None = None):
    return await ClaimService(db, user).list_mine(params, status=status)


@claims_router.get("/{claim_id}", response_model=ClaimOut, summary="One claim with its form values (claimant / admin / finance)")
async def get_claim(claim_id: uuid.UUID, user: CurrentUser, db: DbSession):
    return await ClaimService(db, user).get(claim_id)
