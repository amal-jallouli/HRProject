"""Indexation transactionnelle (SA-45) sur PostgreSQL réel, avec un faux fournisseur."""

import io
import uuid
from pathlib import Path

import pymupdf
import pytest
from app.models import Document, DocumentChunk, SyncJob
from app.models.enums import DocumentStatus, DocumentType, JobStatus
from app.services.embeddings import FakeEmbeddingProvider
from app.services.indexing import DocumentNotIndexable, IndexingError, index_document
from app.services.storage import LocalFileStorage
from docx import Document as WordDocument
from sqlalchemy import select

PDF_TYPE = "application/pdf"
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
BODY = "Le candidat doit fournir un dossier complet avant la date limite de dépôt des dossiers."


def pdf_bytes(pages=1, empty_pages=()) -> bytes:
    document = pymupdf.open()
    for number in range(1, pages + 1):
        page = document.new_page()
        if number in empty_pages:
            page.draw_rect(pymupdf.Rect(50, 50, 200, 200))  # page sans texte (image/scan)
            continue
        page.insert_text((50, 70), f"Titre de la page {number}", fontsize=18, fontname="hebo")
        for line in range(4):
            page.insert_text((50, 110 + 14 * line), BODY, fontsize=9.5, fontname="helv")
    return document.tobytes()


def docx_bytes() -> bytes:
    document = WordDocument()
    document.add_heading("Guide", 0)
    document.add_heading("Clubs", 1)
    document.add_paragraph("Les étudiants peuvent créer ou rejoindre des clubs sur le campus.")
    document.add_heading("Services", 1)
    document.add_paragraph("Le campus propose une bibliothèque numérique et des salles de travail.")
    stream = io.BytesIO()
    document.save(stream)
    return stream.getvalue()


@pytest.fixture
def storage(tmp_path: Path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path)


@pytest.fixture
def provider() -> FakeEmbeddingProvider:
    return FakeEmbeddingProvider()


@pytest.fixture
def make_doc(db, iit, storage, tag):
    def _make(content: bytes | None, content_type=PDF_TYPE, extension="pdf") -> Document:
        family = uuid.uuid4()
        key = f"documents/{family}/v1-{uuid.uuid4().hex}.{extension}" if content else None
        if content is not None:
            storage.save(key, [content])
        document = Document(
            family_id=family,
            version=1,
            institution_id=iit.id,
            title=f"Guide {tag}",
            doc_type=DocumentType.brochure,
            storage_key=key,
            content_type=content_type if content is not None else None,
        )
        db.add(document)
        db.commit()
        return document

    return _make


def chunks_of(db, document) -> list[DocumentChunk]:
    db.expire_all()
    query = select(DocumentChunk).where(DocumentChunk.document_id == document.id)
    return list(db.scalars(query.order_by(DocumentChunk.chunk_index)))


def jobs_of(db, document) -> list[SyncJob]:
    db.expire_all()
    return list(db.scalars(select(SyncJob).where(SyncJob.document_id == document.id)))


def test_pdf_is_indexed_with_full_chunk_metadata(db, storage, provider, make_doc):
    document = make_doc(pdf_bytes())
    result = index_document(db, document, storage, provider)
    chunks = chunks_of(db, document)
    assert result.status == "indexed" and result.chunks == len(chunks) >= 1
    first = chunks[0]
    assert first.chunk_index == 0 and first.embedding_model == "fake"
    assert first.char_count == len(first.content) and first.section_title == "Titre de la page 1"
    assert first.page_start == 1 and first.page_end == 1
    assert len(first.embedding) == 1024 and "dossier complet" in first.content


def test_docx_is_indexed_with_sections_and_no_pages(db, storage, provider, make_doc):
    document = make_doc(docx_bytes(), DOCX_TYPE, "docx")
    result = index_document(db, document, storage, provider)
    chunks = chunks_of(db, document)
    assert result.status == "indexed"
    assert [c.section_title for c in chunks] == ["Clubs", "Services"]
    assert all(c.page_start is None and c.page_end is None for c in chunks)


def test_indexing_marks_the_document_indexed_and_records_a_successful_job(
    db, storage, provider, make_doc
):
    document = make_doc(pdf_bytes())
    result = index_document(db, document, storage, provider)
    db.expire_all()
    job = jobs_of(db, document)[0]
    assert document.status == DocumentStatus.indexed
    assert job.id == result.job_id and job.status == JobStatus.success
    assert job.started_at and job.finished_at and job.error_message is None


def test_second_run_is_skipped_and_keeps_the_same_chunks(db, storage, provider, make_doc):
    document = make_doc(pdf_bytes())
    index_document(db, document, storage, provider)
    ids = [c.id for c in chunks_of(db, document)]
    again = index_document(db, document, storage, provider)
    assert again.status == "skipped" and again.job_id is None
    assert [c.id for c in chunks_of(db, document)] == ids
    assert len(jobs_of(db, document)) == 1


