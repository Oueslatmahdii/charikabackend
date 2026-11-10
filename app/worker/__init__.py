"""Background worker (Celery). Run it with Docker: `docker compose up -d worker`.

    celery_app.py  Celery configuration (broker = Redis, reliability settings, schedule)
    tasks.py       the tasks: process a document, sweep stuck documents
"""
