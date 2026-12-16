"""API de suivi et de relance de la synchronisation (SA-47) : bout en bout via les endpoints."""

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pymupdf
import pytest
from app.api.embeddings_dep import embedding_provider
from app.main import app
from app.models import DocumentChange
from app.models.enums import JobStatus, UserRole
from app.services.embeddings import FakeEmbeddingProvider
from app.services.storage import LocalFileStorage, get_storage

DOCUMENTS = "/api/v1/documents"
SYNC = "/api/v1/sync"
ZERO_ID = "00000000-0000-0000-0000-000000000000"


@pytest.fixture
def storage(tmp_path: Path):
    backend = LocalFileStorage(tmp_path)
    app.dependency_overrides[get_storage] = lambda: backend
    yield backend
    app.dependency_overrides.pop(get_storage, None)


@pytest.fixture(autouse=True)
def fake_provider():
    app.dependency_overrides[embedding_provider] = lambda: FakeEmbeddingProvider()
    yield
    app.dependency_overrides.pop(embedding_provider, None)


@pytest.fixture(autouse=True)
def isolated_queue(db):
    db.execute(
        DocumentChange.__table__.update()
        .where(DocumentChange.status.in_([JobStatus.pending, JobStatus.running]))
        .values(status=JobStatus.success, finished_at=datetime.now(UTC))
    )
    db.commit()


def pdf_bytes(text="règles de dépôt du dossier") -> bytes:
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((50, 70), "Dépôt du dossier", fontsize=18, fontname="hebo")
    for line in range(4):
        page.insert_text((50, 110 + 14 * line), f"{text} numéro {line}", fontsize=9.5)
    return document.tobytes()


def upload(client, headers, content=None, title="Guide"):
    response = client.post(
        DOCUMENTS,
        headers=headers,
        data={"title": title, "doc_type": "brochure"},
        files={"file": ("doc.pdf", content or pdf_bytes())},
    )
    assert response.status_code == 201, response.text
    return response.json()


def changes(client, headers, **params):
    response = client.get(f"{SYNC}/changes", headers=headers, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def run(client, headers, **params):
    response = client.post(f"{SYNC}/run", headers=headers, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def chunk_count(client, headers, document_id) -> int:
    response = client.get(f"{DOCUMENTS}/{document_id}/index-status", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["chunk_count"]


# ----------------------------------------------------------------------------- accès
@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/summary"),
        ("GET", "/changes"),
        ("GET", f"/changes/{ZERO_ID}"),
        ("POST", f"/changes/{ZERO_ID}/retry"),
        ("POST", "/retry-failed"),
        ("POST", "/run"),
    ],
)
def test_requires_authentication(client, method, path):
    assert client.request(method, SYNC + path).status_code == 401


@pytest.mark.parametrize("role", [UserRole.candidate, UserRole.interviewer, UserRole.academic])
@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/summary"),
        ("GET", "/changes"),
        ("POST", "/retry-failed"),
        ("POST", "/run"),
    ],
)
def test_only_admin_can_use_sync(client, make_user, auth_headers, iit, role, method, path):
    user = make_user(role, iit if role == UserRole.academic else None)
    response = client.request(method, SYNC + path, headers=auth_headers(user))
    assert response.status_code == 403


# ----------------------------------------------------------------------- bout en bout
def test_upload_is_logged_then_indexed_by_run(client, storage, admin, academic_iit, auth_headers):
    headers = auth_headers(admin)
    document = upload(client, auth_headers(academic_iit))
    page = changes(client, headers, document_id=document["id"])
    assert page["total"] == 1
    (change,) = page["items"]
    assert change["change_type"] == "created" and change["status"] == "pending"
    assert chunk_count(client, headers, document["id"]) == 0

    result = run(client, headers)
    assert result["processed"] == 1 and result["indexed"] == 1
    (change,) = changes(client, headers, document_id=document["id"])["items"]
    assert change["status"] == "success" and change["attempts"] == 1
    assert chunk_count(client, headers, document["id"]) > 0


def test_publish_and_archive_flow(client, storage, admin, academic_iit, auth_headers):
    headers, staff = auth_headers(admin), auth_headers(academic_iit)
    document = upload(client, staff)
    run(client, headers)
    assert client.post(f"{DOCUMENTS}/{document['id']}/publish", headers=staff).status_code == 200
    run(client, headers)
    assert chunk_count(client, headers, document["id"]) > 0
    assert client.post(f"{DOCUMENTS}/{document['id']}/archive", headers=staff).status_code == 200
    result = run(client, headers)
    assert result["removed"] == 1
    assert chunk_count(client, headers, document["id"]) == 0


def test_delete_removes_passages_and_keeps_history(
    client, storage, admin, academic_iit, auth_headers
):
    headers, staff = auth_headers(admin), auth_headers(academic_iit)
    document = upload(client, staff)
    run(client, headers)
    assert client.delete(f"{DOCUMENTS}/{document['id']}", headers=staff).status_code == 204
    result = run(client, headers)
    assert result["removed"] == 1
    kinds = [
        c["change_type"] for c in changes(client, headers, document_id=document["id"])["items"]
    ]
    assert kinds == ["deleted", "created"]  # le plus récent d'abord


