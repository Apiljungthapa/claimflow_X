import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.dependencies import CurrentUser, require_roles
from app.modules.auth.models import Role, User
from app.modules.forms.schemas import (
    EvaluateRequest,
    EvaluateResponse,
    FieldTypeInfo,
    FormDefinition,
    FormValidationResult,
    FormVersionOut,
    FormVersionSummary,
)
from app.modules.forms.service import FormService
from app.shared.database import get_db

router = APIRouter(tags=["Form Builder"])
DbSession = Annotated[AsyncSession, Depends(get_db)]
SuperAdmin = Annotated[User, Depends(require_roles(Role.SUPER_ADMIN))]
FORM = "/expense-categories/{category_id}/form"


@router.get("/form-builder/field-types", response_model=list[FieldTypeInfo], summary="'Add field' palette")
async def field_types(_: CurrentUser):
    return FormService.field_types()


@router.get(FORM, response_model=FormVersionOut, summary="Current form of a category (mobile app + builder)")
async def get_form(category_id: uuid.UUID, user: CurrentUser, db: DbSession):
    return await FormService(db, user).current(category_id)


@router.put(FORM, response_model=FormVersionOut, summary="Save form -> new version for new claims (super admin)")
async def save_form(category_id: uuid.UUID, body: FormDefinition, actor: SuperAdmin, db: DbSession):
    return await FormService(db, actor).save(category_id, body)


@router.post(f"{FORM}/validate", response_model=FormValidationResult, summary="'Test validation': check a draft without saving")
async def validate_form(category_id: uuid.UUID, body: FormDefinition, actor: SuperAdmin, db: DbSession):
    return FormService(db, actor).validate(body)


@router.post(
    f"{FORM}/evaluate", response_model=EvaluateResponse,
    summary="Live preview: calculated values, visibility, required flags and errors for entered values",
)
async def evaluate_form(category_id: uuid.UUID, body: EvaluateRequest, user: CurrentUser, db: DbSession):
    return await FormService(db, user).evaluate(category_id, body)


@router.get(f"{FORM}/versions", response_model=list[FormVersionSummary], summary="Version history")
async def form_versions(category_id: uuid.UUID, user: CurrentUser, db: DbSession):
    return await FormService(db, user).versions(category_id)


@router.get("/form-versions/{version_id}", response_model=FormVersionOut, summary="A specific version (e.g. the one a claim used)")
async def get_form_version(version_id: uuid.UUID, user: CurrentUser, db: DbSession):
    return await FormService(db, user).get_version(version_id)
