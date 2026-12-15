"""Recherche vectorielle (SA-46) : seuls les passages publiés ET autorisés sont retournés."""

import io
import uuid
from pathlib import Path

import pymupdf
import pytest
from app.core.config import settings
from app.models import Document, DocumentChunk
from app.models.enums import DocumentType, PublicationStatus, UserRole
from app.services.embeddings import FakeEmbeddingProvider
from app.services.indexing import index_document
from app.services.retrieval import search_chunks
from app.services.storage import LocalFileStorage
from docx import Document as WordDocument

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PUBLISHED, DRAFT, ARCHIVED = (
    PublicationStatus.published,
    PublicationStatus.draft,
    PublicationStatus.archived,
)


@pytest.fixture(autouse=True)
def use_fake_embedding_score_range(monkeypatch):
    monkeypatch.setattr(settings, "RAG_MIN_SCORE", 0.0)


@pytest.fixture
def marker(tag) -> str:
    """Mot unique du test (lettres seulement : le faux fournisseur ignore les chiffres)."""
    return "zq" + "".join(chr(97 + int(char, 16)) for char in tag)


@pytest.fixture
def provider():
    return FakeEmbeddingProvider()


@pytest.fixture
def storage(tmp_path: Path):
    return LocalFileStorage(tmp_path)


def pdf_bytes(heading: str, body: str) -> bytes:
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((50, 70), heading, fontsize=18, fontname="hebo")
    for line in range(4):
        page.insert_text((50, 110 + 14 * line), body, fontsize=9.5, fontname="helv")
    return document.tobytes()


@pytest.fixture
def make_indexed(db, storage, provider, iit, marker):
    """Crée un document réel, l'indexe, puis fixe son état de publication."""

    def _make(
        *,
        text: str = "règles de dépôt du dossier",
        status=PUBLISHED,
        institution=None,
        program=None,
        doc_type=DocumentType.brochure,
        family_id=None,
        version=1,
        heading: str = "Dépôt du dossier",
        index: bool = True,
    ) -> Document:
        family = family_id or uuid.uuid4()
        key = f"documents/{family}/v{version}-{uuid.uuid4().hex}.pdf"
        storage.save(key, [pdf_bytes(heading, f"{marker} {text} {marker}")])
        document = Document(
            family_id=family,
            version=version,
            institution_id=(institution or iit).id,
            program_id=program.id if program else None,
            title=f"Guide {marker} v{version}",
            doc_type=doc_type,
            storage_key=key,
            content_type=PDF,
        )
        db.add(document)
        db.commit()
        if index:
            index_document(db, document, storage, provider)
        document.publication_status = status
        db.commit()
        return document

    return _make


def ids_of(results) -> set:
    return {result.document_id for result in results}


def search(db, provider, marker, **kwargs):
    return search_chunks(db, provider, f"{marker} dépôt dossier", **kwargs)


# ----------------------------------------------------------------- publication state
def test_only_published_documents_are_returned_to_the_public(db, provider, marker, make_indexed):
    published = make_indexed(status=PUBLISHED)
    make_indexed(status=DRAFT)
    make_indexed(status=ARCHIVED)
    assert ids_of(search(db, provider, marker)) == {published.id}


def test_archiving_a_published_document_removes_it_immediately(db, provider, marker, make_indexed):
    document = make_indexed(status=PUBLISHED)
    assert ids_of(search(db, provider, marker)) == {document.id}
    document.publication_status = ARCHIVED  # aucune réindexation
    db.commit()
    assert search(db, provider, marker) == []


def test_publishing_a_new_version_replaces_the_old_one_in_results(
    db, provider, marker, make_indexed
):
    family = uuid.uuid4()
    old = make_indexed(status=PUBLISHED, family_id=family, version=1)
    new = make_indexed(status=DRAFT, family_id=family, version=2)
    assert ids_of(search(db, provider, marker)) == {old.id}
    old.publication_status = ARCHIVED
    db.flush()
    new.publication_status = PUBLISHED
    db.commit()
    results = search(db, provider, marker)
    assert ids_of(results) == {new.id} and {r.version for r in results} == {2}


def test_public_results_never_include_drafts_even_when_asked(db, provider, marker, make_indexed):
    make_indexed(status=DRAFT)
    assert search(db, provider, marker, include_unpublished=True) == []


@pytest.mark.parametrize("role", [UserRole.candidate, UserRole.interviewer])
def test_include_unpublished_is_ignored_for_non_staff(
    db, provider, marker, make_indexed, make_user, role
):
    published = make_indexed(status=PUBLISHED)
    make_indexed(status=DRAFT)
    viewer = make_user(role)
    results = search(db, provider, marker, viewer=viewer, include_unpublished=True)
    assert ids_of(results) == {published.id}


