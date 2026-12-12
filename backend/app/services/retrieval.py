"""Recherche vectorielle autorisée : les filtres de publication restent dans la requête SQL."""

import uuid
from dataclasses import dataclass

from sqlalchemy import and_, or_, select, text

from app.models import Document, DocumentChunk, Institution, User
from app.models.enums import DocumentType, PublicationStatus, UserRole


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    family_id: uuid.UUID
    version: int
    document_title: str
    doc_type: DocumentType
    institution_code: str
    program_id: uuid.UUID | None
    section_title: str | None
    page_start: int | None
    page_end: int | None
    content: str
    score: float


def search_chunks(
    db,
    provider,
    query: str,
    *,
    k: int = 5,
    viewer: User | None = None,
    institution_code: str | None = None,
    program_id: uuid.UUID | None = None,
    doc_types: list[DocumentType] | None = None,
    include_unpublished: bool = False,
    include_general: bool = True,
    min_score: float | None = None,
) -> list[RetrievedChunk]:
    if not query.strip():
        raise ValueError("La requête ne peut pas être vide.")
    vector = provider.embed_query(query)
    k = min(max(k, 1), 20)
    distance = DocumentChunk.embedding.cosine_distance(vector)
    clauses = [
        DocumentChunk.embedding.is_not(None),
        DocumentChunk.embedding_model == provider.model_name,
        Document.publication_status == PublicationStatus.published,
    ]
    allowed_unpublished = (
        include_unpublished
        and viewer is not None
        and viewer.role in {UserRole.admin, UserRole.academic}
    )
    if allowed_unpublished:
        # Les brouillons sont réservés au personnel : l'administrateur voit tous les brouillons,
        # un responsable académique seulement ceux de son institution. Les documents publiés
        # (informations publiques) restent visibles pour tous, quelle que soit l'institution.
        drafts = Document.publication_status == PublicationStatus.draft
        if viewer.role == UserRole.academic:
            drafts = and_(drafts, Document.institution_id == viewer.institution_id)
        clauses[-1] = or_(Document.publication_status == PublicationStatus.published, drafts)
    if institution_code:
        clauses.append(Institution.code == institution_code.upper())
    if program_id:
        clauses.append(
            or_(Document.program_id == program_id, Document.program_id.is_(None))
            if include_general
            else Document.program_id == program_id
        )
    if doc_types:
        clauses.append(Document.doc_type.in_(doc_types))
    score = 1 - distance
    if min_score is not None:
        clauses.append(score >= min_score)
    # HNSW filtré peut sous-retourner; élargit la recherche approximative dans cette transaction.
    db.execute(text("SET LOCAL hnsw.ef_search = 100"))
    rows = db.execute(
        select(DocumentChunk, Document, Institution, score.label("score"))
        .join(Document, Document.id == DocumentChunk.document_id)
        .join(Institution, Institution.id == Document.institution_id)
        .where(*clauses)
        .order_by(distance)
        .limit(k)
    ).all()
    return [
        RetrievedChunk(
            chunk.id,
            document.id,
            document.family_id,
            document.version,
            document.title,
            document.doc_type,
            institution.code,
            document.program_id,
            chunk.section_title,
            chunk.page_start,
            chunk.page_end,
            chunk.content,
            float(similarity),
        )
        for chunk, document, institution, similarity in rows
    ]
