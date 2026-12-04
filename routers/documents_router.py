import logging
from typing import Annotated
from fastapi import APIRouter, Depends,File,UploadFile, HTTPException
from auth.dependencies import get_current_user
from database import   sessionDep,get_document_from_db,delete_document,get_documents_by_user
from moduls import  UsersModel
from rag.scripts.ingest import process_document
from schems import DocumentRead

router = APIRouter(prefix="/documents", tags=["documents"])

@router.get("/document/{document_id}",response_model=DocumentRead)
def get_document(document_id: int,
                session: sessionDep,
                current_user: Annotated[
        UsersModel,
        Depends(get_current_user)
    ]):

    return get_document_from_db(document_id=document_id, session=session, user_id=current_user.id)


@router.delete("/delete_document/{document_id}",)
def delete_document_on_page(document_id: int, session: sessionDep,
                            current_user: Annotated[
                                                    UsersModel,
                                                    Depends(get_current_user)
                                                ]):
    return delete_document(document_id=document_id, session=session,user_id=current_user.id)

@router.post("/document")
def upload_document(
    
    session: sessionDep ,
    current_user: Annotated[
        UsersModel,
        Depends(get_current_user)],
    file: UploadFile = File(...),
    ):
    MAX_UPLOAD = 10 * 1024 * 1024  # 10 МБ

    try:
        file_bytes = file.file.read(MAX_UPLOAD + 1)
        if len(file_bytes) > MAX_UPLOAD:
            raise HTTPException(status_code=413, detail="File too large (max 10 MB)")
        result = process_document(
            filename=file.filename,
            file_bytes=file_bytes,
            owner_id=current_user.id,
            session=session
        )
        return result
    except HTTPException:
        raise
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    except Exception:
        logging.getLogger(__name__).exception("Document processing failed")
        raise HTTPException(status_code=500, detail="Document processing failed")

    

# documents_router.py
@router.get("/get_documents/", response_model=list[DocumentRead])
def get_documents(
    session: sessionDep,
    current_user: Annotated[
        UsersModel,
        Depends(get_current_user)
    ]
):
    result=get_documents_by_user(session=session, user_id=current_user.id)
    
    return result

