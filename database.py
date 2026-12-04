from sqlalchemy import create_engine,select
from sqlalchemy.orm import sessionmaker ,Session
from config import settings
from moduls import UsersModel,DocumentsModel
from typing import Annotated
from fastapi import Depends, HTTPException
from security import hash_password_func
from sqlalchemy.exc import IntegrityError


engine=create_engine(settings.database_url,echo=False)

new_session=sessionmaker(engine,expire_on_commit=False)

 
def get_db():
    with new_session() as session:
        yield session


sessionDep=Annotated[Session, Depends(get_db)]


def create_user(email:str,firstname:str,lastname:str,password:str,session:sessionDep):
    query=select(UsersModel).filter(UsersModel.email==email)
    if session.execute(query).scalars().first():
        raise HTTPException(status_code=409, detail="Email already exists")
    hashed_password=hash_password_func(password)
  
    user=UsersModel(
                email=email,
                firstname=firstname,
                lastname=lastname,
                hashed_password=hashed_password
        )
    session.add(user)
    session.commit()
    return user

    
def get_user(user_id: int,session:sessionDep):
    
    query=select(UsersModel).where(UsersModel.id==user_id)
    user=session.execute(query).scalars().first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user

    
def delete_user(user_id: int,session:sessionDep):
    
    query=select(UsersModel).where(UsersModel.id==user_id)
    user=session.execute(query).scalars().first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    session.delete(user)
    session.commit()
    return {"message":"User deleted successfully","user_id":user_id}

    
def update_user(user_id: int, data: dict, session: sessionDep):
    user = get_user(user_id=user_id, session=session)
    for field, value in data.items():
        setattr(user, field, value)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="Email already exists")
    return user



def get_document_from_db(document_id: int, session: sessionDep, user_id: int):
    query = select(DocumentsModel).where(DocumentsModel.id == document_id)
    document = session.execute(query).scalars().first()
    if not document:
        raise HTTPException(status_code=404, detail="Document not found")
    if document.owner_id != user_id:
        raise HTTPException(status_code=403, detail="Not allowed to access this document")
    return document



def delete_document(document_id: int, session: sessionDep, user_id: int):
    query = select(DocumentsModel).where(DocumentsModel.id == document_id)
    document = session.execute(query).scalars().first()
    if not document:
        raise HTTPException(status_code=404, detail="Document not found")
    if document.owner_id != user_id:
        raise HTTPException(status_code=403, detail="Not allowed to delete this document")
    session.delete(document)
    session.commit()
    return {"message": "Document deleted successfully", "document_id": document_id}

def get_documents_by_user(user_id: int, session: sessionDep):
    query = select(DocumentsModel).where(DocumentsModel.owner_id == user_id)
    documents = session.execute(query).scalars().all()
    return documents