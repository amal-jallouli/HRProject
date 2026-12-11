"""Extraction (SA-44) : cas réels qui ont mis en défaut l'extracteur (tableaux, pied de page)."""

import io
import json
from pathlib import Path

import pymupdf
import pytest
from app.services.extraction import ExtractionStatus, extract_document
from docx import Document as WordDocument

SAMPLE_DIR = Path(__file__).parents[2] / "sample_docs"
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
BODY = "Le candidat doit fournir un dossier complet avant la date limite de dépôt."


def make_pdf(items) -> bytes:
    """items : (y, taille, texte[, gras[, x]]). Une seule page A4."""
    document = pymupdf.open()
    page = document.new_page()
    for item in items:
        y, size, text, *rest = item
        bold = rest[0] if rest else False
        x = rest[1] if len(rest) > 1 else 50
        page.insert_text((x, y), text, fontsize=size, fontname="hebo" if bold else "helv")
    return document.tobytes()


def headings(result):
    return [section.heading for section in result.sections]


def table_rows(n=10):
    """Un tableau de petits caractères (8 pt) : 3 colonnes, n lignes."""
    items = [(200, 8, "Formation", False, 50), (200, 8, "Moyenne", False, 250)]
    items.append((200, 8, "Sections de bac", False, 330))
    for i in range(n):
        y = 216 + 16 * i
        items += [
            (y, 8, f"Cycle numéro {i}", False, 50),
            (y, 8, f"{10 + i}.00 / 20", False, 250),
            (y, 8, "toutes les sections", False, 330),
        ]
    return items


def document_with_small_table():
    return make_pdf(
        [
            (70, 18, "Conditions d'admission", True),
            (110, 12.5, "Conditions générales", True),
            (130, 9.5, BODY),
            (144, 9.5, BODY),
            (158, 9.5, BODY),
            *table_rows(),
            (500, 12.5, "Calendrier", True),
            (520, 9.5, BODY),
            (534, 9.5, BODY),
            (
                815,
                7.5,
                "Pied de page : document fictif de démonstration pour les tests unitaires",
            ),
            (830, 7.5, "Page 1"),
        ]
    )


def test_small_table_text_does_not_turn_body_text_into_headings():
    result = extract_document(document_with_small_table(), "application/pdf")
    assert headings(result) == [
        "Conditions d'admission",
        "Conditions générales",
        "Calendrier",
    ]


def test_footer_text_is_removed_on_a_single_page_document():
    result = extract_document(document_with_small_table(), "application/pdf")
    assert "Pied de page" not in result.text and "Page 1" not in result.text


def test_table_cells_on_the_same_line_become_one_row_with_separators():
    result = extract_document(document_with_small_table(), "application/pdf")
    text = result.text
    assert "Cycle numéro 3 | 13.00 / 20 | toutes les sections" in text
    assert "Formation | Moyenne | Sections de bac" in text


def test_each_table_row_is_its_own_paragraph():
    result = extract_document(document_with_small_table(), "application/pdf")
    general = next(s for s in result.sections if s.heading == "Conditions générales")
    rows = [p for p in general.text.split("\n\n") if " | " in p]
    assert len(rows) == 11 and all(row.count(" | ") == 2 for row in rows)


def test_body_text_keeps_its_paragraph_before_the_table():
    result = extract_document(document_with_small_table(), "application/pdf")
    general = next(s for s in result.sections if s.heading == "Conditions générales")
    assert general.text.split("\n\n")[0].startswith("Le candidat doit fournir")


# --------------------------------------------------------------------------- DOCX
def make_docx(build) -> bytes:
    document = WordDocument()
    build(document)
    stream = io.BytesIO()
    document.save(stream)
    return stream.getvalue()


