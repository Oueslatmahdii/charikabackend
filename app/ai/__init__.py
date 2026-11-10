"""AI building blocks (Phase 8). Provider-agnostic: the app depends on the
interfaces, `config.py` picks the implementation.

    embeddings.py  EmbeddingProvider — text → vector (the "finder")
    llm.py         LLMProvider       — messages → answer, plain or streamed (the "writer")
    chunking.py    pages → passages of ~800 characters, page numbers kept
    prompts.py     the RAG instructions: answer only from sources, cite them

Today: Ollama (local, free, private). Later: a cloud provider (AWS Bedrock,
Claude, ...) = one new class per interface + a setting. See docs/ai-architecture.md.
"""

from app.ai.embeddings import EmbeddingProvider, OllamaEmbeddings, get_embedding_provider
from app.ai.errors import AIUnavailableError
from app.ai.llm import ChatMessage, LLMProvider, LLMResult, OllamaLLM, get_llm_provider

__all__ = [
    "AIUnavailableError",
    "ChatMessage",
    "EmbeddingProvider",
    "LLMProvider",
    "LLMResult",
    "OllamaEmbeddings",
    "OllamaLLM",
    "get_embedding_provider",
    "get_llm_provider",
]
