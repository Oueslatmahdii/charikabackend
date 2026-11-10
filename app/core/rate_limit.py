"""Rate limiting (Phase 14): fixed windows counted in Redis.

    @router.post("/login", dependencies=[RateLimit("login", 10, 60)])

Each rule counts hits per key (client IP, or user id for signed-in actions)
in a time window: key `rl:<rule>:<who>:<window number>`, INCR + EXPIRE in one
round trip. Over the limit → 429 `too_many_requests` with Retry-After.

Shared by every API process (Redis), so the limit holds with several
servers. If Redis is down the request is ALLOWED and a warning is logged:
an outage of the limiter must not take the whole product down (account
lockout and plan limits still protect the sensitive paths).

Client IP: `request.client.host`. Behind the frontend / a load balancer,
uvicorn's `--proxy-headers --forwarded-allow-ips=<proxy IPs>` puts the real
client there; headers from anyone else are ignored.
"""

import logging
import time
from collections import defaultdict
from functools import lru_cache
from typing import Protocol

from fastapi import Depends, Request

from app.core.config import settings
from app.core.errors import AppError

logger = logging.getLogger(__name__)

_clock = time.time  # replaced in tests


class RateLimitedError(AppError):
    status_code = 429
    code = "too_many_requests"
    message = "Too many requests. Please wait a moment and try again."


class RateLimiter(Protocol):
    async def hit(self, key: str, window_seconds: int) -> int:
        """Count one hit in the current window; return the window's total."""


class RedisRateLimiter:
    def __init__(self, url: str) -> None:
        from redis.asyncio import Redis

        self.redis = Redis.from_url(url, socket_timeout=0.5, socket_connect_timeout=0.5)

    async def hit(self, key: str, window_seconds: int) -> int:
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.incr(key)
            pipe.expire(key, window_seconds + 1, nx=True)
            count, _ = await pipe.execute()
        return int(count)


class MemoryRateLimiter:
    """For tests (and a single process): same behaviour, no Redis."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = defaultdict(int)

    async def hit(self, key: str, window_seconds: int) -> int:
        self.counts[key] += 1
        return self.counts[key]


@lru_cache
def get_rate_limiter() -> RateLimiter:
    return RedisRateLimiter(settings.redis_url)


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def RateLimit(rule: str, limit: int, window_seconds: int, *, per: str = "ip"):  # noqa: N802
    """Dependency: at most `limit` requests per `window_seconds` per client IP
    (`per="ip"`) or per signed-in user (`per="user"`, needs the access token)."""

    async def dependency(request: Request, limiter: RateLimiter = Depends(get_rate_limiter)) -> None:
        if not settings.rate_limit_enabled:
            return
        if per == "user":
            from app.core.security import decode_access_token  # local: avoids an import cycle

            auth = request.headers.get("authorization", "")
            subject = None
            if auth.lower().startswith("bearer "):
                try:
                    subject = decode_access_token(auth[7:])
                except Exception:  # invalid token: the auth dependency answers 401
                    subject = None
            who = f"user:{subject}" if subject else f"ip:{client_ip(request)}"
        else:
            who = f"ip:{client_ip(request)}"
        now = int(_clock())
        window = now // window_seconds
        try:
            count = await limiter.hit(f"rl:{rule}:{who}:{window}", window_seconds)
        except Exception:
            logger.warning("Rate limiter unavailable; request allowed", extra={"rule": rule})
            return
        if count > limit:
            retry_after = (window + 1) * window_seconds - now
            logger.warning("Rate limit exceeded", extra={"rule": rule, "who": who})
            raise RateLimitedError(headers={"Retry-After": str(max(retry_after, 1))})

    return Depends(dependency)
