"""Extraction locale de PDF et DOCX, sans base de données ni réseau."""

from io import BytesIO
from pathlib import Path

import pytest
from app.services.extraction import ExtractionStatus, extract_document

fitz = pytest.importorskip("fitz", reason="PyMuPDF requis pour les tests d'extraction")
docx = pytest.importorskip("docx", reason="python-docx requis pour les tests d'extraction")

DOCX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def make_pdf(*pages: str) -> bytes:
    document = fitz.open()
    for text in pages:
        page = document.new_page()
        page.insert_text((72, 72), text, fontsize=12)
    return document.tobytes()


def make_structured_pdf() -> bytes:
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), "Titre du document", fontsize=22)
    page.insert_text(
        (72, 110),
        "Introduction suffisamment longue pour valider le document et préserver le texte.",
    )
    page.insert_text((72, 160), "Première section", fontsize=18)
    page.insert_text(
        (72, 190), "Texte de la première section avec assez de caractères pour l'extraction."
    )
    page.insert_text((72, 240), "Deuxième section", fontsize=16)
    page.insert_text(
        (72, 270), "Texte de la deuxième section avec assez de caractères pour l'extraction."
    )
    return document.tobytes()


def make_docx(paragraphs: list[tuple[str, str]]) -> bytes:
    document = docx.Document()
    for text, style in paragraphs:
        document.add_paragraph(text, style=style)
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def test_pdf_text_before_first_heading_is_kept() -> None:
    result = extract_document(
        make_pdf("Introduction avant titre suffisamment longue pour être un document lisible."),
        "application/pdf",
    )
    assert result.sections[0].heading is None


def test_pdf_title_and_headings_keep_levels_and_page_start() -> None:
    result = extract_document(make_structured_pdf(), "application/pdf")
    headings = [section for section in result.sections if section.heading]
    assert [section.heading for section in headings] == [
        "Titre du document",
        "Première section",
        "Deuxième section",
    ]
    assert [section.level for section in headings] == [1, 2, 3]
    assert all(section.page_start == 1 for section in headings)


def test_pdf_paragraph_continues_across_page_break() -> None:
    result = extract_document(
        make_pdf(
            "Première partie de phrase suffisamment longue pour garder le document lisible.",
            "suite de la phrase sur une autre page avec assez de texte pour l'extraction.",
        ),
        "application/pdf",
    )
    assert len(result.sections) == 1
    assert "Première partie" in result.sections[0].text
    assert "suite de la phrase" in result.sections[0].text
    assert result.sections[0].page_end == 2


def test_pdf_repeated_footer_is_removed() -> None:
    document = fitz.open()
    for number in range(3):
        page = document.new_page()
        page.insert_text(
            (72, 72), f"Contenu de la page {number} avec assez de texte pour extraction."
        )
        page.insert_text((72, 800), "SmartCampus - pied de page")
    result = extract_document(document.tobytes(), "application/pdf")
    assert "pied de page" not in result.text


def test_pdf_with_no_text_is_unreadable() -> None:
    document = fitz.open()
    document.new_page()
    result = extract_document(document.tobytes(), "application/pdf")
    assert result.status == ExtractionStatus.unreadable


@pytest.mark.parametrize("content", [b"garbage", b"%PDF-1.4 truncated"])
def test_invalid_pdf_never_raises(content: bytes) -> None:
    result = extract_document(content, "application/pdf")
    assert result.status == ExtractionStatus.unreadable


def test_docx_headings_and_accents_are_preserved() -> None:
    content = make_docx(
        [
            ("Présentation", "Title"),
            (
                "Étudiants à Sfax : cette présentation détaillée conserve les accents français "
                "et fournit assez de texte pour dépasser le seuil minimal d'extraction.",
                "Normal",
            ),
        ]
    )
    result = extract_document(content, DOCX_CONTENT_TYPE)
    assert result.status == ExtractionStatus.ok
    assert result.sections[0].heading == "Présentation"
    assert "Étudiants" in result.text


