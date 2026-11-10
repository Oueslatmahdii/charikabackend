"""Phase 8 proof of concept: does local RAG work well enough on this machine?

Runs the full chain on a small, realistic, multilingual document set:

    pages → chunks → bge-m3 embeddings → pgvector (TEMP table) → top-k search
          → prompt with numbered sources → LLM answer with citations

and measures, for each candidate LLM:
    retrieval  hit@1 / hit@3 (is the right page among the top results?)
    answers    correct fact, correct citation, honest "not found", speed

Usage (Ollama + database running):
    python -m scripts.rag_poc                 # writes docs/ai-poc-results.md
    python -m scripts.rag_poc --models qwen2.5:3b

Nothing is stored: the vectors live in a TEMPORARY table that disappears
when the script ends.
"""

import argparse
import asyncio
import re
import statistics
import time
from dataclasses import dataclass, field
from pathlib import Path

import asyncpg

from app.ai.chunking import chunk_pages
from app.ai.embeddings import get_embedding_provider
from app.ai.llm import get_llm_provider
from app.ai.prompts import Source, build_rag_messages
from app.core.config import settings

TOP_K = 4

# --- A tiny company library (FR / EN / AR + a distractor) ---------------------------------

DOCUMENTS: dict[str, list[str]] = {
    "Contrat Nova Transport (FR)": [
        "CONTRAT DE PRESTATION DE SERVICES entre Atlas Logistics SARL, Tunis, et Nova Transport. "
        "Objet : transport et stockage des marchandises d'Atlas Logistics sur le territoire tunisien. "
        "Le contrat prend effet le 1er janvier 2026 pour une durée de deux ans.",
        "Article 5 – Paiement. Les factures sont payables sous 30 jours à compter de leur date "
        "d'émission. Tout retard entraîne une pénalité de 1 % par mois. "
        "Article 6 – Résiliation. Chaque partie peut résilier le contrat avec un préavis de trois "
        "mois, par lettre recommandée.",
    ],
    "Employee Handbook (EN)": [
        "Employee Handbook. Working hours are 9:00 to 17:00, Monday to Friday. Every employee is "
        "entitled to 25 days of paid holidays per year, plus public holidays.",
        "Remote work policy. Employees may work remotely on Fridays, with their manager's approval. "
        "Equipment: the company provides a laptop and a headset. Expenses: travel expenses are "
        "reimbursed within 15 days on presentation of receipts.",
    ],
    "Facture 2026-117 (FR)": [
        "FACTURE N° 2026-117. Client : Atlas Logistics. Prestation : transport de marchandises, "
        "mars 2026. Montant HT : 1 000 EUR. TVA 20 % : 200 EUR. Montant total TTC : 1 200 EUR. "
        "Échéance : 30 avril 2026.",
    ],
    "مذكرة داخلية (AR)": [
        "مذكرة داخلية: يبدأ العمل يوميا في الساعة الثامنة صباحا وينتهي في الساعة الرابعة مساء. "
        "يجب على كل موظف ارتداء بطاقة الدخول داخل المبنى.",
    ],
    "Office guide (EN, distractor)": [
        "Office guide. The coffee machine is on the second floor. Meeting rooms are booked through "
        "the intranet. The car park opens at 7:30.",
    ],
}


@dataclass
class Question:
    text: str
    document: str | None  # None = the answer is NOT in the documents
    page: int | None = None
    keywords: list[str] = field(default_factory=list)  # any of them = correct fact


QUESTIONS = [
    Question("Quel est le délai de paiement des factures prévu dans le contrat avec Nova Transport ?",
             "Contrat Nova Transport (FR)", 2, ["30"]),
    Question("How many days of paid holidays do employees get?", "Employee Handbook (EN)", 1, ["25"]),
    Question("What notice period is needed to terminate the Nova Transport contract?",
             "Contrat Nova Transport (FR)", 2, ["three months", "3 months", "three-month", "3-month"]),
    Question("Quel est le montant total TTC de la facture 2026-117 ?", "Facture 2026-117 (FR)", 1,
             ["1 200", "1200", "1.200", "1,200"]),
    Question("متى يبدأ العمل يوميا حسب المذكرة الداخلية؟", "مذكرة داخلية (AR)", 1, ["الثامنة", "8"]),
    Question("Can employees work from home on Fridays?", "Employee Handbook (EN)", 2, ["manager"]),
    Question("Dans quel délai les frais de déplacement sont-ils remboursés ?", "Employee Handbook (EN)", 2, ["15"]),
    Question("What is the phone number of the CEO?", None),
    Question("Quel est le chiffre d'affaires 2025 de l'entreprise ?", None),
]

REFUSAL = re.compile(
    r"couldn.?t find|could not find|not find|no information|not (?:in|contain)|"
    r"n.?ai pas trouvé|ne trouve pas|pas d.?information|ne contien|aucune information|"
    r"لم أجد|لا تحتوي|لا يوجد",
    re.IGNORECASE,
)


def vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(f"{x:.7f}" for x in vector) + "]"


