"""SA-56 : métriques d'évaluation d'un système RAG (inspirées de RAGAS).

Quatre métriques, calculées par question :

- **Context Precision** : part des passages récupérés qui proviennent d'un document attendu ;
- **Context Recall** : part des documents attendus effectivement récupérés ;
- **Answer Relevancy** : proximité sémantique entre la question et la réponse générée
  (similarité cosinus des embeddings) ;
- **Faithfulness** : part des affirmations de la réponse soutenues par le contexte.

Context Precision et Context Recall sont **déterministes** (aucun modèle requis). Answer
Relevancy utilise le fournisseur d'embeddings. Faithfulness accepte un **juge** injectable
(`judge`) — par exemple un LLM ; à défaut, un recouvrement lexical déterministe sert de repli
(`faithfulness_lexicale`). Deux bases vectorielles indexées avec des modèles différents ne sont
jamais mélangées : l'appelant fournit des passages déjà restreints au bon modèle.
"""

import math
import re
import unicodedata
from collections.abc import Callable
from dataclasses import asdict, dataclass

from app.services.embeddings import EmbeddingProvider
from app.services.retrieval import RetrievedChunk

# Juge de fidélité : reçoit la réponse et les passages, renvoie un score dans [0, 1].
FaithfulnessJudge = Callable[[str, list[RetrievedChunk]], float]

_TOKEN_RE = re.compile(r"[0-9a-z]{4,}")
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)?")
_PHRASE_RE = re.compile(r"[^.!?\n]+")

# Mots-outils fréquents (fr / arabizi) écartés du recouvrement lexical.
_STOPWORDS = {
    "dans",
    "pour",
    "avec",
    "sont",
    "cette",
    "quel",
    "quelle",
    "quels",
    "quelles",
    "est",
    "les",
    "des",
    "une",
    "aux",
    "par",
    "sur",
    "que",
    "qui",
    "quoi",
    "comment",
    "plus",
    "tout",
    "tous",
    "bien",
    "donc",
    "alors",
    "mais",
    "aussi",
    "être",
    "etre",
    "chnowa",
    "chnow",
}


def _normalise(value: str) -> str:
    decomposed = unicodedata.normalize("NFD", value.lower())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def _tokens(value: str) -> set[str]:
    return {token for token in _TOKEN_RE.findall(_normalise(value)) if token not in _STOPWORDS}


def _numbers(value: str) -> set[str]:
    return {number.replace(",", ".") for number in _NUMBER_RE.findall(value)}


def _cosine(vector_a: list[float], vector_b: list[float]) -> float:
    produit = sum(a * b for a, b in zip(vector_a, vector_b, strict=False))
    norme_a = math.sqrt(sum(a * a for a in vector_a))
    norme_b = math.sqrt(sum(b * b for b in vector_b))
    if not norme_a or not norme_b:
        return 0.0
    return max(-1.0, min(1.0, produit / (norme_a * norme_b)))


def context_precision(expected_titles: list[str], retrieved: list[RetrievedChunk]) -> float:
    """Part des passages récupérés issus d'un document attendu (0 si aucun passage)."""
    if not retrieved:
        return 0.0
    attendus = set(expected_titles)
    pertinents = sum(1 for passage in retrieved if passage.document_title in attendus)
    return pertinents / len(retrieved)


def context_recall(expected_titles: list[str], retrieved: list[RetrievedChunk]) -> float:
    """Part des documents attendus réellement présents dans les passages récupérés."""
    if not expected_titles:
        return 1.0
    retrouves = {passage.document_title for passage in retrieved}
    return len(retrouves & set(expected_titles)) / len(set(expected_titles))


def reciprocal_rank(expected_titles: list[str], retrieved: list[RetrievedChunk]) -> float:
    """Inverse du rang du premier passage pertinent (0 s'il est absent)."""
    attendus = set(expected_titles)
    for position, passage in enumerate(retrieved, start=1):
        if passage.document_title in attendus:
            return 1 / position
    return 0.0


