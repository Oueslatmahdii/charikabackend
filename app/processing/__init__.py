"""Document processing (Phase 7): turning uploaded files into clean text.

    extractors.py  file bytes → pages of text (+ metadata). Pure functions, no database.
    ocr.py         OCR engine for scanned PDF pages (Tesseract), optional.

The database side (statuses, retries, storing pages) is in
app/services/processing.py; the Celery tasks are in app/worker/.
"""
