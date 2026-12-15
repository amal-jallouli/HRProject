"""Indexation en masse et contrôle de la recherche sur les documents d'exemple."""

import json
import uuid
from pathlib import Path

import pytest
from app.core.config import settings
from app.db.index_documents import index_all
from app.db.rag_check import format_result, run_check
from app.models import Document, DocumentChunk
from app.models.enums import DocumentType, PublicationStatus
from app.services.embeddings import FakeEmbeddingProvider
from app.services.retrieval import search_chunks
from app.services.storage import LocalFileStorage
from sqlalchemy import delete, func, select

SAMPLE_DIR = Path(__file__).parents[2] / "sample_docs"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@pytest.fixture(autouse=True)
def use_fake_embedding_score_range(monkeypatch):
    monkeypatch.setattr(settings, "RAG_MIN_SCORE", 0.0)


@pytest.fixture(autouse=True)
def empty_documents(db):
    """Vide la table dans la transaction du test (annulée à la fin) : la démo reste intacte."""
    db.execute(delete(Document))
    db.flush()


@pytest.fixture
def provider():
    return FakeEmbeddingProvider()


@pytest.fixture
def storage(tmp_path):
    return LocalFileStorage(tmp_path)


@pytest.fixture
def samples(db, storage, iit, isb):
    """Charge les documents d'exemple comme le fait la démo : tout publié, sauf v2 IIT."""
    manifest_path = SAMPLE_DIR / "manifest.json"
    if not manifest_path.exists():
        pytest.skip("backend/sample_docs/manifest.json absent")
    families: dict[str, uuid.UUID] = {}
    documents = []
    for entry in json.loads(manifest_path.read_text(encoding="utf-8")):
        path = SAMPLE_DIR / entry["file"]
        family = families.setdefault(entry["family"], uuid.uuid4())
        is_pdf = path.suffix == ".pdf"
        key = f"documents/{family}/v{entry['version']}-{uuid.uuid4().hex}{path.suffix}"
        storage.save(key, [path.read_bytes()])
        draft = entry["family"] == "iit-conditions-admission" and entry["version"] == 2
        document = Document(
            family_id=family,
            version=entry["version"],
            institution_id=(iit if entry["institution"] == "IIT" else isb).id,
            title=entry["title"],
            doc_type=DocumentType(entry["doc_type"]),
            storage_key=key,
            content_type="application/pdf" if is_pdf else DOCX,
            publication_status=PublicationStatus.draft if draft else PublicationStatus.published,
        )
        # v1 publiée et v2 brouillon : un seul « publié » par famille (index unique en base)
        db.add(document)
        documents.append(document)
    db.commit()
    return documents


def chunk_count(db) -> int:
    return db.scalar(select(func.count()).select_from(DocumentChunk))


def test_index_all_indexes_every_sample_document(db, storage, provider, samples):
    problems: list[str] = []
    counts = index_all(db, storage, provider, problems=problems)
    assert counts["indexed"] == len(samples) and counts["failed"] == 0
    assert counts["chunks"] == chunk_count(db) > len(samples)
    assert problems == []


def test_second_run_skips_everything(db, storage, provider, samples):
    index_all(db, storage, provider)
    before = chunk_count(db)
    counts = index_all(db, storage, provider)
    assert counts == {
        "indexed": 0,
        "skipped": len(samples),
        "failed": 0,
        "chunks": before,
    }


def test_only_published_leaves_drafts_unindexed(db, storage, provider, samples):
    counts = index_all(db, storage, provider, only_published=True)
    drafts = [d for d in samples if d.publication_status == PublicationStatus.draft]
    assert counts["indexed"] == len(samples) - len(drafts) and drafts
    assert all(
        not db.scalars(select(DocumentChunk).filter_by(document_id=d.id)).first() for d in drafts
    )


def test_archived_documents_are_not_indexed(db, storage, provider, samples):
    samples[0].publication_status = PublicationStatus.archived
    db.commit()
    counts = index_all(db, storage, provider)
    assert counts["indexed"] == len(samples) - 1


