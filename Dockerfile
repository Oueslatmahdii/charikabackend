# CharikaIA backend image — used by the background worker today, by the API
# itself at deployment (Phase 15). Same Python version as development.
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    # requirements.txt builds SQLAlchemy from source (for Windows Smart App
    # Control); here it simply skips the optional C extension.
    DISABLE_SQLALCHEMY_CEXT=1

# System tools for OCR of scanned PDFs:
#   tesseract-ocr (+ English, French, Arabic) reads text from images,
#   poppler-utils (pdftoppm) turns PDF pages into images.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        tesseract-ocr tesseract-ocr-eng tesseract-ocr-fra tesseract-ocr-ara \
        poppler-utils \
    && rm -rf /var/lib/apt/lists/*

# Never run as root inside the container.
RUN useradd --create-home --uid 1000 app
WORKDIR /app

# Dependencies first: this layer is cached until requirements.txt changes.
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app

# Uploaded files (local storage backend). Owned by the app user: a new Docker
# volume mounted here copies this ownership — otherwise it is root-owned and
# the non-root process can't write (found in the production rehearsal).
RUN mkdir -p /app/storage && chown app:app /app/storage

USER app

# Default: the background worker (+ the periodic sweeper with -B).
CMD ["celery", "-A", "app.worker.celery_app", "worker", "-B", "--loglevel=INFO", \
     "--concurrency=2", "--schedule=/tmp/celerybeat-schedule"]
