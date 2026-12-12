"""SA-41 : gestion privée, versions et fichiers de documents."""

import hashlib
import uuid
import zipfile
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote

import pytest
from app.main import app
from app.models import Document
from app.models.enums import DocumentStatus, DocumentType, PublicationStatus, UserRole
from app.services import documents as service
from app.services.storage import LocalFileStorage, build_document_key, get_storage

URL = "/api/v1/documents"
ZERO_ID = "00000000-0000-0000-0000-000000000000"


# --------------------------------------------------------------------------- helpers
@pytest.fixture
def storage(tmp_path: Path):
    backend = LocalFileStorage(tmp_path)
    app.dependency_overrides[get_storage] = lambda: backend
    yield backend
    app.dependency_overrides.pop(get_storage, None)


def make_pdf(text="x") -> bytes:
    return f"%PDF-1.4\\n{text}\\n%%EOF".encode()


def stored_files(storage: LocalFileStorage) -> list[Path]:
    """Retourne tous les fichiers réellement écrits par le stockage de test."""
    if not storage.base_dir.exists():
        return []
    return [path for path in storage.base_dir.rglob("*") if path.is_file()]


def upload(client, headers, content=None, filename="document.pdf", **data):
    return client.post(
        URL,
        headers=headers,
        data={"title": "Guide", "doc_type": "brochure", **data},
        files={
            "file": (
                filename,
                make_pdf() if content is None else content,
                "application/pdf",
            )
        },
    )


def new_version(client, headers, document_id, content=None, filename="v.pdf", **data):
    return client.post(
        f"{URL}/{document_id}/versions",
        headers=headers,
        data=data,
        files={"file": (filename, make_pdf("v") if content is None else content)},
    )


def ids(response) -> list[str]:
    return [item["id"] for item in response.json()["items"]]


@pytest.fixture
def make_document(db, storage, iit, tag):
    """Crée directement en base (et dans le stockage) une version de document."""

    def _make(
        *,
        institution=None,
        family_id=None,
        version=1,
        status=PublicationStatus.draft,
        indexed=False,
        title=None,
        doc_type=DocumentType.brochure,
        program=None,
        with_file=True,
        updated_at=None,
    ) -> Document:
        family_id = family_id or uuid.uuid4()
        content = make_pdf(f"{family_id}-{version}")
        key = None
        if with_file:
            key = build_document_key(family_id, version)
            storage.save(key, [content])
        document = Document(
            family_id=family_id,
            version=version,
            institution_id=(institution or iit).id,
            program_id=program.id if program else None,
            title=title or f"Guide {tag}",
            doc_type=doc_type,
            publication_status=status,
            status=DocumentStatus.indexed if indexed else DocumentStatus.draft,
            published_at=datetime.now(UTC) if status == PublicationStatus.published else None,
            storage_key=key,
            checksum=hashlib.sha256(content).hexdigest() if with_file else None,
            size_bytes=len(content) if with_file else None,
            original_filename="document.pdf",
            content_type="application/pdf" if with_file else None,
        )
        if updated_at is not None:
            document.updated_at = updated_at
        db.add(document)
        db.commit()
        return document

    return _make


# ---------------------------------------------------------------------------- CREATE
def test_create_returns_v1_draft_with_institution_object(
    client, storage, academic_iit, auth_headers, db
):
    content = make_pdf("premier")
    response = upload(client, auth_headers(academic_iit), content)
    assert response.status_code == 201
    body = response.json()
    document = db.get(Document, uuid.UUID(body["id"]))
    assert body["version"] == 1
    assert body["publication_status"] == "draft" and body["status"] == "draft"
    assert body["family_id"] and body["institution"]["code"] == "IIT"
    assert body["created_by"] == str(academic_iit.id)
    assert body["checksum"] == hashlib.sha256(content).hexdigest()
    assert body["size_bytes"] == len(content) and body["content_type"] == "application/pdf"
    assert storage.exists(document.storage_key)
    assert "storage_key" not in response.text


def test_create_with_program_of_same_institution(
    client, storage, academic_iit, auth_headers, make_program
):
    program = make_program("Prog")
    response = upload(client, auth_headers(academic_iit), program_id=str(program.id))
    assert response.status_code == 201
    assert response.json()["program_id"] == str(program.id)


