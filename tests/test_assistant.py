"""Phase 9 — Assistant (RAG): retrieval, answers, citations, isolation."""

import uuid

import pytest
from sqlalchemy import update

from app.ai.embeddings import get_embedding_provider
from app.ai.errors import AIUnavailableError
from app.ai.llm import ChatMessage, LLMResult, get_llm_provider
from app.models import Document
from app.services import assistant, processing
from app.services.storage import LocalFileStorage, get_file_storage
from tests import files
from tests.helpers import ORGS, create_org


class FakeLLM:
    """Scripted model: `reply` is a string or a function(messages) -> string."""

    model = "fake-llm"

    def __init__(self, reply="Invoices are due within 30 days [1].") -> None:
        self.reply = reply
        self.calls: list[list[ChatMessage]] = []

    def _text(self, messages):
        self.calls.append(messages)
        return self.reply(messages) if callable(self.reply) else self.reply

    async def generate(self, messages, **kwargs) -> LLMResult:
        return LLMResult(self._text(messages), self.model, 10, 5, 0.01)

    async def stream(self, messages, **kwargs):
        for word in self._text(messages).split(" "):
            yield word + " "


@pytest.fixture
def storage(app, tmp_path):
    local = LocalFileStorage(tmp_path / "storage")
    app.dependency_overrides[get_file_storage] = lambda: local
    return local


@pytest.fixture
def embedder(app):
    fake = files.FakeEmbedder()
    app.dependency_overrides[get_embedding_provider] = lambda: fake
    return fake


@pytest.fixture
def llm(app):
    fake = FakeLLM()
    app.dependency_overrides[get_llm_provider] = lambda: fake
    return fake


async def ingest(client, db_session, storage, team, pages, name="contract.pdf", who="owner") -> str:
    """Upload + process (extract, chunk, embed) a PDF; returns the document id."""
    response = await client.post(
        f"{ORGS}/{team.id}/documents",
        headers=team.headers[who],
        files={"file": (name, files.text_pdf(pages), "application/pdf")},
    )
    doc_id = response.json()["id"]
    outcome = await processing.process_document(
        db_session, storage, uuid.UUID(doc_id), ocr=None, embedder=files.FakeEmbedder()
    )
    assert outcome == "ready"
    return doc_id


def ask_url(team) -> str:
    return f"{ORGS}/{team.id}/assistant/ask"


@pytest.fixture
async def library(client, db_session, storage, team, embedder, llm) -> dict:
    contract = await ingest(
        client, db_session, storage, team,
        ["Service agreement between Atlas Logistics and Nova Transport for two years.",
         "Article 5 Payment. Invoices are due for payment within 30 days of the invoice date."],
        name="Nova contract.pdf",
    )
    handbook = await ingest(
        client, db_session, storage, team,
        ["Employee handbook. Every employee gets 25 days of paid holidays per year.",
         "Remote work is allowed on Fridays with manager approval."],
        name="Handbook.pdf",
    )
    return {"contract": contract, "handbook": handbook}


# --- Answers -----------------------------------------------------------------------------------


