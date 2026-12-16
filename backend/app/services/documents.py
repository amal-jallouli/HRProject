"""Règles métier des documents, versions, publications et fichiers associés."""

import hashlib
import logging
import re
import uuid
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from urllib.parse import quote

from fastapi import HTTPException, UploadFile
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from app.core.config import settings
from app.models import Document, Institution, Program, User
from app.models.enums import DocumentStatus, DocumentType, PublicationStatus, UserRole
from app.schemas.documents import DocumentUpdate
from app.services.storage import FileStorage, build_document_key

logger = logging.getLogger(__name__)
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def _error(code: int, message: str) -> HTTPException:
    return HTTPException(code, message)


def _scope(user: User, institution_id: uuid.UUID) -> None:
    if user.role == UserRole.academic and user.institution_id != institution_id:
        raise _error(403, "Ce document appartient à une autre institution")


def _document(db: Session, user: User, document_id: uuid.UUID) -> Document:
    document = db.get(Document, document_id)
    if document is None:
        raise _error(404, "Document introuvable")
    _scope(user, document.institution_id)
    return document


def _program(
    db: Session, institution_id: uuid.UUID, program_id: uuid.UUID | None
) -> uuid.UUID | None:
    if program_id is None:
        return None
    program = db.get(Program, program_id)
    if program is None or program.institution_id != institution_id:
        raise _error(422, "La formation doit exister et appartenir à la même institution")
    return program.id


def _institution(db: Session, user: User, code: str | None) -> Institution:
    if user.role == UserRole.academic:
        institution = db.get(Institution, user.institution_id) if user.institution_id else None
        if institution is None:
            raise _error(403, "Aucune institution n'est associée à ce responsable")
        if code and code.upper() != institution.code:
            raise _error(403, "Vous ne gérez pas cette institution")
        return institution
    if not code:
        raise _error(422, "institution_code est obligatoire")
    institution = db.scalar(select(Institution).where(Institution.code == code.upper()))
    if institution is None:
        raise _error(404, "Institution introuvable")
    return institution


@dataclass(frozen=True)
class StoredUpload:
    key: str
    checksum: str
    size_bytes: int
    original_filename: str
    content_type: str


async def store_pdf_upload(
    upload: UploadFile,
    storage: FileStorage,
    family_id: uuid.UUID,
    version: int,
    build_key: Callable[[str], str] | None = None,
    images: bool = False,
) -> StoredUpload:
    """Vérifie et enregistre un PDF ou DOCX.

    `build_key(extension)` change l'emplacement ; `images` accepte aussi les photos JPG et PNG.
    """
    maximum = settings.DOCUMENT_MAX_SIZE_MB * 1024 * 1024
    chunks: list[bytes] = []
    digest = hashlib.sha256()
    size = 0
    prefix = b""
    while chunk := await upload.read(64 * 1024):
        size += len(chunk)
        if size > maximum:
            raise _error(413, "Le fichier dépasse la taille maximale autorisée")
        prefix += chunk[: max(0, 5 - len(prefix))]
        digest.update(chunk)
        chunks.append(chunk)
    if not size:
        raise _error(422, "Le fichier ne peut pas être vide")
    content = b"".join(chunks)
    if prefix == b"%PDF-":
        content_type, extension = "application/pdf", ".pdf"
    elif content.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(BytesIO(content)) as archive:
                names = set(archive.namelist())
                total = sum(info.file_size for info in archive.infolist())
                if len(names) > 2000 or total > 100 * 1024 * 1024:
                    raise ValueError
                if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                    raise ValueError
        except (OSError, ValueError, zipfile.BadZipFile):
            raise _error(415, "Le fichier doit être un PDF ou DOCX valide") from None
        content_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        extension = ".docx"
    elif images and content.startswith(b"\xff\xd8\xff"):
        content_type, extension = "image/jpeg", ".jpg"
    elif images and content.startswith(b"\x89PNG\r\n\x1a\n"):
        content_type, extension = "image/png", ".png"
    else:
        formats = "PDF, DOCX, JPG ou PNG" if images else "PDF ou DOCX"
        raise _error(415, f"Le fichier doit être un {formats} valide")
    key = build_key(extension) if build_key else build_document_key(family_id, version, extension)
    storage.save(key, chunks)
    filename = (
        _CONTROL_CHARS.sub("", Path(upload.filename or "document.pdf").name)
        .replace('"', "_")
        .strip()
    )
    return StoredUpload(key, digest.hexdigest(), size, (filename or "document")[:255], content_type)


