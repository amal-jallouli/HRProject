"""Indexe les documents stockés : `python -m app.db.index_documents [--force]`."""

import argparse

from app.db.session import SessionLocal
from app.models import Document
from app.models.enums import PublicationStatus
from app.services.embeddings import get_embedding_provider
from app.services.indexing import DocumentNotIndexable, IndexingError, index_document
from app.services.storage import get_storage


def index_all(
    db,
    storage,
    provider,
    *,
    force: bool = False,
    only_published: bool = False,
    problems: list[str] | None = None,
) -> dict[str, int]:
    """Indexe tous les documents qui ont un fichier. `problems` reçoit un message par souci."""
    query = db.query(Document).filter(Document.storage_key.is_not(None))
    if only_published:
        query = query.filter(Document.publication_status == PublicationStatus.published)
    else:
        query = query.filter(Document.publication_status != PublicationStatus.archived)
    counts = {"indexed": 0, "skipped": 0, "failed": 0, "chunks": 0}
    for document in query.order_by(Document.title, Document.version):
        label = f"{document.title} (v{document.version})"
        try:
            result = index_document(db, document, storage, provider, force=force)
        except (IndexingError, DocumentNotIndexable) as exc:
            counts["failed"] += 1
            if problems is not None:
                problems.append(f"{label} : {exc}")
            continue
        counts[result.status] += 1
        counts["chunks"] += result.chunks
        if problems is not None and result.warnings:
            problems.append(f"{label} : {' '.join(result.warnings)}")
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description="Indexe les documents pour la recherche RAG.")
    parser.add_argument("--force", action="store_true", help="réindexe même si déjà à jour")
    parser.add_argument("--only-published", action="store_true", help="seulement les publiés")
    args = parser.parse_args()
    problems: list[str] = []
    with SessionLocal() as db:
        counts = index_all(
            db,
            get_storage(),
            get_embedding_provider(),
            force=args.force,
            only_published=args.only_published,
            problems=problems,
        )
    print("Indexation des documents (skipped = déjà à jour) :")
    for name, count in counts.items():
        print(f"  {name:<10} {count}")
    if problems:
        print("\nÀ vérifier :")
        for problem in problems:
            print(f"  - {problem}")


if __name__ == "__main__":
    main()