async def test_answer_cites_the_right_document_and_page(client, team, library, llm):
    response = await client.post(
        ask_url(team), headers=team.headers["employee"], json={"question": "When are invoices due for payment?"}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["found"] is True and body["grounded"] is True
    assert body["answer"] == "Invoices are due within 30 days [1]."
    citation = body["citations"][0]
    assert citation["number"] == 1
    assert citation["document_id"] == library["contract"]
    assert citation["document_title"] == "Nova contract"
    assert (citation["page_number"], citation["page_kind"]) == (2, "page")
    assert "30 days" in citation["snippet"]
    # The model received numbered sources and the strict rules.
    system, user = llm.calls[0][0], llm.calls[0][-1]
    assert system.role == "system" and "ONLY the numbered sources" in system.content
    assert user.content.startswith("Sources:\n\n[1] Nova contract — page 2")


async def test_no_relevant_passage_means_not_found_without_calling_the_model(client, team, library, llm):
    response = await client.post(
        ask_url(team), headers=team.headers["owner"], json={"question": "Quel est le chiffre d'affaires 2025 ?"}
    )

    body = response.json()
    assert body["found"] is False
    assert body["answer"] == "Je n'ai pas trouvé cette information dans les documents de votre organisation."
    assert body["citations"] == []
    assert llm.calls == []  # nothing to invent from


async def test_model_saying_not_found_gives_a_clean_localized_answer(client, team, library, llm):
    llm.reply = "I couldn't find this information in your organization's documents. [1][2]"

    body = (await client.post(
        ask_url(team), headers=team.headers["owner"], json={"question": "Quel est le délai de paiement des invoices ?"}
    )).json()

    assert body["found"] is False
    assert body["citations"] == []  # no stray sources
    assert body["answer"].startswith("Je n'ai pas trouvé")


async def test_invented_citations_are_removed(client, team, library, llm):
    llm.reply = "Invoices are due within 30 days [1][9]."

    body = (await client.post(ask_url(team), headers=team.headers["owner"], json={"question": "invoices payment due"})).json()

    assert body["answer"] == "Invoices are due within 30 days [1]."
    assert [c["number"] for c in body["citations"]] == [1]


async def test_answer_without_citation_is_flagged_unverified(client, team, library, llm):
    llm.reply = "Thirty days."

    body = (await client.post(ask_url(team), headers=team.headers["owner"], json={"question": "invoices payment due"})).json()

    assert body["found"] is True and body["grounded"] is False and body["citations"] == []


async def test_restrict_to_some_documents(client, team, library, llm, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "rag_min_similarity", 0.0)  # this test is about the filter
    llm.reply = lambda messages: "From the handbook [1]."

    await client.post(
        ask_url(team), headers=team.headers["owner"],
        json={"question": "invoices payment holidays", "document_ids": [library["handbook"]]},
    )

    sources = llm.calls[0][-1].content
    assert "Handbook" in sources and "Nova contract" not in sources


async def test_only_ready_documents_are_searched(client, team, library, llm, db_session):
    await db_session.execute(
        update(Document).where(Document.id == uuid.UUID(library["contract"])).values(status="processing")
    )
    await db_session.commit()

    body = (await client.post(ask_url(team), headers=team.headers["owner"], json={"question": "invoices payment due within 30 days"})).json()

    assert library["contract"] not in [c["document_id"] for c in body["citations"]]


async def test_ai_service_down_is_a_clear_503(client, team, library, app):
    class Down:
        model, dimensions = "down", 1024

        async def embed(self, texts):
            raise AIUnavailableError("connection refused")

    app.dependency_overrides[get_embedding_provider] = lambda: Down()

    response = await client.post(ask_url(team), headers=team.headers["owner"], json={"question": "anything"})

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "assistant_unavailable"


@pytest.mark.parametrize("payload", [{"question": ""}, {"question": "x" * 2001}, {}, {"question": "ok", "extra": 1}])
async def test_invalid_questions(client, team, embedder, llm, payload):
    assert (await client.post(ask_url(team), headers=team.headers["owner"], json=payload)).status_code == 422


# --- Isolation and permissions ----------------------------------------------------------------


async def test_another_organization_never_sees_these_passages(client, team, library, llm, db_session, storage):
    other = await create_org(client, team.headers["outsider"], "Other Co")

    response = await client.post(
        f"{ORGS}/{other['id']}/assistant/ask",
        headers=team.headers["outsider"],
        json={"question": "When are invoices due for payment within 30 days?"},
    )

    assert response.json()["found"] is False  # Acme's identical passage is invisible
    assert llm.calls == []
    hits = (await client.get(f"{ORGS}/{other['id']}/search?q=invoices payment", headers=team.headers["outsider"])).json()
    assert hits == []


async def test_non_members_and_anonymous_users_are_refused(client, team, embedder, llm):
    assert (await client.post(ask_url(team), headers=team.headers["outsider"], json={"question": "x"})).status_code == 404
    assert (await client.post(ask_url(team), json={"question": "x"})).status_code == 401


# --- Semantic search ----------------------------------------------------------------------------


async def test_semantic_search_returns_ranked_passages(client, team, library):
    hits = (await client.get(f"{ORGS}/{team.id}/search?q=paid holidays employee", headers=team.headers["employee"])).json()

    assert hits[0]["document_title"] == "Handbook"
    assert hits[0]["page_number"] == 1
    assert hits == sorted(hits, key=lambda h: -h["similarity"])
    assert all(0 <= h["similarity"] <= 1 for h in hits)


async def test_search_requires_a_query(client, team, embedder):
    assert (await client.get(f"{ORGS}/{team.id}/search", headers=team.headers["owner"])).status_code == 422


# --- Unit: helpers ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "language"),
    [("Quel est le délai de paiement ?", "fr"), ("What is the notice period?", "en"), ("متى يبدأ العمل؟", "ar")],
)
def test_detect_language(text, language):
    assert assistant.detect_language(text) == language


def test_follow_up_questions_reuse_the_previous_question_for_search():
    history = [ChatMessage("user", "Payment terms of the Nova contract?"), ChatMessage("assistant", "30 days [1].")]

    assert assistant._retrieval_query("And the notice period?", history) == (
        "Payment terms of the Nova contract? And the notice period?"
    )


def test_finalize_orders_and_deduplicates_citations():
    hit = lambda n: assistant.Hit(uuid.uuid4(), uuid.uuid4(), f"Doc {n}", n, "page", f"text {n}", 0.9)  # noqa: E731
    prepared = assistant.Prepared("en", [hit(1), hit(2), hit(3)], [])

    answer = assistant.finalize("A [3]. B [1]. C [3].", prepared)

    assert [c.number for c in answer.citations] == [1, 3]
    assert answer.grounded
