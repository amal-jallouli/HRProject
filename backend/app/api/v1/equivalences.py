"""SA-70 : le candidat connecté prépare sa demande d'équivalence vers un cycle ingénieur."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, UploadFile, status
from fastapi.responses import StreamingResponse

from app.api.deps import CandidateUser, DbSession
from app.models import EquivalenceSubject
from app.models.enums import EquivalenceFileKind
from app.schemas.equivalences import (
    RequestCreate,
    RequestOut,
    RequestSummaryOut,
    RequestUpdate,
    SubjectIn,
    SubjectOut,
    SubjectPatch,
    TargetProgramOut,
)
from app.services import equivalences as service
from app.services.documents import content_disposition
from app.services.storage import FileStorage, get_storage

router = APIRouter(prefix="/equivalences", tags=["équivalences (candidat)"])

Storage = Annotated[FileStorage, Depends(get_storage)]


@router.get(
    "/programs",
    response_model=list[TargetProgramOut],
    summary="Cycles ingénieur, spécialités et options proposés",
)
def list_targets(db: DbSession, _: CandidateUser) -> list[TargetProgramOut]:
    return service.list_targets(db)


# --------------------------------------------------------------------------- dossier
@router.post(
    "",
    response_model=RequestOut,
    status_code=status.HTTP_201_CREATED,
    summary="Créer un dossier (brouillon)",
)
def create_request(body: RequestCreate, db: DbSession, user: CandidateUser) -> RequestOut:
    return service.create_request(db, user, body)


@router.get("", response_model=list[RequestSummaryOut], summary="Mes dossiers")
def list_requests(db: DbSession, user: CandidateUser) -> list[RequestSummaryOut]:
    return service.list_requests(db, user)


@router.get("/{request_id}", response_model=RequestOut, summary="Mon dossier complet")
def get_request(request_id: uuid.UUID, db: DbSession, user: CandidateUser) -> RequestOut:
    return service.get_request(db, user, request_id)


@router.patch("/{request_id}", response_model=RequestOut, summary="Modifier le brouillon")
def update_request(
    request_id: uuid.UUID, body: RequestUpdate, db: DbSession, user: CandidateUser
) -> RequestOut:
    return service.update_request(db, user, request_id, body)


@router.delete(
    "/{request_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Supprimer le brouillon"
)
def delete_request(
    request_id: uuid.UUID, db: DbSession, user: CandidateUser, storage: Storage
) -> None:
    service.delete_request(db, user, storage, request_id)


@router.post(
    "/{request_id}/submit", response_model=RequestOut, summary="Envoyer le dossier (définitif)"
)
def submit_request(request_id: uuid.UUID, db: DbSession, user: CandidateUser) -> RequestOut:
    return service.submit_request(db, user, request_id)


# -------------------------------------------------------------------------- fichiers
@router.post(
    "/{request_id}/files",
    response_model=RequestOut,
    status_code=status.HTTP_201_CREATED,
    summary="Déposer un relevé ou un descriptif et en extraire les matières",
)
async def add_file(
    request_id: uuid.UUID,
    kind: Annotated[
        EquivalenceFileKind,
        Form(description="transcript : relevé de notes ; syllabus : descriptif des matières"),
    ],
    file: Annotated[UploadFile, File(description="PDF, DOCX, JPG ou PNG (scan accepté)")],
    db: DbSession,
    user: CandidateUser,
    storage: Storage,
) -> RequestOut:
    return await service.add_file(db, user, storage, request_id, kind, file)


@router.get("/{request_id}/files/{file_id}", summary="Télécharger un de mes fichiers")
def download_file(
    request_id: uuid.UUID,
    file_id: uuid.UUID,
    db: DbSession,
    user: CandidateUser,
    storage: Storage,
) -> StreamingResponse:
    fichier, contenu = service.open_file(db, user, storage, request_id, file_id)
    return StreamingResponse(
        contenu,
        media_type=fichier.content_type,
        headers={
            "Content-Disposition": content_disposition(fichier.original_filename),
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete(
    "/{request_id}/files/{file_id}",
    response_model=RequestOut,
    summary="Retirer un fichier et ses matières non corrigées",
)
def delete_file(
    request_id: uuid.UUID,
    file_id: uuid.UUID,
    db: DbSession,
    user: CandidateUser,
    storage: Storage,
) -> RequestOut:
    return service.delete_file(db, user, storage, request_id, file_id)


# -------------------------------------------------------------------------- matières
@router.post(
    "/{request_id}/subjects",
    response_model=SubjectOut,
    status_code=status.HTTP_201_CREATED,
    summary="Ajouter une matière à la main",
)
def add_subject(
    request_id: uuid.UUID, body: SubjectIn, db: DbSession, user: CandidateUser
) -> EquivalenceSubject:
    return service.add_subject(db, user, request_id, body)


@router.post(
    "/{request_id}/subjects/confirm",
    response_model=RequestOut,
    summary="Confirmer les matières lues dans un scan",
)
def confirm_subjects(request_id: uuid.UUID, db: DbSession, user: CandidateUser) -> RequestOut:
    return service.confirm_subjects(db, user, request_id)


@router.patch(
    "/{request_id}/subjects/{subject_id}",
    response_model=SubjectOut,
    summary="Corriger une matière",
)
def update_subject(
    request_id: uuid.UUID,
    subject_id: uuid.UUID,
    body: SubjectPatch,
    db: DbSession,
    user: CandidateUser,
) -> EquivalenceSubject:
    return service.update_subject(db, user, request_id, subject_id, body)


@router.delete(
    "/{request_id}/subjects/{subject_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Supprimer une matière",
)
def delete_subject(
    request_id: uuid.UUID, subject_id: uuid.UUID, db: DbSession, user: CandidateUser
) -> None:
    service.delete_subject(db, user, request_id, subject_id)
