import pytest
from sqlalchemy import func, select
import jwt

from config import settings

from moduls import UsersModel


def count_users(session) -> int:
    return session.scalar(select(func.count()).select_from(UsersModel))


def test_register_success(client, user_payload, db_session):
    response = client.post("/auth/register", json=user_payload)

    assert response.status_code == 201
    body = response.json()
    assert body["email"] == "user@example.com"
    assert body["firstname"] == "Ivan"
    assert body["lastname"] == "Petrov"
    assert isinstance(body["id"], int)
    # пароль и хеш не должны утекать в ответ
    assert "password" not in body
    assert "hashed_password" not in body

    user = db_session.scalar(select(UsersModel).where(UsersModel.email == "user@example.com"))
    assert user is not None
    assert user.id == body["id"]
    assert user.created_at is not None
    assert user.sex == "male"  # server_default


def test_password_is_stored_hashed(client, user_payload, db_session):
    client.post("/auth/register", json=user_payload)

    user = db_session.scalar(select(UsersModel))
    assert user.hashed_password != user_payload["password"]
    assert user_payload["password"] not in user.hashed_password


def test_email_is_saved_lowercase(client, user_payload, db_session):
    user_payload["email"] = "UsEr@Example.COM"

    response = client.post("/auth/register", json=user_payload)

    assert response.status_code == 201
    assert response.json()["email"] == "user@example.com"
    assert db_session.scalar(select(UsersModel.email)) == "user@example.com"


def test_duplicate_email_returns_409(client, user_payload, registered_user, db_session):
    response = client.post("/auth/register", json=user_payload)

    assert response.status_code == 409
    assert response.json()["detail"] == "Email already exists"
    assert count_users(db_session) == 1


def test_duplicate_email_is_case_insensitive(client, user_payload, registered_user):
    user_payload["email"] = "USER@EXAMPLE.COM"

    response = client.post("/auth/register", json=user_payload)

    assert response.status_code == 409


@pytest.mark.parametrize(
    "field, value",
    [
        ("password", "Short1"),                 # короче 8
        ("password", "NoDigitsHere"),           # нет цифры
        ("password", "alllowercase1"),          # нет заглавной
        ("email", "not-an-email"),
        ("email", ""),
        ("firstname", ""),
        ("firstname", "   "),                   # пустое после strip
        ("lastname", "x" * 101),                # длиннее 100
    ],
)
def test_invalid_input_returns_422_and_creates_nothing(
    client, user_payload, db_session, field, value
):
    user_payload[field] = value
    if field == "password":
        user_payload["password_repeat"] = value  # чтобы упасть именно на правиле пароля

    response = client.post("/auth/register", json=user_payload)

    assert response.status_code == 422
    assert count_users(db_session) == 0


def test_passwords_do_not_match_returns_422(client, user_payload, db_session):
    user_payload["password_repeat"] = "Different1"

    response = client.post("/auth/register", json=user_payload)

    assert response.status_code == 422
    assert count_users(db_session) == 0


@pytest.mark.parametrize("missing", ["email", "firstname", "lastname", "password", "password_repeat"])
def test_missing_field_returns_422(client, user_payload, missing):
    del user_payload[missing]

    response = client.post("/auth/register", json=user_payload)

    assert response.status_code == 422




def login(client, email, password):
    # форма, а не JSON
    return client.post("/auth/login", data={"username": email, "password": password})


def test_login_success(client, registered_user, user_payload):
    response = login(client, user_payload["email"], user_payload["password"])

    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["access_token"]


def test_token_contains_user_id_and_expiration(client, registered_user, user_payload):
    token = login(client, user_payload["email"], user_payload["password"]).json()["access_token"]

    payload = jwt.decode(token, settings.jwt_secret_key, algorithms=["HS256"])

    assert payload["sub"] == str(registered_user["id"])
    assert "exp" in payload


def test_login_email_is_case_insensitive(client, registered_user, user_payload):
    response = login(client, "USER@Example.com", user_payload["password"])

    assert response.status_code == 200


def test_wrong_password_returns_401(client, registered_user, user_payload):
    response = login(client, user_payload["email"], "WrongPassword1")

    assert response.status_code == 401
    assert response.json()["detail"] == "Incorrect email or password"
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_unknown_email_returns_401(client):
    response = login(client, "nobody@example.com", "Password1")

    assert response.status_code == 401
    assert response.json()["detail"] == "Incorrect email or password"


def test_unknown_email_and_wrong_password_give_same_error(client, registered_user, user_payload):
    """Ответ не должен выдавать, существует ли такой email."""
    wrong_password = login(client, user_payload["email"], "WrongPassword1")
    unknown_email = login(client, "nobody@example.com", "Password1")

    assert wrong_password.status_code == unknown_email.status_code == 401
    assert wrong_password.json() == unknown_email.json()


def test_login_with_json_body_is_rejected(client, registered_user, user_payload):
    """Эндпоинт ждёт форму. JSON должен давать 422, а не пускать внутрь."""
    response = client.post(
        "/auth/login",
        json={"username": user_payload["email"], "password": user_payload["password"]},
    )

    assert response.status_code == 422


def test_login_missing_password_returns_422(client, registered_user, user_payload):
    response = client.post("/auth/login", data={"username": user_payload["email"]})

    assert response.status_code == 422