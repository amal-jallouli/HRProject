"""Recherche vectorielle autorisée : les filtres de publication restent dans la requête SQL."""

import re
import unicodedata
import uuid
from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy import and_, or_, select, text

from app.core.config import settings
from app.models import Document, DocumentChunk, Institution, User
from app.models.enums import DocumentType, PublicationStatus, UserRole

# Tokens conservés pour le recouvrement lexical du réordonnancement (SA-58) :
# lettres/chiffres, au moins deux caractères (on garde « 12 », « 20 », « ib »…).
_TOKEN_RE = re.compile(r"[0-9a-z]{2,}")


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


def _tokens(value: str) -> set[str]:
    """Tokens normalisés (minuscules, sans accents) pour le recouvrement lexical."""
    decomposed = unicodedata.normalize("NFD", value.lower())
    without_accents = "".join(char for char in decomposed if not unicodedata.combining(char))
    return set(_TOKEN_RE.findall(without_accents))


def lexical_overlap(query: str, content: str) -> float:
    """Part des tokens de la requête présents dans le passage (0 = aucun, 1 = tous)."""
    query_tokens = _tokens(query)
    if not query_tokens:
        return 0.0
    return len(query_tokens & _tokens(content)) / len(query_tokens)


def hybrid_score(
    query: str, content: str, vector_score: float, *, alpha: float | None = None
) -> float:
    """Score de réordonnancement : mélange similarité vectorielle et recouvrement lexical."""
    weight = settings.RAG_RERANK_ALPHA if alpha is None else alpha
    return weight * vector_score + (1 - weight) * lexical_overlap(query, content)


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
    rerank: bool | None = None,
    excluded_sources: Collection[tuple[str, DocumentType]] = (),
) -> list[RetrievedChunk]:
    normalized_query = unicodedata.normalize("NFC", " ".join(query.split()))
    if not normalized_query:
        raise ValueError("La requête ne peut pas être vide.")
    vector = provider.embed_query(normalized_query)
    k = min(max(k, 1), 20)
    family_limit = settings.RAG_MAX_CHUNKS_PER_FAMILY
    use_rerank = settings.RAG_RERANK_ENABLED if rerank is None else rerank
    candidate_limit = min(k * family_limit * 10, 100)
    if use_rerank:
        # Le réordonnancement a besoin d'un vivier plus large que le seul top-k.
        candidate_limit = min(max(candidate_limit, settings.RAG_RERANK_CANDIDATES), 200)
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
    if excluded_sources:  # SA-67 : sources désactivées par un responsable
        clauses.append(
            and_(
                *(
                    or_(Institution.code != code, Document.doc_type != doc_type)
                    for code, doc_type in sorted(excluded_sources)
                )
            )
        )
    score = 1 - distance
    score_threshold = settings.RAG_MIN_SCORE if min_score is None else min_score
    clauses.append(score >= score_threshold)
    # HNSW filtré peut sous-retourner; élargit la recherche approximative dans cette transaction.
    db.execute(text("SET LOCAL hnsw.ef_search = 100"))
    rows = db.execute(
        select(DocumentChunk, Document, Institution, score.label("score"))
        .join(Document, Document.id == DocumentChunk.document_id)
        .join(Institution, Institution.id == Document.institution_id)
        .where(*clauses)
        .order_by(distance)
        .limit(candidate_limit)
    ).all()

    # (chunk, document, institution, similarité vectorielle, score final)
    candidates = [
        (chunk, document, institution, float(similarity), float(similarity))
        for chunk, document, institution, similarity in rows
    ]
    if use_rerank:
        candidates = [
            (
                chunk,
                document,
                institution,
                similarity,
                hybrid_score(normalized_query, chunk.content, similarity),
            )
            for chunk, document, institution, similarity, _ in candidates
        ]
        candidates.sort(key=lambda row: row[4], reverse=True)

    results = []
    family_counts: dict[uuid.UUID, int] = {}
    for chunk, document, institution, _similarity, score in candidates:
        family_count = family_counts.get(document.family_id, 0)
        if family_count >= family_limit:
            continue
        family_counts[document.family_id] = family_count + 1
        results.append(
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
                float(score),
            )
        )
        if len(results) == k:
            break
    return results
