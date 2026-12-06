"""Redis cache for available slots.

Computing slots costs several queries (hours, day off, breaks,
appointments), and the availability endpoint is the most-hit public
read - every customer browsing a day calls it.

Invalidation uses a per-professional *version number* that is part of
every cache key:

    slots:{professional_id}:v{version}:{service_id}:{date}

Any write that changes a professional's availability (booking, cancel,
reschedule, schedule edit) just INCRs that version. Old keys are never
read again and expire on their own TTL. That's one O(1) command, instead
of finding and deleting every key for that professional.

Every Redis error is swallowed: on failure we simply compute from the DB.
"""

import json
import logging
from datetime import date, datetime, timezone

import redis
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.redis import get_redis
from app.models.professional import Professional
from app.models.service import Service
from app.services.availability_service import Interval, find_available_slots

logger = logging.getLogger(__name__)


def _version_key(professional_id: int) -> str:
    return f"slots:{professional_id}:version"


def invalidate_professional_slots(professional_id: int) -> None:
    client = get_redis()
    if client is None:
        return
    try:
        client.incr(_version_key(professional_id))
    except redis.RedisError:
        logger.warning("slot cache invalidation failed", extra={"professional_id": professional_id})


def get_available_slots(
    db: Session, professional: Professional, service: Service, day: date
) -> list[Interval]:
    client = get_redis()
    cache_key = None

    if client is not None:
        try:
            version = client.get(_version_key(professional.id)) or "0"
            cache_key = f"slots:{professional.id}:v{version}:{service.id}:{day.isoformat()}"
            cached = client.get(cache_key)
            if cached is not None:
                now = datetime.now(timezone.utc)
                slots = [
                    (datetime.fromisoformat(s), datetime.fromisoformat(e))
                    for s, e in json.loads(cached)
                ]
                # A cached list for *today* may contain slots that have
                # passed since it was stored.
                return [slot for slot in slots if slot[0] >= now]
        except redis.RedisError:
            logger.warning("slot cache read failed", extra={"professional_id": professional.id})
            cache_key = None

    slots = find_available_slots(db, professional, service, day)

    if client is not None and cache_key is not None:
        try:
            payload = json.dumps([(s.isoformat(), e.isoformat()) for s, e in slots])
            client.set(cache_key, payload, ex=settings.slots_cache_ttl_seconds)
        except redis.RedisError:
            logger.warning("slot cache write failed", extra={"professional_id": professional.id})

    return slots
