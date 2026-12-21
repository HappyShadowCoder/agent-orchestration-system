import json
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any

import redis

from app.config import get_settings

HISTORY_TTL_SECONDS = 60 * 60 * 24  # 24 hours


@lru_cache
def get_redis_client() -> redis.Redis:
    """Sync Redis client used by Celery workers to publish events and persist replay history."""
    settings = get_settings()
    return redis.Redis.from_url(settings.redis_url, decode_responses=True)


def channel_name(thread_id: str) -> str:
    return f"run:{thread_id}"


def history_key(thread_id: str) -> str:
    return f"run_history:{thread_id}"


def publish_run_event(thread_id: str, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Append event to Redis history list and publish it to Pub/Sub for live SSE streaming."""
    event = {
        "type": event_type,
        "thread_id": thread_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        **payload,
    }
    serialized = json.dumps(event, default=str)

    client = get_redis_client()
    h_key = history_key(thread_id)
    pipe = client.pipeline()
    pipe.rpush(h_key, serialized)
    pipe.expire(h_key, HISTORY_TTL_SECONDS)
    pipe.publish(channel_name(thread_id), serialized)
    pipe.execute()
    return event


def get_run_history(thread_id: str) -> list[dict[str, Any]]:
    """Read previously emitted events for a run so late-connecting SSE clients don't miss steps."""
    client = get_redis_client()
    raw_items = client.lrange(history_key(thread_id), 0, -1)
    events: list[dict[str, Any]] = []
    for raw in raw_items:
        try:
            events.append(json.loads(raw))
        except json.JSONDecodeError:
            continue
    return events
