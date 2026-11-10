"""Embeddings: turn text into a vector that represents its MEANING.

Texts with similar meaning get vectors pointing in similar directions, even
across languages ("Invoices are due within 30 days" ≈ "Les factures sont
payables sous 30 jours"). We compare vectors with cosine distance (pgvector).

The same model must embed the documents AND the questions: vectors from two
different models live in different "spaces" and can't be compared.
"""

from typing import Protocol

import httpx

from app.ai.errors import AIUnavailableError
from app.core.config import settings


class EmbeddingProvider(Protocol):
    model: str
    dimensions: int

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """One vector per text, in the same order."""
        ...


class OllamaEmbeddings:
    """Local embeddings through Ollama's /api/embed (batched)."""

    def __init__(
        self,
        base_url: str,
        model: str,
        dimensions: int,
        *,
        batch_size: int = 32,
        timeout: float = 120.0,
        keep_alive: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,  # tests inject a fake
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.dimensions = dimensions
        self.batch_size = batch_size
        self._timeout = timeout
        self._keep_alive = keep_alive
        self._transport = transport

    async def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
            for start in range(0, len(texts), self.batch_size):
                batch = texts[start : start + self.batch_size]
                try:
                    response = await client.post(
                        f"{self.base_url}/api/embed",
                        json={"model": self.model, "input": batch}
                        | ({"keep_alive": self._keep_alive} if self._keep_alive else {}),
                    )
                    response.raise_for_status()
                except httpx.HTTPError as error:
                    raise AIUnavailableError(f"Embedding service unavailable: {error}") from error
                embeddings = response.json().get("embeddings") or []
                if len(embeddings) != len(batch):
                    raise AIUnavailableError("Embedding service returned a wrong number of vectors.")
                for vector in embeddings:
                    if len(vector) != self.dimensions:
                        # Wrong model configured: storing these would break search.
                        raise AIUnavailableError(
                            f"Expected {self.dimensions}-dimension vectors from {self.model}, got {len(vector)}."
                        )
                vectors.extend(embeddings)
        return vectors


def get_embedding_provider() -> EmbeddingProvider:
    return OllamaEmbeddings(
        settings.ollama_url,
        settings.embedding_model,
        settings.embedding_dimensions,
        keep_alive=settings.ollama_keep_alive,
    )
