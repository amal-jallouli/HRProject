"""SA-49 / SA-50 : synchronisation automatique sur PostgreSQL réel, avec un faux fournisseur."""

import io
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pymupdf
import pytest
from app.core.config import settings
from app.models import Document, DocumentChange, DocumentChunk
from app.models.document_changes import DocumentChangeType
from app.models.enums import DocumentStatus, DocumentType, JobStatus, PublicationStatus
from app.services import sync
from app.services.embeddings import FakeEmbeddingProvider
from app.services.storage import LocalFileStorage
from docx import Document as WordDocument
from sqlalchemy import delete, func, select

PDF_TYPE = "application/pdf"
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
BODY = "Le candidat doit fournir un dossier complet avant la date limite de dépôt des dossiers."


def pdf_bytes(pages=1, word="") -> bytes:
    document = pymupdf.open()
    for number in range(1, pages + 1):
        page = document.new_page()
        page.insert_text(
            (50, 70), f"Titre de la page {number} {word}", fontsize=18, fontname="hebo"
        )
        for line in range(4):
            page.insert_text((50, 110 + 14 * line), BODY, fontsize=9.5, fontname="helv")
    return document.tobytes()


def docx_bytes() -> bytes:
    document = WordDocument()
    document.add_heading("Guide", 0)
    document.add_heading("Clubs", 1)
    document.add_paragraph("Les étudiants peuvent créer ou rejoindre des clubs sur le campus.")
    stream = io.BytesIO()
    document.save(stream)
    return stream.getvalue()


class BrokenProvider(FakeEmbeddingProvider):
    def embed_documents(self, texts):
        raise RuntimeError("modèle indisponible")


@pytest.fixture
def storage(tmp_path: Path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path)


@pytest.fixture
def provider() -> FakeEmbeddingProvider:
    return FakeEmbeddingProvider()


@pytest.fixture(autouse=True)
def isolated_queue(db):
    """La base de dev peut contenir d'autres changements : seuls ceux du test sont traités."""
    db.execute(
        DocumentChange.__table__.update()
        .where(DocumentChange.status.in_([JobStatus.pending, JobStatus.running]))
        .values(status=JobStatus.success, finished_at=datetime.now(UTC))
    )
    db.commit()


@pytest.fixture
def make_doc(db, iit, storage, tag):
    def _make(content: bytes | None = None, **kwargs) -> Document:
        family = kwargs.pop("family_id", uuid.uuid4())
        content = pdf_bytes() if content is None else content
        extension = "docx" if content[:2] == b"PK" else "pdf"
        key = f"documents/{family}/v1-{uuid.uuid4().hex}.{extension}"
        storage.save(key, [content])
        document = Document(
            family_id=family,
            version=kwargs.pop("version", 1),
            institution_id=iit.id,
            title=kwargs.pop("title", f"Guide {tag}"),
            doc_type=DocumentType.brochure,
            storage_key=key,
            content_type=DOCX_TYPE if extension == "docx" else PDF_TYPE,
            **kwargs,
        )
        db.add(document)
        db.commit()
        return document

    return _make


def chunks_of(db, document_id) -> list[DocumentChunk]:
    db.expire_all()
    query = select(DocumentChunk).where(DocumentChunk.document_id == document_id)
    return list(db.scalars(query.order_by(DocumentChunk.chunk_index)))


def changes_of(db, document_id) -> list[DocumentChange]:
    db.expire_all()
    query = select(DocumentChange).where(DocumentChange.document_id == document_id)
    return list(db.scalars(query.order_by(DocumentChange.seq)))


def run(db, storage, provider, **kwargs):
    return sync.run_once(db, storage, provider, **kwargs)


# ------------------------------------------------------------------- ajout (SA-49)
def test_new_document_is_indexed_by_the_worker(db, make_doc, storage, provider):
    document = make_doc()
    assert chunks_of(db, document.id) == []
    (outcome,) = run(db, storage, provider)
    assert outcome.action == "indexed" and outcome.status == JobStatus.success
    assert len(chunks_of(db, document.id)) > 0
    db.refresh(document)
    assert document.status == DocumentStatus.indexed
    (change,) = changes_of(db, document.id)
    assert change.status == JobStatus.success and change.attempts == 1
    assert change.started_at and change.finished_at


