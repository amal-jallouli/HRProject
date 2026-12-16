"""API d'indexation et de recherche RAG (SA-46) : accès, validation, autorisations."""

import io
import uuid
from pathlib import Path

import pymupdf
import pytest
from app.api.embeddings_dep import embedding_provider
from app.core.config import settings
from app.main import app
from app.models import Document
from app.models.enums import DocumentType, PublicationStatus, UserRole
from app.services import embeddings as embeddings_module
from app.services.embeddings import EmbeddingError, FakeEmbeddingProvider
from app.services.storage import LocalFileStorage, get_storage
from docx import Document as WordDocument

DOCUMENTS = "/api/v1/documents"
SEARCH = "/api/v1/rag/search"
ZERO_ID = "00000000-0000-0000-0000-000000000000"
PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@pytest.fixture
def storage(tmp_path: Path):
    backend = LocalFileStorage(tmp_path)
    app.dependency_overrides[get_storage] = lambda: backend
    yield backend
    app.dependency_overrides.pop(get_storage, None)


@pytest.fixture(autouse=True)
def fake_provider(monkeypatch):
    monkeypatch.setattr(settings, "RAG_MIN_SCORE", 0.0)
    app.dependency_overrides[embedding_provider] = lambda: FakeEmbeddingProvider()
    yield
    app.dependency_overrides.pop(embedding_provider, None)


@pytest.fixture
def marker(tag) -> str:
    return "zq" + "".join(chr(97 + int(char, 16)) for char in tag)


def pdf_bytes(marker: str, text: str = "règles de dépôt du dossier") -> bytes:
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((50, 70), "Dépôt du dossier", fontsize=18, fontname="hebo")
    for line in range(4):
        page.insert_text((50, 110 + 14 * line), f"{marker} {text} {marker}", fontsize=9.5)
    return document.tobytes()


def docx_bytes(marker: str) -> bytes:
    document = WordDocument()
    document.add_heading("Guide", 0)
    document.add_heading("Clubs", 1)
    document.add_paragraph(f"{marker} Les étudiants peuvent rejoindre des clubs sur le campus.")
    stream = io.BytesIO()
    document.save(stream)
    return stream.getvalue()


def upload(client, headers, content, filename="doc.pdf", **data):
    response = client.post(
        DOCUMENTS,
        headers=headers,
        data={"title": "Guide", "doc_type": "brochure", **data},
        files={"file": (filename, content)},
    )
    assert response.status_code == 201, response.text
    return response.json()


def publish(client, headers, document_id):
    response = client.post(f"{DOCUMENTS}/{document_id}/publish", headers=headers)
    assert response.status_code == 200, response.text


def index(client, headers, document_id, **params):
    return client.post(f"{DOCUMENTS}/{document_id}/index", headers=headers, params=params)


def search(client, headers, query, **body):
    return client.post(SEARCH, headers=headers, json={"query": query, **body})


# ------------------------------------------------------------------- access control
@pytest.mark.parametrize("method,suffix", [("POST", "/index"), ("GET", "/index-status")])
def test_indexing_endpoints_require_authentication(
    client, storage, academic_iit, auth_headers, method, suffix
):
    document = upload(client, auth_headers(academic_iit), pdf_bytes("zqx"))
    assert client.request(method, f"{DOCUMENTS}/{document['id']}{suffix}").status_code == 401


@pytest.mark.parametrize("role", [UserRole.candidate, UserRole.interviewer])
@pytest.mark.parametrize("method,suffix", [("POST", "/index"), ("GET", "/index-status")])
def test_indexing_endpoints_are_forbidden_to_non_staff(
    client, storage, academic_iit, make_user, auth_headers, role, method, suffix
):
    document = upload(client, auth_headers(academic_iit), pdf_bytes("zqx"))
    headers = auth_headers(make_user(role))
    assert (
        client.request(method, f"{DOCUMENTS}/{document['id']}{suffix}", headers=headers).status_code
        == 403
    )


@pytest.mark.parametrize("method,suffix", [("POST", "/index"), ("GET", "/index-status")])
def test_academic_of_another_institution_cannot_index_or_read_status(
    client, storage, academic_iit, academic_isb, auth_headers, method, suffix, db
):
    document = upload(client, auth_headers(academic_iit), pdf_bytes("zqx"))
    response = client.request(
        method,
        f"{DOCUMENTS}/{document['id']}{suffix}",
        headers=auth_headers(academic_isb),
    )
    assert response.status_code == 403
    assert db.query(Document).filter_by(id=uuid.UUID(document["id"])).one().status.value == "draft"


def test_search_requires_staff(client, storage, make_user, auth_headers):
    assert client.post(SEARCH, json={"query": "frais"}).status_code == 401
    for role in (UserRole.candidate, UserRole.interviewer):
        assert search(client, auth_headers(make_user(role)), "frais").status_code == 403


