"""SA-62 : outils en lecture seule (RAG + catalogue) exécutés via le registre."""

import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path

import pymupdf
import pytest
from app.agents.tools import build_read_registry
from app.agents.tools.base import ToolContext
from app.core.config import settings
from app.models import Document, Subject
from app.models.enums import DocumentType, PublicationStatus
from app.services.embeddings import FakeEmbeddingProvider
from app.services.indexing import index_document
from app.services.storage import LocalFileStorage

PDF = "application/pdf"
PUBLISHED, DRAFT = PublicationStatus.published, PublicationStatus.draft
TODAY = date(2026, 11, 23)


@pytest.fixture(autouse=True)
def use_fake_embedding_score_range(monkeypatch):
    monkeypatch.setattr(settings, "RAG_MIN_SCORE", 0.0)


@pytest.fixture
def provider():
    return FakeEmbeddingProvider()


@pytest.fixture
def storage(tmp_path: Path):
    return LocalFileStorage(tmp_path)


@pytest.fixture
def ctx(db, provider) -> ToolContext:
    return ToolContext(db=db, provider=provider, today=TODAY)


@pytest.fixture
def marker(tag) -> str:
    """Mot unique du test (lettres seulement : le faux fournisseur ignore les chiffres)."""
    return "zq" + "".join(chr(97 + int(char, 16)) for char in tag)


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

    def _make(*, text: str = "règles de dépôt du dossier", status=PUBLISHED, **kw) -> Document:
        family = uuid.uuid4()
        key = f"documents/{family}/v1-{uuid.uuid4().hex}.pdf"
        storage.save(key, [pdf_bytes("Dépôt du dossier", f"{marker} {text} {marker}")])
        document = Document(
            family_id=family,
            version=1,
            institution_id=iit.id,
            title=f"Guide {marker}",
            doc_type=DocumentType.brochure,
            storage_key=key,
            content_type=PDF,
        )
        db.add(document)
        db.commit()
        index_document(db, document, storage, provider)
        document.publication_status = status
        db.commit()
        return document

    return _make


def run(name: str, ctx: ToolContext, arguments: dict):
    return build_read_registry().execute(name, ctx, arguments)


# ----------------------------------------------------------------- recherche (RAG)
def test_search_official_documents_renvoie_le_passage_et_ses_sources(ctx, marker, make_indexed):
    document = make_indexed()
    result = run("search_official_documents", ctx, {"query": f"{marker} dépôt dossier"})
    assert result.ok is True and result.data["count"] >= 1
    assert {source.document_id for source in result.sources} == {document.id}
    assert marker in result.data["results"][0]["content"]


def test_search_official_documents_exclut_les_brouillons(ctx, marker, make_indexed):
    published = make_indexed(status=PUBLISHED)
    make_indexed(status=DRAFT)
    result = run("search_official_documents", ctx, {"query": f"{marker} dépôt dossier"})
    assert {source.document_id for source in result.sources} == {published.id}


@pytest.mark.parametrize("arguments", [{}, {"query": ""}])
def test_search_official_documents_requete_invalide(ctx, arguments):
    result = run("search_official_documents", ctx, arguments)
    assert result.ok is False and result.error == "arguments invalides"


# --------------------------------------------------------------------- catalogue
def test_rechercher_formations_par_mot_cle(ctx, tag, make_program, make_year):
    program = make_program("Génie Logiciel")
    make_year(program)
    result = run("rechercher_formations", ctx, {"q": tag})
    assert result.ok is True and result.data["total"] == 1
    item = result.data["results"][0]
    assert item["name"] == program.name
    assert item["offer"]["academic_year"] == "2026-2027"
    assert float(item["offer"]["tuition_amount"]) == 7500.0


def test_rechercher_formations_filtre_par_institution(ctx, tag, make_program, isb):
    make_program("Prog IIT")
    programme_isb = make_program("Prog ISB", institution=isb)
    result = run("rechercher_formations", ctx, {"q": tag, "institution": "ISB"})
    assert [item["name"] for item in result.data["results"]] == [programme_isb.name]


def test_rechercher_formations_repli_par_mots(ctx, tag, make_program, make_year):
    """« licence informatique » ne matche pas en sous-chaîne « Licence en Informatique »."""
    program = make_program("Licence en Informatique")
    make_year(program)
    result = run("rechercher_formations", ctx, {"q": f"licence informatique {tag}"})
    assert result.ok is True and result.data["total"] == 1
    assert result.data["results"][0]["name"] == program.name


def test_le_repli_par_mots_respecte_les_filtres(ctx, tag, make_program, isb):
    make_program("Licence en Informatique")
    programme_isb = make_program("Licence en Informatique Appliquée", institution=isb)
    result = run(
        "rechercher_formations", ctx, {"q": f"licence informatique {tag}", "institution": "ISB"}
    )
    assert [item["name"] for item in result.data["results"]] == [programme_isb.name]
    assert result.data["total"] == 1


def test_details_formation_renvoie_la_formation_et_son_offre(ctx, make_program, make_year):
    program = make_program("Génie Logiciel")
    make_year(program)
    result = run("details_formation", ctx, {"program_id": str(program.id)})
    assert result.ok is True and result.data["id"] == str(program.id)
    assert result.data["offer"]["academic_year"] == "2026-2027"


def test_details_formation_introuvable(ctx):
    result = run("details_formation", ctx, {"program_id": str(uuid.uuid4())})
    assert result.ok is False and result.error == "Formation introuvable"


def test_matieres_formation_liste_et_filtre_par_semestre(ctx, db, tag, make_program):
    program = make_program("Génie Logiciel")
    db.add(Subject(program_id=program.id, name=f"Algo {tag}", semester=1, credits=3))
    db.add(Subject(program_id=program.id, name=f"Maths {tag}", semester=2, credits=4))
    db.commit()
    all_subjects = run("matieres_formation", ctx, {"program_id": str(program.id)})
    assert all_subjects.data["count"] == 2
    only_s2 = run("matieres_formation", ctx, {"program_id": str(program.id), "semestre": 2})
    assert [subject["name"] for subject in only_s2.data["results"]] == [f"Maths {tag}"]


def test_frais_formation_renvoie_l_offre_valide(ctx, make_program, make_year):
    program = make_program("Génie Logiciel")
    make_year(program, tuition_amount=Decimal("7500"))
    result = run("frais_formation", ctx, {"program_id": str(program.id)})
    assert result.ok is True and result.data["academic_year"] == "2026-2027"
    assert float(result.data["tuition_amount"]) == 7500.0


def test_frais_formation_sans_offre_valide(ctx, make_program):
    program = make_program("Sans offre")
    result = run("frais_formation", ctx, {"program_id": str(program.id)})
    assert result.ok is False


def test_arguments_invalides_sont_refuses(ctx):
    result = run("rechercher_formations", ctx, {"frais_max": -1})
    assert result.ok is False and result.error == "arguments invalides"