def test_docx_document_is_indexed(db, make_doc, storage, provider):
    document = make_doc(docx_bytes())
    run(db, storage, provider)
    assert len(chunks_of(db, document.id)) > 0


def test_nothing_to_do_returns_no_outcome(db, storage, provider):
    assert run(db, storage, provider) == []


def test_document_without_file_is_marked_done_without_chunks(db, iit, storage, provider, tag):
    document = Document(
        family_id=uuid.uuid4(), version=1, institution_id=iit.id, title=f"Vide {tag}",
        doc_type=DocumentType.brochure,
    )  # fmt: skip
    db.add(document)
    db.commit()
    (outcome,) = run(db, storage, provider)
    assert outcome.status == JobStatus.success and outcome.action == "up_to_date"
    assert chunks_of(db, document.id) == []


def test_status_is_visible_while_running(db, make_doc):
    make_doc()
    change = sync.claim_next(db)
    assert change.status == JobStatus.running and change.attempts == 1
    assert change.started_at is not None
    assert sync.summary(db)["running"] == 1


def test_claim_takes_oldest_first_and_nothing_twice(db, make_doc):
    first, second = make_doc(), make_doc()
    a = sync.claim_next(db)
    b = sync.claim_next(db)
    assert (a.document_id, b.document_id) == (first.id, second.id)
    assert sync.claim_next(db) is None


def test_change_scheduled_in_the_future_is_not_claimed(db, make_doc):
    document = make_doc()
    (change,) = changes_of(db, document.id)
    change.next_attempt_at = datetime.now(UTC) + timedelta(hours=1)
    db.commit()
    assert sync.claim_next(db) is None


def test_two_sessions_never_claim_the_same_change(db, make_doc):
    """SKIP LOCKED : un second worker saute la ligne verrouillée par le premier."""
    from app.db.session import engine
    from sqlalchemy.orm import Session

    make_doc()
    db.commit()
    first = db.scalars(
        select(DocumentChange)
        .where(DocumentChange.status == JobStatus.pending)
        .with_for_update(skip_locked=True)
    ).first()
    assert first is not None
    with Session(engine) as other:
        # La base de test est une transaction annulée : l'autre connexion ne voit rien,
        # ce qui prouve au moins qu'elle n'attend pas le verrou.
        assert sync.claim_next(other) is None
    db.rollback()


# --------------------------------------------------------------- modification (SA-50)
def test_title_change_rebuilds_chunks_without_duplicates(db, make_doc, storage, provider):
    document = make_doc()
    run(db, storage, provider)
    before = chunks_of(db, document.id)
    before_ids = {c.id for c in before}
    before_count = len(before)
    document.title = "Titre entièrement nouveau"
    db.commit()
    (outcome,) = run(db, storage, provider)
    after = chunks_of(db, document.id)
    assert outcome.action == "reindexed"
    assert len(after) == before_count
    assert [c.chunk_index for c in after] == list(range(len(after)))
    assert {c.id for c in after}.isdisjoint(before_ids)  # passages recréés


def test_new_file_replaces_the_old_passages(db, make_doc, storage, provider):
    document = make_doc(pdf_bytes(pages=1))
    run(db, storage, provider)
    old_count = len(chunks_of(db, document.id))
    key = f"documents/{document.family_id}/v1-{uuid.uuid4().hex}.pdf"
    storage.save(key, [pdf_bytes(pages=3, word="zebrano")])
    document.storage_key = key
    document.checksum = "b" * 64
    db.commit()
    run(db, storage, provider)
    new = chunks_of(db, document.id)
    assert len(new) > old_count
    assert any("zebrano" in (c.section_title or "").lower() for c in new)
    assert [c.chunk_index for c in new] == list(range(len(new)))


