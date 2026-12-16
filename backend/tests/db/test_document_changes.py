"""SA-48 : le déclencheur PostgreSQL enregistre chaque changement de document."""

import uuid

import pytest
from app.models import Document, DocumentChange
from app.models.document_changes import DocumentChangeType
from app.models.enums import DocumentStatus, DocumentType, JobStatus, PublicationStatus
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError


@pytest.fixture
def make_doc(db, iit, tag):
    def _make(**kwargs) -> Document:
        document = Document(
            family_id=kwargs.pop("family_id", uuid.uuid4()),
            version=kwargs.pop("version", 1),
            institution_id=iit.id,
            title=kwargs.pop("title", f"Guide {tag}"),
            doc_type=kwargs.pop("doc_type", DocumentType.brochure),
            storage_key=kwargs.pop("storage_key", f"documents/{uuid.uuid4().hex}.pdf"),
            **kwargs,
        )
        db.add(document)
        db.commit()
        return document

    return _make


def changes_of(db, document_id) -> list[DocumentChange]:
    db.expire_all()
    query = select(DocumentChange).where(DocumentChange.document_id == document_id)
    return list(db.scalars(query.order_by(DocumentChange.seq)))


def test_creating_a_document_logs_a_created_change(db, make_doc, tag):
    document = make_doc()
    (change,) = changes_of(db, document.id)
    assert change.change_type == DocumentChangeType.created
    assert change.family_id == document.family_id and change.version == 1
    assert change.title == f"Guide {tag}" and change.changed_fields is None


def test_new_change_is_pending_with_no_attempt(db, make_doc):
    (change,) = changes_of(db, make_doc().id)
    assert change.status == JobStatus.pending and change.attempts == 0
    assert change.started_at is None and change.finished_at is None
    assert change.error_message is None and change.next_attempt_at is not None


def test_changing_the_title_logs_an_updated_change_with_the_field(db, make_doc):
    document = make_doc()
    document.title = "Nouveau titre"
    db.commit()
    created, updated = changes_of(db, document.id)
    assert updated.change_type == DocumentChangeType.updated
    assert updated.changed_fields == ["title"] and updated.title == "Nouveau titre"


def test_every_watched_column_is_reported_when_several_change_at_once(db, make_doc, make_program):
    program = make_program("Prog")
    document = make_doc()
    document.title = "Autre"
    document.checksum = "a" * 64
    document.storage_key = f"documents/{uuid.uuid4().hex}.pdf"
    document.content_type = "application/pdf"
    document.doc_type = DocumentType.faq
    document.program_id = program.id
    db.commit()
    # L'ORM peut répartir les colonnes sur plusieurs UPDATE : on réunit tous les champs notés.
    updates = changes_of(db, document.id)[1:]
    assert all(c.change_type == DocumentChangeType.updated for c in updates)
    fields = {field for change in updates for field in change.changed_fields}
    assert fields == {
        "title",
        "checksum",
        "storage_key",
        "content_type",
        "doc_type",
        "program_id",
    }


def test_publication_status_change_is_logged(db, make_doc):
    document = make_doc()
    document.publication_status = PublicationStatus.published
    db.commit()
    assert changes_of(db, document.id)[-1].changed_fields == ["publication_status"]


@pytest.mark.parametrize(
    "column,value",
    [
        ("status", DocumentStatus.indexed),
        ("change_note", "relecture"),
        ("original_filename", "autre.pdf"),
        ("size_bytes", 123),
        ("source_url", "https://exemple.test"),
    ],
)
def test_unwatched_columns_do_not_log_a_change(db, make_doc, column, value):
    document = make_doc()
    setattr(document, column, value)
    db.commit()
    assert len(changes_of(db, document.id)) == 1  # seulement « created »


def test_indexing_state_updates_do_not_create_a_loop(db, make_doc):
    document = make_doc()
    for state in (
        DocumentStatus.indexed,
        DocumentStatus.outdated,
        DocumentStatus.indexed,
    ):
        document.status = state
        db.commit()
    assert len(changes_of(db, document.id)) == 1


def test_setting_a_value_to_itself_logs_nothing(db, make_doc):
    document = make_doc(title="Même titre")
    document.title = "Même titre"
    db.commit()
    assert len(changes_of(db, document.id)) == 1


def test_deleting_a_document_logs_a_deleted_change_that_survives(db, make_doc, tag):
    document = make_doc(version=3)
    document_id, family_id = document.id, document.family_id
    db.delete(document)
    db.commit()
    assert db.get(Document, document_id) is None
    created, deleted = changes_of(db, document_id)
    assert deleted.change_type == DocumentChangeType.deleted
    assert deleted.family_id == family_id and deleted.version == 3
    assert deleted.title == f"Guide {tag}"


def test_changes_are_ordered_by_a_strictly_increasing_sequence(db, make_doc):
    first, second = make_doc(), make_doc()
    first.title = "Modifié"
    db.commit()
    rows = db.scalars(
        select(DocumentChange)
        .where(DocumentChange.document_id.in_([first.id, second.id]))
        .order_by(DocumentChange.seq)
    ).all()
    assert [r.change_type.value for r in rows] == ["created", "created", "updated"]
    sequence = [r.seq for r in rows]
    assert sequence == sorted(set(sequence))


def test_a_rolled_back_document_change_leaves_no_trace(db, make_doc):
    document = make_doc()
    nested = db.begin_nested()
    document.title = "Annulé"
    db.flush()
    nested.rollback()
    db.expire_all()
    assert len(changes_of(db, document.id)) == 1


def test_a_rolled_back_creation_leaves_no_change(db, iit):
    family = uuid.uuid4()
    nested = db.begin_nested()
    db.add(
        Document(
            family_id=family,
            version=1,
            institution_id=iit.id,
            title="Annulé",
            doc_type=DocumentType.faq,
        )
    )
    db.flush()
    nested.rollback()
    count = db.scalar(
        text("SELECT count(*) FROM document_changes WHERE family_id = :f"),
        {"f": family},
    )
    assert count == 0


def test_attempts_cannot_be_negative(db, make_doc):
    (change,) = changes_of(db, make_doc().id)
    change.attempts = -1
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


def test_deleting_all_documents_logs_one_deleted_change_each(db, make_doc):
    ids = [make_doc().id for _ in range(3)]
    db.execute(delete(Document).where(Document.id.in_(ids)))
    db.commit()
    for document_id in ids:
        assert [c.change_type.value for c in changes_of(db, document_id)] == [
            "created",
            "deleted",
        ]
