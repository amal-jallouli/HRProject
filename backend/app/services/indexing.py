"""Indexation transactionnelle des documents extraits en chunks vectorisés."""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select

from app.models import Document, DocumentChunk, SyncJob
from app.models.enums import DocumentStatus, JobStatus
from app.services.chunking import chunk_document
from app.services.extraction import ExtractionStatus, extract_from_storage


class DocumentNotIndexable(Exception):
    pass


class IndexingError(Exception):
    pass


@dataclass(frozen=True)
class IndexResult:
    status: str
    chunks: int
    warnings: list[str]
    job_id: object | None


def index_document(
    db, document: Document, storage, provider, *, force: bool = False
) -> IndexResult:
    if not document.storage_key or not document.content_type:
        raise DocumentNotIndexable("Document sans fichier stocké.")
    existing = list(
        db.scalars(select(DocumentChunk).where(DocumentChunk.document_id == document.id))
    )
    if (
        not force
        and document.status == DocumentStatus.indexed
        and existing
        and all(chunk.embedding_model == provider.model_name for chunk in existing)
    ):
        return IndexResult("skipped", len(existing), [], None)
    job = SyncJob(document_id=document.id, status=JobStatus.running, started_at=datetime.now(UTC))
    db.add(job)
    db.commit()
    try:
        extracted = extract_from_storage(storage, document.storage_key, document.content_type)
        if extracted.status == ExtractionStatus.unreadable:
            job.status = JobStatus.failed
            job.finished_at = datetime.now(UTC)
            job.error_message = " ".join(extracted.warnings)[:2000]
            db.commit()
            return IndexResult("failed", 0, extracted.warnings, job.id)
        chunks = chunk_document(
            extracted,
            document_title=document.title,
            settings=__import__("app.core.config", fromlist=["settings"]).settings,
        )
        vectors = provider.embed_documents([chunk.embed_text for chunk in chunks])
        db.query(DocumentChunk).filter(DocumentChunk.document_id == document.id).delete()
        for chunk, vector in zip(chunks, vectors, strict=True):
            db.add(
                DocumentChunk(
                    document_id=document.id,
                    chunk_index=chunk.index,
                    content=chunk.content,
                    section_title=chunk.section_title,
                    page_start=chunk.page_start,
                    page_end=chunk.page_end,
                    embedding=vector,
                    embedding_model=provider.model_name,
                    char_count=len(chunk.content),
                )
            )
        document.status = DocumentStatus.indexed
        job.status = JobStatus.success
        job.finished_at = datetime.now(UTC)
        job.error_message = (
            f"Extraction partielle : {' '.join(extracted.warnings)}"
            if extracted.status == ExtractionStatus.partial
            else None
        )
        db.commit()
        return IndexResult("indexed", len(chunks), extracted.warnings, job.id)
    except Exception as exc:
        db.rollback()
        job.status = JobStatus.failed
        job.finished_at = datetime.now(UTC)
        job.error_message = "Échec de l'indexation."[:2000]
        db.add(job)
        db.commit()
        raise IndexingError("Échec de l'indexation du document.") from exc