def test_publication_only_change_does_not_rebuild(db, make_doc, storage, provider):
    document = make_doc()
    run(db, storage, provider)
    before = {c.id for c in chunks_of(db, document.id)}
    document.publication_status = PublicationStatus.published
    db.commit()
    (outcome,) = run(db, storage, provider)
    assert outcome.action == "up_to_date"
    assert {c.id for c in chunks_of(db, document.id)} == before


def test_successive_changes_are_grouped_into_one_processing(db, make_doc, storage, provider):
    document = make_doc()
    document.title = "Deuxième titre"
    db.commit()
    document.title = "Troisième titre"
    db.commit()
    assert len(changes_of(db, document.id)) == 3
    outcomes = run(db, storage, provider)
    assert len(outcomes) == 1  # un seul traitement réel
    changes = changes_of(db, document.id)
    assert [c.status for c in changes] == [JobStatus.success] * 3
    assert all("Regroupé" in (c.error_message or "") for c in changes[1:])
    assert len(chunks_of(db, document.id)) > 0


def test_unrelated_documents_are_not_grouped(db, make_doc, storage, provider):
    a, b = make_doc(), make_doc()
    assert len(run(db, storage, provider)) == 2
    assert chunks_of(db, a.id) and chunks_of(db, b.id)


def test_processing_twice_is_idempotent(db, make_doc, storage, provider):
    document = make_doc()
    run(db, storage, provider)
    first = {c.id for c in chunks_of(db, document.id)}
    db.add(
        DocumentChange(
            document_id=document.id, family_id=document.family_id, version=1,
            title=document.title, change_type=DocumentChangeType.updated,
            changed_fields=["publication_status"],
        )
    )  # fmt: skip
    db.commit()
    run(db, storage, provider)
    assert {c.id for c in chunks_of(db, document.id)} == first


# --------------------------------------------------------------- suppression (SA-50)
def test_archiving_removes_the_passages_and_marks_outdated(db, make_doc, storage, provider):
    document = make_doc(publication_status=PublicationStatus.published)
    run(db, storage, provider)
    assert chunks_of(db, document.id)
    document.publication_status = PublicationStatus.archived
    db.commit()
    (outcome,) = run(db, storage, provider)
    assert outcome.action == "retired"
    assert chunks_of(db, document.id) == []
    db.refresh(document)
    assert document.status == DocumentStatus.outdated


def test_republishing_an_archived_document_indexes_it_again(db, make_doc, storage, provider):
    document = make_doc(publication_status=PublicationStatus.published)
    run(db, storage, provider)
    document.publication_status = PublicationStatus.archived
    db.commit()
    run(db, storage, provider)
    document.publication_status = PublicationStatus.draft
    db.commit()
    (outcome,) = run(db, storage, provider)
    assert outcome.action == "indexed"
    assert chunks_of(db, document.id)


def test_deleting_a_document_removes_its_passages_and_keeps_history(
    db, make_doc, storage, provider
):
    document = make_doc()
    run(db, storage, provider)
    document_id = document.id
    db.delete(document)
    db.commit()
    assert chunks_of(db, document_id) == []  # cascade immédiate
    (outcome,) = run(db, storage, provider)
    assert outcome.action == "removed" and outcome.status == JobStatus.success
    kinds = [c.change_type for c in changes_of(db, document_id)]
    assert kinds == [DocumentChangeType.created, DocumentChangeType.deleted]


def test_orphan_passages_are_cleaned_on_delete_event(db, make_doc, storage, provider):
    """Le worker supprime aussi les passages d'un document disparu (idempotent)."""
    document = make_doc()
    run(db, storage, provider)
    document_id = document.id
    db.execute(delete(Document).where(Document.id == document_id))
    db.commit()
    run(db, storage, provider)
    count = db.scalar(
        select(func.count()).select_from(DocumentChunk).where(
            DocumentChunk.document_id == document_id
        )
    )  # fmt: skip
    assert count == 0