# --------------------------------------------------------------------------- indexing
def store_docx(db, storage, iit, marker) -> Document:
    """Crée un DOCX directement (le chemin d'envoi DOCX est testé dans test_documents.py)."""
    family = uuid.uuid4()
    key = f"documents/{family}/v1-{uuid.uuid4().hex}.docx"
    storage.save(key, [docx_bytes(marker)])
    document = Document(
        family_id=family,
        version=1,
        institution_id=iit.id,
        title=f"Guide {marker}",
        doc_type=DocumentType.brochure,
        storage_key=key,
        content_type=DOCX,
    )
    db.add(document)
    db.commit()
    return document


def test_index_pdf_and_docx_then_second_call_is_skipped(
    client, storage, academic_iit, auth_headers, marker, db, iit
):
    headers = auth_headers(academic_iit)
    pdf = upload(client, headers, pdf_bytes(marker), "a.pdf")
    docx = store_docx(db, storage, iit, marker)
    for document_id in (pdf["id"], str(docx.id)):
        first = index(client, headers, document_id)
        assert first.status_code == 200
        assert first.json()["status"] == "indexed" and first.json()["chunks"] >= 1
        assert first.json()["job_id"]
        again = index(client, headers, document_id).json()
        assert again["status"] == "skipped" and again["job_id"] is None


def test_force_reindexes_an_already_indexed_document(
    client, storage, academic_iit, auth_headers, marker
):
    headers = auth_headers(academic_iit)
    document = upload(client, headers, pdf_bytes(marker))
    index(client, headers, document["id"])
    forced = index(client, headers, document["id"], force=True).json()
    assert forced["status"] == "indexed"


def test_unreadable_file_returns_failed_with_warnings_not_an_error(
    client, storage, academic_iit, auth_headers, db
):
    headers = auth_headers(academic_iit)
    document = upload(client, headers, b"%PDF-1.4 pas un vrai pdf")
    response = index(client, headers, document["id"])
    status = client.get(f"{DOCUMENTS}/{document['id']}/index-status", headers=headers).json()
    assert response.status_code == 200
    assert response.json()["status"] == "failed" and response.json()["warnings"]
    assert status["chunk_count"] == 0 and status["last_job_status"] == "failed"
    assert status["last_job_message"]


def test_document_without_file_returns_409(client, db, iit, academic_iit, auth_headers):
    document = Document(
        family_id=uuid.uuid4(),
        version=1,
        institution_id=iit.id,
        title="Sans fichier",
        doc_type=DocumentType.faq,
    )
    db.add(document)
    db.commit()
    assert index(client, auth_headers(academic_iit), document.id).status_code == 409


def test_index_unknown_document_returns_404(client, storage, academic_iit, auth_headers):
    headers = auth_headers(academic_iit)
    assert index(client, headers, ZERO_ID).status_code == 404
    assert client.get(f"{DOCUMENTS}/{ZERO_ID}/index-status", headers=headers).status_code == 404


def test_index_status_before_and_after_indexing(
    client, storage, academic_iit, auth_headers, marker
):
    headers = auth_headers(academic_iit)
    document = upload(client, headers, pdf_bytes(marker))
    url = f"{DOCUMENTS}/{document['id']}/index-status"
    before = client.get(url, headers=headers).json()
    assert before["chunk_count"] == 0 and before["last_job_status"] is None
    assert before["document_status"] == "draft" and before["embedding_models"] == []
    index(client, headers, document["id"])
    after = client.get(url, headers=headers).json()
    assert after["chunk_count"] >= 1 and after["embedding_models"] == ["fake"]
    assert after["document_status"] == "indexed" and after["last_job_status"] == "success"
    assert after["last_job_finished_at"]


def test_embedding_service_unavailable_returns_503(
    client, storage, academic_iit, auth_headers, monkeypatch
):
    app.dependency_overrides.pop(embedding_provider, None)

    def broken():
        raise EmbeddingError("indisponible")

    monkeypatch.setattr("app.api.embeddings_dep.get_embedding_provider", broken)
    headers = auth_headers(academic_iit)
    assert search(client, headers, "frais").status_code == 503
    document = upload(client, headers, pdf_bytes("zqx"))
    assert index(client, headers, document["id"]).status_code == 503
    assert embeddings_module.EmbeddingError is EmbeddingError


# ---------------------------------------------------------------------------- search
@pytest.mark.parametrize(
    "body",
    [
        {"query": ""},
        {"query": "   "},
        {"query": "x", "k": 0},
        {"query": "x", "k": 100},
        {"query": "x", "min_score": -0.01},
        {"query": "x", "min_score": 1.01},
    ],
)
def test_search_validation_errors_return_422(client, storage, admin, auth_headers, body):
    assert client.post(SEARCH, headers=auth_headers(admin), json=body).status_code == 422


