# ClaimFlow Backend

FastAPI **modular monolith**: one deployable app, split into modules with strict boundaries.

## Quick start (local)

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows  (Linux/Mac: source .venv/bin/activate)
pip install -r requirements-dev.txt

cp .env.example .env              # then set JWT_SECRET_KEY:
python -c "import secrets; print(secrets.token_urlsafe(64))"

docker compose up -d postgres redis   # Postgres on :5433, Redis on :6379
alembic upgrade head                  # create tables

python -m scripts.create_user --email admin@company.com --username admin --name "Admin" --role SUPER_ADMIN

uvicorn app.main:app --reload
```

API docs: http://localhost:8000/docs (disabled when `ENVIRONMENT=production`).

## Auth API (`/api/v1/auth`)

| Method | Path          | Auth            | Description |
|--------|---------------|-----------------|-------------|
| POST   | `/login`      | –               | `{"identifier": "<email or username>", "password": "..."}` → access token + user. Sets refresh cookie. |
| POST   | `/token`      | –               | OAuth2 form login (for Swagger "Authorize" button). |
| POST   | `/refresh`    | refresh cookie  | New access token; refresh token is rotated. |
| POST   | `/logout`     | refresh cookie  | Revokes this session. |
| POST   | `/logout-all` | Bearer          | Revokes all sessions of the user. |
| GET    | `/me`         | Bearer          | Current user. |

### How it works
- **Access token**: JWT (HS256), 15 min, sent as `Authorization: Bearer <token>`. Keep it in memory on the frontend, not localStorage.
- **Refresh token**: random opaque token in an **httpOnly** cookie (path `/api/v1/auth`), stored **hashed** in DB, 7 days.
- **Rotation + reuse detection**: every refresh issues a new token; reusing an old one revokes the whole session family.
- **Passwords**: Argon2id (auto re-hash when parameters change).
- **Brute force**: 5 failures per identifier → 15 min lockout (429 + `Retry-After`); looser per-IP limit.
- **No user enumeration**: same error + same timing for unknown user / wrong password / inactive.
- Frontend must call with `credentials: "include"` and the origin must be in `CORS_ORIGINS`.

### Protecting routes in other modules
```python
from fastapi import Depends
from app.modules.auth import CurrentUser, Role, require_roles

@router.get("/expenses")
async def list_expenses(user: CurrentUser): ...

@router.get("/admin/stats", dependencies=[Depends(require_roles(Role.SUPER_ADMIN))])
async def stats(): ...
```

## Production checklist
- `ENVIRONMENT=production` (app refuses to start with DEBUG on, insecure cookie, or default secret)
- Strong `JWT_SECRET_KEY` from a secret manager
- `REFRESH_COOKIE_SECURE=true`, serve over HTTPS
- If frontend is on a different site, `REFRESH_COOKIE_SAMESITE=none` + add CSRF protection
- Run behind a reverse proxy; set `--forwarded-allow-ips` to the proxy IP (used for rate limiting)