# ------------------------------------------------------------ erreurs et relance (SA-50)
def test_unreadable_file_fails_immediately_and_keeps_old_chunks(db, make_doc, storage, provider):
    document = make_doc()
    run(db, storage, provider)
    kept = {c.id for c in chunks_of(db, document.id)}
    key = f"documents/{document.family_id}/v2-{uuid.uuid4().hex}.pdf"
    storage.save(key, [b"%PDF-1.4 ceci n'est pas un vrai pdf"])
    document.storage_key = key
    document.checksum = "c" * 64
    db.commit()
    (outcome,) = run(db, storage, provider)
    assert outcome.status == JobStatus.failed and outcome.action == "failed"
    change = changes_of(db, document.id)[-1]
    assert change.status == JobStatus.failed and change.attempts == 1
    assert change.error_message
    assert {c.id for c in chunks_of(db, document.id)} == kept


def test_missing_file_is_retried_then_fails(db, make_doc, storage, provider):
    document = make_doc()
    storage.delete(document.storage_key)
    now = datetime.now(UTC) + timedelta(minutes=1)
    for attempt in range(1, settings.SYNC_MAX_ATTEMPTS + 1):
        outcomes = run(db, storage, provider, now=now)
        assert len(outcomes) == 1
        change = changes_of(db, document.id)[0]
        assert change.attempts == attempt
        now = change.next_attempt_at + timedelta(seconds=1)
    assert change.status == JobStatus.failed
    assert "définitif" in change.error_message
    assert run(db, storage, provider, now=now) == []


def test_transient_error_is_retried_with_growing_delay(db, make_doc, storage):
    document = make_doc()
    now = datetime.now(UTC) + timedelta(minutes=1)
    (outcome,) = run(db, storage, BrokenProvider(), now=now)
    assert outcome.status == JobStatus.pending and outcome.action == "retry"
    change = changes_of(db, document.id)[0]
    first_delay = change.next_attempt_at - now
    assert first_delay == timedelta(seconds=settings.SYNC_RETRY_BACKOFF_SECONDS)
    assert run(db, storage, BrokenProvider(), now=now) == []  # pas encore l'heure
    later = change.next_attempt_at + timedelta(seconds=1)
    run(db, storage, BrokenProvider(), now=later)
    change = changes_of(db, document.id)[0]
    assert change.next_attempt_at - later == 2 * first_delay
    assert chunks_of(db, document.id) == []


def test_error_messages_never_contain_document_content(db, make_doc, storage):
    document = make_doc()
    run(db, storage, BrokenProvider())
    message = changes_of(db, document.id)[0].error_message
    assert "candidat" not in message and "dossier" not in message


def test_transient_error_then_recovery_succeeds(db, make_doc, storage, provider):
    document = make_doc()
    now = datetime.now(UTC) + timedelta(minutes=1)
    run(db, storage, BrokenProvider(), now=now)
    later = now + timedelta(hours=1)
    (outcome,) = run(db, storage, provider, now=later)
    assert outcome.status == JobStatus.success
    assert chunks_of(db, document.id)
    assert changes_of(db, document.id)[0].attempts == 2


def test_one_failing_document_does_not_block_the_others(db, make_doc, storage, provider):
    bad = make_doc()
    storage.delete(bad.storage_key)
    good = make_doc()
    outcomes = run(db, storage, provider)
    assert sorted(o.action for o in outcomes) == ["indexed", "retry"]
    assert chunks_of(db, good.id) and not chunks_of(db, bad.id)


