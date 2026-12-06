"""Fixed-window rate limiting on Redis.

One counter per (scope, identity, minute): INCR it, and set a TTL the
first time so old windows clean themselves up. Simple, O(1), and shared
across every API worker - which an in-process counter would not be.

Fails open: if Redis is unavailable, requests are let through rather than
locking every user out because of a cache outage.
"""

import logging
import time
from collections.abc import Callable

import redis
from fastapi import Depends, Request

from app.core.config import settings
from app.core.deps import get_current_user
from app.core.errors import RateLimitExceededError
from app.core.redis import get_redis
from app.models.user import User

logger = logging.getLogger(__name__)

WINDOW_SECONDS = 60


def check_rate_limit(scope: str, identity: str, limit: int) -> None:
    client = get_redis()
    if client is None:
        return

    window = int(time.time() // WINDOW_SECONDS)
    key = f"ratelimit:{scope}:{identity}:{window}"
    try:
        pipe = client.pipeline()
        pipe.incr(key)
        # The key already contains the window number, so refreshing the
        # TTL on every hit is harmless - it only decides when it's cleaned up.
        pipe.expire(key, WINDOW_SECONDS)
        count, _ = pipe.execute()
    except redis.RedisError:
        logger.warning("rate limiter unavailable, allowing request", extra={"scope": scope})
        return

    if count > limit:
        retry_after = WINDOW_SECONDS - int(time.time() % WINDOW_SECONDS)
        logger.info("rate limit exceeded", extra={"scope": scope, "identity": identity})
        raise RateLimitExceededError(headers={"Retry-After": str(retry_after)})


def limit_by_ip(scope: str, setting_name: str) -> Callable:
    """For anonymous endpoints like login."""

    def dependency(request: Request) -> None:
        ip = request.client.host if request.client else "unknown"
        check_rate_limit(scope, ip, getattr(settings, setting_name))

    return dependency


def limit_by_user(scope: str, setting_name: str) -> Callable:
    """For authenticated endpoints - one bucket per user, not per IP."""

    def dependency(current_user: User = Depends(get_current_user)) -> None:
        check_rate_limit(scope, str(current_user.id), getattr(settings, setting_name))

    return dependency
