"""Phase 10 — Conversations: privacy, streaming, history, failures."""

import json
import uuid
from contextlib import asynccontextmanager

import pytest

from app.ai.embeddings import get_embedding_provider
from app.ai.errors import AIUnavailableError
from app.ai.llm import get_llm_provider
from app.models import Message
from app.services import conversations as conversation_service
from app.services.storage import LocalFileStorage, get_file_storage
from tests import files
from tests.helpers import ORGS
from tests.test_assistant import FakeLLM, ingest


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
    fake = FakeLLM("Invoices are due within 30 days [1].")
    app.dependency_overrides[get_llm_provider] = lambda: fake
    return fake


@pytest.fixture
async def contract(client, db_session, storage, team, embedder, llm) -> str:
    return await ingest(
        client, db_session, storage, team,
        ["Service agreement between Atlas and Nova.", "Invoices are due for payment within 30 days."],
        name="Nova contract.pdf",
    )


def conv_url(team, suffix: str = "") -> str:
    return f"{ORGS}/{team.id}/conversations{suffix}"


async def new_conversation(client, team, who="employee", **body) -> dict:
    response = await client.post(conv_url(team), headers=team.headers[who], json=body)
    assert response.status_code == 201, response.text
    return response.json()


def parse_events(raw: str) -> list[dict]:
    return [json.loads(block.split("data: ", 1)[1]) for block in raw.split("\n\n") if "data: " in block]


# --- CRUD + privacy ---------------------------------------------------------------------------


async def test_create_list_rename_delete(client, team, embedder, llm):
    conversation = await new_conversation(client, team)
    assert conversation["title"] == "New conversation"

    renamed = await client.patch(conv_url(team, f"/{conversation['id']}"), headers=team.headers["employee"], json={"title": " Payment terms "})
    assert renamed.json()["title"] == "Payment terms"

    listing = (await client.get(conv_url(team), headers=team.headers["employee"])).json()
    assert [c["id"] for c in listing["items"]] == [conversation["id"]]

    assert (await client.delete(conv_url(team, f"/{conversation['id']}"), headers=team.headers["employee"])).status_code == 204
    assert (await client.get(conv_url(team, f"/{conversation['id']}"), headers=team.headers["employee"])).status_code == 404


async def test_conversations_are_private_even_from_owners(client, team, embedder, llm):
    mine = await new_conversation(client, team, who="employee")

    owner_list = (await client.get(conv_url(team), headers=team.headers["owner"])).json()
    assert owner_list["total"] == 0
    for method, kwargs in [("GET", {}), ("PATCH", {"json": {"title": "x"}}), ("DELETE", {}),
                           ("POST", {"json": {"content": "hi"}})]:
        suffix = f"/{mine['id']}" + ("/messages?stream=false" if method == "POST" else "")
        response = await client.request(method, conv_url(team, suffix), headers=team.headers["owner"], **kwargs)
        assert response.status_code == 404, method
    assert (await client.get(conv_url(team), headers=team.headers["outsider"])).status_code == 404


@pytest.mark.parametrize("payload", [{"title": ""}, {"title": "x" * 121}, {"title": "ok", "user_id": str(uuid.uuid4())}])
async def test_invalid_titles(client, team, embedder, llm, payload):
    assert (await client.post(conv_url(team), headers=team.headers["owner"], json=payload)).status_code == 422


# --- Sending messages --------------------------------------------------------------------------


async def test_reply_as_json_saves_question_and_cited_answer(client, team, contract, llm):
    conversation = await new_conversation(client, team)

    response = await client.post(
        conv_url(team, f"/{conversation['id']}/messages?stream=false"),
        headers=team.headers["employee"],
        json={"content": "When are invoices due for payment?"},
    )

    assert response.status_code == 200
    reply = response.json()
    assert reply["question"]["role"] == "user"
    answer = reply["answer"]
    assert (answer["role"], answer["status"], answer["found"], answer["grounded"]) == ("assistant", "complete", True, True)
    assert answer["content"] == "Invoices are due within 30 days [1]."
    assert answer["citations"][0]["document_id"] == contract
    assert answer["citations"][0]["page_number"] == 2

    detail = (await client.get(conv_url(team, f"/{conversation['id']}"), headers=team.headers["employee"])).json()
    assert detail["title"] == "When are invoices due for payment?"  # named after the first question
    assert [m["role"] for m in detail["messages"]] == ["user", "assistant"]


