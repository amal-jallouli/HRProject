"""Contraintes PostgreSQL des versions et publications de documents."""

import uuid

import pytest
from app.models import Document
from app.models.enums import DocumentType, PublicationStatus
from sqlalchemy.exc import IntegrityError


def make_document(iit, family_id: uuid.UUID | None = None, **kwargs) -> Document:
    return Document(
        institution_id=iit.id,
        family_id=family_id or uuid.uuid4(),
        title="Document de test",
        doc_type=DocumentType.brochure,
        **kwargs,
    )


def test_family_version_must_be_unique(db, iit) -> None:
    family_id = uuid.uuid4()
    db.add(make_document(iit, family_id, version=1))
    db.commit()

    db.add(make_document(iit, family_id, version=1))
    with pytest.raises(IntegrityError):
        db.commit()


def test_only_one_published_version_per_family(db, iit) -> None:
    family_id = uuid.uuid4()
    db.add(make_document(iit, family_id, version=1, publication_status=PublicationStatus.published))
    db.commit()

    db.add(make_document(iit, family_id, version=2, publication_status=PublicationStatus.published))
    with pytest.raises(IntegrityError):
        db.commit()


def test_published_and_archived_versions_can_share_a_family(db, iit) -> None:
    family_id = uuid.uuid4()
    db.add(make_document(iit, family_id, version=1, publication_status=PublicationStatus.published))
    db.add(make_document(iit, family_id, version=2, publication_status=PublicationStatus.archived))
    db.commit()


def test_different_families_can_each_have_a_published_version(db, iit) -> None:
    db.add(make_document(iit, version=1, publication_status=PublicationStatus.published))
    db.add(make_document(iit, version=1, publication_status=PublicationStatus.published))
    db.commit()


def test_version_must_be_positive(db, iit) -> None:
    db.add(make_document(iit, version=0))

    with pytest.raises(IntegrityError):
        db.commit()


def test_size_bytes_cannot_be_negative(db, iit) -> None:
    db.add(make_document(iit, size_bytes=-1))

    with pytest.raises(IntegrityError):
        db.commit()


def test_storage_key_must_be_unique(db, iit) -> None:
    db.add(make_document(iit, storage_key="documents/family/v1-file.pdf"))
    db.commit()

    db.add(make_document(iit, storage_key="documents/family/v1-file.pdf"))
    with pytest.raises(IntegrityError):
        db.commit()