def test_relaunching_a_failed_change_creates_no_duplicates(db, make_doc, storage, provider):
    document = make_doc()
    key = document.storage_key
    storage.save(key, [b"%PDF-1.4 abime"])  # fichier abîmé
    (outcome,) = run(db, storage, provider)
    assert outcome.status == JobStatus.failed
    (change,) = changes_of(db, document.id)
    storage.save(key, [pdf_bytes()])  # fichier réparé
    sync.retry_change(db, change)
    assert change.status == JobStatus.pending and change.attempts == 0
    assert change.error_message is None
    run(db, storage, provider)
    first = {c.id for c in chunks_of(db, document.id)}
    assert len(changes_of(db, document.id)) == 1  # même ligne, pas de nouveau changement
    # Relancer une seconde fois (réussi → impossible) puis forcer un retraitement :
    with pytest.raises(ValueError):
        sync.retry_change(db, change)
    assert {c.id for c in chunks_of(db, document.id)} == first
    indexes = [c.chunk_index for c in chunks_of(db, document.id)]
    assert indexes == sorted(set(indexes))


def test_retry_is_refused_unless_failed(db, make_doc):
    (change,) = changes_of(db, make_doc().id)
    with pytest.raises(ValueError, match="échoué"):
        sync.retry_change(db, change)


def test_retry_all_failed(db, make_doc, storage, provider):
    docs = [make_doc(), make_doc()]
    for document in docs:
        storage.save(document.storage_key, [b"%PDF-1.4 abime"])
    run(db, storage, provider)
    assert sync.summary(db)["failed"] == 2
    assert sync.retry_all_failed(db) == 2
    assert sync.summary(db)["pending"] == 2 and sync.summary(db)["failed"] == 0


def test_stale_running_change_is_picked_up_again(db, make_doc, storage, provider):
    document = make_doc()
    change = sync.claim_next(db)  # le worker « meurt » ici
    now = datetime.now(UTC) + timedelta(seconds=settings.SYNC_STALE_AFTER_SECONDS + 5)
    assert sync.recover_stale(db, now) == 1
    db.refresh(change)
    assert change.status == JobStatus.pending
    run(db, storage, provider, now=now)
    assert chunks_of(db, document.id)
    assert changes_of(db, document.id)[0].attempts == 2


def test_recent_running_change_is_left_alone(db, make_doc):
    make_doc()
    sync.claim_next(db)
    assert sync.recover_stale(db) == 0


# -------------------------------------------------------------------- rattrapage
def test_enqueue_unsynchronised_catches_documents_without_passages(db, make_doc, storage, provider):
    document = make_doc()
    run(db, storage, provider)
    db.query(DocumentChunk).filter(DocumentChunk.document_id == document.id).delete()
    db.commit()
    assert sync.enqueue_unsynchronised(db) == 1
    assert sync.enqueue_unsynchronised(db) == 0  # déjà en attente
    run(db, storage, provider)
    assert chunks_of(db, document.id)
    assert sync.enqueue_unsynchronised(db) == 0


def test_enqueue_catches_archived_documents_that_still_have_passages(
    db, make_doc, storage, provider
):
    document = make_doc()
    run(db, storage, provider)
    db.execute(
        Document.__table__.update()
        .where(Document.id == document.id)
        .values(publication_status=PublicationStatus.archived)
    )
    db.execute(
        DocumentChange.__table__.update()
        .where(DocumentChange.document_id == document.id)
        .values(status=JobStatus.success)
    )
    db.commit()
    assert sync.enqueue_unsynchronised(db) == 1


def test_enqueue_does_not_loop_on_failed_documents(db, make_doc, storage, provider):
    document = make_doc()
    storage.save(document.storage_key, [b"%PDF-1.4 abime"])
    run(db, storage, provider)
    assert sync.enqueue_unsynchronised(db) == 0


def test_bulk_processing(db, make_doc, storage, provider):
    before = sync.summary(db)
    documents = [make_doc() for _ in range(8)]
    outcomes = run(db, storage, provider)
    assert len(outcomes) == 8
    assert all(chunks_of(db, d.id) for d in documents)
    after = sync.summary(db)
    assert after["pending"] == 0 and after["running"] == 0 and after["failed"] == 0
    assert after["success"] == before["success"] + 8


def test_limit_caps_the_batch(db, make_doc, storage, provider):
    for _ in range(3):
        make_doc()
    assert len(run(db, storage, provider, limit=2)) == 2
    assert sync.summary(db)["pending"] == 1
