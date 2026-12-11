"""Providers d'embeddings interchangeables, sans chargement de modèle à l'import."""

import hashlib
import math
import re
import unicodedata
from functools import lru_cache
from typing import Protocol

from app.core.config import settings


class EmbeddingError(Exception):
    """Échec d'encodage sans exposer le contenu du document."""


class EmbeddingProvider(Protocol):
    model_name: str
    dimension: int

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class FakeEmbeddingProvider:
    model_name = "fake"
    dimension = 1024

    def _embed(self, text: str) -> list[float]:
        values = [0.0] * self.dimension
        decomposed = unicodedata.normalize("NFD", text.lower())
        # Sans les accents : « étudiant » reste un seul mot (sinon l'accent le couperait en deux).
        normalized = "".join(char for char in decomposed if not unicodedata.combining(char))
        tokens = [token for token in re.split(r"[^a-z]+", normalized) if len(token) > 1]
        for token in tokens:
            digest = hashlib.sha256(token.encode()).digest()
            index = int.from_bytes(digest[:4], "big") % self.dimension
            values[index] += 1 if digest[4] % 2 else -1
        if not any(values):
            values[0] = 1.0
        norm = math.sqrt(sum(value * value for value in values))
        return [value / norm for value in values]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


class SentenceTransformerProvider:
    def __init__(self) -> None:
        self.model_name = settings.EMBEDDING_MODEL
        self.dimension = settings.EMBEDDING_DIM
        self._model = None

    def _load(self):
        if self._model is None:
            try:
                from sentence_transformers import SentenceTransformer

                self._model = SentenceTransformer(self.model_name, device=settings.EMBEDDING_DEVICE)
                self._model.max_seq_length = settings.EMBEDDING_MAX_TOKENS
            except Exception as exc:
                raise EmbeddingError("Impossible de charger le modèle d'embeddings.") from exc
        return self._model

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        try:
            vectors = (
                self._load()
                .encode(
                    texts,
                    batch_size=settings.EMBEDDING_BATCH_SIZE,
                    normalize_embeddings=True,
                )
                .tolist()
            )
        except EmbeddingError:
            raise
        except Exception as exc:
            raise EmbeddingError("Impossible de calculer les embeddings.") from exc
        if any(len(vector) != self.dimension for vector in vectors):
            raise EmbeddingError("Dimension d'embedding incompatible avec la configuration.")
        return vectors

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]


@lru_cache
def get_embedding_provider() -> EmbeddingProvider:
    if settings.EMBEDDING_PROVIDER == "fake":
        return FakeEmbeddingProvider()
    if settings.EMBEDDING_PROVIDER == "sentence-transformers":
        return SentenceTransformerProvider()
    raise EmbeddingError("Provider d'embeddings inconnu.")
