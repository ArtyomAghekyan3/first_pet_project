import hashlib
from io import BytesIO

import pytest
from docx import Document
from sqlalchemy import func, select

from moduls import ChunkModel, DocumentsModel


def upload(client, headers, filename="notes.txt", content=b"Hello world", mime="text/plain"):
    return client.post(
        "/documents/document",
        headers=headers,
        files={"file": (filename, content, mime)},
    )


def count(session, model) -> int:
    return session.scalar(select(func.count()).select_from(model))


def test_upload_txt_success(client, auth_headers, registered_user, db_session):
    content = b"Warranty is 24 months."

    response = upload(client, auth_headers, "warranty.txt", content)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "created"
    assert body["filename"] == "warranty.txt"
    assert body["chunks_created"] == 1

    doc = db_session.scalar(select(DocumentsModel).where(DocumentsModel.id == body["document_id"]))
    assert doc.owner_id == registered_user["id"]
    assert doc.title == "warranty.txt"
    assert doc.content == "Warranty is 24 months."
    assert doc.content_hash == hashlib.sha256(content).hexdigest()

    chunks = db_session.scalars(select(ChunkModel).where(ChunkModel.document_id == doc.id)).all()
    assert len(chunks) == 1
    assert chunks[0].chunk_id == f"{doc.id}:0"
    assert len(chunks[0].embedding) == 384


def test_long_text_is_split_into_chunks(client, auth_headers, db_session):
    # 4000 символов, после strip 3999. chunk_size=1600, overlap=100 → старты 0, 1500, 3000
    text = ("word " * 800).encode()

    response = upload(client, auth_headers, "long.txt", text)

    assert response.status_code == 200
    assert response.json()["chunks_created"] == 3
    doc_id = response.json()["document_id"]
    chunk_ids = set(db_session.scalars(select(ChunkModel.chunk_id)).all())
    assert chunk_ids == {f"{doc_id}:0", f"{doc_id}:1", f"{doc_id}:2"}


def test_same_file_twice_is_not_duplicated(client, auth_headers, db_session):
    first = upload(client, auth_headers, "a.txt", b"Same content").json()
    chunks_after_first = count(db_session, ChunkModel)

    second = upload(client, auth_headers, "renamed.txt", b"Same content").json()

    assert first["status"] == "created"
    assert second["status"] == "already_exists"
    assert second["document_id"] == first["document_id"]
    assert count(db_session, DocumentsModel) == 1
    assert count(db_session, ChunkModel) == chunks_after_first


def test_same_file_from_two_users_creates_two_documents(client, user_a, user_b, db_session):
    first = upload(client, user_a["headers"], "a.txt", b"Shared content").json()
    second = upload(client, user_b["headers"], "a.txt", b"Shared content").json()

    assert first["status"] == second["status"] == "created"
    assert first["document_id"] != second["document_id"]
    assert count(db_session, DocumentsModel) == 2


def test_csv_is_converted_to_text(client, auth_headers, db_session):
    response = upload(client, auth_headers, "orders.csv", b"name,qty\napple,3\n", "text/csv")

    assert response.status_code == 200
    doc = db_session.scalar(select(DocumentsModel))
    assert doc.content == "name | qty\napple | 3"


def test_docx_is_read(client, auth_headers, db_session):
    document = Document()
    document.add_paragraph("Hello from docx")
    buffer = BytesIO()
    document.save(buffer)

    response = upload(
        client,
        auth_headers,
        "file.docx",
        buffer.getvalue(),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )

    assert response.status_code == 200
    assert db_session.scalar(select(DocumentsModel)).content == "Hello from docx"


def test_long_filename_is_truncated_to_128(client, auth_headers, db_session):
    response = upload(client, auth_headers, "x" * 200 + ".txt", b"content")

    assert response.status_code == 200
    assert len(db_session.scalar(select(DocumentsModel)).title) == 128


def test_unsupported_format_returns_400(client, auth_headers, db_session):
    response = upload(client, auth_headers, "virus.exe", b"MZ...", "application/octet-stream")

    assert response.status_code == 400
    assert response.json()["detail"] == "Unsupported file format"
    assert count(db_session, DocumentsModel) == 0


@pytest.mark.parametrize("content", [b"", b"   \n  "])
def test_empty_file_returns_400(client, auth_headers, db_session, content):
    response = upload(client, auth_headers, "empty.txt", content)

    assert response.status_code == 400
    assert count(db_session, DocumentsModel) == 0


def test_broken_encoding_returns_400(client, auth_headers, db_session):
    response = upload(client, auth_headers, "broken.txt", b"\xff\xfe\x00bad bytes")

    assert response.status_code == 400
    assert count(db_session, DocumentsModel) == 0


def test_file_over_10mb_returns_413(client, auth_headers, db_session):
    too_big = b"a" * (10 * 1024 * 1024 + 1)

    response = upload(client, auth_headers, "big.txt", too_big)

    assert response.status_code == 413
    assert count(db_session, DocumentsModel) == 0


def test_embedding_failure_returns_500_and_saves_nothing(
    client, auth_headers, db_session, monkeypatch
):
    def broken_embed(texts):
        raise RuntimeError("model is down")

    monkeypatch.setattr("rag.scripts.ingest.embed_texts", broken_embed)

    response = upload(client, auth_headers, "a.txt", b"Some text")

    assert response.status_code == 500
    assert response.json()["detail"] == "Document processing failed"
    assert count(db_session, DocumentsModel) == 0
    assert count(db_session, ChunkModel) == 0


def test_upload_without_token_returns_401(client, db_session):
    response = client.post("/documents/document", files={"file": ("a.txt", b"text", "text/plain")})

    assert response.status_code == 401
    assert count(db_session, DocumentsModel) == 0


def test_upload_without_file_returns_422(client, auth_headers):
    response = client.post("/documents/document", headers=auth_headers)

    assert response.status_code == 422