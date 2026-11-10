"""Celery application: the background job system.

How a job flows:
    API (upload) ──send_task──► Redis (queue) ──► worker process ──► PostgreSQL
                                                     (runs tasks.py)

The API only PUTS a small message ("process document <id>") in Redis — it
never waits for the work. Workers take messages one by one and run them.

Reliability settings (why each one matters):
* task_acks_late + task_reject_on_worker_lost: a message is removed from the
  queue only AFTER the task finished. If the worker crashes mid-task, the
  document is processed again instead of being silently lost.
* worker_prefetch_multiplier=1: a busy worker doesn't hoard queued jobs that
  an idle worker could run.
* time limits: one pathological file can't block a worker forever.
* JSON only: never unpickle data from the queue (pickle can execute code).
"""

from celery import Celery

from app.core.config import settings

celery_app = Celery("charika", broker=settings.redis_url, include=["app.worker.tasks"])

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    task_ignore_result=True,  # results are written to PostgreSQL, not to Celery
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_time_limit=15 * 60,
    task_soft_time_limit=14 * 60,
    broker_connection_retry_on_startup=True,
    # Fail fast when Redis is down instead of hanging the upload request.
    broker_transport_options={
        "socket_connect_timeout": 3,
        "socket_timeout": 5,
        # Must exceed the longest task, or Redis re-delivers a running task.
        "visibility_timeout": 30 * 60,
    },
    timezone="UTC",
    # Publish task events so the Flower dashboard can show live progress.
    worker_send_task_events=True,
    task_send_sent_event=True,
    # Periodic jobs (run by the worker started with -B, see docker-compose.yml).
    beat_schedule={
        "sweep-stuck-documents": {"task": "documents.sweep", "schedule": 5 * 60.0},
        "sweep-queued-emails": {"task": "emails.sweep", "schedule": 5 * 60.0},
        "billing-renewals": {"task": "billing.renew", "schedule": 60 * 60.0},
        "retention-cleanup": {"task": "maintenance.cleanup", "schedule": 24 * 60 * 60.0},
    },
)