def _remove(storage: FileStorage, key: str | None) -> None:
    if key:
        try:
            storage.delete(key)
        except Exception:  # noqa: BLE001
            logger.exception("Impossible de supprimer le fichier %s", key)


def content_disposition(filename: str | None) -> str:
    """Construit un en-tête RFC 6266 sûr, y compris pour les noms Unicode."""
    original = filename or "document.pdf"
    fallback = "".join(
        char if char.isascii() and char not in '"\\\r\n' else "_" for char in original
    )
    fallback = fallback.strip() or "document.pdf"
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(original, safe='')}"


def _commit(db: Session, storage: FileStorage, key: str, message: str) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        _remove(storage, key)
        raise _error(409, message) from None
    except Exception:
        db.rollback()
        _remove(storage, key)
        raise


async def create_document(
    db: Session,
    user: User,
    storage: FileStorage,
    upload: UploadFile,
    title: str,
    doc_type: DocumentType,
    institution_code: str | None,
    program_id: uuid.UUID | None,
) -> Document:
    institution = _institution(db, user, institution_code)
    program_id = _program(db, institution.id, program_id)
    family_id = uuid.uuid4()
    stored = await store_pdf_upload(upload, storage, family_id, 1)
    try:
        document = Document(
            family_id=family_id,
            version=1,
            institution_id=institution.id,
            program_id=program_id,
            title=title,
            doc_type=doc_type,
            created_by=user.id,
            storage_key=stored.key,
            checksum=stored.checksum,
            original_filename=stored.original_filename,
            content_type=stored.content_type,
            size_bytes=stored.size_bytes,
        )
        db.add(document)
        _commit(db, storage, stored.key, "Cette version de document existe déjà")
        db.refresh(document)
        return document
    except Exception:
        _remove(storage, stored.key)
        raise


def list_documents(
    db: Session,
    user: User,
    q: str | None,
    doc_type: DocumentType | None,
    institution: str | None,
    program_id: uuid.UUID | None,
    publication_status: PublicationStatus | None,
    latest_only: bool | None,
    offset: int,
    size: int,
) -> tuple[list[Document], int]:
    if latest_only is None:
        latest_only = publication_status is None
    clauses = []
    if q:
        escaped = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        clauses.append(Document.title.ilike(f"%{escaped}%", escape="\\"))
    if doc_type:
        clauses.append(Document.doc_type == doc_type)
    if institution:
        clauses.append(Institution.code == institution.upper())
    if program_id:
        clauses.append(Document.program_id == program_id)
    if publication_status:
        clauses.append(Document.publication_status == publication_status)
    if user.role == UserRole.academic:
        clauses.append(Document.institution_id == user.institution_id)
    stmt = select(Document).join(Institution).where(*clauses)
    if latest_only:
        newer = aliased(Document)
        stmt = stmt.where(
            ~select(newer.id)
            .where(newer.family_id == Document.family_id, newer.version > Document.version)
            .exists()
        )
    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    return list(
        db.scalars(
            stmt.order_by(Document.updated_at.desc(), Document.id).offset(offset).limit(size)
        )
    ), total


def get_document(db: Session, user: User, document_id: uuid.UUID) -> Document:
    return _document(db, user, document_id)


def update_document(
    db: Session, user: User, document_id: uuid.UUID, data: DocumentUpdate
) -> Document:
    document = _document(db, user, document_id)
    if document.publication_status == PublicationStatus.archived:
        raise _error(409, "Une version archivée ne peut pas être modifiée")
    changes = data.model_dump(exclude_unset=True)
    if "program_id" in changes:
        changes["program_id"] = _program(db, document.institution_id, changes["program_id"])
    for field, value in changes.items():
        setattr(document, field, value)
    document.updated_at = datetime.now(UTC)
    db.commit()
    db.refresh(document)
    return document


