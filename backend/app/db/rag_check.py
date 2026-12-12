"""Contrôle humain de la recherche : ``python -m app.db.rag_check "question" [--institution IIT]``.

Affiche les meilleurs passages (vue publique : documents publiés uniquement), avec leur source.
"""

import argparse
import sys

from app.db.session import SessionLocal
from app.services.embeddings import get_embedding_provider
from app.services.retrieval import RetrievedChunk, search_chunks


def run_check(
    db, provider, query: str, *, k: int = 3, institution_code: str | None = None
) -> list[RetrievedChunk]:
    return search_chunks(db, provider, query, k=k, institution_code=institution_code)


def format_result(rank: int, result: RetrievedChunk) -> str:
    pages = ""
    if result.page_start:
        pages = f", p. {result.page_start}"
        if result.page_end and result.page_end != result.page_start:
            pages += f"-{result.page_end}"
    excerpt = " ".join(result.content.split())[:150]
    return (
        f"{rank}. [{result.score:.3f}] {result.document_title} (v{result.version}, "
        f"{result.institution_code})\n"
        f"   Section : {result.section_title or '-'}{pages}\n"
        f"   {excerpt}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Teste la recherche vectorielle.")
    parser.add_argument("query", help="la question à poser, entre guillemets")
    parser.add_argument("--k", type=int, default=3, help="nombre de passages (défaut 3)")
    parser.add_argument("--institution", help="IIT ou ISB (optionnel)")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    with SessionLocal() as db:
        results = run_check(
            db,
            get_embedding_provider(),
            args.query,
            k=args.k,
            institution_code=args.institution,
        )
    if not results:
        print("Aucun passage trouvé (documents non indexés ? lancez make db-index-docs).")
    for rank, result in enumerate(results, 1):
        print(format_result(rank, result))


if __name__ == "__main__":
    main()
