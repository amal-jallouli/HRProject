"""SA-70 : lecture des matières dans un relevé ou un descriptif (PDF, DOCX)."""

from decimal import Decimal
from io import BytesIO
from pathlib import Path

import pymupdf
import pytest
from app.models.enums import EquivalenceFileKind as Kind
from app.services import ocr
from app.services.transcripts import AUCUNE_MATIERE, SANS_CREDITS, SCAN, SCAN_LU, lire
from docx import Document

EXEMPLES = Path(__file__).resolve().parents[2] / "sample_equivalences"
PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def exemple(nom: str, kind: Kind = Kind.transcript):
    return lire((EXEMPLES / nom).read_bytes(), PDF if nom.endswith("pdf") else DOCX, kind)


def docx_tableau(*lignes: tuple[str, ...]) -> bytes:
    document = Document()
    document.add_paragraph("Relevé de notes de l'étudiant pour l'année universitaire 2025-2026.")
    tableau = document.add_table(rows=0, cols=len(lignes[0]))
    for ligne in lignes:
        for cellule, valeur in zip(tableau.add_row().cells, ligne, strict=True):
            cellule.text = valeur
    sortie = BytesIO()
    document.save(sortie)
    return sortie.getvalue()


@pytest.mark.parametrize("nom", ["releve_mastere_exemple.pdf", "releve_mastere_exemple.docx"])
def test_releve_de_deux_pages(nom):
    lecture = exemple(nom)
    assert lecture.status == "ok" and lecture.warnings == []
    assert len(lecture.matieres) == 14  # ni « Total » ni « Semestre »
    premiere = lecture.matieres[0]
    assert premiere.name == "Programmation orientée objet avancée"
    assert premiere.credits == 4
    assert premiere.grade == Decimal("14.10")  # la moyenne, pas la note de DS ou d'examen


def test_descriptif_avec_credits_volume_et_contenu():
    lecture = exemple("descriptif_matieres_exemple.docx", Kind.syllabus)
    assert len(lecture.matieres) == 11
    cloud = next(m for m in lecture.matieres if m.name == "Cloud et virtualisation")
    assert (cloud.credits, cloud.hours, cloud.grade) == (3, 28, None)
    assert "Docker" in cloud.content


def test_un_releve_scanne_est_lu_et_signale():
    """OCR réel : mêmes matières et mêmes valeurs que dans le PDF d'origine."""
    pytest.importorskip("rapidocr")
    lecture, original = exemple("releve_scanne_exemple.pdf"), exemple("releve_mastere_exemple.pdf")
    assert lecture.ocr is True and original.ocr is False
    assert lecture.matieres == original.matieres
    assert lecture.status == "partial" and lecture.warnings[0] == SCAN_LU


def test_une_photo_prise_de_biais_est_lue():
    pytest.importorskip("rapidocr")
    photo = (EXEMPLES / "releve_photo_exemple.jpg").read_bytes()
    lecture = lire(photo, "image/jpeg", Kind.transcript)
    premiere_page = exemple("releve_mastere_exemple.pdf").matieres[:7]
    assert lecture.ocr is True and lecture.matieres == premiere_page


@pytest.mark.parametrize("type_fichier", [PDF, "image/png"])
def test_une_image_sans_texte_est_signalee(type_fichier):
    document = pymupdf.open()
    image = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 400, 300), False)
    image.clear_with(255)
    contenu = image.tobytes("png")
    if type_fichier == PDF:
        page = document.new_page()
        page.insert_image(page.rect, stream=contenu)
        contenu = document.tobytes()
    lecture = lire(contenu, type_fichier, Kind.transcript)
    assert (lecture.status, lecture.matieres, lecture.warnings) == ("unreadable", [], [SCAN])


def test_sans_ocr_installe_le_candidat_est_prevenu(monkeypatch):
    def absent():
        raise ImportError("rapidocr")

    monkeypatch.setattr(ocr, "_moteur", absent)
    assert exemple("releve_scanne_exemple.pdf").warnings == [SCAN]


def test_un_pdf_normal_ne_passe_pas_par_l_ocr(monkeypatch):
    monkeypatch.setattr(ocr, "_moteur", lambda: pytest.fail("OCR inutile"))
    assert len(exemple("releve_mastere_exemple.pdf").matieres) == 14


def test_un_fichier_corrompu_ne_leve_pas_d_erreur():
    lecture = lire(b"%PDF-1.4 casse", PDF, Kind.transcript)
    assert lecture.status == "unreadable" and lecture.matieres == []


def test_les_coefficients_ne_sont_pas_pris_pour_des_credits():
    contenu = docx_tableau(
        ("Module", "Matière", "Coef", "Note"),
        ("GM 1", "Programmation Python", "3", "15"),
        ("GM 1", "Bases de données", "2", "ABS"),
    )
    lecture = lire(contenu, DOCX, Kind.transcript)
    assert [(m.name, m.credits, m.grade) for m in lecture.matieres] == [
        ("Programmation Python", None, 15)
    ]
    assert SANS_CREDITS in lecture.warnings


def test_une_valeur_impossible_reste_vide():
    contenu = docx_tableau(
        ("Matière", "ECTS", "Volume horaire", "Moyenne"),
        ("Réseaux", "5", "42h", "145"),
        ("Moyenne générale", "", "", "13"),
    )
    (reseaux,) = lire(contenu, DOCX, Kind.transcript).matieres
    assert (reseaux.credits, reseaux.hours, reseaux.grade) == (5, 42, None)


def test_un_tableau_pdf_sans_traits():
    document = pymupdf.open()
    page = document.new_page()
    lignes = [
        ("Matière", "Crédits", "Moyenne"),
        ("Programmation Web", "4", "12,50"),
        ("Intelligence artificielle", "3", "16,25"),
        ("Réseaux informatiques", "2", "11,00"),
    ]
    for rang, ligne in enumerate(lignes):
        for x, texte in zip((60, 300, 420), ligne, strict=True):
            page.insert_text((x, 100 + rang * 24), texte, fontsize=11)
    lecture = lire(document.tobytes(), PDF, Kind.transcript)
    assert [(m.name, m.credits, m.grade) for m in lecture.matieres] == [
        ("Programmation Web", 4, Decimal("12.50")),
        ("Intelligence artificielle", 3, Decimal("16.25")),
        ("Réseaux informatiques", 2, 11),
    ]


def test_un_document_sans_matiere_est_signale():
    document = Document()
    document.add_paragraph("Lettre de motivation. " * 10)
    sortie = BytesIO()
    document.save(sortie)
    lecture = lire(sortie.getvalue(), DOCX, Kind.transcript)
    assert lecture.matieres == [] and AUCUNE_MATIERE in lecture.warnings
