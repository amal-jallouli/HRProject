"""Dépendance FastAPI : fournisseur d'embeddings, avec erreur 503 claire s'il est indisponible."""

from typing import Annotated

from fastapi import Depends, HTTPException

from app.services.embeddings import (
    EmbeddingError,
    EmbeddingProvider,
    get_embedding_provider,
)


def embedding_provider() -> EmbeddingProvider:
    try:
        return get_embedding_provider()
    except EmbeddingError:
        raise HTTPException(503, "Le service d'embeddings est indisponible.") from None


Provider = Annotated[EmbeddingProvider, Depends(embedding_provider)]
