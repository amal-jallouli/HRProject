"""SA-56 : métriques d'évaluation du RAG (inspirées de RAGAS), testées de façon déterministe.

Context Precision / Recall et le rang réciproque ne dépendent que des documents attendus ;
Answer Relevancy utilise un fournisseur d'embeddings fixe (le faux fournisseur) ; Faithfulness
accepte un juge injectable et dispose d'un repli lexical.
"""

import uuid

import pytest
from app.models.enums import DocumentType
from app.services.embeddings import FakeEmbeddingProvider
from app.services.rag_metrics import (
    QuestionScore,
    answer_relevancy,
    context_precision,
    context_recall,
    faithfulness,
    faithfulness_lexicale,
    reciprocal_rank,
    summarize,
)
from app.services.retrieval import RetrievedChunk


def chunk(title: str, content: str = "texte du passage", score: float = 1.0) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        family_id=uuid.uuid4(),
        version=1,
        document_title=title,
        doc_type=DocumentType.brochure,
        institution_code="IIT",
        program_id=None,
        section_title="Section",
        page_start=1,
        page_end=1,
        content=content,
        score=score,
    )


@pytest.fixture
def provider() -> FakeEmbeddingProvider:
    return FakeEmbeddingProvider()


# ------------------------------------------------------- Context Precision / Recall / rang
def test_context_precision_is_the_share_of_retrieved_from_expected_documents():
    retrieved = [chunk("A"), chunk("B"), chunk("A")]
    assert context_precision(["A"], retrieved) == pytest.approx(2 / 3)


def test_context_precision_is_zero_without_any_retrieved_passage():
    assert context_precision(["A"], []) == 0.0


def test_context_recall_is_the_share_of_expected_documents_found():
    retrieved = [chunk("A"), chunk("C")]
    assert context_recall(["A", "B"], retrieved) == pytest.approx(0.5)


def test_context_recall_is_one_when_nothing_is_expected():
    assert context_recall([], [chunk("A")]) == 1.0


def test_reciprocal_rank_rewards_the_first_relevant_passage():
    retrieved = [chunk("X"), chunk("B"), chunk("A")]
    assert reciprocal_rank(["A"], retrieved) == pytest.approx(1 / 3)


def test_reciprocal_rank_is_zero_when_no_relevant_passage_is_returned():
    assert reciprocal_rank(["A"], [chunk("X"), chunk("Y")]) == 0.0


# ----------------------------------------------------------------- Answer Relevancy
def test_answer_relevancy_is_high_for_a_repetition_of_the_question(provider):
    score = answer_relevancy(provider, "club robotique campus", "club robotique campus")
    assert score == pytest.approx(1.0, abs=1e-6)


def test_answer_relevancy_is_zero_for_an_empty_answer(provider):
    assert answer_relevancy(provider, "club robotique campus", "   ") == 0.0


# ------------------------------------------------------------------- Faithfulness
def test_faithfulness_lexical_accepts_sentences_backed_by_the_context():
    passages = [chunk("A", "Le club robotique se réunit le mercredi au bâtiment B.")]
    answer = "Le club robotique se réunit le mercredi."
    assert faithfulness_lexicale(answer, passages) == pytest.approx(1.0)


def test_faithfulness_lexical_rejects_sentences_with_new_numbers():
    passages = [chunk("A", "Le club robotique se réunit le mercredi.")]
    answer = "Les frais annuels s'élèvent à 12000 dinars."
    assert faithfulness_lexicale(answer, passages) == 0.0


def test_faithfulness_lexical_is_zero_without_context():
    assert faithfulness_lexicale("Une réponse.", []) == 0.0


def test_faithfulness_uses_the_injected_judge():
    passages = [chunk("A")]
    assert faithfulness("peu importe", passages, judge=lambda a, p: 0.42) == pytest.approx(0.42)


def test_faithfulness_judge_score_is_clamped_to_the_unit_range():
    passages = [chunk("A")]
    assert faithfulness("x", passages, judge=lambda a, p: 1.5) == 1.0
    assert faithfulness("x", passages, judge=lambda a, p: -0.2) == 0.0


# ----------------------------------------------------------------------- Agrégation
def test_summarize_aggregates_retrieval_generation_and_rejection_metrics():
    scores = [
        QuestionScore(
            id="q1",
            language="fr",
            difficulty="facile",
            answerable=True,
            retrieved_titles=["A"],
            rank=1,
            context_precision=1.0,
            context_recall=1.0,
            answer_relevancy=0.9,
            faithfulness=1.0,
        ),
        QuestionScore(
            id="q2",
            language="fr",
            difficulty="difficile",
            answerable=True,
            retrieved_titles=["X"],
            rank=None,
            context_precision=0.5,
            context_recall=0.5,
        ),
        QuestionScore(
            id="q3",
            language="fr",
            difficulty="facile",
            answerable=False,
            retrieved_titles=[],
        ),
        QuestionScore(
            id="q4",
            language="fr",
            difficulty="moyen",
            answerable=False,
            retrieved_titles=["A"],
        ),
    ]
    summary = summarize(scores)

    assert summary.n_questions == 4
    assert summary.n_answerable == 2
    assert summary.n_no_answer == 2
    assert summary.hit_rate == pytest.approx(0.5)
    assert summary.mrr == pytest.approx(1.0)
    assert summary.no_answer_rejection == pytest.approx(0.5)
    assert summary.context_precision == pytest.approx(0.75)
    assert summary.context_recall == pytest.approx(0.75)
    assert summary.answer_relevancy == pytest.approx(0.9)
    assert summary.faithfulness == pytest.approx(1.0)
    assert summary.uses_llm_judge is False


def test_summarize_reports_the_llm_judge_flag():
    assert summarize([], uses_llm_judge=True).uses_llm_judge is True


def test_summarize_serializes_to_a_plain_dict():
    summary = summarize([])
    assert summary.as_dict()["n_questions"] == 0