def test_force_replaces_the_chunks(db, storage, provider, make_doc):
    document = make_doc(pdf_bytes())
    index_document(db, document, storage, provider)
    old_ids = {c.id for c in chunks_of(db, document)}
    result = index_document(db, document, storage, provider, force=True)
    new_ids = {c.id for c in chunks_of(db, document)}
    assert result.status == "indexed" and new_ids and not (old_ids & new_ids)


def test_a_different_embedding_model_triggers_a_new_indexing(db, storage, provider, make_doc):
    class OtherModel(FakeEmbeddingProvider):
        model_name = "fake-v2"

    document = make_doc(pdf_bytes())
    index_document(db, document, storage, provider)
    result = index_document(db, document, storage, OtherModel())
    assert result.status == "indexed"
    assert {c.embedding_model for c in chunks_of(db, document)} == {"fake-v2"}


def test_unreadable_file_fails_the_job_without_touching_chunks_or_status(
    db, storage, provider, make_doc
):
    document = make_doc(b"%PDF-1.4 ceci n'est pas un vrai pdf")
    result = index_document(db, document, storage, provider)
    job = jobs_of(db, document)[0]
    assert result.status == "failed" and result.chunks == 0 and result.warnings
    assert job.status == JobStatus.failed and "illisible" in job.error_message
    assert chunks_of(db, document) == [] and document.status == DocumentStatus.draft


def test_failed_reindex_keeps_the_previous_chunks(db, storage, provider, make_doc):
    document = make_doc(pdf_bytes())
    index_document(db, document, storage, provider)
    previous = [c.id for c in chunks_of(db, document)]
    storage.save(document.storage_key, [b"fichier devenu illisible"])  # le fichier est abîmé
    result = index_document(db, document, storage, provider, force=True)
    assert result.status == "failed"
    assert [c.id for c in chunks_of(db, document)] == previous
    assert document.status == DocumentStatus.indexed


def test_partial_extraction_stores_chunks_and_records_a_warning(db, storage, provider, make_doc):
    document = make_doc(pdf_bytes(pages=2, empty_pages=(2,)))
    result = index_document(db, document, storage, provider)
    job = jobs_of(db, document)[0]
    assert result.status == "indexed" and result.warnings and chunks_of(db, document)
    assert job.status == JobStatus.success
    assert job.error_message.startswith("Extraction partielle : ")
    assert "2" in job.error_message


def test_embedding_failure_leaves_no_chunk_and_records_a_failed_job(db, storage, make_doc):
    class Broken(FakeEmbeddingProvider):
        def embed_documents(self, texts):
            raise RuntimeError("panne du modèle : texte secret du document")

    document = make_doc(pdf_bytes())
    with pytest.raises(IndexingError):
        index_document(db, document, storage, Broken())
    job = jobs_of(db, document)[0]
    assert chunks_of(db, document) == [] and document.status == DocumentStatus.draft
    assert job.status == JobStatus.failed and job.finished_at
    assert "secret" not in job.error_message  # jamais de contenu dans les messages


def test_embedding_failure_during_reindex_keeps_previous_chunks(db, storage, provider, make_doc):
    class Broken(FakeEmbeddingProvider):
        def embed_documents(self, texts):
            raise RuntimeError("panne")

    document = make_doc(pdf_bytes())
    index_document(db, document, storage, provider)
    previous = [c.id for c in chunks_of(db, document)]
    with pytest.raises(IndexingError):
        index_document(db, document, storage, Broken(), force=True)
    assert [c.id for c in chunks_of(db, document)] == previous


def test_missing_stored_file_is_reported_as_an_indexing_error(db, storage, provider, make_doc):
    document = make_doc(pdf_bytes())
    storage.delete(document.storage_key)
    with pytest.raises(IndexingError):
        index_document(db, document, storage, provider)
    assert jobs_of(db, document)[0].status == JobStatus.failed


def test_document_without_a_stored_file_is_not_indexable(db, storage, provider, make_doc):
    document = make_doc(None)
    with pytest.raises(DocumentNotIndexable):
        index_document(db, document, storage, provider)
    assert jobs_of(db, document) == []


def test_deleting_a_document_removes_its_chunks(db, storage, provider, make_doc):
    document = make_doc(pdf_bytes())
    index_document(db, document, storage, provider)
    document_id = document.id
    db.delete(document)
    db.commit()
    db.expire_all()
    remaining = db.scalars(select(DocumentChunk).where(DocumentChunk.document_id == document_id))
    assert list(remaining) == []


def test_chunk_index_is_unique_per_document(db, storage, provider, make_doc):
    from sqlalchemy.exc import IntegrityError

    document = make_doc(pdf_bytes())
    index_document(db, document, storage, provider)
    db.add(
        DocumentChunk(
            document_id=document.id,
            chunk_index=0,
            content="doublon",
            embedding_model="fake",
            char_count=7,
        )
    )
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()
