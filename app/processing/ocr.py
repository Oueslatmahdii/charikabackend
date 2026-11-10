"""OCR (optical character recognition) for scanned PDF pages.

A scanned PDF is a photo of paper: it has no text layer, so pypdf finds
nothing. OCR renders the page as an image (Poppler) and reads the letters
(Tesseract). Both are system programs: installed in the worker's Docker
image, usually NOT on a Windows development machine — then OCR is simply
unavailable and scanned PDFs fail with a clear "needs OCR" reason.
"""

import logging
import shutil
from typing import Protocol

logger = logging.getLogger(__name__)


class OcrEngine(Protocol):
    def read_pdf_page(self, pdf: bytes, page_number: int) -> str:
        """Text of one page (1-based) of a PDF."""
        ...


class TesseractOcr:
    def __init__(self, languages: str, dpi: int = 300) -> None:
        self.languages = languages
        self.dpi = dpi

    def read_pdf_page(self, pdf: bytes, page_number: int) -> str:
        from pdf2image import convert_from_bytes  # imported lazily: optional dependency
        import pytesseract

        images = convert_from_bytes(
            pdf, dpi=self.dpi, first_page=page_number, last_page=page_number
        )
        return "\n".join(pytesseract.image_to_string(image, lang=self.languages) for image in images)


def get_ocr_engine(enabled: bool, languages: str) -> OcrEngine | None:
    """Tesseract if enabled AND installed (tesseract + pdftoppm on PATH), else None."""
    if not enabled:
        return None
    missing = [tool for tool in ("tesseract", "pdftoppm") if shutil.which(tool) is None]
    if missing:
        logger.info("OCR unavailable (missing: %s)", ", ".join(missing))
        return None
    return TesseractOcr(languages)