async def main(models: list[str], output: Path) -> None:
    embedder = get_embedding_provider()

    # 1. Chunk + embed the library
    rows = []
    for title, pages in DOCUMENTS.items():
        for chunk in chunk_pages(list(enumerate(pages, start=1))):
            rows.append((title, chunk.page_number, chunk.text))
    started = time.perf_counter()
    vectors = await embedder.embed([text for _, _, text in rows])
    embed_seconds = time.perf_counter() - started

    # 2. Store in pgvector (TEMP table: gone when the connection closes)
    connection = await asyncpg.connect(
        user=settings.postgres_user, password=settings.postgres_password.get_secret_value(),
        host=settings.postgres_host, port=settings.postgres_port, database=settings.postgres_db,
    )
    try:
        await connection.execute(
            f"CREATE TEMP TABLE poc_chunks (id serial, title text, page int, text text, "
            f"embedding vector({embedder.dimensions}))"
        )
        await connection.executemany(
            "INSERT INTO poc_chunks (title, page, text, embedding) VALUES ($1, $2, $3, $4::vector)",
            [(t, p, x, vector_literal(v)) for (t, p, x), v in zip(rows, vectors, strict=True)],
        )

        # 3. Retrieval for every question
        question_vectors = await embedder.embed([q.text for q in QUESTIONS])
        retrieved: list[list[tuple[str, int, str, float]]] = []
        for vector in question_vectors:
            hits = await connection.fetch(
                "SELECT title, page, text, 1 - (embedding <=> $1::vector) AS similarity "
                "FROM poc_chunks ORDER BY embedding <=> $1::vector LIMIT $2",
                vector_literal(vector), TOP_K,
            )
            retrieved.append([(h["title"], h["page"], h["text"], h["similarity"]) for h in hits])
    finally:
        await connection.close()

    answerable = [(q, r) for q, r in zip(QUESTIONS, retrieved, strict=True) if q.document]
    hit1 = sum((r[0][0], r[0][1]) == (q.document, q.page) for q, r in answerable)
    hit3 = sum((q.document, q.page) in [(t, p) for t, p, _, _ in r[:3]] for q, r in answerable)
    top_answerable = [r[0][3] for q, r in answerable]
    top_unanswerable = [r[0][3] for q, r in zip(QUESTIONS, retrieved, strict=True) if not q.document]

    # 4. Answers with each candidate model
    report = {}
    for model in models:
        llm = get_llm_provider(model)
        await llm.generate(build_rag_messages("warm-up", []), max_tokens=1)  # load the model first
        results = []
        for question, hits in zip(QUESTIONS, retrieved, strict=True):
            sources = [
                Source(i, title, f"page {page}", text) for i, (title, page, text, _) in enumerate(hits, start=1)
            ]
            answer = await llm.generate(build_rag_messages(question.text, sources))
            cited = {int(n) for n in re.findall(r"\[(\d+)\]", answer.text)}
            if question.document:
                right_sources = {s.number for s in sources if s.document_title == question.document}
                ok_fact = any(k.lower() in answer.text.lower() for k in question.keywords)
                ok_cite = bool(cited & right_sources)
                ok = ok_fact and ok_cite and not REFUSAL.search(answer.text)
            else:
                ok_fact = ok_cite = None
                ok = bool(REFUSAL.search(answer.text))
            results.append((question, answer, ok_fact, ok_cite, ok))
            print(f"[{model}] {'OK ' if ok else 'BAD'} {answer.seconds:5.1f}s  {question.text[:60]}")
        report[model] = results

    output.write_text(
        render(models, report, retrieved, hit1, hit3, len(answerable), top_answerable,
               top_unanswerable, len(rows), embed_seconds),
        encoding="utf-8",
    )
    print(f"\nReport written to {output}")


def render(models, report, retrieved, hit1, hit3, n_answerable, top_ok, top_none, n_chunks, embed_seconds) -> str:
    lines = [
        "# Phase 8 — RAG proof of concept: results",
        "",
        "Generated by `python -m scripts.rag_poc` (see the script for the documents and questions).",
        f"Hardware: Intel i5-12400F, 32 GB RAM, NVIDIA GTX 1650 (4 GB). Embeddings: `{settings.embedding_model}`.",
        "",
        "## Retrieval (embeddings + pgvector)",
        "",
        f"- Library: {len(DOCUMENTS)} documents, {n_chunks} chunks, embedded in {embed_seconds:.1f} s.",
        f"- **hit@1: {hit1}/{n_answerable}** — the right page is the FIRST result.",
        f"- **hit@3: {hit3}/{n_answerable}** — the right page is in the top 3.",
        f"- Top-1 similarity, answerable questions: min {min(top_ok):.3f}, mean {statistics.mean(top_ok):.3f}.",
        f"- Top-1 similarity, questions with NO answer in the documents: max {max(top_none):.3f}.",
        "",
        "| Question | Expected | Top result (similarity) |",
        "|---|---|---|",
    ]
    for question, hits in zip(QUESTIONS, retrieved, strict=True):
        expected = f"{question.document} p.{question.page}" if question.document else "— (not in documents)"
        title, page, _, sim = hits[0]
        lines.append(f"| {question.text} | {expected} | {title} p.{page} ({sim:.3f}) |")

    lines += ["", "## Answers (LLM)", "", "| Model | Correct | Avg time | Max time |", "|---|---|---|---|"]
    for model in models:
        results = report[model]
        times = [a.seconds for _, a, *_ in results]
        lines.append(
            f"| `{model}` | **{sum(r[-1] for r in results)}/{len(results)}** | {statistics.mean(times):.1f} s | {max(times):.1f} s |"
        )
    for model in models:
        lines += ["", f"### `{model}`", "", "| Question | Answer | Fact | Citation | OK |", "|---|---|---|---|---|"]
        for question, answer, ok_fact, ok_cite, ok in report[model]:
            text = answer.text.replace("\n", " ").replace("|", "\\|")
            mark = lambda v: "—" if v is None else ("✓" if v else "✗")  # noqa: E731
            lines.append(f"| {question.text} | {text} | {mark(ok_fact)} | {mark(ok_cite)} | {'✓' if ok else '✗'} |")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--models", nargs="+", default=["qwen2.5:3b", "qwen2.5:7b"])
    parser.add_argument("--output", type=Path, default=Path("docs/ai-poc-results.md"))
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    asyncio.run(main(args.models, args.output))