def test_docx_bullet_list_is_prefixed() -> None:
    content = make_docx(
        [
            (
                "Choix de parcours et informations complémentaires pour les candidats intéressés.",
                "Normal",
            ),
            ("Premier choix détaillé avec informations utiles pour la candidature.", "List Bullet"),
        ]
    )
    result = extract_document(
        content, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    assert "- Premier choix" in result.text


def test_short_docx_is_unreadable_with_french_warning() -> None:
    result = extract_document(make_docx([("Court", "Normal")]), DOCX_CONTENT_TYPE)
    assert result.status == ExtractionStatus.unreadable
    assert any("texte" in warning.lower() for warning in result.warnings)


def test_docx_empty_is_unreadable() -> None:
    result = extract_document(
        make_docx(
            [],
        ),
        DOCX_CONTENT_TYPE,
    )
    assert result.status == ExtractionStatus.unreadable


def test_corrupt_docx_is_unreadable() -> None:
    result = extract_document(
        b"PK\x03\x04corrupt",
        DOCX_CONTENT_TYPE,
    )
    assert result.status == ExtractionStatus.unreadable


def test_unknown_content_type_is_unreadable() -> None:
    assert extract_document(b"text", "text/plain").status == ExtractionStatus.unreadable


@pytest.mark.parametrize(
    "path",
    [
        *sorted((Path(__file__).parents[2] / "sample_docs").glob("*.pdf")),
        *sorted((Path(__file__).parents[2] / "sample_docs").glob("*.docx")),
    ],
)
def test_sample_documents_are_extractable(path: Path) -> None:
    content_type = "application/pdf" if path.suffix == ".pdf" else DOCX_CONTENT_TYPE
    result = extract_document(path.read_bytes(), content_type)
    assert result.status in {ExtractionStatus.ok, ExtractionStatus.partial}


@pytest.mark.parametrize("path", sorted((Path(__file__).parents[2] / "sample_docs").glob("*.pdf")))
def test_sample_pdf_has_headings(path: Path) -> None:
    result = extract_document(path.read_bytes(), "application/pdf")
    headings = [section.heading for section in result.sections if section.heading]
    assert len(headings) >= 2, headings


def test_iit_fiche_genie_logiciel_has_three_headings() -> None:
    path = Path(__file__).parents[2] / "sample_docs" / "iit_fiche_genie_logiciel.pdf"
    result = extract_document(path.read_bytes(), "application/pdf")
    headings = [section.heading for section in result.sections if section.heading]
    assert len(headings) >= 3, headings


def test_iit_fiche_genie_logiciel_sections_are_preserved() -> None:
    path = Path(__file__).parents[2] / "sample_docs" / "iit_fiche_genie_logiciel.pdf"
    result = extract_document(path.read_bytes(), "application/pdf")
    headings = [(section.heading, section.level) for section in result.sections if section.heading]
    assert headings == [
        ("Fiche formation - Génie Logiciel et Systèmes Intelligents", 1),
        ("Fiche formation : Licence en Informatique - Génie Logiciel et Systèmes Intelligents", 2),
        ("Présentation", 2),
        ("Débouchés", 2),
        ("Dossier de candidature", 2),
    ]
    assert "Niveau : Licence" in result.sections[1].text
    assert "Durée : 3 ans" in result.sections[1].text
    assert "Document fictif" not in result.text


def test_bold_body_key_values_are_not_headings() -> None:
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), "Titre principal", fontsize=18, fontname="hebo")
    page.insert_text((72, 110), "Niveau : Licence", fontsize=9.5, fontname="hebo")
    page.insert_text((72, 126), "Durée : 3 ans", fontsize=9.5, fontname="hebo")
    page.insert_text(
        (72, 142), "Texte régulier suffisamment long pour dépasser le seuil minimal requis."
    )
    result = extract_document(document.tobytes(), "application/pdf")
    assert [section.heading for section in result.sections if section.heading] == [
        "Titre principal"
    ]


def test_headings_separated_by_body_are_not_merged() -> None:
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), "Premier titre", fontsize=12.5, fontname="hebo")
    page.insert_text(
        (72, 95), "Texte intermédiaire suffisamment long pour être conservé dans le corps."
    )
    page.insert_text((72, 130), "Second titre", fontsize=12.5, fontname="hebo")
    page.insert_text(
        (72, 153), "Texte final suffisamment long pour dépasser le seuil de lisibilité."
    )
    result = extract_document(document.tobytes(), "application/pdf")
    assert [section.heading for section in result.sections if section.heading] == [
        "Premier titre",
        "Second titre",
    ]


def test_wrapped_heading_is_merged() -> None:
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), "Titre long sur deux", fontsize=12.5, fontname="hebo")
    page.insert_text((72, 88), "lignes consécutives", fontsize=12.5, fontname="hebo")
    page.insert_text(
        (72, 120), "Texte explicatif suffisamment long pour dépasser cinquante caractères."
    )
    result = extract_document(document.tobytes(), "application/pdf")
    assert [section.heading for section in result.sections if section.heading] == [
        "Titre long sur deux lignes consécutives"
    ]
