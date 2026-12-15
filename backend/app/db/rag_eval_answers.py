"""SA-56 : évalue la qualité des réponses du RAG (métriques + rapport interprétable).

Usage ::

    python -m app.db.rag_eval_answers [--k 3] [--questions chemin.json] [--output rapport.json]

Calcule, pour chaque question du jeu annoté, quatre métriques inspirées de RAGAS :
Context Precision, Context Recall, Answer Relevancy et Faithfulness. La génération utilise le
LLM configuré (Ollama) ; s'il est indisponible, seules les métriques de recherche sont
calculées et la limitation est signalée.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import TypedDict

from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.db.session import SessionLocal
from app.services import llm as llm_service
from app.services.embeddings import EmbeddingProvider, get_embedding_provider
from app.services.rag_answer import MESSAGE_SANS_SOURCE
from app.services.rag_metrics import (
    QuestionScore,
    answer_relevancy,
    context_precision,
    context_recall,
    faithfulness,
    summarize,
)
from app.services.retrieval import search_chunks

DEFAULT_QUESTIONS = (
    Path(__file__).resolve().parents[2] / "tests" / "data" / "rag_eval_questions.json"
)


class EvaluationQuestion(TypedDict, total=False):
    id: str
    language: str
    difficulty: str
    query: str
    relevant_document_titles: list[str]
    expected_answer: str


def evaluate_question(
    db: Session,
    provider: EmbeddingProvider,
    question: EvaluationQuestion,
    *,
    k: int = 3,
    client: llm_service.LLMClient | None = None,
    generate: bool = True,
    rerank: bool | None = None,
) -> QuestionScore:
    """Évalue une question : recherche, génération (si demandée) puis métriques."""
    passages = search_chunks(db, provider, question["query"], k=k, rerank=rerank)
    expected = list(question.get("relevant_document_titles") or [])
    attendus = set(expected)
    rank = next(
        (position for position, p in enumerate(passages, start=1) if p.document_title in attendus),
        None,
    )
    score = QuestionScore(
        id=question.get("id", "?"),
        language=question.get("language", "?"),
        difficulty=question.get("difficulty", "?"),
        answerable=bool(expected),
        retrieved_titles=[passage.document_title for passage in passages],
        rank=rank,
    )
    score.context_precision = context_precision(expected, passages)
    score.context_recall = context_recall(expected, passages)

    if not score.answerable or not generate or client is None:
        return score

    if not passages:
        answer = MESSAGE_SANS_SOURCE
    else:
        messages = llm_service.construire_messages_rag(question["query"], passages)
        try:
            answer = llm_service.generer(client, messages).reponse
        except AppError as exc:
            score.error = f"{exc.code or 'llm'}: {exc}"
            return score
    score.answer = answer
    score.answer_relevancy = answer_relevancy(provider, question["query"], answer)
    score.faithfulness = faithfulness(answer, passages)
    return score


def _format(score: QuestionScore) -> str:
    def value(number: float | None) -> str:
        return "-" if number is None else f"{number:.3f}"

    statut = "OK" if score.rank else "MISS"
    detail = (
        f"ctx_p={value(score.context_precision)} ctx_r={value(score.context_recall)} "
        f"rel={value(score.answer_relevancy)} faith={value(score.faithfulness)}"
    )
    suffixe = f" — {score.error}" if score.error else ""
    return f"{score.id} [{score.difficulty}] {statut} {detail}{suffixe}"


def main() -> None:
    parser = argparse.ArgumentParser(description="Évalue les réponses du RAG.")
    parser.add_argument("--k", type=int, default=3, help="nombre de passages récupérés")
    parser.add_argument(
        "--questions", type=Path, default=DEFAULT_QUESTIONS, help="jeu de questions (JSON)"
    )
    parser.add_argument("--output", type=Path, default=None, help="écrit le rapport JSON")
    parser.add_argument("--rerank", action="store_true", help="active le réordonnancement (SA-58)")
    parser.add_argument(
        "--no-generate", action="store_true", help="ne pas appeler le LLM (métriques de recherche)"
    )
    args = parser.parse_args()
    if not 1 <= args.k <= 20:
        parser.error("--k doit être compris entre 1 et 20")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    questions: list[EvaluationQuestion] = json.loads(args.questions.read_text(encoding="utf-8"))
    if not questions:
        parser.error("Le jeu de questions est vide")

    provider = get_embedding_provider()
    client = llm_service.LLMClient()
    generate = not args.no_generate
    if generate and client.statut().get("serveur") != "up":
        print("LLM (Ollama) indisponible : seules les métriques de recherche sont calculées.")
        generate = False

    with SessionLocal() as db:
        scores = [
            evaluate_question(
                db,
                provider,
                question,
                k=args.k,
                client=client if generate else None,
                generate=generate,
                rerank=args.rerank,
            )
            for question in questions
        ]

    summary = summarize(scores)
    print(f"Provider: {provider.model_name} | rerank={'on' if args.rerank else 'off'}")
    print(
        f"Questions: {summary.n_questions} "
        f"(avec réponse: {summary.n_answerable}, sans réponse: {summary.n_no_answer})"
    )
    print(f"Hit@{args.k}: {summary.hit_rate if summary.hit_rate is not None else float('nan'):.3f}")
    print(f"MRR@{args.k}: {summary.mrr if summary.mrr is not None else float('nan'):.3f}")
    print(f"No-answer rejection: {summary.no_answer_rejection}")
    print("--- Métriques RAG (inspirées de RAGAS) ---")
    print(f"Context Precision: {summary.context_precision}")
    print(f"Context Recall:    {summary.context_recall}")
    print(f"Answer Relevancy:  {summary.answer_relevancy}")
    print(f"Faithfulness:      {summary.faithfulness} (repli lexical déterministe)")
    print("--- Détail ---")
    for score in scores:
        print(_format(score))

    if args.output:
        rapport = {
            "provider": provider.model_name,
            "k": args.k,
            "rerank": args.rerank,
            "generate": generate,
            "summary": summary.as_dict(),
            "questions": [vars(score) for score in scores],
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(rapport, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"Rapport écrit dans {args.output}")


if __name__ == "__main__":
    main()