def test_new_version_is_synchronised(client, storage, admin, academic_iit, auth_headers):
    headers, staff = auth_headers(admin), auth_headers(academic_iit)
    document = upload(client, staff)
    run(client, headers)
    response = client.post(
        f"{DOCUMENTS}/{document['id']}/versions",
        headers=staff,
        data={"change_note": "mise à jour"},
        files={"file": ("v2.pdf", pdf_bytes("nouvelles règles"))},
    )
    assert response.status_code == 201, response.text
    version = response.json()
    result = run(client, headers)
    assert result["processed"] >= 1
    assert chunk_count(client, headers, version["id"]) > 0
    assert chunk_count(client, headers, document["id"]) > 0  # v1 intacte


# ------------------------------------------------------------------- suivi / filtres
def test_summary_counts_by_status(client, storage, admin, academic_iit, auth_headers):
    headers = auth_headers(admin)
    upload(client, auth_headers(academic_iit))
    upload(client, auth_headers(academic_iit))
    summary = client.get(f"{SYNC}/summary", headers=headers).json()
    assert summary == {
        "pending": 2,
        "running": 0,
        "success": summary["success"],
        "failed": 0,
    }
    run(client, headers)
    after = client.get(f"{SYNC}/summary", headers=headers).json()
    print(changes(client, headers)["items"])
    assert after["pending"] == 0 and after["success"] == summary["success"] + 2


def test_filter_by_status_and_pagination(client, storage, admin, academic_iit, auth_headers):
    headers = auth_headers(admin)
    for _ in range(3):
        upload(client, auth_headers(academic_iit))
    pending = changes(client, headers, status="pending", size=2)
    assert pending["total"] == 3 and len(pending["items"]) == 2 and pending["size"] == 2
    page2 = changes(client, headers, status="pending", size=2, page=2)
    assert len(page2["items"]) == 1
    assert changes(client, headers, status="failed")["total"] == 0
    seqs = [c["seq"] for c in pending["items"]]
    assert seqs == sorted(seqs, reverse=True)


def test_invalid_status_filter_is_rejected(client, admin, auth_headers):
    response = client.get(f"{SYNC}/changes", headers=auth_headers(admin), params={"status": "x"})
    assert response.status_code == 422


def test_get_change_and_404(client, storage, admin, academic_iit, auth_headers):
    headers = auth_headers(admin)
    document = upload(client, auth_headers(academic_iit))
    (change,) = changes(client, headers, document_id=document["id"])["items"]
    one = client.get(f"{SYNC}/changes/{change['id']}", headers=headers)
    assert one.status_code == 200 and one.json()["id"] == change["id"]
    missing = client.get(f"{SYNC}/changes/{ZERO_ID}", headers=headers)
    assert missing.status_code == 404
    assert missing.json()["error"]["code"]


# ------------------------------------------------------------------------- relance
def test_failed_change_can_be_relaunched(client, storage, db, admin, academic_iit, auth_headers):
    from app.models import Document

    headers, staff = auth_headers(admin), auth_headers(academic_iit)
    document = upload(client, staff)
    row = db.get(Document, uuid.UUID(document["id"]))
    path = storage.base_dir / row.storage_key
    good = path.read_bytes()
    path.write_bytes(b"%PDF-1.4 abime")
    result = run(client, headers)
    assert result["failed"] == 1
    (change,) = changes(client, headers, status="failed", document_id=document["id"])["items"]
    assert change["error_message"]

    path.write_bytes(good)  # fichier réparé
    retried = client.post(f"{SYNC}/changes/{change['id']}/retry", headers=headers)
    assert retried.status_code == 200
    assert retried.json()["status"] == "pending" and retried.json()["attempts"] == 0
    run(client, headers)
    assert chunk_count(client, headers, document["id"]) > 0
    assert changes(client, headers, document_id=document["id"])["total"] == 1  # pas de doublon


def test_retry_of_non_failed_change_is_conflict(client, storage, admin, academic_iit, auth_headers):
    headers = auth_headers(admin)
    document = upload(client, auth_headers(academic_iit))
    (change,) = changes(client, headers, document_id=document["id"])["items"]
    response = client.post(f"{SYNC}/changes/{change['id']}/retry", headers=headers)
    assert response.status_code == 409
    assert response.json()["error"]["code"]


def test_retry_unknown_change_is_404(client, admin, auth_headers):
    response = client.post(f"{SYNC}/changes/{ZERO_ID}/retry", headers=auth_headers(admin))
    assert response.status_code == 404


def test_retry_failed_relaunches_all(client, storage, db, admin, academic_iit, auth_headers):
    from app.models import Document

    headers, staff = auth_headers(admin), auth_headers(academic_iit)
    for _ in range(2):
        document = upload(client, staff)
        row = db.get(Document, uuid.UUID(document["id"]))
        (storage.base_dir / row.storage_key).write_bytes(b"%PDF-1.4 abime")
    assert run(client, headers)["failed"] == 2
    response = client.post(f"{SYNC}/retry-failed", headers=headers)
    assert response.json() == {"relaunched": 2}
    assert client.get(f"{SYNC}/summary", headers=headers).json()["failed"] == 0


def test_run_reports_503_when_embeddings_unavailable(client, storage, admin, auth_headers):
    def broken():
        from fastapi import HTTPException

        raise HTTPException(503, "Le service d'embeddings est indisponible.")

    app.dependency_overrides[embedding_provider] = broken
    response = client.post(f"{SYNC}/run", headers=auth_headers(admin))
    assert response.status_code == 503


def test_run_limit_is_validated(client, admin, auth_headers):
    response = client.post(f"{SYNC}/run", headers=auth_headers(admin), params={"limit": 0})
    assert response.status_code == 422
