"""SA-58 : réordonnancement hybride de la recherche (similarité vectorielle + recouvrement).

Le recouvrement lexical et le mélange des deux scores sont testés directement (déterministes,
sans base). L'effet sur l'ordre des résultats est prouvé avec un fournisseur d'embeddings dont
on fixe les vecteurs : un passage très proche par le vecteur mais sans les mots de la requête
cède la première place, après réordonnancement, à un passage moins proche mais qui contient
réellement la question.
"""

import math
import uuid
from dataclasses import dataclass

import pytest
from app.core.config import settings
from app.models import Document, DocumentChunk
from app.models.documents import EMBEDDING_DIM
from app.models.enums import DocumentType, PublicationStatus
from app.services.retrieval import hybrid_score, lexical_overlap, search_chunks


@pytest.fixture(autouse=True)
def use_fake_embedding_score_range(monkeypatch):
    monkeypatch.setattr(settings, "RAG_MIN_SCORE", 0.0)


# ------------------------------------------------------------------ recouvrement lexical
def test_lexical_overlap_counts_the_share_of_query_tokens_present():
    assert lexical_overlap("robotique club", "robotique club campus ouvert") == 1.0
    assert lexical_overlap("robotique club", "robotique sport") == pytest.approx(0.5)
    assert lexical_overlap("robotique club", "gastronomie cuisine") == 0.0


def test_lexical_overlap_ignores_case_and_accents():
    assert lexical_overlap("Étudiant Internat", "etudiant internat gratuit") == 1.0


def test_lexical_overlap_is_zero_for_an_empty_query():
    assert lexical_overlap("   ", "robotique club") == 0.0


# ------------------------------------------------------------------------ score hybride
def test_hybrid_score_mixes_vector_and_lexical():
    assert hybrid_score("robotique club", "robotique club campus", 0.8) == pytest.approx(0.9)


def test_hybrid_score_alpha_one_is_pure_vector():
    assert hybrid_score("robotique club", "gastronomie", 0.2, alpha=1.0) == pytest.approx(0.2)


def test_hybrid_score_alpha_zero_is_pure_lexical():
    assert hybrid_score("robotique club", "robotique club", 0.2, alpha=0.0) == pytest.approx(1.0)


# ---------------------------------------------------------------- réordonnancement réel
def unit_vector(*components: float) -> list[float]:
    """Vecteur unitaire de dimension d'embedding, non nul sur les premiers axes."""
    values = [0.0] * EMBEDDING_DIM
    for position, component in enumerate(components):
        values[position] = component
    norm = math.sqrt(sum(value * value for value in values)) or 1.0
    return [value / norm for value in values]


class ScriptedProvider:
    """Fournisseur minimal : la requête est projetée sur un vecteur choisi par le test."""

    model_name = "scripted"
    dimension = EMBEDDING_DIM

    def __init__(self, query_vector: list[float]) -> None:
        self._query_vector = query_vector

    def embed_query(self, _text: str) -> list[float]:
        return self._query_vector

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._query_vector for _ in texts]


@dataclass
class Scenario:
    provider: ScriptedProvider
    by_vector: Document
    by_lexical: Document


@pytest.fixture
def scenario(db, iit) -> Scenario:
    """Deux documents publiés : un proche par le vecteur, l'autre riche lexicalement."""

    def add(*, title: str, content: str, embedding: list[float]) -> Document:
        family = uuid.uuid4()
        document = Document(
            family_id=family,
            version=1,
            institution_id=iit.id,
            title=title,
            doc_type=DocumentType.brochure,
            storage_key=f"documents/{family}/v1-{uuid.uuid4().hex}.txt",
            content_type="text/plain",
            publication_status=PublicationStatus.published,
        )
        db.add(document)
        db.flush()
        db.add(
            DocumentChunk(
                document_id=document.id,
                chunk_index=0,
                content=content,
                section_title="Section",
                page_start=1,
                page_end=1,
                embedding=embedding,
                embedding_model=ScriptedProvider.model_name,
                char_count=len(content),
            )
        )
        db.commit()
        return document

    provider = ScriptedProvider(unit_vector(1.0, 0.0))
    # Similarité 1.0 mais aucun mot de la requête.
    by_vector = add(
        title="Vecteur",
        content="gastronomie cuisine traditionnelle du campus",
        embedding=unit_vector(1.0, 0.0),
    )
    # Similarité 0.8 mais contient toute la question.
    by_lexical = add(
        title="Lexical",
        content="robotique club campus ouvert le mercredi",
        embedding=unit_vector(0.8, 0.6),
    )
    return Scenario(provider, by_vector, by_lexical)


def test_vector_search_alone_ranks_the_closest_passage_first(db, scenario):
    results = search_chunks(
        db, scenario.provider, "robotique club", k=2, min_score=0.0, rerank=False
    )
    assert [r.document_id for r in results] == [scenario.by_vector.id, scenario.by_lexical.id]


def test_rerank_promotes_the_passage_that_contains_the_question(db, scenario):
    results = search_chunks(
        db, scenario.provider, "robotique club", k=2, min_score=0.0, rerank=True
    )
    assert [r.document_id for r in results] == [scenario.by_lexical.id, scenario.by_vector.id]


def test_rerank_preserves_the_search_invariants(db, scenario):
    results = search_chunks(
        db, scenario.provider, "robotique club", k=1, min_score=0.0, rerank=True
    )
    assert len(results) == 1
    assert len({r.family_id for r in results}) == len(results)


def test_explicit_rerank_flag_overrides_the_setting(db, scenario, monkeypatch):
    monkeypatch.setattr(settings, "RAG_RERANK_ENABLED", True)
    results = search_chunks(
        db, scenario.provider, "robotique club", k=2, min_score=0.0, rerank=False
    )
    assert [r.document_id for r in results] == [scenario.by_vector.id, scenario.by_lexical.id]
