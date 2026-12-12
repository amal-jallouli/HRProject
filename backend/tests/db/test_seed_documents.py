"""Vérifie le seed idempotent des documents de démonstration."""

from pathlib import Path

import pytest
from app.db import seed
from app.db.seed_documents import seed_documents
from app.models import Document, Program
from app.models.enums import PublicationStatus
from app.services.storage import LocalFileStorage
from sqlalchemy import delete, func, select


@pytest.fixture(autouse=True)
def empty_documents(db) -> None:
    """Isole le seed des documents présents dans la base de développement."""
    db.execute(delete(Document))
    db.flush()


def test_seed_documents_creates_manifest_and_is_idempotent(db, tmp_path: Path) -> None:
    seed.seed(db)
    storage = LocalFileStorage(tmp_path)

    created = seed_documents(db, storage)

    assert created == {"documents": 16, "published": 15, "drafts": 1}
    assert db.scalar(select(func.count()).select_from(Document)) == 16
    draft = db.scalar(
        select(Document).where(
            Document.title == "Conditions d'admission 2026-2027 - IIT", Document.version == 2
        )
    )
    assert draft.publication_status == PublicationStatus.draft
    assert (
        db.scalar(
            select(func.count())
            .select_from(Document)
            .where(Document.publication_status == PublicationStatus.published)
        )
        == 15
    )
    fiche_programs = db.scalars(
        select(Program.name)
        .join(Document, Document.program_id == Program.id)
        .where(Document.title.like("Fiche formation%"))
    ).all()
    assert set(fiche_programs) == {
        "Licence en Informatique - Génie Logiciel et Systèmes Intelligents",
        "Master of Business Administration (MBA)",
    }
    published_by_family = db.execute(
        select(Document.family_id, func.count())
        .where(Document.publication_status == PublicationStatus.published)
        .group_by(Document.family_id)
    ).all()
    assert all(count == 1 for _, count in published_by_family)
    assert seed_documents(db, storage) == {"documents": 0, "published": 0, "drafts": 0}
