"""Background job queue, behind an interface (like email and file storage).

The API depends on `JobQueue`, not on Celery: tests use a fake queue, and
the transport could later become AWS SQS without touching the routes.
"""

import asyncio
import logging
import uuid
from typing import Protocol

logger = logging.getLogger(__name__)

PROCESS_DOCUMENT_TASK = "documents.process"


class JobQueue(Protocol):
    async def enqueue_document(self, document_id: uuid.UUID) -> bool:
        """Ask a worker to process the document. False if the queue is unreachable."""
        ...


class CeleryJobQueue:
    async def enqueue_document(self, document_id: uuid.UUID) -> bool:
        from app.worker.celery_app import celery_app

        try:
            # send_task: we only need the task NAME, not its code (the API
            # never imports the heavy extraction libraries). retry=False:
            # if Redis is down, fail fast — the sweeper retries later.
            await asyncio.to_thread(
                celery_app.send_task,
                PROCESS_DOCUMENT_TASK,
                args=[str(document_id)],
                retry=False,
            )
            return True
        except Exception:
            logger.warning(
                "Could not queue document processing (is Redis running?)",
                extra={"document_id": str(document_id)},
                exc_info=True,
            )
            return False


_queue = CeleryJobQueue()


def get_job_queue() -> JobQueue:
    """FastAPI dependency. Tests override it with a fake queue."""
    return _queue
