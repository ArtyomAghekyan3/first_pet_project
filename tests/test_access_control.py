"""Доступ к чужим данным: документы, поиск, история чата, профиль."""
import asyncio
import json

import pytest
from sqlalchemy import func, select

from database import new_session
from history import get_history, save_exchange
from moduls import ChunkModel, DocumentsModel, UsersModel
from rag.retrieval import search_similar_chunks


def count(session, model) -> int:
    return session.scalar(select(func.count()).select_from(model))


@pytest.fixture
def a_doc(user_a, make_document) -> int:
    return make_document(user_a["id"], "Secret zebra recipe of user A", "a_secret.txt")


# ---------- документы по HTTP ----------

def test_owner_can_read_own_document(client, user_a, a_doc):
    response = client.get(f"/documents/document/{a_doc}", headers=user_a["headers"])

    assert response.status_code == 200
    assert response.json()["title"] == "a_secret.txt"


def test_document_response_does_not_expose_content(client, user_a, a_doc):
    body = client.get(f"/documents/document/{a_doc}", headers=user_a["headers"]).json()

    assert "content" not in body
    assert "zebra" not in json.dumps(body)


def test_cannot_read_foreign_document(client, user_b, a_doc):
    response = client.get(f"/documents/document/{a_doc}", headers=user_b["headers"])

    assert response.status_code == 403
    assert "zebra" not in response.text


def test_cannot_delete_foreign_document(client, user_b, a_doc, db_session):
    response = client.delete(f"/documents/delete_document/{a_doc}", headers=user_b["headers"])

    assert response.status_code == 403
    assert count(db_session, DocumentsModel) == 1
    assert count(db_session, ChunkModel) == 1


def test_owner_can_delete_own_document_with_chunks(client, user_a, a_doc, db_session):
    response = client.delete(f"/documents/delete_document/{a_doc}", headers=user_a["headers"])

    assert response.status_code == 200
    assert count(db_session, DocumentsModel) == 0
    assert count(db_session, ChunkModel) == 0


def test_list_shows_only_own_documents(client, user_a, user_b, make_document):
    a1 = make_document(user_a["id"], "A first", "a1.txt")
    a2 = make_document(user_a["id"], "A second", "a2.txt")
    b1 = make_document(user_b["id"], "B first", "b1.txt")

    a_list = client.get("/documents/get_documents/", headers=user_a["headers"]).json()
    b_list = client.get("/documents/get_documents/", headers=user_b["headers"]).json()

    assert {d["id"] for d in a_list} == {a1, a2}
    assert {d["id"] for d in b_list} == {b1}


def test_new_user_sees_empty_list_even_if_others_have_documents(client, a_doc, user_b):
    response = client.get("/documents/get_documents/", headers=user_b["headers"])

    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.parametrize("method, url", [
    ("GET", "/documents/document/999999"),
    ("DELETE", "/documents/delete_document/999999"),
])
def test_nonexistent_document_returns_404(client, auth_headers, method, url):
    response = client.request(method, url, headers=auth_headers)

    assert response.status_code == 404


# ---------- все защищённые эндпоинты без токена ----------

@pytest.mark.parametrize(
    "method, url, kwargs",
    [
        ("GET", "/users/get_user/info", {}),
        ("PATCH", "/users/update_user", {"json": {"firstname": "X"}}),
        ("DELETE", "/users/delete_user", {}),
        ("GET", "/documents/document/1", {}),
        ("DELETE", "/documents/delete_document/1", {}),
        ("GET", "/documents/get_documents/", {}),
        ("POST", "/documents/document", {"files": {"file": ("a.txt", b"text", "text/plain")}}),
        ("POST", "/llm/get_response", {"json": {"content": "hi", "session_id": "s"}}),
    ],
)
def test_protected_endpoints_require_token(client, method, url, kwargs):
    response = client.request(method, url, **kwargs)

    assert response.status_code == 401


# ---------- профиль ----------

def test_cannot_take_over_foreign_email(client, user_a, user_b):
    response = client.patch(
        "/users/update_user", json={"email": user_a["email"]}, headers=user_b["headers"]
    )

    assert response.status_code == 409
    with new_session() as session:
        assert session.get(UsersModel, user_b["id"]).email == "b@example.com"


def test_update_ignores_foreign_id_and_hash_in_body(client, user_a, user_b):
    with new_session() as session:
        a_hash_before = session.get(UsersModel, user_a["id"]).hashed_password
        b_hash_before = session.get(UsersModel, user_b["id"]).hashed_password

    response = client.patch(
        "/users/update_user",
        json={"id": user_a["id"], "firstname": "Hacked", "hashed_password": "evil"},
        headers=user_b["headers"],
    )

    assert response.status_code == 200
    with new_session() as session:
        a, b = session.get(UsersModel, user_a["id"]), session.get(UsersModel, user_b["id"])
        assert a.firstname == "Alice"           # чужой профиль не тронут
        assert b.firstname == "Hacked"          # изменился только свой
        assert a.hashed_password == a_hash_before
        assert b.hashed_password == b_hash_before


def test_delete_user_removes_only_self(client, user_a, user_b, db_session):
    response = client.delete("/users/delete_user", headers=user_b["headers"])

    assert response.status_code == 200
    emails = db_session.scalars(select(UsersModel.email)).all()
    assert emails == ["a@example.com"]


# ---------- поиск (уровень базы) ----------

@pytest.mark.parametrize("mode", ["vector", "keyword", "hybrid"])
def test_search_never_returns_foreign_chunks(db_session, user_a, user_b, a_doc, make_document, mode):
    secret_query = "Secret zebra recipe of user A"

    # у B нет документов: пусто
    assert search_similar_chunks(db_session, secret_query, owner_id=user_b["id"], mode=mode) == []

    b_doc = make_document(user_b["id"], "Totally different text about cats", "b.txt")
    results = search_similar_chunks(db_session, secret_query, owner_id=user_b["id"], limit=10, mode=mode)

    assert all(chunk.document_id == b_doc for chunk, _ in results)
    assert all(chunk.document.owner_id == user_b["id"] for chunk, _ in results)

    # контроль: владелец свой документ находит, значит предыдущие проверки не пустышка
    own = search_similar_chunks(db_session, secret_query, owner_id=user_a["id"], limit=10, mode=mode)
    assert [chunk.document_id for chunk, _ in own] == [a_doc]


# ---------- история чата ----------

def test_chat_history_is_not_shared_between_users(user_a, user_b):
    # session_id одинаковый: его легко угадать или подсмотреть
    asyncio.run(save_exchange("shared", "A question", "A answer", owner_id=user_a["id"]))

    assert asyncio.run(get_history("shared", owner_id=user_b["id"], limit=10)) == []
    mine = asyncio.run(get_history("shared", owner_id=user_a["id"], limit=10))
    assert [m["content"] for m in mine] == ["A question", "A answer"]


def test_llm_prompt_has_no_foreign_documents_or_history(user_a, user_b, a_doc, ask, fake_llm):
    ask(user_a["id"], "first A question", session_id="shared")
    fake_llm.calls.clear()

    ask(user_b["id"], "What is in my documents?", session_id="shared")

    prompt = json.dumps(fake_llm.calls[0]["messages"], ensure_ascii=False)
    assert "zebra" not in prompt                      # документ A
    assert "first A question" not in prompt           # вопрос A из истории
    assert "Magic number is 42" not in prompt         # ответ модели A из истории
    assert "No relevant documents found." in prompt