def test_docx_table_stays_in_the_section_where_it_appears():
    def build(d):
        d.add_heading("Guide", 0)
        d.add_heading("Services", 1)
        d.add_paragraph("Le campus propose plusieurs services aux étudiants inscrits.")
        table = d.add_table(rows=2, cols=2)
        table.cell(0, 0).text, table.cell(0, 1).text = "Service", "Contact"
        table.cell(1, 0).text, table.cell(1, 1).text = (
            "Scolarité",
            "scolarite@iit.example",
        )
        d.add_heading("Règles", 1)
        d.add_paragraph("Le respect des horaires et du matériel est exigé de chaque étudiant.")

    result = extract_document(make_docx(build), DOCX_TYPE)
    services = next(s for s in result.sections if s.heading == "Services")
    rules = next(s for s in result.sections if s.heading == "Règles")
    assert "Scolarité | scolarite@iit.example" in services.text
    assert "scolarite" not in rules.text


def test_docx_paragraph_after_a_table_belongs_to_the_same_section():
    def build(d):
        d.add_heading("Section", 1)
        table = d.add_table(rows=1, cols=2)
        table.cell(0, 0).text, table.cell(0, 1).text = "Clé", "Valeur"
        d.add_paragraph("Texte après le tableau, dans la même section du document.")

    result = extract_document(make_docx(build), DOCX_TYPE)
    assert len(result.sections) == 1
    assert result.sections[0].text.splitlines()[0] == "Clé | Valeur"
    assert "Texte après le tableau" in result.sections[0].text


def test_docx_merged_cells_are_not_repeated():
    def build(d):
        d.add_heading("Section", 1)
        d.add_paragraph("Un paragraphe d'introduction suffisamment long pour être lu.")
        table = d.add_table(rows=1, cols=3)
        merged = table.cell(0, 0).merge(table.cell(0, 1))
        merged.text = "Cellule fusionnée"
        table.cell(0, 2).text = "Autre"

    result = extract_document(make_docx(build), DOCX_TYPE)
    assert "Cellule fusionnée | Autre" in result.text
    assert result.text.count("Cellule fusionnée") == 1


def test_docx_heading_without_body_is_kept_as_an_empty_section():
    def build(d):
        d.add_heading("Titre seul", 1)
        d.add_heading("Partie", 2)
        d.add_paragraph("Un contenu assez long pour dépasser le seuil minimal de lisibilité.")

    result = extract_document(make_docx(build), DOCX_TYPE)
    assert headings(result) == ["Titre seul", "Partie"]
    assert result.sections[0].text == ""


# ------------------------------------------------------------------ sample files
def _manifest():
    path = SAMPLE_DIR / "manifest.json"
    if not path.exists():
        pytest.skip("backend/sample_docs/manifest.json absent")
    return json.loads(path.read_text(encoding="utf-8"))


def test_no_sample_document_keeps_footer_text_or_long_headings():
    for entry in _manifest():
        path = SAMPLE_DIR / entry["file"]
        kind = "application/pdf" if path.suffix == ".pdf" else DOCX_TYPE
        result = extract_document(path.read_bytes(), kind)
        assert result.status == ExtractionStatus.ok, entry["file"]
        assert "Document fictif" not in result.text, entry["file"]
        found = [h for h in headings(result) if h]
        assert all(len(h) <= 120 for h in found), (entry["file"], found)


def test_admission_conditions_sections_are_the_real_headings():
    path = SAMPLE_DIR / "iit_conditions_admission_2026-2027_v1.pdf"
    if not path.exists():
        pytest.skip("PDF d'exemple absent")
    result = extract_document(path.read_bytes(), "application/pdf")
    assert headings(result) == [
        "Conditions d'admission 2026-2027 - IIT",
        "Conditions générales d'admission",
        "Conditions par formation",
        "Calendrier des candidatures",
        "Pièces à fournir",
    ]
    table = next(s for s in result.sections if s.heading == "Conditions par formation")
    assert "Cycle Ingénieur - Génie Civil | 12.00 / 20 | toutes les sections" in table.text


def test_fees_document_has_two_headings_and_a_fee_row_per_program():
    path = SAMPLE_DIR / "iit_frais_et_paiement_2026-2027.pdf"
    if not path.exists():
        pytest.skip("PDF d'exemple absent")
    result = extract_document(path.read_bytes(), "application/pdf")
    assert "Frais de scolarité 2026-2027" in headings(result)
    assert "Modalités de paiement" in headings(result)
    assert "Cycle Ingénieur - Génie Civil | 7 500 TND | 400 TND" in result.text
