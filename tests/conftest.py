"""
Общие фикстуры. ВАЖНО: переменные окружения и заглушка модели ставятся ДО
импорта проекта, иначе config.py создаст Settings с рабочей базой, а
rag/embeddings.py попытается скачать и загрузить настоящую модель.

Переменные окружения в pydantic-settings важнее, чем .env, поэтому
достаточно подменить DB_NAME. Хост, порт, логин и пароль берутся из .env.
"""
import asyncio
import hashlib
import os
import sys
import types
from types import SimpleNamespace

os.environ["DB_NAME"] = os.environ.get("TEST_DB_NAME", "pet_project_test")
os.environ.setdefault("DEEPSEEK_API_KEY", "test-key")
os.environ.setdefault("JWT_SECRET_KEY", "test-secret-key-for-tests-only-0123456789")

import numpy as np


# ---- Заглушка sentence-transformers: быстро, без скачивания моделей ----
class _FakeSentenceTransformer:
    """Одинаковый текст даёт одинаковый вектор (расстояние 0), разный текст даёт разный."""

    def __init__(self, *args, **kwargs):
        pass

    def encode(self, texts, normalize_embeddings=True, batch_size=32, **kwargs):
        vectors = []
        for text in texts:
            seed = int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big")
            vector = np.random.default_rng(seed).standard_normal(384)
            vectors.append(vector / np.linalg.norm(vector))
        return np.array(vectors)


class _FakeCrossEncoder:
    def __init__(self, *args, **kwargs):
        pass

    def predict(self, pairs, **kwargs):
        return [0.0] * len(pairs)


_fake_module = types.ModuleType("sentence_transformers")
_fake_module.SentenceTransformer = _FakeSentenceTransformer
_fake_module.CrossEncoder = _FakeCrossEncoder
sys.modules["sentence_transformers"] = _fake_module
# ------------------------------------------------------------------------

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from config import settings
from database import engine, new_session
from llm import stream_response_from_llm
from moduls import Base
from rag.scripts.ingest import process_document
from routers.auth_router import router as auth_router
from routers.documents_router import router as documents_router
from routers.llm_routers import router as llm_router
from routers.user_router import router as user_router

# Защита: никогда не трогаем базу, имя которой не оканчивается на _test
assert settings.DB_NAME.endswith("_test"), (
    f"Тесты запущены на базе {settings.DB_NAME!r}, имя должно оканчиваться на _test"
)


def _create_test_database_if_missing() -> None:
    with psycopg.connect(
        host=settings.DB_HOST,
        port=settings.DB_PORT,
        user=settings.DB_USERNAME,
        password=settings.DB_PASSWORD,
        dbname="postgres",
        autocommit=True,
    ) as conn:
        exists = conn.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (settings.DB_NAME,)
        ).fetchone()
        if not exists:
            conn.execute(f'CREATE DATABASE "{settings.DB_NAME}"')


@pytest.fixture(scope="session", autouse=True)
def prepare_database():
    """Один раз за запуск: создать тестовую базу, расширение vector и таблицы."""
    _create_test_database_if_missing()
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    Base.metadata.create_all(engine)
    yield
    engine.dispose()


@pytest.fixture(autouse=True)
def clean_tables():
    """Перед каждым тестом чистим данные (CASCADE заденет documents, chunks, chat_messages)."""
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE users RESTART IDENTITY CASCADE"))
    yield


@pytest.fixture
def db_session():
    with new_session() as session:
        yield session


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(auth_router)
    app.include_router(user_router)
    app.include_router(documents_router)
    app.include_router(llm_router)
    with TestClient(app) as c:
        yield c


# ---------------- пользователи ----------------

@pytest.fixture
def user_payload() -> dict:
    return {
        "email": "user@example.com",
        "firstname": "Ivan",
        "lastname": "Petrov",
        "password": "Password1",
        "password_repeat": "Password1",
    }


@pytest.fixture
def registered_user(client, user_payload) -> dict:
    response = client.post("/auth/register", json=user_payload)
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def auth_headers(client, registered_user, user_payload) -> dict:
    # /auth/login принимает форму (OAuth2PasswordRequestForm), не JSON
    response = client.post(
        "/auth/login",
        data={"username": user_payload["email"], "password": user_payload["password"]},
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _register_and_login(client, email: str, firstname: str) -> dict:
    payload = {
        "email": email,
        "firstname": firstname,
        "lastname": "Test",
        "password": "Password1",
        "password_repeat": "Password1",
    }
    created = client.post("/auth/register", json=payload)
    assert created.status_code == 201, created.text
    login = client.post("/auth/login", data={"username": email, "password": "Password1"})
    assert login.status_code == 200, login.text
    return {
        "id": created.json()["id"],
        "email": email,
        "headers": {"Authorization": f"Bearer {login.json()['access_token']}"},
    }


@pytest.fixture
def user_a(client) -> dict:
    return _register_and_login(client, "a@example.com", "Alice")


@pytest.fixture
def user_b(client) -> dict:
    return _register_and_login(client, "b@example.com", "Bob")


# ---------------- документы ----------------

@pytest.fixture
def make_document(db_session):
    """Создаёт документ напрямую через process_document (с заглушкой эмбеддингов)."""

    def _make(owner_id: int, text_: str, filename: str = "doc.txt") -> int:
        result = process_document(filename, text_.encode("utf-8"), owner_id, db_session)
        assert result["status"] == "created", result
        return result["document_id"]

    return _make


# ---------------- LLM ----------------

class _FakeUsage:
    prompt_tokens = 10
    completion_tokens = 5
    total_tokens = 15

    def model_dump(self):
        return {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}


@pytest.fixture
def fake_llm(monkeypatch, tmp_path):
    """
    Подменяет DeepSeek-клиент в llm.py. Ответ задаётся списком кусочков
    fake_llm.tokens, все запросы к модели лежат в fake_llm.calls.

    llm.py пишет лог в относительный путь notes/llm_usage.log, поэтому уходим
    во временную папку, чтобы не засорять настоящий лог.
    """
    import llm

    (tmp_path / "notes").mkdir()
    monkeypatch.chdir(tmp_path)

    state = SimpleNamespace(tokens=["Magic number is 42", " [1]", "."], calls=[])

    async def create(**kwargs):
        state.calls.append(kwargs)

        async def stream():
            for token in state.tokens:
                yield SimpleNamespace(
                    usage=None,
                    choices=[SimpleNamespace(delta=SimpleNamespace(content=token))],
                )
            # как у настоящего API: последний кусок с usage и без choices
            yield SimpleNamespace(usage=_FakeUsage(), choices=[])

        return stream()

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(llm, "client", fake_client)
    return state


@pytest.fixture
def ask(db_session, fake_llm):
    """ask(owner_id, вопрос, session_id) прогоняет stream_response_from_llm и собирает результат."""

    def _ask(owner_id: int, content: str, session_id: str = "s1") -> dict:
        async def run():
            result = {"content": "", "usage": None, "sources": None}
            async for kind, data in stream_response_from_llm(
                session_id=session_id,
                content=content,
                session=db_session,
                owner_id=owner_id,
            ):
                if kind == "content":
                    result["content"] += data
                elif kind == "usage":
                    result["usage"] = data
                elif kind == "sources":
                    result["sources"] = data
            return result

        return asyncio.run(run())

    return _ask