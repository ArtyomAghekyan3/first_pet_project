"""Проверяем сами ограничения базы, в обход логики приложения."""
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from moduls import DocumentsModel, UsersModel


def make_user(email="a@example.com") -> UsersModel:
    return UsersModel(email=email, firstname="A", lastname="B", hashed_password="x")


def test_unique_email_enforced_by_database(db_session):
    db_session.add(make_user())
    db_session.commit()

    db_session.add(make_user())
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_same_document_hash_for_same_owner_is_rejected(db_session):
    user = make_user()
    db_session.add(user)
    db_session.commit()
    db_session.add(DocumentsModel(owner_id=user.id, title="1", content="x", content_hash="h"))
    db_session.commit()

    db_session.add(DocumentsModel(owner_id=user.id, title="2", content="x", content_hash="h"))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_same_document_hash_for_different_owners_is_allowed(db_session):
    u1, u2 = make_user("1@example.com"), make_user("2@example.com")
    db_session.add_all([u1, u2])
    db_session.commit()

    db_session.add_all([
        DocumentsModel(owner_id=u1.id, title="1", content="x", content_hash="h"),
        DocumentsModel(owner_id=u2.id, title="1", content="x", content_hash="h"),
    ])
    db_session.commit()


def test_document_with_nonexistent_owner_is_rejected(db_session):
    db_session.add(DocumentsModel(owner_id=999999, title="1", content="x", content_hash="h"))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_deleting_user_cascades_to_documents(db_session):
    user = make_user()
    db_session.add(user)
    db_session.commit()
    db_session.add(DocumentsModel(owner_id=user.id, title="1", content="x", content_hash="h"))
    db_session.commit()

    db_session.delete(user)
    db_session.commit()

    assert db_session.scalars(select(DocumentsModel)).all() == []