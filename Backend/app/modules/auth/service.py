import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import NoReturn

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.modules.auth.models import RefreshToken, User
from app.modules.auth.repository import RefreshTokenRepository, UserRepository
from app.modules.auth.schemas import UserCreate
from app.modules.auth.throttle import LoginThrottle
from app.shared.exceptions import BadRequestError, ConflictError, UnauthorizedError
from app.shared.security import (
    create_access_token,
    fake_verify,
    generate_refresh_token,
    hash_password,
    hash_token,
    verify_password,
)

logger = logging.getLogger(__name__)

INVALID_CREDENTIALS = "Invalid email/username or password"
INVALID_SESSION = "Session expired or invalid. Please log in again."


@dataclass(slots=True)
class ClientInfo:
    ip: str
    user_agent: str | None


@dataclass(slots=True)
class AuthResult:
    user: User
    access_token: str
    expires_in: int
    refresh_token: str  # raw value -> goes into httpOnly cookie only


class AuthService:
    def __init__(self, db: AsyncSession, redis: Redis):
        self.db = db
        self.users = UserRepository(db)
        self.tokens = RefreshTokenRepository(db)
        self.throttle = LoginThrottle(redis)

    # ------------------------------------------------------------------ login
    async def login(self, identifier: str, password: str, client: ClientInfo) -> AuthResult:
        await self.throttle.ensure_allowed(identifier, client.ip)

        user = await self.users.get_by_identifier(identifier)
        if user is None:
            fake_verify()  # same timing as a real check -> no user enumeration
            await self._fail(identifier, client, reason="unknown_user")

        valid, new_hash = verify_password(password, user.hashed_password)
        if not valid:
            await self._fail(identifier, client, reason="bad_password", user_id=user.id)
        if not user.is_active:
            # Checked AFTER password so inactive accounts aren't revealed to guessers
            await self._fail(identifier, client, reason="inactive", user_id=user.id)

        if new_hash:  # hashing parameters upgraded -> transparently re-hash
            user.hashed_password = new_hash
        user.last_login_at = datetime.now(UTC)
        await self.throttle.reset(identifier)

        result = await self._issue_tokens(user, client, family_id=uuid.uuid4())
        await self.db.commit()
        logger.info("login_success user_id=%s ip=%s", user.id, client.ip)
        return result

    async def _fail(self, identifier: str, client: ClientInfo, *, reason: str, user_id: uuid.UUID | None = None) -> NoReturn:
        await self.throttle.register_failure(identifier, client.ip)
        logger.warning("login_failed reason=%s user_id=%s ip=%s", reason, user_id, client.ip)
        raise UnauthorizedError(INVALID_CREDENTIALS)

    # ---------------------------------------------------------------- refresh
    async def refresh(self, raw_refresh_token: str | None, client: ClientInfo) -> AuthResult:
        if not raw_refresh_token:
            raise UnauthorizedError(INVALID_SESSION)

        stored = await self.tokens.get_by_hash_for_update(hash_token(raw_refresh_token))
        if stored is None:
            raise UnauthorizedError(INVALID_SESSION)

        if stored.revoked_at is not None:
            # A rotated-out token was used again -> likely stolen. Kill the whole session family.
            await self.tokens.revoke_family(stored.family_id)
            await self.db.commit()  # persist revocation before raising (request will roll back)
            logger.warning("refresh_token_reuse user_id=%s family=%s ip=%s", stored.user_id, stored.family_id, client.ip)
            raise UnauthorizedError(INVALID_SESSION)

        if stored.expires_at <= datetime.now(UTC):
            raise UnauthorizedError(INVALID_SESSION) 

        user = await self.users.get_by_id(stored.user_id)
        if user is None or not user.is_active:
            await self.tokens.revoke_family(stored.family_id)
            await self.db.commit()
            raise UnauthorizedError(INVALID_SESSION)

        await self.tokens.revoke(stored)  # rotation: old token can never be used again
        result = await self._issue_tokens(user, client, family_id=stored.family_id)
        await self.db.commit()
        return result

    # ----------------------------------------------------------------- logout
    async def logout(self, raw_refresh_token: str | None) -> None:
        if not raw_refresh_token:
            return
        stored = await self.tokens.get_by_hash_for_update(hash_token(raw_refresh_token))
        if stored is not None:
            await self.tokens.revoke_family(stored.family_id)
            await self.db.commit()

    async def logout_all(self, user_id: uuid.UUID) -> None:
        await self.tokens.revoke_all_for_user(user_id)
        await self.db.commit()

    async def change_password(
        self, user: User, current_password: str, new_password: str, client: ClientInfo
    ) -> AuthResult:
        valid, _ = verify_password(current_password, user.hashed_password)
        if not valid:
            raise BadRequestError("Current password is incorrect")
        user.hashed_password = hash_password(new_password)
        user.must_change_password = False
        # Log out every other session, then start a fresh one for this device
        await self.tokens.revoke_all_for_user(user.id)
        result = await self._issue_tokens(user, client, family_id=uuid.uuid4())
        await self.db.commit()
        logger.info("password_changed user_id=%s ip=%s", user.id, client.ip)
        return result

    # ------------------------------------------------------------ user mgmt
    async def create_user(self, data: UserCreate) -> User:
        if await self.users.exists(data.email, data.username):
            raise ConflictError("A user with this email or username already exists")
        user = User(
            email=data.email,
            username=data.username,
            full_name=data.full_name,
            hashed_password=hash_password(data.password),
            role=data.role,
        )
        await self.users.add(user)
        await self.db.commit()
        return user

    # ---------------------------------------------------------------- helpers
    async def _issue_tokens(self, user: User, client: ClientInfo, *, family_id: uuid.UUID) -> AuthResult:
        access_token, expires_in = create_access_token(str(user.id), {"role": user.role.value})

        raw_refresh = generate_refresh_token()
        await self.tokens.add(
            RefreshToken(
                user_id=user.id,
                token_hash=hash_token(raw_refresh),
                family_id=family_id,
                expires_at=datetime.now(UTC) + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
                ip_address=client.ip,
                user_agent=(client.user_agent or "")[:255] or None,
            )
        )
        return AuthResult(user=user, access_token=access_token, expires_in=expires_in, refresh_token=raw_refresh)