def test_create_unknown_program_returns_422_and_leaves_no_file(
    client, storage, academic_iit, auth_headers, db
):
    before = db.query(Document).count()
    response = upload(client, auth_headers(academic_iit), program_id=ZERO_ID)
    assert response.status_code == 422
    assert stored_files(storage) == []
    assert db.query(Document).count() == before


def test_create_program_of_other_institution_returns_422_and_leaves_no_file(
    client, storage, academic_iit, auth_headers, make_program, isb, db
):
    other_program = make_program("Autre", isb)
    before = db.query(Document).count()
    response = upload(client, auth_headers(academic_iit), program_id=str(other_program.id))
    assert response.status_code == 422
    assert stored_files(storage) == []
    assert db.query(Document).count() == before


@pytest.mark.parametrize(
    "data",
    [{}, {"title": "Guide"}, {"doc_type": "brochure"}],
    ids=["nothing", "no-doc-type", "no-title"],
)
def test_create_missing_fields_returns_422(client, storage, academic_iit, auth_headers, data):
    response = client.post(
        URL,
        headers=auth_headers(academic_iit),
        data=data,
        files={"file": ("x.pdf", make_pdf())},
    )
    assert response.status_code == 422
    assert stored_files(storage) == []


def test_create_without_file_returns_422(client, storage, academic_iit, auth_headers):
    response = client.post(
        URL,
        headers=auth_headers(academic_iit),
        data={"title": "Guide", "doc_type": "faq"},
    )
    assert response.status_code == 422


def test_create_title_too_short_returns_422(client, storage, academic_iit, auth_headers):
    response = upload(client, auth_headers(academic_iit), title="A")
    assert response.status_code == 422
    assert stored_files(storage) == []


def test_create_invalid_doc_type_returns_422(client, storage, academic_iit, auth_headers):
    response = upload(client, auth_headers(academic_iit), doc_type="unknown")
    assert response.status_code == 422
    assert stored_files(storage) == []


def test_admin_must_provide_institution_code(client, storage, admin, auth_headers, iit, isb):
    headers = auth_headers(admin)
    assert upload(client, headers).status_code == 422
    assert upload(client, headers, institution_code="XXX").status_code == 404
    assert stored_files(storage) == []
    response = upload(client, headers, institution_code="isb")  # insensible à la casse
    assert response.status_code == 201 and response.json()["institution"]["code"] == "ISB"


def test_academic_cannot_create_for_other_institution(
    client, storage, academic_iit, auth_headers, isb
):
    response = upload(client, auth_headers(academic_iit), institution_code="ISB")
    assert response.status_code == 403
    assert stored_files(storage) == []


# --------------------------------------------------------------------------- UPLOAD
def test_non_pdf_content_returns_415(client, storage, academic_iit, auth_headers):
    response = upload(client, auth_headers(academic_iit), b"not a pdf", "fake.pdf")
    assert response.status_code == 415
    assert stored_files(storage) == []


def test_pdf_content_with_txt_name_is_accepted(client, storage, academic_iit, auth_headers):
    response = upload(client, auth_headers(academic_iit), make_pdf(), "notes.txt")
    assert response.status_code == 201
    assert response.json()["original_filename"] == "notes.txt"


def test_empty_file_returns_422(client, storage, academic_iit, auth_headers):
    response = upload(client, auth_headers(academic_iit), b"", "empty.pdf")
    assert response.status_code == 422
    assert stored_files(storage) == []


def test_file_too_large_returns_413(client, storage, academic_iit, auth_headers, monkeypatch):
    monkeypatch.setattr(service.settings, "DOCUMENT_MAX_SIZE_MB", 1)
    big = b"%PDF-" + b"0" * (1024 * 1024)
    response = upload(client, auth_headers(academic_iit), big)
    assert response.status_code == 413
    assert stored_files(storage) == []


def test_filename_is_sanitized(client, storage, academic_iit, auth_headers, db):
    response = upload(client, auth_headers(academic_iit), filename="../../evil.pdf")
    document = db.get(Document, uuid.UUID(response.json()["id"]))
    assert document.original_filename == "evil.pdf"
    assert "evil" not in document.storage_key
    assert storage.exists(document.storage_key)


