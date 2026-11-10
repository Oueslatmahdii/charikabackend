"""6.2 — Upload checks: extension allow-list, real content type, size, checksum."""

import hashlib
import io

import pytest

from app.core.errors import FileTooLargeError, InvalidFileError, UnsupportedFileTypeError
from app.services.file_validation import clean_filename, validate_upload
from tests import files

MB = 1024 * 1024


def check(name: str, content: bytes, max_bytes: int = MB):
    return validate_upload(name, io.BytesIO(content), max_bytes=max_bytes)


@pytest.mark.parametrize(
    ("name", "content", "file_type", "content_type"),
    [
        ("report.pdf", files.PDF, "pdf", "application/pdf"),
        ("Report.PDF", files.PDF, "pdf", "application/pdf"),
        ("letter.docx", files.docx(), "docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        ("notes.txt", files.TXT, "txt", "text/plain; charset=utf-8"),
        ("policy.md", files.MD, "md", "text/markdown; charset=utf-8"),
        ("policy.markdown", files.MD, "md", "text/markdown; charset=utf-8"),
    ],
)
def test_accepted_files(name, content, file_type, content_type):
    result = check(name, content)

    assert result.file_type == file_type
    assert result.content_type == content_type
    assert result.size_bytes == len(content)
    assert result.sha256 == hashlib.sha256(content).hexdigest()


def test_the_file_is_rewound_for_storage():
    stream = io.BytesIO(files.PDF)
    validate_upload("a.pdf", stream, max_bytes=MB)

    assert stream.read() == files.PDF


@pytest.mark.parametrize("name", ["virus.exe", "script.js", "page.html", "archive.zip", "noextension", "image.png"])
def test_unsupported_extensions(name):
    with pytest.raises(UnsupportedFileTypeError):
        check(name, b"anything")


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("invoice.pdf", b"MZ\x90\x00 this is really a Windows program"),  # renamed .exe
        ("letter.docx", files.plain_zip()),  # a zip, but not a Word document
        ("letter.docx", files.PDF),
        ("notes.txt", b"binary\x00data"),
        ("notes.txt", b"\xff\xfe\xfa invalid utf-8"),
        ("empty.pdf", b""),
        ("empty.txt", b""),
    ],
)
def test_content_must_match_the_extension(name, content):
    with pytest.raises(InvalidFileError):
        check(name, content)


def test_size_is_counted_not_trusted():
    with pytest.raises(FileTooLargeError):
        check("big.txt", b"a" * (MB + 1))
    assert check("ok.txt", b"a" * MB).size_bytes == MB


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("../../etc/passwd.txt", "passwd.txt"),
        ("C:\\Users\\me\\report.pdf", "report.pdf"),
        ("evil\r\nheader.pdf", "evilheader.pdf"),
        ("عقد العمل.pdf", "عقد العمل.pdf"),
        ("", "document"),
        (None, "document"),
    ],
)
def test_filenames_are_cleaned(raw, clean):
    assert clean_filename(raw) == clean