def test_academic_sees_own_drafts_and_published_of_both_institutions(
    db, provider, marker, make_indexed, academic_iit, iit, isb
):
    own_draft = make_indexed(status=DRAFT, institution=iit)
    other_draft = make_indexed(status=DRAFT, institution=isb)
    own_published = make_indexed(status=PUBLISHED, institution=iit)
    other_published = make_indexed(status=PUBLISHED, institution=isb)
    make_indexed(status=ARCHIVED, institution=iit)
    results = search(db, provider, marker, viewer=academic_iit, include_unpublished=True)
    assert ids_of(results) == {own_draft.id, own_published.id, other_published.id}
    assert other_draft.id not in ids_of(results)


def test_academic_without_include_unpublished_sees_published_only(
    db, provider, marker, make_indexed, academic_iit, iit
):
    published = make_indexed(status=PUBLISHED, institution=iit)
    make_indexed(status=DRAFT, institution=iit)
    assert ids_of(search(db, provider, marker, viewer=academic_iit)) == {published.id}


def test_admin_sees_all_drafts_but_never_archived(
    db, provider, marker, make_indexed, admin, iit, isb
):
    drafts = [make_indexed(status=DRAFT, institution=i) for i in (iit, isb)]
    published = make_indexed(status=PUBLISHED)
    make_indexed(status=ARCHIVED)
    results = search(db, provider, marker, viewer=admin, include_unpublished=True)
    assert ids_of(results) == {drafts[0].id, drafts[1].id, published.id}


# -------------------------------------------------------------------------- filters
def test_institution_filter_is_case_insensitive_and_unknown_code_returns_nothing(
    db, provider, marker, make_indexed, iit, isb
):
    in_iit = make_indexed(institution=iit)
    in_isb = make_indexed(institution=isb)
    assert ids_of(search(db, provider, marker, institution_code="isb")) == {in_isb.id}
    assert ids_of(search(db, provider, marker, institution_code="IIT")) == {in_iit.id}
    assert search(db, provider, marker, institution_code="XXX") == []


def test_program_filter_includes_general_documents_by_default(
    db, provider, marker, make_indexed, make_program
):
    program, other = make_program("Prog A"), make_program("Prog B")
    for_program = make_indexed(program=program)
    general = make_indexed(program=None)
    make_indexed(program=other)
    results = search(db, provider, marker, program_id=program.id)
    assert ids_of(results) == {for_program.id, general.id}


def test_program_filter_can_exclude_general_documents(
    db, provider, marker, make_indexed, make_program
):
    program = make_program("Prog A")
    for_program = make_indexed(program=program)
    make_indexed(program=None)
    results = search(db, provider, marker, program_id=program.id, include_general=False)
    assert ids_of(results) == {for_program.id}


def test_doc_type_filter(db, provider, marker, make_indexed):
    faq = make_indexed(doc_type=DocumentType.faq)
    make_indexed(doc_type=DocumentType.brochure)
    results = search(db, provider, marker, doc_types=[DocumentType.faq])
    assert ids_of(results) == {faq.id}


# ------------------------------------------------------------------ index integrity
def test_chunks_of_another_embedding_model_are_never_returned(db, provider, marker, make_indexed):
    document = make_indexed()
    for chunk in db.query(DocumentChunk).filter_by(document_id=document.id):
        chunk.embedding_model = "autre-modele"
    db.commit()
    assert search(db, provider, marker) == []


def test_chunks_without_embedding_are_never_returned(db, provider, marker, make_indexed):
    document = make_indexed()
    for chunk in db.query(DocumentChunk).filter_by(document_id=document.id):
        chunk.embedding = None
    db.commit()
    assert search(db, provider, marker) == []


def test_unindexed_document_is_not_searchable(db, provider, marker, make_indexed):
    make_indexed(index=False, status=PUBLISHED)
    assert search(db, provider, marker) == []


# ------------------------------------------------------------------------- ranking
def test_a_passage_copied_from_a_document_ranks_first(
    db, provider, marker, make_indexed, make_user
):
    target = make_indexed(text="calendrier des préinscriptions et date limite", heading="Dates")
    make_indexed(text="frais de scolarité payables en trois tranches", heading="Frais")
    make_indexed(text="procédure de stage en entreprise", heading="Stage")
    results = search_chunks(db, provider, "calendrier préinscriptions date limite")
    assert results[0].document_id == target.id


