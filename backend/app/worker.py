"""Worker de synchronisation : `python -m app.worker [--once] [--poll 5]`.

Il consulte régulièrement la table `document_changes` et met à jour la base vectorielle.
Le modèle d'embeddings est chargé une seule fois. Arrêt propre avec Ctrl+C.
"""

import argparse
import logging
import signal
import threading

from app.core.config import settings
from app.db.session import SessionLocal
from app.services import sync
from app.services.embeddings import get_embedding_provider
from app.services.storage import get_storage

logger = logging.getLogger("smartcampus.worker")


def run_cycle(storage, provider, *, limit: int = 100) -> int:
    """Un passage : traite les changements prêts. Retourne le nombre de traitements."""
    with SessionLocal() as db:
        outcomes = sync.run_once(db, storage, provider, limit=limit)
    for outcome in outcomes:
        logger.info(
            "Changement %s : %s (%s)%s",
            outcome.change_id,
            outcome.action,
            outcome.status.value,
            f" - {outcome.message}" if outcome.message else "",
        )
    return len(outcomes)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Synchronise les documents avec la base vectorielle."
    )
    parser.add_argument("--once", action="store_true", help="un seul passage puis arrêt")
    parser.add_argument(
        "--poll",
        type=float,
        default=settings.SYNC_POLL_SECONDS,
        help="secondes entre deux passages",
    )
    parser.add_argument(
        "--enqueue-missing",
        action="store_true",
        help="ajoute d'abord les documents dont l'état vectoriel est en retard",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if args.enqueue_missing:
        with SessionLocal() as db:
            logger.info("%d document(s) ajouté(s) à la file.", sync.enqueue_unsynchronised(db))

    storage = get_storage()
    provider = get_embedding_provider()
    stop = threading.Event()
    for name in ("SIGINT", "SIGTERM"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: stop.set())

    logger.info("Worker de synchronisation démarré.")
    while not stop.is_set():
        try:
            done = run_cycle(storage, provider)
        except Exception:  # noqa: BLE001 - base momentanément injoignable : on réessaie
            logger.exception("Passage interrompu, nouvelle tentative au prochain cycle.")
            done = 0
        if args.once:
            break
        if not done:
            stop.wait(args.poll)
    logger.info("Worker arrêté.")


if __name__ == "__main__":
    main()
