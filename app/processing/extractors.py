"""Extract text from a document, keeping where each piece came from.

Output: a list of *pages* (PDF: the real pages, so the assistant can cite
"page 4") or *sections* (DOCX/TXT/MD have no fixed pages: we cut them into
sections of ~3,000 characters at paragraph boundaries, keeping headings).

These functions only read bytes and return text — no database, no network —
so they are easy to test and safe to run in a worker thread.

Errors that retrying can't fix raise `ExtractionError` with a stable code
(shown to the user); anything else is unexpected and gets retried.
"""

import io
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.models.document import FileType
from app.processing.ocr import OcrEngine

logger = logging.getLogger(__name__)

SECTION_TARGET_CHARS = 3000
# A PDF page with less text than this is probably a scan (or just an image).
MIN_TEXT_CHARS_PER_PAGE = 20


class ExtractionError(Exception):
    """A permanent problem with the file itself (retrying won't help)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class ExtractedPage:
    number: int  # 1-based
    text: str
    ocr: bool = False


@dataclass
class Extraction:
    pages: list[ExtractedPage]
    page_kind: str  # "page" (PDF) or "section" (DOCX/TXT/MD)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def char_count(self) -> int:
        return sum(len(p.text) for p in self.pages)


def extract(
    data: bytes,
    file_type: FileType | str,
    *,
    max_pages: int,
    ocr: OcrEngine | None = None,
    ocr_max_pages: int = 100,
) -> Extraction:
    file_type = FileType(file_type)
    if file_type == FileType.PDF:
        extraction = _extract_pdf(data, max_pages=max_pages, ocr=ocr, ocr_max_pages=ocr_max_pages)
    elif file_type == FileType.DOCX:
        extraction = _extract_docx(data)
    else:
        extraction = _extract_text(data, markdown=file_type == FileType.MD)

    # (PDF pages keep their numbers even when empty: "page 4" must stay page 4.)
    if extraction.char_count == 0:
        raise ExtractionError("no_text", "No readable text was found in this document.")
    if len(extraction.pages) > max_pages:
        raise ExtractionError(
            "too_many_pages", f"This document has more than {max_pages} pages/sections."
        )
    return extraction


# --- Cleaning ------------------------------------------------------------------------


def clean_text(text: str) -> str:
    """Normalize whitespace without destroying paragraphs."""
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t\f\v ]+", " ", text)  # runs of spaces → one space
    text = re.sub(r" *\n *", "\n", text)  # no spaces around line breaks
    text = re.sub(r"\n{3,}", "\n\n", text)  # at most one empty line
    return text.strip()


def split_sections(blocks: list[str], target: int = SECTION_TARGET_CHARS) -> list[str]:
    """Group paragraphs/blocks into sections of about `target` characters.

    A heading (line starting with '#') starts a new section when the current
    one already has some content — sections then follow the document's outline.
    A single block longer than the target becomes its own section.
    """
    sections: list[str] = []
    current: list[str] = []
    size = 0
    for block in (b.strip() for b in blocks):
        if not block:
            continue
        starts_heading = block.startswith("#")
        if current and (size + len(block) > target or (starts_heading and size > target // 4)):
            sections.append("\n\n".join(current))
            current, size = [], 0
        current.append(block)
        size += len(block) + 2
    if current:
        sections.append("\n\n".join(current))
    return sections


# --- PDF ------------------------------------------------------------------------------


def _extract_pdf(
    data: bytes, *, max_pages: int, ocr: OcrEngine | None, ocr_max_pages: int
) -> Extraction:
    from pypdf import PdfReader
    from pypdf.errors import FileNotDecryptedError, PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            # Many PDFs are "encrypted" with an empty password (copy protection only).
            try:
                if not reader.decrypt(""):
                    raise ExtractionError("encrypted_pdf", "This PDF is password-protected.")
            except FileNotDecryptedError:
                raise ExtractionError("encrypted_pdf", "This PDF is password-protected.") from None
        page_total = len(reader.pages)
    except ExtractionError:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError) as error:
        raise ExtractionError("damaged_file", "This PDF is damaged or can't be read.") from error

    if page_total > max_pages:
        raise ExtractionError("too_many_pages", f"This PDF has more than {max_pages} pages.")

    pages: list[ExtractedPage] = []
    ocr_used = 0
    needs_ocr = 0
    for index, page in enumerate(reader.pages, start=1):
        try:
            text = clean_text(page.extract_text() or "")
        except Exception:  # one broken page must not lose the whole document
            logger.warning("Could not read PDF page %s", index, exc_info=True)
            text = ""
        is_ocr = False
        if len(text) < MIN_TEXT_CHARS_PER_PAGE:
            if ocr is not None and ocr_used < ocr_max_pages:
                ocr_text = clean_text(ocr.read_pdf_page(data, index))
                ocr_used += 1
                if len(ocr_text) > len(text):
                    text, is_ocr = ocr_text, True
            else:
                needs_ocr += 1
        pages.append(ExtractedPage(number=index, text=text, ocr=is_ocr))

    if sum(len(p.text) for p in pages) == 0:
        if needs_ocr and ocr is None:
            raise ExtractionError(
                "needs_ocr",
                "This PDF looks scanned (images, no text) and OCR is not available.",
            )
        raise ExtractionError("no_text", "No readable text was found in this PDF.")

    return Extraction(
        pages=pages,
        page_kind="page",
        metadata=_pdf_metadata(reader) | {"ocr_pages": sum(p.ocr for p in pages)},
    )


def _pdf_metadata(reader: Any) -> dict[str, Any]:
    info: dict[str, Any] = {}
    try:
        meta = reader.metadata
        if meta:
            for key, value in (("title", meta.title), ("author", meta.author), ("creator", meta.creator)):
                if isinstance(value, str) and value.strip():
                    info[key] = value.strip()[:300]
            created = meta.creation_date
            if isinstance(created, datetime):
                info["created"] = created.isoformat()
    except Exception:  # metadata is a bonus; never fail on it
        logger.debug("PDF metadata unreadable", exc_info=True)
    return info


# --- DOCX ------------------------------------------------------------------------------


def _extract_docx(data: bytes) -> Extraction:
    from docx import Document as load_docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    try:
        document = load_docx(io.BytesIO(data))
    except Exception as error:
        raise ExtractionError("damaged_file", "This Word document is damaged or can't be read.") from error

    blocks: list[str] = []
    # Walk the body in order so tables stay where they are in the document.
    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            paragraph = Paragraph(child, document)
            text = clean_text(paragraph.text)
            if not text:
                continue
            level = _heading_level(paragraph.style.name if paragraph.style is not None else "")
            blocks.append(f"{'#' * level} {text}" if level else text)
        elif tag == "tbl":
            rows = []
            for row in Table(child, document).rows:
                cells = [clean_text(cell.text) for cell in row.cells]
                if any(cells):
                    rows.append(" | ".join(cells))
            if rows:
                blocks.append("\n".join(rows))

    props = document.core_properties
    metadata: dict[str, Any] = {}
    if props.title:
        metadata["title"] = props.title[:300]
    if props.author:
        metadata["author"] = props.author[:300]
    if isinstance(props.created, datetime):
        metadata["created"] = props.created.isoformat()

    sections = split_sections(blocks)
    return Extraction(
        pages=[ExtractedPage(number=i, text=s) for i, s in enumerate(sections, start=1)],
        page_kind="section",
        metadata=metadata,
    )


def _heading_level(style_name: str) -> int:
    match = re.match(r"(?:Heading|Titre)\s*(\d)", style_name or "")
    if match:
        return min(int(match.group(1)), 6)
    return 1 if (style_name or "").lower() == "title" else 0


# --- TXT / Markdown --------------------------------------------------------------------


def _extract_text(data: bytes, *, markdown: bool) -> Extraction:
    text = clean_text(data.decode("utf-8-sig", errors="replace"))
    blocks = re.split(r"\n\s*\n", text)
    if markdown:
        # Make sure every heading starts its own block (sections follow the outline).
        blocks = [part for block in blocks for part in re.split(r"\n(?=#{1,6} )", block)]
    sections = split_sections(blocks)
    return Extraction(
        pages=[ExtractedPage(number=i, text=s) for i, s in enumerate(sections, start=1)],
        page_kind="section",
        metadata={},
    )