def test_search_returns_sources_and_never_the_storage_key(
    client, storage, academic_iit, auth_headers, marker
):
    headers = auth_headers(academic_iit)
    document = upload(client, headers, pdf_bytes(marker), title=f"Guide {marker}")
    index(client, headers, document["id"])
    publish(client, headers, document["id"])
    response = search(client, headers, f"{marker} dépôt dossier")
    assert response.status_code == 200
    first = response.json()[0]
    assert first["document_id"] == document["id"] and first["version"] == 1
    assert first["institution_code"] == "IIT" and first["section_title"] == "Dépôt du dossier"
    assert first["page_start"] == 1 and marker in first["content"]
    assert "storage_key" not in response.text and "embedding" not in response.text


def test_search_only_returns_published_documents(
    client, storage, academic_iit, auth_headers, marker
):
    headers = auth_headers(academic_iit)
    published = upload(client, headers, pdf_bytes(marker, "dépôt public"))
    draft = upload(client, headers, pdf_bytes(marker, "dépôt brouillon"))
    for document in (published, draft):
        index(client, headers, document["id"])
    publish(client, headers, published["id"])
    results = search(client, headers, f"{marker} dépôt").json()
    assert {item["document_id"] for item in results} == {published["id"]}
    with_drafts = search(client, headers, f"{marker} dépôt", include_unpublished=True).json()
    assert {item["document_id"] for item in with_drafts} == {
        published["id"],
        draft["id"],
    }


def test_search_after_archive_returns_nothing(client, storage, academic_iit, auth_headers, marker):
    headers = auth_headers(academic_iit)
    document = upload(client, headers, pdf_bytes(marker))
    index(client, headers, document["id"])
    publish(client, headers, document["id"])
    assert search(client, headers, f"{marker} dépôt").json()
    client.post(f"{DOCUMENTS}/{document['id']}/archive", headers=headers)
    assert search(client, headers, f"{marker} dépôt").json() == []


def test_academic_never_sees_other_institution_drafts_but_sees_its_published_documents(
    client, storage, academic_iit, academic_isb, auth_headers, marker
):
    iit_headers, isb_headers = auth_headers(academic_iit), auth_headers(academic_isb)
    isb_draft = upload(client, isb_headers, pdf_bytes(marker, "brouillon isb"))
    isb_published = upload(client, isb_headers, pdf_bytes(marker, "publié isb"))
    for document in (isb_draft, isb_published):
        index(client, isb_headers, document["id"])
    publish(client, isb_headers, isb_published["id"])
    results = search(client, iit_headers, f"{marker} isb", include_unpublished=True).json()
    assert {item["document_id"] for item in results} == {isb_published["id"]}


def test_admin_can_search_drafts_of_every_institution(
    client, storage, admin, academic_isb, auth_headers, marker
):
    document = upload(client, auth_headers(academic_isb), pdf_bytes(marker))
    index(client, auth_headers(academic_isb), document["id"])
    results = search(
        client, auth_headers(admin), f"{marker} dépôt", include_unpublished=True
    ).json()
    assert [item["document_id"] for item in results] == [document["id"]]


def test_search_filters_by_institution_and_type(
    client, storage, admin, academic_iit, auth_headers, marker
):
    headers = auth_headers(academic_iit)
    faq = upload(client, headers, pdf_bytes(marker), doc_type="faq")
    brochure = upload(client, headers, pdf_bytes(marker), doc_type="brochure")
    for document in (faq, brochure):
        index(client, headers, document["id"])
        publish(client, headers, document["id"])
    only_faq = search(client, headers, marker, doc_types=["faq"]).json()
    assert {item["document_id"] for item in only_faq} == {faq["id"]}
    assert search(client, headers, marker, institution_code="ISB").json() == []


def test_search_passes_general_document_filter(
    client, storage, academic_iit, auth_headers, marker, make_program
):
    headers = auth_headers(academic_iit)
    program = make_program()
    specific = upload(
        client, headers, pdf_bytes(marker), program_id=str(program.id)
    )
    general = upload(client, headers, pdf_bytes(marker))
    for document in (specific, general):
        index(client, headers, document["id"])
        publish(client, headers, document["id"])

    included = search(client, headers, marker, program_id=str(program.id)).json()
    excluded = search(
        client, headers, marker, program_id=str(program.id), include_general=False
    ).json()
    assert {item["document_id"] for item in included} == {specific["id"], general["id"]}
    assert {item["document_id"] for item in excluded} == {specific["id"]}


def test_published_status_is_not_changed_by_search_or_indexing(
    client, storage, academic_iit, auth_headers, marker, db
):
    headers = auth_headers(academic_iit)
    document = upload(client, headers, pdf_bytes(marker))
    index(client, headers, document["id"])
    search(client, headers, marker)
    row = db.query(Document).filter_by(id=uuid.UUID(document["id"])).one()
    db.refresh(row)
    assert row.publication_status == PublicationStatus.draft