async def test_streamed_reply(client, team, contract, llm):
    conversation = await new_conversation(client, team)

    response = await client.post(
        conv_url(team, f"/{conversation['id']}/messages"),
        headers=team.headers["employee"],
        json={"content": "When are invoices due for payment?"},
    )

    assert response.headers["content-type"].startswith("text/event-stream")
    events = parse_events(response.text)
    kinds = [e["type"] for e in events]
    assert kinds[0] == "user_message" and kinds[1] == "sources" and kinds[-1] == "done"
    assert events[1]["count"] >= 1
    streamed = "".join(e["text"] for e in events if e["type"] == "token")
    assert streamed.strip() == "Invoices are due within 30 days [1]."
    assert events[-1]["message"]["citations"][0]["page_number"] == 2


async def test_follow_up_questions_get_the_history(client, team, contract, llm):
    conversation = await new_conversation(client, team)
    url = conv_url(team, f"/{conversation['id']}/messages?stream=false")
    await client.post(url, headers=team.headers["employee"], json={"content": "When are invoices due for payment?"})

    await client.post(url, headers=team.headers["employee"], json={"content": "And what about invoices paid late?"})

    sent = llm.calls[-1]
    assert [m.role for m in sent] == ["system", "user", "assistant", "user"]
    assert sent[1].content == "When are invoices due for payment?"
    assert sent[2].content == "Invoices are due within 30 days [1]."


async def test_not_found_without_calling_the_model(client, team, contract, llm):
    conversation = await new_conversation(client, team)

    reply = (await client.post(
        conv_url(team, f"/{conversation['id']}/messages?stream=false"),
        headers=team.headers["employee"], json={"content": "Quel est le numéro de téléphone du directeur ?"},
    )).json()

    assert reply["answer"]["found"] is False
    assert reply["answer"]["content"].startswith("Je n'ai pas trouvé")
    assert llm.calls == []


async def test_ai_down_during_the_answer(client, team, contract, llm):
    async def broken_stream(messages, **kwargs):
        yield "Invoices "
        raise AIUnavailableError("model crashed")

    llm.stream = broken_stream
    conversation = await new_conversation(client, team)

    events = parse_events((await client.post(
        conv_url(team, f"/{conversation['id']}/messages"),
        headers=team.headers["employee"], json={"content": "When are invoices due for payment?"},
    )).text)

    assert events[-1]["type"] == "error" and events[-1]["code"] == "assistant_unavailable"
    saved = events[-1]["message"]
    assert (saved["status"], saved["content"], saved["error_code"]) == ("error", "Invoices ", "assistant_unavailable")

    json_reply = await client.post(
        conv_url(team, f"/{conversation['id']}/messages?stream=false"),
        headers=team.headers["employee"], json={"content": "When are invoices due for payment?"},
    )
    assert json_reply.status_code == 503


async def test_interrupted_answer_keeps_the_partial_text(team, contract, llm, db_session):
    from app.services.organizations import get_context

    ctx = await get_context(db_session, user_id=team.users["employee"].id, organization_id=uuid.UUID(team.id))
    conversation = await conversation_service.create(db_session, ctx, team.users["employee"], title=None)

    @asynccontextmanager
    async def same_session():
        yield db_session

    events = conversation_service.stream_reply(
        same_session, organization_id=ctx.organization.id, user_id=team.users["employee"].id,
        conversation_id=conversation.id, content="When are invoices due for payment?",
        embedder=files.FakeEmbedder(), llm=llm,
    )
    async for event in events:
        if '"token"' in event:
            break  # the user closes the page after the first word
    await events.aclose()

    messages = await conversation_service.messages_of(db_session, conversation)
    answer = [m for m in messages if m.role == "assistant"][0]
    assert answer.status == "interrupted"
    assert answer.content == "Invoices "


async def test_messages_belong_to_the_organization(client, team, contract, llm, db_session):
    conversation = await new_conversation(client, team)
    await client.post(conv_url(team, f"/{conversation['id']}/messages?stream=false"), headers=team.headers["employee"], json={"content": "invoices due?"})

    from sqlalchemy import select

    rows = (await db_session.scalars(select(Message))).all()
    assert {str(m.organization_id) for m in rows} == {team.id}


@pytest.mark.parametrize("payload", [{"content": ""}, {"content": "x" * 2001}, {}])
async def test_invalid_messages(client, team, embedder, llm, payload):
    conversation = await new_conversation(client, team)

    response = await client.post(conv_url(team, f"/{conversation['id']}/messages"), headers=team.headers["employee"], json=payload)

    assert response.status_code == 422
