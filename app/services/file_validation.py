"""Check an uploaded file BEFORE storing it.

Never trust what the browser says: the filename extension and the
Content-Type header are chosen by the client. We check:

1. the extension is on the allow-list (pdf, docx, txt, md),
2. the size (counted while reading — not the declared size),
3. the CONTENT really is that type ("magic bytes" / structure):
   - PDF  → starts with "%PDF-"
   - DOCX → a ZIP archive containing word/document.xml
   - TXT/MD → valid UTF-8 text, no binary NUL bytes
4. a SHA-256 checksum (integrity, duplicate detection later).

A renamed executable ("invoice.pdf.exe" → "invoice.pdf") fails check 3.
"""

import codecs
import hashlib
import zipfile
from dataclasses import dataclass
from pathlib import PurePath
from typing import BinaryIO

from app.core.errors import FileTooLargeError, InvalidFileError, UnsupportedFileTypeError
from app.models.document import FileType

CONTENT_TYPES: dict[FileType, str] = {
    FileType.PDF: "application/pdf",
    FileType.DOCX: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    FileType.TXT: "text/plain; charset=utf-8",
    FileType.MD: "text/markdown; charset=utf-8",
}

_CHUNK = 64 * 1024


@dataclass(frozen=True)
class ValidatedFile:
    file_type: FileType
    content_type: str
    size_bytes: int
    sha256: str
    original_filename: str


def clean_filename(filename: str | None) -> str:
    """Display-safe name: no folders, no control characters, max 255 chars."""
    name = PurePath((filename or "").replace("\\", "/")).name
    name = "".join(ch for ch in name if ch.isprintable()).strip()
    return name[:255] or "document"


def file_type_from_name(filename: str) -> FileType:
    suffix = PurePath(filename).suffix.lower().lstrip(".")
    if suffix == "markdown":
        suffix = "md"
    try:
        return FileType(suffix)
    except ValueError:
        raise UnsupportedFileTypeError() from None


def validate_upload(filename: str | None, file: BinaryIO, *, max_bytes: int) -> ValidatedFile:
    """Raise UnsupportedFileType / FileTooLarge / InvalidFile, or describe the file.

    Leaves `file` positioned at the start, ready to be stored.
    """
    name = clean_filename(filename)
    file_type = file_type_from_name(name)

    file.seek(0)
    digest = hashlib.sha256()
    size = 0
    head = b""
    text_decoder = codecs.getincrementaldecoder("utf-8")() if file_type in (
        FileType.TXT,
        FileType.MD,
    ) else None
    try:
        while chunk := file.read(_CHUNK):
            size += len(chunk)
            if size > max_bytes:
                raise FileTooLargeError(
                    f"This file is too large (maximum {max_bytes // (1024 * 1024)} MB)."
                )
            if len(head) < 8:
                head += chunk[: 8 - len(head)]
            digest.update(chunk)
            if text_decoder is not None:
                if b"\x00" in chunk:
                    raise InvalidFileError()
                text_decoder.decode(chunk)  # raises on invalid UTF-8
        if text_decoder is not None:
            text_decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        raise InvalidFileError("This text file is not valid UTF-8 text.") from None

    if size == 0:
        raise InvalidFileError("This file is empty.")
    if file_type == FileType.PDF and not head.startswith(b"%PDF-"):
        raise InvalidFileError()
    if file_type == FileType.DOCX and not _is_docx(file):
        raise InvalidFileError()

    file.seek(0)
    return ValidatedFile(
        file_type=file_type,
        content_type=CONTENT_TYPES[file_type],
        size_bytes=size,
        sha256=digest.hexdigest(),
        original_filename=name,
    )


def _is_docx(file: BinaryIO) -> bool:
    """A .docx is a ZIP with a Word part. Only the directory is read —
    nothing is decompressed (no "zip bomb" risk here)."""
    file.seek(0)
    try:
        with zipfile.ZipFile(file) as archive:
            names = set(archive.namelist())
    except (zipfile.BadZipFile, OSError, ValueError):
        return False
    return "word/document.xml" in names and "[Content_Types].xml" in names
