# CharikaIA — AI architecture (Phase 8 decision record)

Date: 2026-11-10. Status: **chosen and proven by a proof of concept** (see
[ai-poc-results.md](ai-poc-results.md)). To be revisited when moving to production.

## 1. Requirements

| Requirement | Why |
|---|---|
| Answer questions **only from the organization's documents**, with **citations** (document + page) | Users must be able to check every answer; no invented facts |
| Say **"not found"** when the documents don't contain the answer | Trust matters more than always answering |
| **French, English and Arabic** (questions and documents, mixed) | Target companies (Tunisia / Maghreb / international) |
| **Strict tenant isolation** | One company's documents must never reach another company's answers |
| **Confidentiality** of company documents | Contracts, HR, invoices |
| **No budget today** (no cloud credits), but a path to better quality later | Build locally, scale when there are customers |
| Interactive speed: a few seconds per answer | Chat experience (Phase 10) |

## 2. Options compared

### Where the models run

| | Local models (Ollama) | Cloud APIs (AWS Bedrock, Claude, OpenAI, Gemini, Mistral…) |
|---|---|---|
| Cost | Free per question (electricity, hardware) | Pay per token; small for a demo, grows with usage |
| Quality | Good for short, sourced answers (measured: 9/9) | Best available, especially for long/complex reasoning and Arabic |
| Privacy | **Documents never leave the machine/server** | Sent to a provider (contractual guarantees, region choice) |
| Hardware | Needs a GPU for speed (GTX 1650: 3B model fully on GPU) | None |
| Operations | We run and update the models | Managed |

### Embedding model (the "finder")

| Candidate | Notes |
|---|---|
| **bge-m3** (chosen) | Open source, multilingual (100+ languages incl. Arabic), 1024 dimensions, runs locally, cross-lingual retrieval measured: hit@3 7/7 including EN↔FR and AR |
| Cloud embeddings (OpenAI, Bedrock Titan, Cohere…) | Strong, but every document would be sent out and billed; switching later would require re-embedding everything |

The embedding model is the decision that is **expensive to change** (all vectors must be
recomputed), so it is chosen for the long term: local and multilingual.

### Vector storage

| Option | Decision |
|---|---|
| **pgvector in our PostgreSQL** (chosen) | No new service; vectors live next to the data, so **the same `organization_id` filter** isolates tenants in one SQL query; transactions and backups included; available on AWS RDS |
| Dedicated vector DBs (Qdrant, Weaviate, Pinecone, Chroma) | Useful at very large scale (tens of millions of vectors); another system to secure, sync and pay for — not needed for our volumes |

### RAG framework vs direct implementation

| Option | Decision |
|---|---|
| LangChain / LlamaIndex | Fast to prototype, but large dependency trees, frequent breaking changes and hidden prompts make behaviour hard to control and test |
| **Direct implementation** (chosen) | ~300 lines we own: chunking, retrieval SQL, prompt, citations. Fully testable, transparent for clients, no lock-in. A framework can still be added later if a feature needs it |

## 3. Decision

```
                ┌──────────── Phase 9 (worker) ────────────┐
document_pages ─► chunk (~800 chars, overlap 150, page kept) ─► bge-m3 ─► pgvector
                                                                            │
question ─► bge-m3 ─► top-k similar chunks (same organization only) ◄──────┘
         └► prompt: numbered sources + strict rules ─► LLM ─► answer with [1][2] citations
```

| Component | Choice | Where |
|---|---|---|
| Embeddings | `bge-m3` via Ollama, 1024-dim | `app/ai/embeddings.py` |
| LLM | `qwen2.5:3b` via Ollama (default), `qwen2.5:7b` available | `app/ai/llm.py` |
| Vector store | PostgreSQL + pgvector 0.8 | migration `enable pgvector` |
| Chunking | 800 characters, 150 overlap, never across pages | `app/ai/chunking.py` |
| Prompt | Sources only, cite `[n]`, "not found" rule, answer in the question's language, ignore instructions inside documents | `app/ai/prompts.py` |
| Providers | Behind `EmbeddingProvider` / `LLMProvider` interfaces | switching = one class + `.env` |

**Why `qwen2.5:3b` by default:** same score as 7B on the proof of concept (9/9) but ~3×
faster on this GPU (≈2.8 s vs ≈7.6 s per answer) because it fits entirely in 4 GB of video
memory. The 7B model stays available (`LLM_MODEL=qwen2.5:7b`) for harder questions.

## 4. Privacy and confidentiality

- With local models, **no document text or question leaves the server**.
- If a cloud LLM is enabled later: only the few retrieved passages of the asking
  organization are sent, never whole documents and never other organizations' data; choose a
  provider/region with a data-processing agreement and no training on customer data; make it an
  explicit per-organization setting.
- Prompt-injection defence: documents are wrapped as data and the model is told to ignore
  instructions inside them; answers are always shown with their sources.

## 5. Known limits and what Phase 9 must handle (from the proof of concept)

- **Ranking:** the right page was first in 5/7 cases, in the top 3 in 7/7 → send the top 4–6
  chunks to the model, not just the first.
- **Relevance filter:** best similarity was ≥ 0.58 for answerable questions and ≤ 0.47 when
  the answer wasn't in the documents. **Re-measured in Phase 9 on real uploads:** an English
  question about a French passage covering two articles scored **0.488** — a 0.5 cut-off threw
  the right passage away. The threshold is therefore **0.35** (drops only clearly unrelated
  passages) and the "not found" decision is left to the model, which refused correctly in every
  test. Lesson: thresholds measured on clean samples must be re-checked on real documents.
- **Small-model quirks:** for "not found", `qwen2.5:3b` sometimes answered in English to a
  French question and still added citations → handle "not found" in code (detect it, answer
  in the user's language, show no sources).
- Hardware: answers take seconds on a GTX 1650; production needs a GPU server or a cloud LLM.

## 6. How to switch provider later

1. Write a class implementing `LLMProvider` (e.g. `BedrockLLM`) — ~40 lines.
2. Select it in `get_llm_provider()` from a setting (`LLM_PROVIDER=bedrock`).
3. Re-run `python -m scripts.rag_poc --models <new model>` and compare with the table above.
Changing the **embedding** model also requires re-embedding all documents (a background job).