def test_docx_upload_is_accepted_and_downloaded(client, storage, academic_iit, auth_headers):
    docx = pytest.importorskip("docx", reason="python-docx requis")
    output = BytesIO()
    document = docx.Document()
    document.add_paragraph("Document DOCX de démonstration suffisamment long pour validation.")
    document.save(output)
    content = output.getvalue()

    created = upload(client, auth_headers(academic_iit), content, "guide.docx")
    assert created.status_code == 201
    body = created.json()
    assert body["content_type"].endswith("wordprocessingml.document")
    downloaded = client.get(f"{URL}/{body['id']}/file", headers=auth_headers(academic_iit))
    assert downloaded.content == content
    assert downloaded.headers["content-type"].endswith("wordprocessingml.document")


def test_fake_docx_zip_is_rejected(client, storage, academic_iit, auth_headers):
    output = BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("[Content_Types].xml", "x")
    response = upload(client, auth_headers(academic_iit), output.getvalue(), "fake.docx")
    assert response.status_code == 415
    assert stored_files(storage) == []


def test_docx_name_with_pdf_content_is_stored_as_pdf(client, storage, academic_iit, auth_headers):
    response = upload(client, auth_headers(academic_iit), make_pdf("format"), "fake.docx")
    assert response.status_code == 201
    assert response.json()["content_type"] == "application/pdf"


def test_pdf_name_with_docx_content_is_stored_as_docx(client, storage, academic_iit, auth_headers):
    docx = pytest.importorskip("docx", reason="python-docx requis")
    output = BytesIO()
    document = docx.Document()
    document.add_paragraph("Contenu DOCX valide avec suffisamment de texte.")
    document.save(output)
    response = upload(client, auth_headers(academic_iit), output.getvalue(), "fake.pdf")
    assert response.status_code == 201
    assert response.json()["content_type"].endswith("wordprocessingml.document")


def test_database_failure_after_save_removes_the_file(
    client, storage, academic_iit, auth_headers, db, monkeypatch
):
    headers = auth_headers(academic_iit)
    before = db.query(Document).count()

    def boom():
        raise RuntimeError("panne base de données")

    monkeypatch.setattr(db, "commit", boom)
    with pytest.raises(RuntimeError):
        upload(client, headers)
    assert stored_files(storage) == []
    assert db.query(Document).count() == before


# ------------------------------------------------------------------------ LIST / GET
def test_list_filters(client, storage, admin, auth_headers, make_document, make_program, isb, tag):
    program = make_program("Prog")
    a = make_document(
        doc_type=DocumentType.faq, program=program, status=PublicationStatus.published
    )
    b = make_document(doc_type=DocumentType.brochure, institution=isb)
    c = make_document(doc_type=DocumentType.brochure)
    headers = auth_headers(admin)

    def found(**params):
        response = client.get(URL, params={"q": tag, "size": 100, **params}, headers=headers)
        assert response.status_code == 200
        return set(ids(response))

    assert found() == {str(a.id), str(b.id), str(c.id)}
    assert found(doc_type="faq") == {str(a.id)}
    assert found(institution="isb") == {str(b.id)}
    assert found(program_id=str(program.id)) == {str(a.id)}
    assert found(publication_status="published") == {str(a.id)}


def test_list_search_escapes_like_wildcards(
    client, storage, admin, auth_headers, make_document, tag
):
    percent = make_document(title=f"Remise 100% {tag}")
    make_document(title=f"Remise 100X {tag}")  # serait trouvé si « % » restait un joker
    underscore = make_document(title=f"Data_Set {tag}")
    make_document(title=f"DataXSet {tag}")  # idem pour « _ »
    headers = auth_headers(admin)
    r1 = client.get(URL, params={"q": f"100% {tag}"}, headers=headers)
    r2 = client.get(URL, params={"q": f"Data_Set {tag}"}, headers=headers)
    assert ids(r1) == [str(percent.id)]
    assert ids(r2) == [str(underscore.id)]


def test_list_latest_only_default_hides_old_versions(
    client, storage, academic_iit, auth_headers, tag
):
    headers = auth_headers(academic_iit)
    first = upload(client, headers, make_pdf("one"), title=f"Guide {tag}").json()
    assert new_version(client, headers, first["id"], make_pdf("two")).status_code == 201
    response = client.get(URL, params={"q": tag}, headers=headers)
    assert [item["version"] for item in response.json()["items"]] == [2]