def list_versions(db: Session, user: User, document_id: uuid.UUID) -> list[Document]:
    document = _document(db, user, document_id)
    return list(
        db.scalars(
            select(Document)
            .where(Document.family_id == document.family_id)
            .order_by(Document.version.desc())
        )
    )


async def create_version(
    db: Session,
    user: User,
    storage: FileStorage,
    document_id: uuid.UUID,
    upload: UploadFile,
    change_note: str | None,
) -> Document:
    source = _document(db, user, document_id)
    version = (
        db.scalar(select(func.max(Document.version)).where(Document.family_id == source.family_id))
        or 0
    ) + 1
    stored = await store_pdf_upload(upload, storage, source.family_id, version)
    try:
        existing = db.scalar(
            select(Document.version).where(
                Document.family_id == source.family_id, Document.checksum == stored.checksum
            )
        )
        if existing is not None:
            raise _error(409, f"Ce fichier correspond déjà à la version {existing}")
        document = Document(
            family_id=source.family_id,
            version=version,
            institution_id=source.institution_id,
            program_id=source.program_id,
            title=source.title,
            doc_type=source.doc_type,
            change_note=change_note,
            created_by=user.id,
            storage_key=stored.key,
            checksum=stored.checksum,
            original_filename=stored.original_filename,
            content_type=stored.content_type,
            size_bytes=stored.size_bytes,
        )
        db.add(document)
        _commit(db, storage, stored.key, "Une version concurrente a déjà été créée")
        db.refresh(document)
        return document
    except Exception:
        _remove(storage, stored.key)
        raise


def publish_document(db: Session, user: User, document_id: uuid.UUID) -> Document:
    document = _document(db, user, document_id)
    if document.publication_status == PublicationStatus.published:
        raise _error(409, "Cette version est déjà publiée")
    if not document.storage_key:
        raise _error(409, "Cette version ne possède pas de fichier stocké")
    current = db.scalar(
        select(Document).where(
            Document.family_id == document.family_id,
            Document.publication_status == PublicationStatus.published,
        )
    )
    if current:
        current.publication_status = PublicationStatus.archived
        if current.status == DocumentStatus.indexed:
            current.status = DocumentStatus.outdated
        db.flush()
    document.publication_status = PublicationStatus.published
    document.published_at = datetime.now(UTC)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise _error(409, "Une autre version est déjà publiée") from None
    db.refresh(document)
    return document


def archive_document(db: Session, user: User, document_id: uuid.UUID) -> Document:
    document = _document(db, user, document_id)
    if document.publication_status != PublicationStatus.published:
        raise _error(409, "Seule une version publiée peut être retirée")
    document.publication_status = PublicationStatus.archived
    if document.status == DocumentStatus.indexed:
        document.status = DocumentStatus.outdated
    db.commit()
    db.refresh(document)
    return document


def delete_document(db: Session, user: User, storage: FileStorage, document_id: uuid.UUID) -> None:
    document = _document(db, user, document_id)
    if document.publication_status != PublicationStatus.draft:
        raise _error(409, "Seule une version brouillon peut être supprimée")
    key = document.storage_key
    db.delete(document)
    db.commit()
    _remove(storage, key)


def file_for_document(
    db: Session, user: User, storage: FileStorage, document_id: uuid.UUID
) -> tuple[Document, Iterable[bytes]]:
    document = _document(db, user, document_id)
    if not document.storage_key or not storage.exists(document.storage_key):
        logger.error("Fichier introuvable pour le document %s", document.id)
        raise _error(404, "Fichier du document introuvable")

    def stream() -> Iterable[bytes]:
        with storage.open(document.storage_key) as file:
            while chunk := file.read(64 * 1024):
                yield chunk

    return document, stream()
