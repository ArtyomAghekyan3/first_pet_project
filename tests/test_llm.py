"""
Вопрос к LLM: DeepSeek заменён заглушкой (fake_llm), поэтому тесты проверяют
НАШ код вокруг модели: контекст, источники, историю, логирование. Качество
ответов и качество поиска они не проверяют.
"""
import shutil
from pathlib import Path

import pytest
from sqlalchemy import select

from moduls import ChatMessageModel

QUESTION = "The warranty period is 24 months."  # совпадает с текстом документа, поэтому чанк найдётся первым


@pytest.fixture
def doc_id(registered_user, make_document):
    return make_document(registered_user["id"], QUESTION, "warranty.txt")


# ---------- логика stream_response_from_llm ----------

def test_answer_is_streamed_with_sources(registered_user, doc_id, ask):
    result = ask(registered_user["id"], QUESTION)

    assert result["content"] == "Magic number is 42 [1]."
    assert result["usage"] == {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
    assert result["sources"] == [
        {
            "ref": 1,
            "document_id": doc_id,
            "document": "warranty.txt",
            "chunk_index": f"{doc_id}:0",
            "similarity": pytest.approx(1.0, abs=1e-3),
        }
    ]


def test_citation_of_nonexistent_fragment_is_ignored(registered_user, doc_id, ask, fake_llm):
    fake_llm.tokens = ["Answer from nowhere [7]."]

    result = ask(registered_user["id"], QUESTION)

    assert result["sources"] == []


def test_answer_without_citations_has_no_sources(registered_user, doc_id, ask, fake_llm):
    fake_llm.tokens = ["I do not know."]

    result = ask(registered_user["id"], QUESTION)

    assert result["sources"] == []


def test_prompt_contains_document_and_question(registered_user, doc_id, ask, fake_llm):
    ask(registered_user["id"], QUESTION)

    messages = fake_llm.calls[0]["messages"]
    assert messages[0]["role"] == "system"
    last = messages[-1]
    assert last["role"] == "user"
    assert "[1] (document: warranty.txt)" in last["content"]
    assert QUESTION in last["content"]
    assert fake_llm.calls[0]["stream"] is True


def test_prompt_without_documents_says_nothing_found(registered_user, ask, fake_llm):
    result = ask(registered_user["id"], "What is the warranty?")

    assert "No relevant documents found." in fake_llm.calls[0]["messages"][-1]["content"]
    assert result["sources"] == []


def test_exchange_is_saved_to_history_without_citations(registered_user, doc_id, ask, db_session):
    ask(registered_user["id"], QUESTION, session_id="chat-1")

    rows = db_session.execute(
        select(ChatMessageModel.role, ChatMessageModel.content, ChatMessageModel.owner_id)
        .where(ChatMessageModel.session_id == "chat-1")
        .order_by(ChatMessageModel.id)
    ).all()
    assert rows == [
        ("user", QUESTION, registered_user["id"]),
        ("assistant", "Magic number is 42.", registered_user["id"]),  # " [1]" вырезано
    ]


def test_previous_messages_are_sent_to_model(registered_user, doc_id, ask, fake_llm):
    ask(registered_user["id"], QUESTION, session_id="chat-2")
    ask(registered_user["id"], "And what about delivery?", session_id="chat-2")

    second_call_messages = fake_llm.calls[1]["messages"]
    assert {"role": "user", "content": QUESTION} in second_call_messages
    assert {"role": "assistant", "content": "Magic number is 42."} in second_call_messages


def test_history_of_another_session_is_not_used(registered_user, doc_id, ask, fake_llm):
    ask(registered_user["id"], QUESTION, session_id="chat-A")
    ask(registered_user["id"], "New topic", session_id="chat-B")

    assert {"role": "user", "content": QUESTION} not in fake_llm.calls[1]["messages"]


def test_empty_answer_is_not_saved(registered_user, ask, fake_llm, db_session):
    fake_llm.tokens = []

    ask(registered_user["id"], "Question without answer", session_id="chat-3")

    assert db_session.scalars(select(ChatMessageModel)).all() == []


def test_usage_is_written_to_log(registered_user, doc_id, ask):
    ask(registered_user["id"], QUESTION)

    log = Path("notes/llm_usage.log").read_text()  # fake_llm перенёс нас во временную папку
    assert "LLM usage: prompt=10 completion=5 total=15" in log


@pytest.mark.xfail(
    strict=True,
    reason="llm.py пишет в notes/llm_usage.log и падает, если папки notes/ нет "
    "(а она в .gitignore, то есть после git clone её не будет)",
)
def test_missing_notes_folder_does_not_break_answer(registered_user, doc_id, ask):
    shutil.rmtree(Path("notes"))

    result = ask(registered_user["id"], QUESTION)

    assert result["content"] == "Magic number is 42 [1]."


# ---------- HTTP: POST /llm/get_response ----------

def test_llm_endpoint_requires_token(client):
    response = client.post("/llm/get_response", json={"content": "hi", "session_id": "s"})

    assert response.status_code == 401


@pytest.mark.parametrize(
    "body",
    [
        {"content": "", "session_id": "s"},            # пустой вопрос
        {"content": "x" * 501, "session_id": "s"},     # длиннее 500
        {"session_id": "s"},                           # нет вопроса
        {"content": "hello"},                          # нет session_id
    ],
)
def test_llm_endpoint_validates_input(client, auth_headers, fake_llm, body):
    response = client.post("/llm/get_response", json=body, headers=auth_headers)

    assert response.status_code == 422
    assert fake_llm.calls == []  # до модели дело не дошло


def test_llm_endpoint_streams_events_and_saves_history(
    client, auth_headers, registered_user, doc_id, fake_llm, db_session
):
    response = client.post(
        "/llm/get_response",
        json={"content": QUESTION, "session_id": "http-session"},
        headers=auth_headers,
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "event: content" in response.text
    assert "event: sources" in response.text
    assert "Magic number is 42" in response.text

    owners = db_session.scalars(
        select(ChatMessageModel.owner_id).where(ChatMessageModel.session_id == "http-session")
    ).all()
    assert owners == [registered_user["id"]] * 2