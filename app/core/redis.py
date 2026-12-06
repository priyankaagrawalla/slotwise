"""Redis connection.

Redis is an optimisation here (slot cache + rate limiting), never the
source of truth. If REDIS_URL is unset or Redis is down, callers get
`None` / swallow the error and the API keeps working off PostgreSQL.
"""

import logging

import redis

from app.core.config import settings

logger = logging.getLogger(__name__)

_client: redis.Redis | None = None


def get_redis() -> redis.Redis | None:
    global _client
    if _client is None and settings.redis_url:
        _client = redis.Redis.from_url(
            settings.redis_url,
            decode_responses=True,
            # Fail fast: a slow cache is worse than no cache.
            socket_timeout=0.5,
            socket_connect_timeout=0.5,
        )
    return _client


def set_redis(client: redis.Redis | None) -> None:
    """Swap the client (tests use fakeredis through this)."""
    global _client
    _client = client
