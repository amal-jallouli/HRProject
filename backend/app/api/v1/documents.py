"""API privée de gestion des documents institutionnels."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import func, select

from app.api.deps import CatalogueManager, DbSession, Pagination
from app.api.embeddings_dep import Provider
from app.models import DocumentChunk, SyncJob
from app.models.enums import DocumentType, PublicationStatus
from app.schemas.common import Page
from app.schemas.documents import DocumentOut, DocumentTitle, DocumentUpdate
from app.schemas.rag import IndexOut, IndexStatusOut
from app.services import documents as service
from app.services.indexing import DocumentNotIndexable, IndexingError, index_document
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


@router.post("/{document_id}/index", response_model=IndexOut)
def index(
    document_id: uuid.UUID,
    db: DbSession,
    user: CatalogueManager,
    storage: Storage,
    provider: Provider,
    force: bool = False,
) -> IndexOut:
    document = service.get_document(db, user, document_id)
    try:
        result = index_document(db, document, storage, provider, force=force)
    except DocumentNotIndexable as exc:
        raise HTTPException(409, str(exc)) from None
    except IndexingError:
        raise HTTPException(502, "Échec de l'indexation du document.") from None
    return IndexOut(
        status=result.status,
        chunks=result.chunks,
        warnings=result.warnings,
        job_id=result.job_id,
    )


@router.get("/{document_id}/index-status", response_model=IndexStatusOut)
def index_status(document_id: uuid.UUID, db: DbSession, user: CatalogueManager) -> IndexStatusOut:
    document = service.get_document(db, user, document_id)
    models = db.scalars(
        select(DocumentChunk.embedding_model)
        .where(DocumentChunk.document_id == document.id)
        .distinct()
    )
    count = db.scalar(
        select(func.count())
        .select_from(DocumentChunk)
        .where(DocumentChunk.document_id == document.id)
    )
    job = db.scalar(
        select(SyncJob)
        .where(SyncJob.document_id == document.id)
        .order_by(SyncJob.started_at.desc().nulls_last())
        .limit(1)
    )
    return IndexStatusOut(
        document_status=document.status.value,
        chunk_count=count or 0,
        embedding_models=sorted(models),
        last_job_status=job.status.value if job else None,
        last_job_started_at=job.started_at if job else None,
        last_job_finished_at=job.finished_at if job else None,
        last_job_message=job.error_message if job else None,
    )
