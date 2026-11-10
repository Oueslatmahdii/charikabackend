"""Small, valid sample files for upload tests (built in memory)."""

import io
import zipfile

PDF = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\ntrailer << /Root 1 0 R >>\n%%EOF\n"
TXT = "Invoices are due within 30 days.\nLes factures sont payables sous 30 jours.\n".encode()
MD = b"# Policy\n\nRemote work is allowed on Fridays.\n"


def docx() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", "<w:document/>")
    return buffer.getvalue()


def plain_zip() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("readme.txt", "not a word document")
    return buffer.getvalue()


def text_pdf(pages: list[str], *, title: str | None = None) -> bytes:
    """A real PDF with a text layer (Helvetica), one string per page.

    Built by hand (objects + cross-reference table) so tests need no PDF
    library to CREATE files — only the code under test READS them.
    """

    def escape(line: str) -> str:
        return line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    count = len(pages)
    page_ids = [5 + 2 * i for i in range(count)]
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{' '.join(f'{p} 0 R' for p in page_ids)}] /Count {count} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        (f"<< /Title ({escape(title)}) /Author (Test Suite) >>" if title else "<< >>").encode(),
    ]
    for i, text in enumerate(pages):
        content_id = page_ids[i] + 1
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>".encode()
        )
        ops = " ".join(f"({escape(line)}) Tj T*" for line in text.split("\n"))
        stream = f"BT /F1 12 Tf 14 TL 72 720 Td {ops} ET".encode("latin-1")
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 4 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def encrypted_pdf(password: str = "secret") -> bytes:
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(text_pdf(["Confidential salary grid"]))))
    writer.encrypt(password)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def scanned_pdf(pages: int = 2) -> bytes:
    """Image-only PDF (like a scanner produces): no text layer at all."""
    from PIL import Image

    images = [Image.new("RGB", (400, 300), "white") for _ in range(pages)]
    buffer = io.BytesIO()
    images[0].save(buffer, "PDF", save_all=True, append_images=images[1:])
    return buffer.getvalue()


def rich_docx() -> bytes:
    """A Word document with a title, headings, paragraphs and a table."""
    from docx import Document

    document = Document()
    document.core_properties.title = "Employee handbook"
    document.core_properties.author = "HR Team"
    document.add_heading("Employee handbook", level=0)
    document.add_heading("Working hours", level=1)
    document.add_paragraph("We work from 9:00 to 17:00, Monday to Friday.")
    document.add_heading("Holidays", level=1)
    document.add_paragraph("Every employee has 25 days of paid holidays per year.")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Seniority"
    table.cell(0, 1).text = "Extra days"
    table.cell(1, 0).text = "5 years"
    table.cell(1, 1).text = "2"
    document.add_paragraph("Questions? Contact hr@example.com.")
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


class FakeOcr:
    """Pretends to read scanned pages (real OCR runs in the worker container)."""

    def __init__(self) -> None:
        self.calls: list[int] = []

    def read_pdf_page(self, pdf: bytes, page_number: int) -> str:
        self.calls.append(page_number)
        return f"Scanned invoice page {page_number}: total due 1200 EUR"


class FakeEmbedder:
    """Deterministic "embeddings" for tests: each word lights up one dimension.

    Texts sharing words get similar vectors (cosine), so search behaves
    sensibly — without a real model.
    """

    model = "fake-embedder"

    def __init__(self, dimensions: int = 1024) -> None:
        self.dimensions = dimensions
        self.calls = 0

    async def embed(self, texts: list[str]) -> list[list[float]]:
        import hashlib
        import math
        import re

        self.calls += 1
        vectors = []
        for text in texts:
            vector = [0.0] * self.dimensions
            for word in re.findall(r"\w+", text.lower()):
                if len(word) > 2:
                    vector[int(hashlib.md5(word.encode()).hexdigest(), 16) % self.dimensions] += 1.0
            norm = math.sqrt(sum(x * x for x in vector)) or 1.0
            vectors.append([x / norm for x in vector] if any(vector) else [1.0 / math.sqrt(self.dimensions)] * self.dimensions)
        return vectors

