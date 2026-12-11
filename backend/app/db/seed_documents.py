"""Seed idempotent des documents de démonstration (après ``make db-seed``)."""

import asyncio
import hashlib
import json
from io import BytesIO
from pathlib import Path

from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models import Document, Institution, Program, User
from app.models.enums import DocumentType
from app.services import documents as document_service
from app.services.storage import FileStorage, get_storage

SAMPLE_DIR = Path(__file__).resolve().parents[2] / "sample_docs"
MANIFEST = SAMPLE_DIR / "manifest.json"
ADMIN_EMAIL = "admin@smartcampus.tn"


def _upload(path: Path) -> UploadFile:
    return UploadFile(filename=path.name, file=BytesIO(path.read_bytes()))


def seed_documents(session: Session, storage: FileStorage | None = None) -> dict[str, int]:
    """Insère le manifeste sans modifier les documents ou fichiers existants."""
    admin = session.scalar(select(User).where(User.email == ADMIN_EMAIL))
    if admin is None:
        raise RuntimeError("Données de base absentes : exécutez d'abord `make db-seed`.")
    storage = storage or get_storage()
    entries = json.loads(MANIFEST.read_text(encoding="utf-8"))
    created = {"documents": 0, "published": 0, "drafts": 0}
    families: dict[tuple[str, str], Document] = {}
    for entry in sorted(
        entries, key=lambda item: (item["institution"], item["family"], item["version"])
    ):
        institution = session.scalar(
            select(Institution).where(Institution.code == entry["institution"])
        )
        if institution is None:
            raise RuntimeError("Données de base absentes : exécutez d'abord `make db-seed`.")
        path = SAMPLE_DIR / entry["file"]
        checksum = hashlib.sha256(path.read_bytes()).hexdigest()
        existing = session.scalar(
            select(Document).where(
                Document.institution_id == institution.id, Document.checksum == checksum
            )
        )
        key = (entry["institution"], entry["family"])
        if existing is not None:
            if entry["version"] == 1:
                families[key] = existing
            continue
        program_id = None
        if entry["program"]:
            program = session.scalar(
                select(Program).where(
                    Program.institution_id == institution.id, Program.name == entry["program"]
                )
            )
            if program is None:
                raise RuntimeError(
                    f"Formation inconnue : {entry['program']} ({entry['institution']})"
                )
            program_id = program.id
        if entry["version"] == 1:
            document = asyncio.run(
                document_service.create_document(
                    session,
                    admin,
                    storage,
                    _upload(path),
                    entry["title"],
                    DocumentType(entry["doc_type"]),
                    institution.code,
                    program_id,
                )
            )
            families[key] = document
        else:
            source = families.get(key)
            if source is None:
                raise RuntimeError(f"Version 1 introuvable pour la famille {entry['family']}")
            document = asyncio.run(
                document_service.create_version(
                    session, admin, storage, source.id, _upload(path), None
                )
            )
        created["documents"] += 1
        draft = key == ("IIT", "iit-conditions-admission") and entry["version"] == 2
        if draft:
            created["drafts"] += 1
        else:
            document_service.publish_document(session, admin, document.id)
            created["published"] += 1
    return created


def main() -> None:
    with SessionLocal() as session:
        try:
            created = seed_documents(session)
        except RuntimeError as exc:
            print(exc)
            return
    print("Documents de démonstration insérés (0 = déjà présents) :")
    for kind, count in created.items():
        print(f"  {kind:<15} +{count}")


if __name__ == "__main__":
    main()
