"""Cut pages into passages ("chunks") for search.

Why chunks smaller than a page: a page can talk about several things; the
search compares the QUESTION with each passage, and a focused passage of a
few sentences matches far better than a whole page. Each chunk remembers
its page so answers can cite "page 4".

Overlap: the end of one chunk is repeated at the start of the next, so a
sentence cut at a boundary is still complete in one of them.
"""

import re
from dataclasses import dataclass

DEFAULT_SIZE = 800
DEFAULT_OVERLAP = 150


@dataclass(frozen=True)
class Chunk:
    page_number: int
    index: int  # position in the whole document (0, 1, 2...)
    text: str


_SENTENCE_END = re.compile(r"(?<=[.!?؟。])\s+|\n+")


def _pieces(text: str) -> list[str]:
    """Paragraphs, then sentences, then (last resort) hard cuts."""
    pieces: list[str] = []
    for part in _SENTENCE_END.split(text):
        part = part.strip()
        if part:
            pieces.append(part)
    return pieces


def chunk_pages(
    pages: list[tuple[int, str]], *, size: int = DEFAULT_SIZE, overlap: int = DEFAULT_OVERLAP
) -> list[Chunk]:
    """Chunks never cross a page boundary (a citation points to ONE page)."""
    if overlap >= size:
        raise ValueError("overlap must be smaller than size")
    chunks: list[Chunk] = []
    for page_number, text in pages:
        current = ""
        for piece in _pieces(text):
            while len(piece) > size:  # a giant "sentence" (tables, no punctuation)
                head, piece = piece[:size], piece[size - overlap :]
                if current:
                    chunks.append(Chunk(page_number, len(chunks), current))
                    current = ""
                chunks.append(Chunk(page_number, len(chunks), head))
            candidate = f"{current} {piece}".strip() if current else piece
            if len(candidate) <= size:
                current = candidate
                continue
            chunks.append(Chunk(page_number, len(chunks), current))
            tail = current[-overlap:]
            # start the overlap at a word boundary
            tail = tail[tail.find(" ") + 1 :] if " " in tail else tail
            current = f"{tail} {piece}".strip()
            if len(current) > size:
                current = piece
        if current:
            chunks.append(Chunk(page_number, len(chunks), current))
    return chunks
