from fastapi import APIRouter

from app.modules.approval.router import router as approval_router
from app.modules.auth import router as auth_router
from app.modules.business_rules.router import router as business_rules_router
from app.modules.dashboard.router import employee_router as employee_dashboard_router
from app.modules.dashboard.router import router as dashboard_router
from app.modules.new_claim.router import router as new_claim_router
from app.modules.entities.router import router as entities_router
from app.modules.events.router import budgets_router, events_router
from app.modules.expense.router import categories_router, claims_router, gl_router
from app.modules.forms.router import router as forms_router
from app.modules.reports.router import router as reports_router
from app.modules.teams.router import router as teams_router
from app.modules.users.router import router as users_router

api_router = APIRouter()
api_router.include_router(auth_router)
api_router.include_router(entities_router)
api_router.include_router(users_router)
api_router.include_router(teams_router)
api_router.include_router(business_rules_router)
api_router.include_router(gl_router)
api_router.include_router(categories_router)
api_router.include_router(budgets_router)
api_router.include_router(events_router)
api_router.include_router(forms_router)
api_router.include_router(claims_router)
api_router.include_router(reports_router)
api_router.include_router(approval_router)
api_router.include_router(dashboard_router)
api_router.include_router(employee_dashboard_router)
api_router.include_router(new_claim_router)

# Future modules plug in here:
# api_router.include_router(expense_router)
# api_router.include_router(finance_router)
# api_router.include_router(payment_router)