def answer_relevancy(provider: EmbeddingProvider, question: str, answer: str) -> float:
    """Similarité cosinus entre la question et la réponse générée."""
    if not answer.strip():
        return 0.0
    question_vector = provider.embed_query(question)
    answer_vector = provider.embed_query(answer)
    return _cosine(question_vector, answer_vector)


def faithfulness_lexicale(
    answer: str, passages: list[RetrievedChunk], *, seuil_terme: float = 0.6
) -> float:
    """Repli déterministe : part des affirmations de la réponse appuyées par le contexte.

    Une phrase est considérée comme appuyée si ses nombres figurent dans le contexte et si au
    moins ``seuil_terme`` de ses mots porteurs y apparaissent aussi.
    """
    if not passages:
        return 0.0
    phrases = [phrase.strip() for phrase in _PHRASE_RE.findall(answer) if phrase.strip()]
    if not phrases:
        return 0.0
    contexte = " ".join(passage.content for passage in passages)
    contexte_tokens = _tokens(contexte)
    contexte_nombres = _numbers(contexte)

    appuyees = 0
    for phrase in phrases:
        nombres = _numbers(phrase)
        nombres_ok = nombres <= contexte_nombres
        tokens = _tokens(phrase)
        recouvrement = len(tokens & contexte_tokens) / len(tokens) if tokens else 1.0
        if nombres_ok and recouvrement >= seuil_terme:
            appuyees += 1
    return appuyees / len(phrases)


def faithfulness(
    answer: str,
    passages: list[RetrievedChunk],
    *,
    judge: FaithfulnessJudge | None = None,
) -> float:
    """Fidélité de la réponse au contexte, via le juge fourni sinon par repli lexical."""
    if judge is not None:
        return max(0.0, min(1.0, judge(answer, passages)))
    return faithfulness_lexicale(answer, passages)


@dataclass
class QuestionScore:
    """Résultat d'évaluation d'une question (champs None si non mesurables)."""

    id: str
    language: str
    difficulty: str
    answerable: bool
    retrieved_titles: list[str]
    rank: int | None = None
    context_precision: float | None = None
    context_recall: float | None = None
    answer_relevancy: float | None = None
    faithfulness: float | None = None
    answer: str | None = None
    error: str | None = None


@dataclass
class MetricsSummary:
    """Moyennes des métriques, par famille de questions."""

    n_questions: int
    n_answerable: int
    n_no_answer: int
    hit_rate: float | None = None
    mrr: float | None = None
    no_answer_rejection: float | None = None
    context_precision: float | None = None
    context_recall: float | None = None
    answer_relevancy: float | None = None
    faithfulness: float | None = None
    uses_llm_judge: bool = False

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def _moyenne(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def summarize(scores: list[QuestionScore], *, uses_llm_judge: bool = False) -> MetricsSummary:
    """Agrège les scores : recherche sur les questions avec réponse, rejet sur les autres."""
    answerable = [score for score in scores if score.answerable]
    no_answer = [score for score in scores if not score.answerable]
    rangs = [score.rank for score in answerable if score.rank]

    return MetricsSummary(
        n_questions=len(scores),
        n_answerable=len(answerable),
        n_no_answer=len(no_answer),
        hit_rate=_moyenne([1.0 if s.rank else 0.0 for s in answerable]),
        mrr=_moyenne([1 / rank for rank in rangs]) if rangs else 0.0,
        no_answer_rejection=_moyenne([1.0 if not s.retrieved_titles else 0.0 for s in no_answer]),
        context_precision=_moyenne(
            [s.context_precision for s in answerable if s.context_precision is not None]
        ),
        context_recall=_moyenne(
            [s.context_recall for s in answerable if s.context_recall is not None]
        ),
        answer_relevancy=_moyenne(
            [s.answer_relevancy for s in answerable if s.answer_relevancy is not None]
        ),
        faithfulness=_moyenne([s.faithfulness for s in answerable if s.faithfulness is not None]),
        uses_llm_judge=uses_llm_judge,
    )
