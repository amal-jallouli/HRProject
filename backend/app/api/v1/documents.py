"""API privée de gestion des documents institutionnels."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from fastapi.responses import Response, StreamingResponse

from app.api.deps import CatalogueManager, DbSession, Pagination
from app.models.enums import DocumentType, PublicationStatus
from app.schemas.common import Page
from app.schemas.documents import DocumentOut, DocumentTitle, DocumentUpdate
from app.services import documents as service
from app.services.storage import FileStorage, get_storage

router = APIRouter(prefix="/documents", tags=["documents (gestion)"])
Storage = Annotated[FileStorage, Depends(get_storage)]


@router.post("", response_model=DocumentOut, status_code=201)
async def create_document(
    db: DbSession,
    user: CatalogueManager,
    storage: Storage,
    file: Annotated[UploadFile, File()],
    title: Annotated[DocumentTitle, Form()],
    doc_type: Annotated[DocumentType, Form()],
    institution_code: Annotated[str | None, Form()] = None,
    program_id: Annotated[uuid.UUID | None, Form()] = None,
) -> DocumentOut:
    document = await service.create_document(
        db, user, storage, file, title, doc_type, institution_code, program_id
    )
    return DocumentOut.model_validate(document)


@router.get("", response_model=Page[DocumentOut])
def list_documents(
    db: DbSession,
    user: CatalogueManager,
    pagination: Pagination,
    q: str | None = None,
    doc_type: DocumentType | None = None,
    institution: str | None = None,
    program_id: uuid.UUID | None = None,
    publication_status: PublicationStatus | None = None,
    latest_only: bool | None = Query(
        default=None,
        description=(
            "Par défaut, seule la dernière version est retournée, sauf avec publication_status."
        ),
    ),
) -> Page[DocumentOut]:
    items, total = service.list_documents(
        db,
        user,
        q,
        doc_type,
        institution,
        program_id,
        publication_status,
        latest_only,
        pagination.offset,
        pagination.size,
    )
    return Page(
        items=[DocumentOut.model_validate(item) for item in items],
        total=total,
        page=pagination.page,
        size=pagination.size,
    )


@router.get("/{document_id}", response_model=DocumentOut)
def get_document(document_id: uuid.UUID, db: DbSession, user: CatalogueManager) -> DocumentOut:
    return DocumentOut.model_validate(service.get_document(db, user, document_id))


@router.patch("/{document_id}", response_model=DocumentOut)
def update_document(
    document_id: uuid.UUID, data: DocumentUpdate, db: DbSession, user: CatalogueManager
) -> DocumentOut:
    return DocumentOut.model_validate(service.update_document(db, user, document_id, data))


@router.get("/{document_id}/versions", response_model=list[DocumentOut])
def list_versions(
    document_id: uuid.UUID, db: DbSession, user: CatalogueManager
) -> list[DocumentOut]:
    return [
        DocumentOut.model_validate(item) for item in service.list_versions(db, user, document_id)
    ]


@router.post("/{document_id}/versions", response_model=DocumentOut, status_code=201)
async def create_version(
    document_id: uuid.UUID,
    db: DbSession,
    user: CatalogueManager,
    storage: Storage,
    file: Annotated[UploadFile, File()],
    change_note: Annotated[str | None, Form()] = None,
) -> DocumentOut:
    document = await service.create_version(db, user, storage, document_id, file, change_note)
    return DocumentOut.model_validate(document)


@router.post("/{document_id}/publish", response_model=DocumentOut)
def publish_document(document_id: uuid.UUID, db: DbSession, user: CatalogueManager) -> DocumentOut:
    return DocumentOut.model_validate(service.publish_document(db, user, document_id))


@router.post("/{document_id}/archive", response_model=DocumentOut)
def archive_document(document_id: uuid.UUID, db: DbSession, user: CatalogueManager) -> DocumentOut:
    return DocumentOut.model_validate(service.archive_document(db, user, document_id))


@router.delete("/{document_id}", status_code=204)
def delete_document(
    document_id: uuid.UUID, db: DbSession, user: CatalogueManager, storage: Storage
) -> Response:
    service.delete_document(db, user, storage, document_id)
    return Response(status_code=204)


@router.get("/{document_id}/file")
def download_file(
    document_id: uuid.UUID, db: DbSession, user: CatalogueManager, storage: Storage
) -> StreamingResponse:
    document, stream = service.file_for_document(db, user, storage, document_id)
    return StreamingResponse(
        stream,
        media_type=document.content_type or "application/octet-stream",
        headers={"Content-Disposition": service.content_disposition(document.original_filename)},
    )