def test_results_are_sorted_by_decreasing_score(db, provider, marker, make_indexed):
    for text in ("dépôt dossier", "dossier", "autre sujet sans rapport"):
        make_indexed(text=text)
    scores = [r.score for r in search(db, provider, marker)]
    assert scores == sorted(scores, reverse=True) and len(scores) == 3


def test_k_limits_the_number_of_results(db, provider, marker, make_indexed):
    for _ in range(4):
        make_indexed()
    assert len(search(db, provider, marker, k=2)) == 2


def test_search_returns_at_most_one_chunk_per_document_family(db, provider, make_indexed):
    first = make_indexed(text="robotique club campus")
    chunk = db.query(DocumentChunk).filter_by(document_id=first.id).first()
    for chunk_index in range(1, 4):
        db.add(
            DocumentChunk(
                document_id=first.id,
                chunk_index=chunk_index,
                content=chunk.content,
                section_title=chunk.section_title,
                page_start=chunk.page_start,
                page_end=chunk.page_end,
                embedding=chunk.embedding,
                embedding_model=chunk.embedding_model,
                char_count=chunk.char_count,
            )
        )
    make_indexed(text="robotique club étudiant", heading="Club étudiant")

    results = search_chunks(db, provider, "robotique club", k=3, min_score=0.0)

    assert len(results) == 2
    assert len({result.family_id for result in results}) == len(results)


def test_k_is_capped_at_twenty(db, provider, marker, storage, iit, monkeypatch):
    monkeypatch.setattr(settings, "RAG_MAX_CHUNKS_PER_FAMILY", 20)
    document = WordDocument()
    for number in range(25):
        document.add_heading(f"Partie {number}", 1)
        document.add_paragraph(f"{marker} contenu {number} " + "texte de remplissage " * 15)
    stream = io.BytesIO()
    document.save(stream)
    family = uuid.uuid4()
    key = f"documents/{family}/v1-{uuid.uuid4().hex}.docx"
    storage.save(key, [stream.getvalue()])
    row = Document(
        family_id=family,
        version=1,
        institution_id=iit.id,
        title=f"Long {marker}",
        doc_type=DocumentType.brochure,
        storage_key=key,
        content_type=DOCX,
        publication_status=PUBLISHED,
    )
    db.add(row)
    db.commit()
    index_document(db, row, storage, provider)
    assert len(search(db, provider, marker, k=100)) == 20
    assert len(search(db, provider, marker, k=0)) == 1  # borné à 1 au minimum


def test_min_score_filters_weak_matches(db, provider, marker, make_indexed):
    make_indexed()
    assert search(db, provider, marker, min_score=1.0) == []
    assert len(search(db, provider, marker, min_score=0.1)) == 1


def test_configured_min_score_is_applied_and_can_be_overridden(
    db, provider, marker, make_indexed, monkeypatch
):
    make_indexed()
    monkeypatch.setattr(settings, "RAG_MIN_SCORE", 1.0)

    assert search(db, provider, marker) == []
    assert search(db, provider, marker, min_score=0.0)


def test_search_normalizes_unicode_and_whitespace_before_embedding(db, provider, monkeypatch):
    queries = []
    embed_query = provider.embed_query

    def record_query(query: str) -> list[float]:
        queries.append(query)
        return embed_query(query)

    monkeypatch.setattr(provider, "embed_query", record_query)
    search_chunks(db, provider, "  cafe\u0301\t frais   ", min_score=0.0)

    assert queries == ["café frais"]


def test_min_score_must_be_optional_or_within_the_similarity_range():
    from app.schemas.rag import SearchIn

    assert SearchIn(query="frais").min_score is None
    assert SearchIn(query="frais", min_score=0.0).min_score == 0.0
    assert SearchIn(query="frais", min_score=1.0).min_score == 1.0
    with pytest.raises(ValueError):
        SearchIn(query="frais", min_score=1.01)


def test_empty_query_is_rejected(db, provider):
    with pytest.raises(ValueError, match="vide"):
        search_chunks(db, provider, "   ")


def test_results_expose_their_source(db, provider, marker, make_indexed, iit):
    document = make_indexed(heading="Dépôt du dossier", doc_type=DocumentType.faq)
    result = search(db, provider, marker)[0]
    assert result.document_id == document.id and result.family_id == document.family_id
    assert result.document_title == document.title and result.version == 1
    assert result.institution_code == "IIT" and result.doc_type == DocumentType.faq
    assert result.section_title == "Dépôt du dossier" and result.page_start == 1
    assert marker in result.content and -1.0 <= result.score <= 1.0
