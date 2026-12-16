"""Suivi et relance de la synchronisation des documents (réservé aux administrateurs)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.deps import DbSession, Pagination, require_roles
from app.api.embeddings_dep import Provider
from app.api.v1.documents import Storage
from app.models import DocumentChange, User
from app.models.enums import JobStatus, UserRole
from app.schemas.sync import ChangeOut, ChangePage, RetryAllOut, RunOut, SyncSummary
from app.services import sync as service

router = APIRouter(prefix="/sync", tags=["sync"])

# Les changements de documents supprimés n'ont plus d'établissement : accès admin uniquement.
AdminUser = Annotated[User, Depends(require_roles(UserRole.admin))]


@router.get("/summary", response_model=SyncSummary)
def get_summary(db: DbSession, _: AdminUser) -> SyncSummary:
    return SyncSummary(**service.summary(db))


@router.get("/changes", response_model=ChangePage)
def list_changes(
    db: DbSession,
    _: AdminUser,
    pagination: Pagination,
    status: JobStatus | None = None,
    document_id: uuid.UUID | None = None,
    family_id: uuid.UUID | None = None,
) -> ChangePage:
    query = db.query(DocumentChange)
    if status is not None:
        query = query.filter(DocumentChange.status == status)
    if document_id is not None:
        query = query.filter(DocumentChange.document_id == document_id)
    if family_id is not None:
        query = query.filter(DocumentChange.family_id == family_id)
    total = query.count()
    items = (
        query.order_by(DocumentChange.seq.desc())
        .offset(pagination.offset)
        .limit(pagination.size)
        .all()
    )
    return ChangePage(
        items=[ChangeOut.model_validate(item) for item in items],
        total=total,
        page=pagination.page,
        size=pagination.size,
    )


@router.get("/changes/{change_id}", response_model=ChangeOut)
def get_change(change_id: uuid.UUID, db: DbSession, _: AdminUser) -> DocumentChange:
    change = db.get(DocumentChange, change_id)
    if change is None:
        raise HTTPException(404, "Changement introuvable.")
    return change


@router.post("/changes/{change_id}/retry", response_model=ChangeOut)
def retry_change(change_id: uuid.UUID, db: DbSession, _: AdminUser) -> DocumentChange:
    change = db.get(DocumentChange, change_id)
    if change is None:
        raise HTTPException(404, "Changement introuvable.")
    try:
        return service.retry_change(db, change)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


@router.post("/retry-failed", response_model=RetryAllOut)
def retry_failed(db: DbSession, _: AdminUser) -> RetryAllOut:
    return RetryAllOut(relaunched=service.retry_all_failed(db))


@router.post("/run", response_model=RunOut)
def run_now(
    db: DbSession,
    _: AdminUser,
    storage: Storage,
    provider: Provider,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> RunOut:
    """Traite tout de suite les changements prêts (utile sans worker, ou pour une démonstration)."""
    outcomes = service.run_once(db, storage, provider, limit=limit)
    actions = [outcome.action for outcome in outcomes]
    return RunOut(
        processed=len(outcomes),
        indexed=sum(a in ("indexed", "reindexed") for a in actions),
        removed=sum(a in ("removed", "retired") for a in actions),
        failed=actions.count("failed"),
        retry=actions.count("retry"),
    )
