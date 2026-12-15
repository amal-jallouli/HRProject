"""Évalue la recherche RAG sur le jeu de questions annotées.

Usage : ``python -m app.db.rag_evaluate [--k 3] [--questions chemin.json]``.
"""

import argparse
import json
from pathlib import Path
from typing import TypedDict

from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import SessionLocal
from app.services.embeddings import EmbeddingProvider, get_embedding_provider
from app.services.retrieval import search_chunks

DEFAULT_QUESTIONS = (
    Path(__file__).resolve().parents[2] / "tests" / "data" / "rag_eval_questions.json"
)


class EvaluationQuestion(TypedDict):
    id: str
    language: str
    query: str
    relevant_document_titles: list[str]


def evaluate_questions(
    db: Session,
    provider: EmbeddingProvider,
    questions: list[EvaluationQuestion],
    *,
    k: int = 3,
    rerank: bool | None = None,
) -> tuple[float, float, float, list[tuple[str, int | None, bool, list[str]]]]:
    answerable_ranks: list[int | None] = []
    no_answer_successes: list[bool] = []
    outcomes = []

    for question in questions:
        results = search_chunks(db, provider, question["query"], k=k, rerank=rerank)
        expected_titles = set(question["relevant_document_titles"])
        rank = next(
            (
                position
                for position, result in enumerate(results, start=1)
                if result.document_title in expected_titles
            ),
            None,
        )
        if expected_titles:
            answerable_ranks.append(rank)
            success = rank is not None
        else:
            no_answer_successes.append(not results)
            success = not results
        outcomes.append(
            (
                question["id"],
                rank,
                success,
                [result.document_title for result in results],
            )
        )

    hit_rate = (
        sum(rank is not None for rank in answerable_ranks) / len(answerable_ranks)
        if answerable_ranks
        else 0.0
    )
    mean_reciprocal_rank = (
        sum(1 / rank if rank else 0 for rank in answerable_ranks) / len(answerable_ranks)
        if answerable_ranks
        else 0.0
    )
    no_answer_rejection = (
        sum(no_answer_successes) / len(no_answer_successes) if no_answer_successes else 1.0
    )
    return hit_rate, mean_reciprocal_rank, no_answer_rejection, outcomes


def main() -> None:
    parser = argparse.ArgumentParser(description="Évalue la recherche RAG.")
    parser.add_argument("--k", type=int, default=3, help="nombre de résultats évalués")
    parser.add_argument(
        "--questions",
        type=Path,
        default=DEFAULT_QUESTIONS,
        help="jeu de questions annotées (JSON)",
    )
    parser.add_argument("--rerank", action="store_true", help="active le réordonnancement (SA-58)")
    args = parser.parse_args()
    if not 1 <= args.k <= 20:
        parser.error("--k doit être compris entre 1 et 20")

    questions: list[EvaluationQuestion] = json.loads(
        args.questions.read_text(encoding="utf-8")
    )
    if not questions:
        parser.error("Le jeu de questions est vide")

    provider = get_embedding_provider()
    with SessionLocal() as db:
        hit_rate, mrr, no_answer_rejection, outcomes = evaluate_questions(
            db, provider, questions, k=args.k, rerank=args.rerank
        )

    print(f"Provider: {provider.model_name}")
    print(f"rerank={'on' if args.rerank else 'off'}; RAG_MIN_SCORE={settings.RAG_MIN_SCORE}; "
          f"RAG_RERANK_ALPHA={settings.RAG_RERANK_ALPHA}; "
          f"RAG_MAX_CHUNKS_PER_FAMILY={settings.RAG_MAX_CHUNKS_PER_FAMILY}")
    print(f"Hit@{args.k}: {hit_rate:.3f}")
    print(f"MRR@{args.k}: {mrr:.3f}")
    print(f"No-answer rejection: {no_answer_rejection:.3f}")
    for question_id, rank, success, top_titles in outcomes:
        status = "OK" if success else "MISS"
        detail = f"rang {rank}" if rank is not None else ", ".join(top_titles) or "aucun résultat"
        print(f"{question_id}: {status} — {detail}")


if __name__ == "__main__":
    main()