def test_unreadable_document_is_reported_and_does_not_stop_the_run(db, storage, provider, samples):
    storage.save(samples[0].storage_key, [b"fichier abime"])
    problems: list[str] = []
    counts = index_all(db, storage, provider, problems=problems)
    assert counts["indexed"] == len(samples) - 1 and len(problems) == 1
    assert samples[0].title in problems[0]


def test_missing_file_counts_as_failed_without_stopping(db, storage, provider, samples):
    storage.delete(samples[1].storage_key)
    problems: list[str] = []
    counts = index_all(db, storage, provider, problems=problems)
    assert counts["failed"] == 1 and counts["indexed"] == len(samples) - 1
    assert samples[1].title in problems[0]


def test_force_rebuilds_all_chunks(db, storage, provider, samples):
    index_all(db, storage, provider)
    counts = index_all(db, storage, provider, force=True)
    assert counts["indexed"] == len(samples) and counts["skipped"] == 0


def test_search_over_samples_finds_the_internship_procedure_in_the_docx(
    db, storage, provider, samples
):
    index_all(db, storage, provider)
    results = search_chunks(db, provider, "convention de stage signée avant le début", k=3)
    assert results[0].document_title == "Procédure de stage - IIT"
    assert results[0].section_title == "Convention de stage"


def test_search_over_samples_finds_the_right_faq_answer(db, storage, provider, samples):
    index_all(db, storage, provider)
    results = search_chunks(db, provider, "comment payer les frais en tranches", k=3)
    assert any(
        r.document_title == "FAQ des candidats - IIT"
        and r.section_title == "Comment payer les frais ?"
        for r in results
    )


def test_search_over_samples_returns_only_published_versions(db, storage, provider, samples):
    index_all(db, storage, provider)
    results = search_chunks(db, provider, "conditions d'admission moyenne minimale", k=20)
    published_ids = {d.id for d in samples if d.publication_status == PublicationStatus.published}
    draft_ids = {d.id for d in samples} - published_ids
    assert results and {r.document_id for r in results} <= published_ids
    assert not ({r.document_id for r in results} & draft_ids)
    assert all(
        r.version == 1
        for r in results
        if "conditions" in r.document_title.lower() and "IIT" in r.document_title
    )


def test_rag_evaluation_question_set_meets_retrieval_quality_targets(
    db, storage, provider, samples
):
    index_all(db, storage, provider, only_published=True)
    questions_path = Path(__file__).parents[1] / "data" / "rag_eval_questions.json"
    questions = [
        question
        for question in json.loads(questions_path.read_text(encoding="utf-8"))
        if question["language"] != "tn_ar" and question["relevant_document_titles"]
    ]
    reciprocal_ranks = []

    for question in questions:
        results = search_chunks(db, provider, question["query"], k=3)
        expected_titles = set(question["relevant_document_titles"])
        rank = next(
            (
                position
                for position, result in enumerate(results, start=1)
                if result.document_title in expected_titles
            ),
            None,
        )
        reciprocal_ranks.append(1 / rank if rank else 0)

    hit_rate_at_3 = sum(rank > 0 for rank in reciprocal_ranks) / len(questions)
    mean_reciprocal_rank_at_3 = sum(reciprocal_ranks) / len(reciprocal_ranks)
    assert hit_rate_at_3 >= 0.8, f"Hit@3={hit_rate_at_3:.2f}"
    assert mean_reciprocal_rank_at_3 >= 0.6, f"MRR@3={mean_reciprocal_rank_at_3:.2f}"


def test_institution_filter_over_samples(db, storage, provider, samples):
    index_all(db, storage, provider)
    results = search_chunks(db, provider, "frais de scolarité", k=10, institution_code="ISB")
    assert results and {r.institution_code for r in results} == {"ISB"}


def test_rag_check_returns_and_formats_results(db, storage, provider, samples):
    index_all(db, storage, provider)
    results = run_check(db, provider, "procédure de stage convention", k=2)
    assert len(results) == 2
    text = format_result(1, results[0])
    assert text.startswith("1. [") and results[0].document_title in text and "Section :" in text
    assert "\n" not in text.split("\n")[2].strip()  # l'extrait tient sur une ligne


def test_rag_check_with_nothing_indexed_returns_empty(db, provider, samples):
    assert run_check(db, provider, "frais de scolarité") == []
