"""Phase 7 — Text extraction (pure functions: bytes in, pages out)."""

import pytest

from app.processing.extractors import (
    ExtractionError,
    clean_text,
    extract,
    split_sections,
)
from tests import files


def run(data: bytes, file_type: str, **kwargs):
    return extract(data, file_type, max_pages=kwargs.pop("max_pages", 100), **kwargs)


# --- PDF ---------------------------------------------------------------------------------


def test_pdf_keeps_page_numbers():
    result = run(files.text_pdf(["Contract between Atlas and Nova", "Payment is due within 30 days"]), "pdf")

    assert result.page_kind == "page"
    assert [(p.number, p.text) for p in result.pages] == [
        (1, "Contract between Atlas and Nova"),
        (2, "Payment is due within 30 days"),
    ]
    assert result.char_count == sum(len(p.text) for p in result.pages)


def test_pdf_metadata():
    result = run(files.text_pdf(["Some text on the page"], title="Atlas contract"), "pdf")

    assert result.metadata["title"] == "Atlas contract"
    assert result.metadata["author"] == "Test Suite"
    assert result.metadata["ocr_pages"] == 0


def test_empty_pages_keep_their_place():
    # Page 2 is blank (e.g. a separator page): page 3 must still be "page 3".
    result = run(files.text_pdf(["First page has text", "", "Third page has text"]), "pdf")

    assert [p.number for p in result.pages] == [1, 2, 3]
    assert result.pages[1].text == ""


def test_password_protected_pdf_is_refused():
    with pytest.raises(ExtractionError) as error:
        run(files.encrypted_pdf(), "pdf")

    assert error.value.code == "encrypted_pdf"


def test_damaged_pdf_is_refused():
    with pytest.raises(ExtractionError) as error:
        run(b"%PDF-1.4\n this is not really a pdf", "pdf")

    assert error.value.code in {"damaged_file", "no_text"}


def test_scanned_pdf_without_ocr_explains_why():
    with pytest.raises(ExtractionError) as error:
        run(files.scanned_pdf(), "pdf", ocr=None)

    assert error.value.code == "needs_ocr"


def test_scanned_pdf_with_ocr():
    ocr = files.FakeOcr()

    result = run(files.scanned_pdf(pages=2), "pdf", ocr=ocr)

    assert ocr.calls == [1, 2]
    assert all(p.ocr for p in result.pages)
    assert result.pages[1].text.startswith("Scanned invoice page 2")
    assert result.metadata["ocr_pages"] == 2


def test_ocr_only_for_pages_without_text():
    ocr = files.FakeOcr()
    result = run(files.text_pdf(["A normal page with plenty of text", ""]), "pdf", ocr=ocr)

    assert ocr.calls == [2]  # page 1 already had text
    assert [p.ocr for p in result.pages] == [False, True]


def test_ocr_page_limit():
    ocr = files.FakeOcr()

    result = run(files.scanned_pdf(pages=3), "pdf", ocr=ocr, ocr_max_pages=2)

    assert ocr.calls == [1, 2]
    assert result.pages[2].text == ""


def test_too_many_pages():
    with pytest.raises(ExtractionError) as error:
        run(files.text_pdf(["page"] * 5), "pdf", max_pages=3)

    assert error.value.code == "too_many_pages"


# --- DOCX --------------------------------------------------------------------------------


def test_docx_keeps_headings_tables_and_order():
    result = run(files.rich_docx(), "docx")
    text = "\n\n".join(p.text for p in result.pages)

    assert result.page_kind == "section"
    assert "# Working hours" in text and "# Holidays" in text
    assert "Seniority | Extra days\n5 years | 2" in text
    # The table stays between the paragraphs around it.
    assert text.index("25 days") < text.index("Seniority") < text.index("Questions?")
    assert result.metadata["title"] == "Employee handbook"
    assert result.metadata["author"] == "HR Team"


def test_damaged_docx_is_refused():
    with pytest.raises(ExtractionError) as error:
        run(files.plain_zip(), "docx")

    assert error.value.code == "damaged_file"


# --- TXT / Markdown -----------------------------------------------------------------------


def test_text_is_cleaned_and_kept():
    result = run("Line one\r\n\r\n\r\n\r\nLine   two\x00\n".encode(), "txt")

    assert result.pages[0].text == "Line one\n\nLine two"


def test_long_text_is_split_into_sections_at_paragraphs():
    paragraphs = [f"Paragraph {i}. " + "word " * 150 for i in range(10)]  # ~760 chars each

    result = run("\n\n".join(paragraphs).encode(), "txt")

    assert len(result.pages) > 1
    assert all(len(p.text) <= 3100 for p in result.pages)
    assert [p.number for p in result.pages] == list(range(1, len(result.pages) + 1))
    # Nothing lost, nothing cut in the middle of a paragraph.
    joined = "\n\n".join(p.text for p in result.pages)
    assert all(paragraph.strip() in joined for paragraph in paragraphs)


def test_markdown_sections_follow_headings():
    body = "text " * 300  # ~1500 chars per chapter
    markdown = f"# Chapter 1\n{body}\n# Chapter 2\n{body}\n# Chapter 3\n{body}"

    result = run(markdown.encode(), "md")

    assert [p.text.split("\n")[0] for p in result.pages] == ["# Chapter 1", "# Chapter 2", "# Chapter 3"]


def test_empty_text_file_has_no_text():
    with pytest.raises(ExtractionError) as error:
        run(b"   \n\n  ", "txt")

    assert error.value.code == "no_text"


def test_clean_text_and_split_helpers():
    assert clean_text("a \t b\n\n\n\nc  \n d") == "a b\n\nc\nd"
    assert split_sections(["one", "", "two"], target=100) == ["one\n\ntwo"]
    assert split_sections(["x" * 80, "y" * 80], target=100) == ["x" * 80, "y" * 80]
