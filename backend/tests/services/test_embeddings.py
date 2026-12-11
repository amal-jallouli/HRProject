"""Providers d'embeddings (SA-45) : aucun modèle n'est jamais chargé ici."""

import math
import subprocess
import sys

import pytest
from app.services import embeddings as module
from app.services.embeddings import (
    EmbeddingError,
    FakeEmbeddingProvider,
    SentenceTransformerProvider,
    get_embedding_provider,
)

fake = FakeEmbeddingProvider()


def cosine(a, b):
    return sum(x * y for x, y in zip(a, b, strict=True))


def test_fake_vectors_have_1024_dimensions():
    assert len(fake.embed_query("bonjour")) == 1024 and fake.dimension == 1024


def test_fake_vectors_are_normalised():
    for text in ("frais de scolarité", "a", "", "   "):
        assert math.isclose(math.sqrt(sum(v * v for v in fake.embed_query(text))), 1.0)


def test_fake_is_deterministic():
    assert fake.embed_query("conditions d'admission") == fake.embed_query("conditions d'admission")
    assert fake.embed_documents(["a b", "c d"]) == fake.embed_documents(["a b", "c d"])


def test_fake_embed_documents_returns_one_vector_per_text():
    vectors = fake.embed_documents(["un texte", "deux textes", "trois textes"])
    assert len(vectors) == 3 and all(len(v) == 1024 for v in vectors)
    assert fake.embed_documents([]) == []


def test_fake_related_texts_are_closer_than_unrelated_ones():
    query = fake.embed_query("frais de scolarité par année")
    related = fake.embed_documents(["les frais de scolarité sont payables par année"])[0]
    unrelated = fake.embed_documents(["procédure de stage en entreprise"])[0]
    assert cosine(query, related) > cosine(query, unrelated)


def test_fake_ignores_accents_and_case():
    assert fake.embed_query("Scolarité ÉTUDIANT") == fake.embed_query("scolarite etudiant")


def test_fake_empty_text_gives_a_fixed_unit_vector():
    assert fake.embed_query("") == fake.embed_query("!!! ??? 123")
    assert fake.embed_query("")[0] == 1.0


def test_model_name_identifies_the_fake_provider():
    assert fake.model_name == "fake"


def test_importing_the_module_does_not_import_torch():
    code = (
        "import sys, app.services.embeddings; "
        "assert 'torch' not in sys.modules and 'sentence_transformers' not in sys.modules"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


class StubModel:
    def __init__(self, dimension):
        self.dimension = dimension

    def encode(self, texts, **kwargs):
        class Matrix(list):
            def tolist(self):
                return list(self)

        return Matrix([[0.5] * self.dimension for _ in texts])


def provider_with(monkeypatch, dimension):
    provider = SentenceTransformerProvider()
    monkeypatch.setattr(provider, "_load", lambda: StubModel(dimension))
    return provider


def test_wrong_dimension_raises_a_french_error_without_the_text(monkeypatch):
    provider = provider_with(monkeypatch, 384)
    with pytest.raises(EmbeddingError, match="Dimension") as error:
        provider.embed_documents(["texte confidentiel du document"])
    assert "confidentiel" not in str(error.value)


def test_correct_dimension_is_accepted(monkeypatch):
    provider = provider_with(monkeypatch, 1024)
    assert len(provider.embed_query("question")) == 1024


def test_model_loading_failure_is_reported_in_french(monkeypatch):
    provider = SentenceTransformerProvider()
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)  # import impossible
    with pytest.raises(EmbeddingError, match="Impossible de charger"):
        provider.embed_documents(["texte"])


def test_provider_factory_returns_the_configured_provider(monkeypatch):
    monkeypatch.setattr(module.settings, "EMBEDDING_PROVIDER", "fake")
    get_embedding_provider.cache_clear()
    try:
        assert isinstance(get_embedding_provider(), FakeEmbeddingProvider)
        monkeypatch.setattr(module.settings, "EMBEDDING_PROVIDER", "inconnu")
        get_embedding_provider.cache_clear()
        with pytest.raises(EmbeddingError):
            get_embedding_provider()
    finally:
        get_embedding_provider.cache_clear()
