"""Recherche vectorielle de démonstration pour le personnel."""

from fastapi import APIRouter, HTTPException

from app.api.deps import CatalogueManager, DbSession
from app.api.embeddings_dep import Provider
from app.schemas.rag import SearchChunkOut, SearchIn
from app.services.embeddings import EmbeddingError
from app.services.retrieval import search_chunks

router = APIRouter(prefix="/rag", tags=["rag"])


@router.post("/search", response_model=list[SearchChunkOut])
def search(
    data: SearchIn, db: DbSession, user: CatalogueManager, provider: Provider
) -> list[SearchChunkOut]:
    try:
        results = search_chunks(
            db,
            provider,
            data.query,
            k=data.k,
            viewer=user,
            institution_code=data.institution_code,
            program_id=data.program_id,
            doc_types=data.doc_types,
            include_unpublished=data.include_unpublished,
            include_general=data.include_general,
            min_score=data.min_score,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except EmbeddingError:
        raise HTTPException(503, "Le service d'embeddings est indisponible.") from None
    return [SearchChunkOut(**result.__dict__) for result in results]