def test_list_status_filter_disables_latest_only_by_default(
    client, storage, academic_iit, auth_headers, tag
):
    headers = auth_headers(academic_iit)
    first = upload(client, headers, make_pdf("one"), title=f"Guide {tag}").json()
    second = new_version(client, headers, first["id"], make_pdf("two")).json()
    assert client.post(f"{URL}/{first['id']}/publish", headers=headers).status_code == 200
    base = {"q": tag}
    published = client.get(URL, params={**base, "publication_status": "published"}, headers=headers)
    latest = client.get(
        URL,
        params={**base, "publication_status": "published", "latest_only": True},
        headers=headers,
    )
    everything = client.get(URL, params={**base, "latest_only": False}, headers=headers)
    assert ids(published) == [first["id"]]
    assert latest.json()["items"] == []
    assert set(ids(everything)) == {first["id"], second["id"]}


def test_list_pagination_and_order(client, storage, admin, auth_headers, make_document, tag):
    days = [datetime(2026, 1, day, tzinfo=UTC) for day in (1, 2, 3)]
    oldest, middle, newest = (make_document(updated_at=day) for day in days)
    headers = auth_headers(admin)
    page1 = client.get(URL, params={"q": tag, "size": 2}, headers=headers).json()
    page2 = client.get(URL, params={"q": tag, "size": 2, "page": 2}, headers=headers).json()
    assert page1["total"] == 3 and page1["page"] == 1 and page1["size"] == 2
    assert [i["id"] for i in page1["items"]] == [str(newest.id), str(middle.id)]
    assert [i["id"] for i in page2["items"]] == [str(oldest.id)]


def test_academic_sees_only_own_institution_admin_sees_all(
    client,
    storage,
    academic_iit,
    academic_isb,
    admin,
    auth_headers,
    make_document,
    isb,
    tag,
):
    doc_iit = make_document()
    doc_isb = make_document(institution=isb)
    params = {"q": tag}
    as_iit = client.get(URL, params=params, headers=auth_headers(academic_iit))
    as_isb = client.get(URL, params=params, headers=auth_headers(academic_isb))
    as_admin = client.get(URL, params=params, headers=auth_headers(admin))
    assert ids(as_iit) == [str(doc_iit.id)]
    assert ids(as_isb) == [str(doc_isb.id)]
    assert set(ids(as_admin)) == {str(doc_iit.id), str(doc_isb.id)}


def test_get_unknown_returns_404_and_malformed_id_422(client, storage, academic_iit, auth_headers):
    headers = auth_headers(academic_iit)
    assert client.get(f"{URL}/{ZERO_ID}", headers=headers).status_code == 404
    assert client.get(f"{URL}/not-a-uuid", headers=headers).status_code == 422


