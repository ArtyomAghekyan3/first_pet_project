from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from config import settings
from database import create_user, delete_user, get_document_from_db, get_user
from moduls import DocumentsModel, UsersModel
from security import create_access_token


# ---------- GET /users/get_user/info (через токен) ----------

def test_get_current_user_info(client, registered_user, auth_headers):
    response = client.get("/users/get_user/info", headers=auth_headers)

    assert response.status_code == 200
    assert response.json() == {
        "id": registered_user["id"],
        "email": "user@example.com",
        "firstname": "Ivan",
        "lastname": "Petrov",
    }


def test_get_info_without_token_returns_401(client):
    response = client.get("/users/get_user/info")

    assert response.status_code == 401


def test_get_info_with_garbage_token_returns_401(client):
    response = client.get("/users/get_user/info", headers={"Authorization": "Bearer abc.def.ghi"})

    assert response.status_code == 401
    assert response.json()["detail"] == "Could not validate credentials"


def test_get_info_with_expired_token_returns_401(client, registered_user):
    expired = jwt.encode(
        {"sub": str(registered_user["id"]), "exp": datetime.now(timezone.utc) - timedelta(minutes=1)},
        settings.jwt_secret_key,
        algorithm="HS256",
    )

    response = client.get("/users/get_user/info", headers={"Authorization": f"Bearer {expired}"})

    assert response.status_code == 401


def test_get_info_with_token_signed_by_wrong_secret_returns_401(client, registered_user):
    forged = jwt.encode(
        {"sub": str(registered_user["id"]), "exp": datetime.now(timezone.utc) + timedelta(minutes=5)},
        "some-other-secret-0123456789-0123456789",
        algorithm="HS256",
    )

    response = client.get("/users/get_user/info", headers={"Authorization": f"Bearer {forged}"})

    assert response.status_code == 401


def test_get_info_with_token_without_sub_returns_401(client):
    token = jwt.encode(
        {"exp": datetime.now(timezone.utc) + timedelta(minutes=5)},
        settings.jwt_secret_key,
        algorithm="HS256",
    )

    response = client.get("/users/get_user/info", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401


def test_get_info_with_non_numeric_sub_returns_401(client):
    token = jwt.encode(
        {"sub": "abc", "exp": datetime.now(timezone.utc) + timedelta(minutes=5)},
        settings.jwt_secret_key,
        algorithm="HS256",
    )

    response = client.get("/users/get_user/info", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401


def test_token_of_deleted_user_returns_401(client, registered_user, auth_headers):
    assert client.delete("/users/delete_user", headers=auth_headers).status_code == 200

    response = client.get("/users/get_user/info", headers=auth_headers)

    assert response.status_code == 401


def test_each_user_gets_only_own_data(client, auth_headers):
    other = client.post(
        "/auth/register",
        json={
            "email": "other@example.com",
            "firstname": "Anna",
            "lastname": "Sidorova",
            "password": "Password1",
            "password_repeat": "Password1",
        },
    ).json()
    other_token = create_access_token(other["id"])

    mine = client.get("/users/get_user/info", headers=auth_headers).json()
    theirs = client.get("/users/get_user/info", headers={"Authorization": f"Bearer {other_token}"}).json()

    assert mine["email"] == "user@example.com"
    assert theirs["email"] == "other@example.com"


# ---------- функции из database.py напрямую ----------

def test_get_user_returns_user(db_session):
    created = create_user("a@example.com", "A", "B", "Password1", db_session)

    found = get_user(created.id, db_session)

    assert found.email == "a@example.com"


def test_get_user_not_found_raises_404(db_session):
    with pytest.raises(HTTPException) as exc:
        get_user(999999, db_session)

    assert exc.value.status_code == 404


def test_delete_user_removes_row(db_session):
    created = create_user("a@example.com", "A", "B", "Password1", db_session)

    delete_user(created.id, db_session)

    assert db_session.scalar(select(UsersModel).where(UsersModel.id == created.id)) is None


def test_get_document_of_another_user_raises_403(db_session):
    owner = create_user("owner@example.com", "O", "W", "Password1", db_session)
    stranger = create_user("stranger@example.com", "S", "T", "Password1", db_session)
    doc = DocumentsModel(owner_id=owner.id, title="doc.txt", content="hello", content_hash="h1")
    db_session.add(doc)
    db_session.commit()

    with pytest.raises(HTTPException) as exc:
        get_document_from_db(doc.id, db_session, stranger.id)

    assert exc.value.status_code == 403


def test_get_document_not_found_raises_404(db_session):
    user = create_user("a@example.com", "A", "B", "Password1", db_session)

    with pytest.raises(HTTPException) as exc:
        get_document_from_db(999999, db_session, user.id)

    assert exc.value.status_code == 404