from celery import Celery

from app.config import get_settings

settings = get_settings()

celery_app = Celery(
    "agent_orchestration_system",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["app.worker.tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_track_started=True,
    # Acknowledge after task finishes so a crashed worker doesn't silently drop a PR review
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
)