# ----------------------------------------------------------------------------- PATCH
def test_patch_partial_update_changes_only_sent_fields(
    client, storage, academic_iit, auth_headers, make_document, db
):
    old = datetime(2020, 1, 1, tzinfo=UTC)
    document = make_document(doc_type=DocumentType.faq, updated_at=old)
    response = client.patch(
        f"{URL}/{document.id}",
        json={"title": "Nouveau titre", "change_note": "relecture"},
        headers=auth_headers(academic_iit),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["title"] == "Nouveau titre" and body["change_note"] == "relecture"
    assert body["doc_type"] == "faq"  # non envoyé : inchangé
    db.refresh(document)
    assert document.updated_at > old


def test_patch_null_program_detaches_it(
    client, storage, academic_iit, auth_headers, make_document, make_program
):
    document = make_document(program=make_program("Prog"))
    response = client.patch(
        f"{URL}/{document.id}",
        json={"program_id": None},
        headers=auth_headers(academic_iit),
    )
    assert response.status_code == 200 and response.json()["program_id"] is None


@pytest.mark.parametrize("body", [{"title": None}, {"doc_type": None}])
def test_patch_null_title_or_doc_type_returns_422(
    client, storage, academic_iit, auth_headers, make_document, body
):
    document = make_document()
    response = client.patch(f"{URL}/{document.id}", json=body, headers=auth_headers(academic_iit))
    assert response.status_code == 422


def test_patch_archived_version_returns_409(
    client, storage, academic_iit, auth_headers, make_document
):
    document = make_document(status=PublicationStatus.archived)
    response = client.patch(
        f"{URL}/{document.id}",
        json={"title": "Autre"},
        headers=auth_headers(academic_iit),
    )
    assert response.status_code == 409


def test_patch_program_of_other_institution_returns_422(
    client, storage, academic_iit, auth_headers, make_document, make_program, isb
):
    document = make_document()
    other = make_program("Autre", isb)
    response = client.patch(
        f"{URL}/{document.id}",
        json={"program_id": str(other.id)},
        headers=auth_headers(academic_iit),
    )
    assert response.status_code == 422


def test_patch_published_version_is_allowed(
    client, storage, academic_iit, auth_headers, make_document
):
    document = make_document(status=PublicationStatus.published)
    response = client.patch(
        f"{URL}/{document.id}",
        json={"title": "Titre corrigé"},
        headers=auth_headers(academic_iit),
    )
    assert response.status_code == 200 and response.json()["title"] == "Titre corrigé"


# -------------------------------------------------------------------------- VERSIONS
def test_new_version_increments_and_inherits_metadata(
    client, storage, academic_iit, auth_headers, make_program
):
    headers = auth_headers(academic_iit)
    program = make_program("Prog")
    first = upload(
        client,
        headers,
        make_pdf("one"),
        title="Conditions",
        doc_type="faq",
        program_id=str(program.id),
    ).json()
    response = new_version(
        client, headers, first["id"], make_pdf("two"), change_note="date prolongée"
    )
    assert response.status_code == 201
    second = response.json()
    assert second["version"] == 2 and second["family_id"] == first["family_id"]
    assert second["title"] == "Conditions" and second["doc_type"] == "faq"
    assert second["program_id"] == str(program.id) and second["institution"]["code"] == "IIT"
    assert second["publication_status"] == "draft"
    assert second["change_note"] == "date prolongée"
    assert second["created_by"] == str(academic_iit.id)


def test_identical_file_returns_409_and_mentions_version(
    client, storage, academic_iit, auth_headers
):
    headers = auth_headers(academic_iit)
    first = upload(client, headers, make_pdf("same")).json()
    response = new_version(client, headers, first["id"], make_pdf("same"))
    assert response.status_code == 409
    assert "version 1" in response.json()["error"]["message"]
    assert len(stored_files(storage)) == 1


def test_list_versions_newest_first(client, storage, academic_iit, auth_headers):
    headers = auth_headers(academic_iit)
    first = upload(client, headers, make_pdf("1")).json()
    new_version(client, headers, first["id"], make_pdf("2"))
    new_version(client, headers, first["id"], make_pdf("3"))
    response = client.get(f"{URL}/{first['id']}/versions", headers=headers)
    assert [item["version"] for item in response.json()] == [3, 2, 1]


def test_each_version_has_its_own_file(client, storage, academic_iit, auth_headers):
    headers = auth_headers(academic_iit)
    first = upload(client, headers, make_pdf("one")).json()
    second = new_version(client, headers, first["id"], make_pdf("two")).json()
    assert len(stored_files(storage)) == 2
    body1 = client.get(f"{URL}/{first['id']}/file", headers=headers).content
    body2 = client.get(f"{URL}/{second['id']}/file", headers=headers).content
    assert body1 == make_pdf("one") and body2 == make_pdf("two")


def test_version_race_conflict_returns_409_and_cleans_up(
    client, storage, academic_iit, auth_headers, db, monkeypatch
):
    headers = auth_headers(academic_iit)
    first = upload(client, headers, make_pdf("one")).json()
    original = service.store_pdf_upload

    async def racing(upload_file, storage_, family_id, version):
        # Une autre requête crée la même version juste avant la nôtre.
        db.add(
            Document(
                family_id=family_id,
                version=version,
                institution_id=academic_iit.institution_id,
                title="Concurrent",
                doc_type=DocumentType.brochure,
            )
        )
        db.commit()
        return await original(upload_file, storage_, family_id, version)

    monkeypatch.setattr(service, "store_pdf_upload", racing)
    response = new_version(client, headers, first["id"], make_pdf("two"))
    assert response.status_code == 409
    assert len(stored_files(storage)) == 1  # seul le fichier de la v1 reste


# ------------------------------------------------------------------ PUBLISH / ARCHIVE
def test_publish_draft_sets_status_and_published_at(
    client, storage, academic_iit, auth_headers, make_document
):
    document = make_document()
    response = client.post(f"{URL}/{document.id}/publish", headers=auth_headers(academic_iit))
    assert response.status_code == 200
    assert response.json()["publication_status"] == "published"
    assert response.json()["published_at"] is not None


@pytest.mark.parametrize(
    "current_id,target_id",
    [(uuid.UUID(int=2), uuid.UUID(int=1)), (uuid.UUID(int=1), uuid.UUID(int=2))],
)
def test_publish_archives_before_publishing_target(
    client, db, academic_iit, auth_headers, current_id, target_id
):
    family_id = uuid.uuid4()
    current = Document(
        id=current_id,
        family_id=family_id,
        version=1,
        institution_id=academic_iit.institution_id,
        title="Guide",
        doc_type=DocumentType.brochure,
        publication_status=PublicationStatus.published,
        storage_key=f"documents/{family_id}/v1.pdf",
    )
    target = Document(
        id=target_id,
        family_id=family_id,
        version=2,
        institution_id=academic_iit.institution_id,
        title="Guide",
        doc_type=DocumentType.brochure,
        publication_status=PublicationStatus.draft,
        storage_key=f"documents/{family_id}/v2.pdf",
    )
    db.add_all([current, target])
    db.commit()
    response = client.post(f"{URL}/{target.id}/publish", headers=auth_headers(academic_iit))
    assert response.status_code == 200
    db.refresh(current)
    db.refresh(target)
    assert current.publication_status == PublicationStatus.archived
    assert target.publication_status == PublicationStatus.published


def test_publish_new_version_archives_previous_via_api(client, storage, academic_iit, auth_headers):
    headers = auth_headers(academic_iit)
    first = upload(client, headers, make_pdf("one")).json()
    second = new_version(client, headers, first["id"], make_pdf("two")).json()
    assert client.post(f"{URL}/{first['id']}/publish", headers=headers).status_code == 200
    assert client.post(f"{URL}/{second['id']}/publish", headers=headers).status_code == 200
    versions = client.get(f"{URL}/{first['id']}/versions", headers=headers).json()
    assert [item["publication_status"] for item in versions] == [
        "published",
        "archived",
    ]


def test_publish_old_version_again_rolls_back(client, storage, academic_iit, auth_headers):
    headers = auth_headers(academic_iit)
    first = upload(client, headers, make_pdf("one")).json()
    second = new_version(client, headers, first["id"], make_pdf("two")).json()
    for document in (first, second, first):
        assert client.post(f"{URL}/{document['id']}/publish", headers=headers).status_code == 200
    versions = client.get(f"{URL}/{first['id']}/versions", headers=headers).json()
    assert [item["publication_status"] for item in versions] == [
        "archived",
        "published",
    ]


def test_publish_already_published_returns_409(
    client, storage, academic_iit, auth_headers, make_document
):
    document = make_document(status=PublicationStatus.published)
    response = client.post(f"{URL}/{document.id}/publish", headers=auth_headers(academic_iit))
    assert response.status_code == 409


def test_publish_without_stored_file_returns_409(
    client, storage, academic_iit, auth_headers, make_document
):
    document = make_document(with_file=False)
    response = client.post(f"{URL}/{document.id}/publish", headers=auth_headers(academic_iit))
    assert response.status_code == 409


def test_publish_replacing_indexed_version_marks_it_outdated(
    client, storage, academic_iit, auth_headers, make_document, db
):
    family = uuid.uuid4()
    old = make_document(
        family_id=family, version=1, status=PublicationStatus.published, indexed=True
    )
    new = make_document(family_id=family, version=2)
    response = client.post(f"{URL}/{new.id}/publish", headers=auth_headers(academic_iit))
    assert response.status_code == 200
    db.refresh(old)
    assert old.publication_status == PublicationStatus.archived
    assert old.status == DocumentStatus.outdated


def test_archive_indexed_version_marks_it_outdated(
    client, storage, academic_iit, auth_headers, make_document, db
):
    document = make_document(status=PublicationStatus.published, indexed=True)
    response = client.post(f"{URL}/{document.id}/archive", headers=auth_headers(academic_iit))
    assert response.status_code == 200
    db.refresh(document)
    assert document.status == DocumentStatus.outdated


def test_archive_requires_published_and_keeps_file(
    client, storage, academic_iit, auth_headers, make_document
):
    headers = auth_headers(academic_iit)
    draft = make_document()
    assert client.post(f"{URL}/{draft.id}/archive", headers=headers).status_code == 409
    published = make_document(status=PublicationStatus.published)
    response = client.post(f"{URL}/{published.id}/archive", headers=headers)
    assert response.status_code == 200 and response.json()["publication_status"] == "archived"
    assert client.get(f"{URL}/{published.id}/file", headers=headers).status_code == 200


def test_family_never_has_two_published_versions(client, storage, academic_iit, auth_headers, db):
    headers = auth_headers(academic_iit)
    first = upload(client, headers, make_pdf("1")).json()
    docs = [first] + [
        new_version(client, headers, first["id"], make_pdf(str(n))).json() for n in (2, 3)
    ]
    for index in (0, 1, 2, 0, 2, 1):
        client.post(f"{URL}/{docs[index]['id']}/publish", headers=headers)
        db.expire_all()
        published = (
            db.query(Document)
            .filter(
                Document.family_id == uuid.UUID(first["family_id"]),
                Document.publication_status == PublicationStatus.published,
            )
            .count()
        )
        assert published == 1


# ---------------------------------------------------------------------------- DELETE
def test_delete_draft_removes_row_and_file(
    client, storage, academic_iit, auth_headers, make_document, db
):
    document = make_document()
    document_id = document.id
    response = client.delete(f"{URL}/{document_id}", headers=auth_headers(academic_iit))
    assert response.status_code == 204
    db.expire_all()
    assert db.get(Document, document_id) is None
    assert stored_files(storage) == []


@pytest.mark.parametrize("status", [PublicationStatus.published, PublicationStatus.archived])
def test_delete_published_or_archived_returns_409(
    client, storage, academic_iit, auth_headers, make_document, db, status
):
    document = make_document(status=status)
    response = client.delete(f"{URL}/{document.id}", headers=auth_headers(academic_iit))
    assert response.status_code == 409
    db.expire_all()
    assert db.get(Document, document.id) is not None
    assert len(stored_files(storage)) == 1


def test_delete_v2_keeps_v1(client, storage, academic_iit, auth_headers):
    headers = auth_headers(academic_iit)
    first = upload(client, headers, make_pdf("one")).json()
    second = new_version(client, headers, first["id"], make_pdf("two")).json()
    assert client.delete(f"{URL}/{second['id']}", headers=headers).status_code == 204
    assert client.get(f"{URL}/{first['id']}", headers=headers).status_code == 200
    assert len(stored_files(storage)) == 1


def test_delete_succeeds_even_if_file_removal_fails(
    client, storage, academic_iit, auth_headers, make_document, db, monkeypatch
):
    document = make_document()
    document_id = document.id

    def boom(key):
        raise OSError("disque indisponible")

    monkeypatch.setattr(storage, "delete", boom)
    response = client.delete(f"{URL}/{document_id}", headers=auth_headers(academic_iit))
    assert response.status_code == 204
    db.expire_all()
    assert db.get(Document, document_id) is None


# -------------------------------------------------------------------------- DOWNLOAD
def test_download_returns_same_bytes_and_headers(client, storage, academic_iit, auth_headers):
    headers = auth_headers(academic_iit)
    content = make_pdf("contenu")
    created = upload(client, headers, content, "Brochure 2026.pdf").json()
    response = client.get(f"{URL}/{created['id']}/file", headers=headers)
    assert response.status_code == 200 and response.content == content
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"].startswith("attachment;")


def test_download_missing_file_returns_404(
    client, storage, academic_iit, auth_headers, make_document, db
):
    document = make_document()
    storage.delete(document.storage_key)  # le fichier disparaît derrière le dos de l'API
    response = client.get(f"{URL}/{document.id}/file", headers=auth_headers(academic_iit))
    assert response.status_code == 404


@pytest.mark.parametrize("filename", ["برنامج الاختيار.pdf", "résumé–été.pdf"])
def test_download_unicode_filename_uses_rfc5987_header(
    client, storage, academic_iit, auth_headers, filename
):
    content = make_pdf(filename)
    created = upload(client, auth_headers(academic_iit), content, filename).json()
    response = client.get(f"{URL}/{created['id']}/file", headers=auth_headers(academic_iit))
    header = response.headers["content-disposition"]
    encoded = header.split("filename*=UTF-8''", 1)[1]
    assert response.status_code == 200 and response.content == content
    assert 'filename="' in header and unquote(encoded) == filename


# ------------------------------------------------------------------- ACCESS CONTROL
ENDPOINTS = [
    ("create", "POST", ""),
    ("list", "GET", ""),
    ("get", "GET", "/{id}"),
    ("patch", "PATCH", "/{id}"),
    ("versions-list", "GET", "/{id}/versions"),
    ("versions-create", "POST", "/{id}/versions"),
    ("publish", "POST", "/{id}/publish"),
    ("archive", "POST", "/{id}/archive"),
    ("delete", "DELETE", "/{id}"),
    ("file", "GET", "/{id}/file"),
]
ID_ENDPOINTS = [e for e in ENDPOINTS if "{id}" in e[2]]


def call(client, method, suffix, document_id, headers=None):
    kwargs = {"headers": headers or {}}
    if method == "POST" and suffix in ("", "/{id}/versions"):
        kwargs["files"] = {"file": ("x.pdf", make_pdf("accès"), "application/pdf")}
        if suffix == "":
            kwargs["data"] = {"title": "Guide", "doc_type": "brochure"}
    if method == "PATCH":
        kwargs["json"] = {"title": "Autre titre"}
    return client.request(method, URL + suffix.format(id=document_id), **kwargs)


@pytest.mark.parametrize("name,method,suffix", ENDPOINTS, ids=[e[0] for e in ENDPOINTS])
def test_anonymous_gets_401_on_every_endpoint(client, storage, make_document, name, method, suffix):
    document = make_document()
    assert call(client, method, suffix, document.id).status_code == 401


@pytest.mark.parametrize("role", [UserRole.candidate, UserRole.interviewer])
@pytest.mark.parametrize("name,method,suffix", ENDPOINTS, ids=[e[0] for e in ENDPOINTS])
def test_candidate_and_interviewer_get_403_on_every_endpoint(
    client, storage, make_user, auth_headers, make_document, role, name, method, suffix
):
    document = make_document()
    headers = auth_headers(make_user(role))
    assert call(client, method, suffix, document.id, headers).status_code == 403


@pytest.mark.parametrize("name,method,suffix", ID_ENDPOINTS, ids=[e[0] for e in ID_ENDPOINTS])
def test_academic_of_other_institution_gets_403_on_every_endpoint(
    client, storage, academic_isb, auth_headers, make_document, db, name, method, suffix
):
    document = make_document()  # document de l'IIT
    response = call(client, method, suffix, document.id, auth_headers(academic_isb))
    assert response.status_code == 403
    db.refresh(document)
    assert document.publication_status == PublicationStatus.draft
    assert document.title.startswith("Guide")


def test_admin_can_manage_any_institution(
    client, storage, admin, auth_headers, make_document, isb, db
):
    headers = auth_headers(admin)
    doc_iit = make_document()
    doc_isb = make_document(institution=isb)
    for document in (doc_iit, doc_isb):
        url = f"{URL}/{document.id}"
        assert client.get(url, headers=headers).status_code == 200
        assert client.patch(url, json={"title": "Admin"}, headers=headers).status_code == 200
        assert client.post(f"{url}/publish", headers=headers).status_code == 200
        assert client.get(f"{url}/file", headers=headers).status_code == 200
        assert client.post(f"{url}/archive", headers=headers).status_code == 200
    created = upload(client, headers, institution_code="IIT")
    assert created.status_code == 201
    assert client.delete(f"{URL}/{created.json()['id']}", headers=headers).status_code == 204
