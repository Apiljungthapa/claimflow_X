from redis.asyncio import Redis

from app.core.config import settings
from app.shared.exceptions import TooManyRequestsError


class LoginThrottle:
    """
    Brute-force protection backed by Redis.
    - Per identifier: LOGIN_MAX_ATTEMPTS failures -> locked for LOGIN_LOCKOUT_MINUTES
    - Per IP: a looser limit to slow down credential stuffing across many accounts
    """

    IP_MULTIPLIER = 4

    def __init__(self, redis: Redis):
        self.redis = redis
        self.window = settings.LOGIN_LOCKOUT_MINUTES * 60

    @staticmethod
    def _id_key(identifier: str) -> str:
        return f"auth:login_fail:id:{identifier}"

    @staticmethod
    def _ip_key(ip: str) -> str:
        return f"auth:login_fail:ip:{ip}"

    async def ensure_allowed(self, identifier: str, ip: str) -> None:
        id_key, ip_key = self._id_key(identifier), self._ip_key(ip)
        id_count, ip_count = await self.redis.mget(id_key, ip_key)

        if id_count and int(id_count) >= settings.LOGIN_MAX_ATTEMPTS:
            ttl = await self.redis.ttl(id_key)
            raise TooManyRequestsError("Too many failed login attempts. Try again later.", retry_after=max(ttl, 1))
        if ip_count and int(ip_count) >= settings.LOGIN_MAX_ATTEMPTS * self.IP_MULTIPLIER:
            ttl = await self.redis.ttl(ip_key)
            raise TooManyRequestsError("Too many failed login attempts. Try again later.", retry_after=max(ttl, 1))

    async def register_failure(self, identifier: str, ip: str) -> None:
        async with self.redis.pipeline(transaction=True) as pipe:
            for key in (self._id_key(identifier), self._ip_key(ip)):
                pipe.incr(key)
                pipe.expire(key, self.window, nx=True)  # window starts at first failure
            await pipe.execute()

    async def reset(self, identifier: str) -> None:
        await self.redis.delete(self._id_key(identifier))
