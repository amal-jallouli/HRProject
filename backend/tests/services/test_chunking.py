"""Découpage en passages (SA-45) : règles de chunking, sans base de données."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.core.config import settings as real_settings
from app.services.chunking import chunk_document
from app.services.extraction import (
    ExtractedSection,
    ExtractionResult,
    ExtractionStatus,
    extract_document,
)

SAMPLE_DIR = Path(__file__).parents[2] / "sample_docs"
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
CFG = SimpleNamespace(
    CHUNK_TARGET_CHARS=300,
    CHUNK_MAX_CHARS=450,
    CHUNK_OVERLAP_CHARS=60,
    CHUNK_MIN_CHARS=120,
)


# Un chunk peut dépasser le maximum de la taille de la reprise (chevauchement).
LIMIT = CFG.CHUNK_MAX_CHARS + CFG.CHUNK_OVERLAP_CHARS + 2


def section(heading, text, level=2, pages=(1, 1)):
    return ExtractedSection(heading, level, text, pages[0], pages[1])


def result(*sections, status=ExtractionStatus.ok):
    chars = sum(len(s.text) for s in sections)
    return ExtractionResult(status, list(sections), 1, chars, [])


def chunk(*sections, title="Guide", cfg=CFG):
    return chunk_document(result(*sections), document_title=title, settings=cfg)


def words(n, prefix="mot"):
    return " ".join(f"{prefix}{i}" for i in range(n))


def sentences(n):
    return " ".join(f"Ceci est la phrase numéro {i} du document." for i in range(n))


def test_chunk_never_crosses_a_section_boundary():
    chunks = chunk(section("A", "alpha " * 30), section("B", "bravo " * 30))
    assert [c.section_title for c in chunks] == ["A", "B"]
    assert "bravo" not in chunks[0].content and "alpha" not in chunks[1].content


def test_paragraphs_are_packed_up_to_the_target_size():
    paragraphs = "\n\n".join(f"Paragraphe {i}. " + "x" * 80 for i in range(6))
    chunks = chunk(section("A", paragraphs))
    assert len(chunks) > 1
    assert all(len(c.content) <= LIMIT for c in chunks)
    assert "Paragraphe 0." in chunks[0].content and "Paragraphe 1." in chunks[0].content


def test_long_paragraph_is_split_on_sentence_boundaries():
    chunks = chunk(section("A", sentences(40)))
    assert len(chunks) > 1
    assert all(len(c.content) <= LIMIT for c in chunks)
    assert all(c.content.rstrip().endswith(".") for c in chunks)


def test_sentence_longer_than_the_maximum_is_split_on_whitespace():
    chunks = chunk(section("A", words(300)))
    assert len(chunks) > 1
    assert all(len(c.content) <= LIMIT for c in chunks)
    joined = " ".join(c.content for c in chunks)
    assert "mot0" in joined and "mot299" in joined


def test_overlap_repeats_the_end_of_the_previous_chunk_starting_on_a_whole_word():
    original = sentences(40)
    chunks = chunk(section("A", original))
    original_words = set(original.split())
    for previous, following in zip(chunks, chunks[1:], strict=False):
        first_word = following.content.split()[0]
        assert first_word in original_words  # jamais « umero » ou un mot coupé
        assert following.content.split("\n\n")[0] in previous.content


def test_there_is_no_overlap_between_two_sections():
    chunks = chunk(section("A", sentences(30)), section("B", "Texte propre à B. " * 12))
    last_of_a = [c for c in chunks if c.section_title == "A"][-1]
    first_of_b = [c for c in chunks if c.section_title == "B"][0]
    assert "phrase numéro" not in first_of_b.content
    assert "Texte propre" not in last_of_a.content


def test_heading_without_text_is_merged_with_the_next_section():
    chunks = chunk(section("Partie", ""), section("Détail", "Contenu du détail. " * 10))
    assert len(chunks) == 1 and chunks[0].section_title == "Partie / Détail"


def test_last_heading_without_text_is_merged_with_the_previous_section():
    chunks = chunk(section("Détail", "Contenu du détail. " * 10), section("Fin", ""))
    assert len(chunks) == 1 and chunks[0].section_title == "Détail / Fin"


def test_short_but_complete_sections_stay_separate():
    chunks = chunk(
        section("Question 1 ?", "Réponse un."),
        section("Question 2 ?", "Réponse deux."),
        section("Question 3 ?", "Réponse trois."),
    )
    assert [c.section_title for c in chunks] == [
        "Question 1 ?",
        "Question 2 ?",
        "Question 3 ?",
    ]
    assert [c.content for c in chunks] == [
        "Réponse un.",
        "Réponse deux.",
        "Réponse trois.",
    ]


def test_document_title_with_short_subtitle_joins_the_first_real_section():
    chunks = chunk(
        section("Titre du document", "Sous-titre 2026", level=1),
        section("Introduction", "Texte de l'introduction. " * 8),
    )
    assert len(chunks) == 1
    assert chunks[0].section_title == "Introduction"
    assert chunks[0].content.startswith("Sous-titre 2026")


def test_table_rows_are_never_split_in_the_middle():
    rows = [f"Formation {i} | {10 + i}.00 / 20 | Mathématiques, Informatique" for i in range(30)]
    chunks = chunk(section("Tableau", "\n\n".join(rows)))
    assert len(chunks) > 1
    produced = [line for c in chunks for line in c.content.split("\n\n")]
    assert all(line in rows for line in produced)  # chaque ligne est entière


def test_chunking_is_deterministic():
    sections = [section("A", sentences(25)), section("B", words(120))]
    assert chunk(*sections) == chunk(*sections)


def test_indexes_are_contiguous_and_no_chunk_is_empty():
    chunks = chunk(section("A", sentences(30)), section("B", "   \n\n  "), section("C", words(80)))
    assert [c.index for c in chunks] == list(range(len(chunks)))
    assert all(c.content.strip() for c in chunks)


def test_unreadable_extraction_produces_no_chunk():
    unreadable = ExtractionResult(ExtractionStatus.unreadable, [], None, 0, ["illisible"])
    assert chunk_document(unreadable, document_title="Guide", settings=CFG) == []


def test_partial_extraction_still_produces_chunks():
    partial = result(section("A", "Texte exploitable. " * 10), status=ExtractionStatus.partial)
    assert chunk_document(partial, document_title="Guide", settings=CFG)


def test_pages_are_propagated_from_the_section():
    chunks = chunk(section("A", sentences(30), pages=(2, 3)))
    assert all(c.page_start == 2 and c.page_end == 3 for c in chunks)


def test_docx_sections_have_no_page_numbers():
    chunks = chunk(section("A", "Texte. " * 20, pages=(None, None)))
    assert chunks[0].page_start is None and chunks[0].page_end is None


def test_embed_text_contains_document_title_section_and_content():
    only = chunk(section("Débouchés", "Développeur web."), title="Fiche GL")[0]
    assert only.embed_text == "Fiche GL > Débouchés\n\nDéveloppeur web."


def test_embed_text_omits_missing_parts():
    no_heading = chunk(section(None, "Texte seul. " * 12, level=0), title="Fiche GL")[0]
    assert no_heading.embed_text.startswith("Fiche GL\n\n")
    no_title = chunk(section("A", "Texte. " * 12), title="")[0]
    assert no_title.embed_text.startswith("A\n\n")


# ------------------------------------------------------------------ sample documents
def _manifest():
    path = SAMPLE_DIR / "manifest.json"
    if not path.exists():
        pytest.skip("backend/sample_docs/manifest.json absent")
    return json.loads(path.read_text(encoding="utf-8"))


def _extract(entry):
    path = SAMPLE_DIR / entry["file"]
    content_type = "application/pdf" if path.suffix == ".pdf" else DOCX_TYPE
    return extract_document(path.read_bytes(), content_type)


def _chunks_of(entry):
    return chunk_document(_extract(entry), document_title=entry["title"], settings=real_settings)


def test_every_sample_document_produces_bounded_chunks():
    for entry in _manifest():
        chunks = _chunks_of(entry)
        assert chunks, entry["file"]
        limit = real_settings.CHUNK_MAX_CHARS + real_settings.CHUNK_OVERLAP_CHARS + 2
        assert all(len(c.content) <= limit for c in chunks), entry["file"]
        assert all("Document fictif" not in c.content for c in chunks), entry["file"]


def test_faq_gives_one_chunk_per_question_with_its_own_answer():
    entry = next(e for e in _manifest() if e["file"] == "iit_faq_candidats.pdf")
    chunks = _chunks_of(entry)
    titles = [c.section_title for c in chunks]
    assert len(chunks) == 6 and all(t.endswith("?") for t in titles)
    by_title = {c.section_title: c.content for c in chunks}
    assert "Paiement en 3 tranches" in by_title["Comment payer les frais ?"]
    assert "Paiement en 3 tranches" not in by_title["Quand se déroule l'entretien ?"]


def test_docx_table_stays_with_its_own_section():
    entry = next(e for e in _manifest() if e["file"] == "iit_guide_vie_etudiante.docx")
    chunks = _chunks_of(entry)
    services = next(c for c in chunks if c.section_title == "Services aux étudiants")
    assert "Scolarité | scolarite@iit.example" in services.content
    rules = next(c for c in chunks if c.section_title == "Règles de vie sur le campus")
    assert "scolarite@iit.example" not in rules.content


def test_admission_conditions_table_is_readable_row_by_row():
    entry = next(e for e in _manifest() if e["file"] == "iit_conditions_admission_2026-2027_v1.pdf")
    text = "\n".join(c.content for c in _chunks_of(entry))
    assert (
        "Cycle Ingénieur - Génie Civil | 12.00 / 20 | toutes les sections du baccalauréat" in text
    )
