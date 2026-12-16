"""Worker (SA-49) : un passage traite la file ; les arguments de ligne de commande sont valides."""

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pymupdf
import pytest
from app import worker
from app.models import Document, DocumentChange, DocumentChunk
from app.models.enums import DocumentType, JobStatus
from app.services.embeddings import FakeEmbeddingProvider
from app.services.storage import LocalFileStorage
from sqlalchemy import select


@pytest.fixture(autouse=True)
def isolated_queue(db):
    db.execute(
        DocumentChange.__table__.update()
        .where(DocumentChange.status.in_([JobStatus.pending, JobStatus.running]))
        .values(status=JobStatus.success, finished_at=datetime.now(UTC))
    )
    db.commit()


def make_pdf() -> bytes:
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((50, 70), "Titre", fontsize=18, fontname="hebo")
    for line in range(4):
        page.insert_text((50, 110 + 14 * line), "Texte de démonstration du worker.", fontsize=9.5)
    return document.tobytes()


def test_run_cycle_indexes_pending_documents(db, iit, tmp_path: Path, tag, monkeypatch):
    """`run_cycle` ouvre sa propre session : on la branche sur la session de test."""
    storage = LocalFileStorage(tmp_path)
    family = uuid.uuid4()
    key = f"documents/{family}/v1-{uuid.uuid4().hex}.pdf"
    storage.save(key, [make_pdf()])
    document = Document(
        family_id=family, version=1, institution_id=iit.id, title=f"Worker {tag}",
        doc_type=DocumentType.brochure, storage_key=key, content_type="application/pdf",
    )  # fmt: skip
    db.add(document)
    db.commit()

    class SharedSession:
        def __enter__(self):
            return db

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(worker, "SessionLocal", SharedSession)
    assert worker.run_cycle(storage, FakeEmbeddingProvider()) == 1
    assert worker.run_cycle(storage, FakeEmbeddingProvider()) == 0
    chunks = db.scalars(select(DocumentChunk).where(DocumentChunk.document_id == document.id)).all()
    assert chunks


def test_once_flag_stops_after_one_cycle(monkeypatch):
    calls = []
    monkeypatch.setattr("sys.argv", ["worker", "--once", "--poll", "0.1"])
    monkeypatch.setattr(worker, "get_storage", lambda: object())
    monkeypatch.setattr(worker, "get_embedding_provider", lambda: object())
    monkeypatch.setattr(worker, "run_cycle", lambda *a, **k: calls.append(1) or 0)
    worker.main()
    assert calls == [1]


def test_worker_survives_a_failing_cycle(monkeypatch):
    attempts = []

    def flaky(*args, **kwargs):
        attempts.append(1)
        raise RuntimeError("base injoignable")

    monkeypatch.setattr("sys.argv", ["worker", "--once"])
    monkeypatch.setattr(worker, "get_storage", lambda: object())
    monkeypatch.setattr(worker, "get_embedding_provider", lambda: object())
    monkeypatch.setattr(worker, "run_cycle", flaky)
    worker.main()  # ne lève pas
    assert attempts == [1]
