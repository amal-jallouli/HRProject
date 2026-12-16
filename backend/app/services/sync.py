"""SA-49 / SA-50 : synchronisation automatique des documents vers la base vectorielle.

Principe : un déclencheur PostgreSQL enregistre chaque ajout, modification ou suppression dans
`document_changes` (SA-48). Un worker consomme cette file et **réconcilie** l'état vectoriel avec
l'état *actuel* du document (il ne rejoue pas l'événement). Conséquences :

- un traitement répété ne crée jamais de doublon (réindexation = suppression + insertion dans
  une seule transaction, contrainte d'unicité `(document_id, chunk_index)`) ;
- plusieurs changements successifs d'un même document sont regroupés en un seul traitement ;
- une erreur transitoire (modèle, disque) est retentée avec un délai croissant ; un fichier
  illisible échoue tout de suite, car réessayer donnerait le même résultat.

États (enum `job_status`) : pending = en attente, running = en cours, success = terminé,
failed = échoué.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import Document, DocumentChange, DocumentChunk
from app.models.document_changes import DocumentChangeType
from app.models.enums import DocumentStatus, JobStatus, PublicationStatus
from app.services.indexing import DocumentNotIndexable, IndexingError, index_document

# Un changement de ces colonnes modifie le contenu vectorisé : réindexation obligatoire.
CONTENT_FIELDS = {"title", "checksum", "storage_key", "content_type"}


@dataclass(frozen=True)
class ProcessOutcome:
    change_id: object
    status: JobStatus
    action: str  # indexed, reindexed, up_to_date, removed, retired, superseded, failed, retry
    message: str | None = None


def utcnow() -> datetime:
    return datetime.now(UTC)


# ----------------------------------------------------------------------------- queue
def recover_stale(db: Session, now: datetime | None = None) -> int:
    """Remet en attente les traitements « en cours » abandonnés (worker arrêté en plein travail)."""
    now = now or utcnow()
    limit = now - timedelta(seconds=settings.SYNC_STALE_AFTER_SECONDS)
    result = db.execute(
        update(DocumentChange)
        .where(
            DocumentChange.status == JobStatus.running,
            DocumentChange.started_at < limit,
        )
        .values(
            status=JobStatus.pending,
            next_attempt_at=now,
            error_message="Traitement interrompu : repris automatiquement.",
        )
    )
    db.commit()
    return result.rowcount or 0


def claim_next(db: Session, now: datetime | None = None) -> DocumentChange | None:
    """Réserve le plus ancien changement prêt. `SKIP LOCKED` : plusieurs workers sans conflit.

    Sans `now`, « prêt » se mesure avec l'horloge de PostgreSQL (celle qui a écrit
    `next_attempt_at`) : un décalage entre l'horloge du PC et celle de Docker ne bloque rien.
    """
    limit = func.now() if now is None else now
    change = db.scalars(
        select(DocumentChange)
        .where(
            DocumentChange.status == JobStatus.pending,
            DocumentChange.next_attempt_at <= limit,
        )
        .order_by(DocumentChange.seq)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).first()
    if change is None:
        db.rollback()
        return None
    change.status = JobStatus.running
    change.started_at = now or utcnow()
    change.finished_at = None
    change.attempts += 1
    db.commit()
    return change


def _finish(change: DocumentChange, status: JobStatus, message: str | None, now: datetime) -> None:
    change.status = status
    change.finished_at = now
    change.error_message = message


def _absorb_pending(db: Session, change: DocumentChange, now: datetime) -> set[str]:
    """Regroupe les autres changements en attente du même document dans celui-ci.

    Le traitement réconcilie avec l'état actuel du document : un seul passage suffit. Retourne
    les champs modifiés de tous les changements regroupés (pour décider d'une reconstruction).
    """
    others = db.scalars(
        select(DocumentChange).where(
            DocumentChange.document_id == change.document_id,
            DocumentChange.status == JobStatus.pending,
            DocumentChange.id != change.id,
        )
    ).all()
    fields: set[str] = set()
    for other in others:
        fields |= set(other.changed_fields or [])
        if other.change_type == DocumentChangeType.created:
            fields.add("storage_key")
        other.status = JobStatus.success
        other.finished_at = now
        other.error_message = f"Regroupé avec le changement n°{change.seq}."
    return fields


# ------------------------------------------------------------------------ processing
def _remove_chunks(db: Session, document_id) -> int:
    return db.query(DocumentChunk).filter(DocumentChunk.document_id == document_id).delete()


def _needs_rebuild(change: DocumentChange, absorbed: set[str]) -> bool:
    fields = set(change.changed_fields or []) | absorbed
    return (change.change_type == DocumentChangeType.updated or bool(absorbed)) and bool(
        fields & CONTENT_FIELDS
    )


def process_change(
    db: Session, change: DocumentChange, storage, provider, now: datetime | None = None
) -> ProcessOutcome:
    """Traite un changement déjà réservé (statut `running`) et enregistre son résultat."""
    now = now or utcnow()
    try:
        outcome = _reconcile(db, change, storage, provider, now)
    except (IndexingError, DocumentNotIndexable, OSError) as exc:
        db.rollback()
        outcome = _retry_or_fail(db, change, f"{type(exc).__name__} : {exc}", now)
    except Exception as exc:  # noqa: BLE001 - le worker ne doit jamais s'arrêter sur un document
        db.rollback()
        outcome = _retry_or_fail(db, change, f"Erreur inattendue ({type(exc).__name__}).", now)
    db.commit()
    return outcome


def _reconcile(db, change, storage, provider, now) -> ProcessOutcome:
    absorbed = _absorb_pending(db, change, now)
    document = db.get(Document, change.document_id)

    if document is None:  # supprimé (ou jamais validé) : plus aucun passage ne doit rester
        removed = _remove_chunks(db, change.document_id)
        _finish(change, JobStatus.success, None, now)
        return ProcessOutcome(change.id, JobStatus.success, "removed", f"{removed} passage(s)")

    if document.publication_status == PublicationStatus.archived:  # document retiré
        removed = _remove_chunks(db, document.id)
        if document.status == DocumentStatus.indexed:
            document.status = DocumentStatus.outdated
        _finish(change, JobStatus.success, None, now)
        return ProcessOutcome(change.id, JobStatus.success, "retired", f"{removed} passage(s)")

    if not document.storage_key:
        _finish(change, JobStatus.success, "Aucun fichier à indexer.", now)
        return ProcessOutcome(change.id, JobStatus.success, "up_to_date", "sans fichier")

    rebuild = _needs_rebuild(change, absorbed)
    result = index_document(db, document, storage, provider, force=rebuild)
    if result.status == "failed":  # fichier illisible : inutile de réessayer
        message = " ".join(result.warnings) or "Extraction impossible."
        _finish(change, JobStatus.failed, message, now)
        return ProcessOutcome(change.id, JobStatus.failed, "failed", message)
    partial = f"Extraction partielle : {' '.join(result.warnings)}" if result.warnings else None
    _finish(change, JobStatus.success, partial, now)
    action = {"indexed": "reindexed" if rebuild else "indexed"}.get(result.status, "up_to_date")
    return ProcessOutcome(change.id, JobStatus.success, action, partial)


def _retry_or_fail(db, change, message: str, now: datetime) -> ProcessOutcome:
    change = db.merge(change)
    if change.attempts >= settings.SYNC_MAX_ATTEMPTS:
        _finish(change, JobStatus.failed, f"Échec définitif : {message}", now)
        return ProcessOutcome(change.id, JobStatus.failed, "failed", message)
    delay = settings.SYNC_RETRY_BACKOFF_SECONDS * 2 ** (change.attempts - 1)
    change.status = JobStatus.pending
    change.next_attempt_at = now + timedelta(seconds=delay)
    change.finished_at = None
    change.error_message = f"Tentative {change.attempts} échouée : {message}"
    return ProcessOutcome(change.id, JobStatus.pending, "retry", message)


def run_once(db: Session, storage, provider, *, limit: int = 100, now: datetime | None = None):
    """Traite les changements prêts (au plus `limit`). Retourne la liste des résultats."""
    recover_stale(db, now)
    outcomes = []
    for _ in range(limit):
        change = claim_next(db, now)
        if change is None:
            break
        outcomes.append(process_change(db, change, storage, provider, now))
    return outcomes


# ------------------------------------------------------------------------------ retry
def retry_change(
    db: Session, change: DocumentChange, now: datetime | None = None
) -> DocumentChange:
    """Relance un changement échoué. Même ligne, même traitement : jamais de doublon."""
    if change.status != JobStatus.failed:
        raise ValueError("Seul un traitement échoué peut être relancé.")
    change.status = JobStatus.pending
    change.attempts = 0
    change.next_attempt_at = now or func.now()
    change.finished_at = None
    change.error_message = None
    db.commit()
    return change


def retry_all_failed(db: Session, now: datetime | None = None) -> int:
    result = db.execute(
        update(DocumentChange)
        .where(DocumentChange.status == JobStatus.failed)
        .values(
            status=JobStatus.pending,
            attempts=0,
            next_attempt_at=now or func.now(),
            finished_at=None,
            error_message=None,
        )
    )
    db.commit()
    return result.rowcount or 0


def summary(db: Session) -> dict[str, int]:
    rows = db.execute(
        select(DocumentChange.status, func.count()).group_by(DocumentChange.status)
    ).all()
    counts = {status.value: 0 for status in JobStatus}
    counts.update({status.value: count for status, count in rows})
    return counts


# ------------------------------------------------------------------------------ enqueue
def enqueue_unsynchronised(db: Session) -> int:
    """Ajoute un changement pour chaque document dont l'état vectoriel est en retard.

    Sert à rattraper des documents existants avant l'installation du déclencheur, ou après une
    perte de données vectorielles. Ne crée rien si un traitement est en attente ou échoué.
    """
    has_chunks = select(DocumentChunk.id).where(DocumentChunk.document_id == Document.id).exists()
    pending = (
        select(DocumentChange.id)
        .where(
            DocumentChange.document_id == Document.id,
            DocumentChange.status.in_([JobStatus.pending, JobStatus.running]),
        )
        .exists()
    )
    failed = (
        select(DocumentChange.id)
        .where(
            DocumentChange.document_id == Document.id,
            DocumentChange.status == JobStatus.failed,
        )
        .exists()
    )
    stale = db.scalars(
        select(Document).where(
            Document.storage_key.is_not(None),
            ~pending,
            ~failed,  # un échec attend une relance explicite, pas un nouveau changement
            ((Document.publication_status != PublicationStatus.archived) & ~has_chunks)
            | ((Document.publication_status == PublicationStatus.archived) & has_chunks),
        )
    ).all()
    for document in stale:
        db.add(
            DocumentChange(
                document_id=document.id,
                family_id=document.family_id,
                version=document.version,
                title=document.title,
                change_type=DocumentChangeType.updated,
                changed_fields=["storage_key"],
            )
        )
    db.commit()
    return len(stale)
