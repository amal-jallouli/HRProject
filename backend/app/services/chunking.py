"""Découpage déterministe des sections extraites.

Un chunk ne traverse jamais une section : paragraphes, listes et lignes de tableau restent groupés.
Les longues phrases sont découpées, avec chevauchement limité à une même section.
Les titres très courts sans corps sont fusionnés au voisin, et aucun chunk vide n'est émis.
"""

import re
from dataclasses import dataclass

from app.services.extraction import ExtractionResult, ExtractionStatus


@dataclass(frozen=True)
class Chunk:
    index: int
    content: str
    section_title: str | None
    page_start: int | None
    page_end: int | None
    embed_text: str


def _embed_text(title: str, section: str | None, content: str) -> str:
    prefix = " > ".join(part for part in (title, section) if part)
    return f"{prefix}\n\n{content}" if prefix else content


def _split(text: str, maximum: int) -> list[str]:
    parts, remaining = [], text.strip()
    while len(remaining) > maximum:
        positions = [
            match.end() for match in re.finditer(r"(?<=[.!?;])\s+", remaining[: maximum + 1])
        ]
        cut = positions[-1] if positions else remaining.rfind(" ", 0, maximum)
        cut = cut if cut > 0 else maximum
        parts.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()
    return [*parts, remaining] if remaining else parts


def _overlap_tail(text: str, size: int) -> str:
    """Fin du texte précédent reprise au début du chunk suivant (~size caractères).

    Pour un tableau ou une liste, on ne reprend que la dernière ligne entière (jamais une
    ligne coupée). Pour du texte, la reprise commence au début d'un mot entier.
    """
    if size <= 0:
        return ""
    last = text.rsplit("\n\n", 1)[-1]
    if " | " in last or last.startswith("- "):
        return last if len(last) <= size else ""
    if len(text) <= size:
        return text
    tail = text[-size:]
    if not text[-size - 1].isspace():  # on est tombé au milieu d'un mot : on le saute
        _, _, tail = tail.partition(" ")
    return tail.strip()


def _merge_short_sections(sections, minimum: int):
    """Fusionne uniquement ce qui n'a pas de sens seul.

    - un titre sans aucun texte est rattaché à la section suivante (titre « A / B »), ou à la
      précédente s'il est le dernier ;
    - le titre du document (premier titre de niveau 1) et son sous-titre court sont rattachés à
      la section suivante : le sous-titre devient le début de son contenu.
    Les sections courtes mais complètes (une question de FAQ et sa réponse) restent séparées.
    """
    merged = []
    index = 0
    while index < len(sections):
        section = sections[index]
        following = sections[index + 1] if index + 1 < len(sections) else None
        is_cover = index == 0 and section.level <= 1 and len(section.text) < minimum
        if following is not None and (is_cover or not section.text.strip()):
            title = following.heading if is_cover else _join_titles(section, following)
            section = type(following)(
                title,
                following.level,
                f"{section.text}\n\n{following.text}".strip() if is_cover else following.text,
                following.page_start if following.page_start else section.page_start,
                following.page_end,
            )
            index += 1
        elif not section.text.strip() and merged:
            previous = merged.pop()
            section = type(previous)(
                _join_titles(previous, section),
                previous.level,
                previous.text,
                previous.page_start,
                section.page_end or previous.page_end,
            )
        merged.append(section)
        index += 1
    return merged


def _join_titles(first, second) -> str | None:
    return " / ".join(part for part in (first.heading, second.heading) if part) or None


def chunk_document(result: ExtractionResult, *, document_title: str, settings) -> list[Chunk]:
    if result.status == ExtractionStatus.unreadable:
        return []
    output: list[Chunk] = []
    for section in _merge_short_sections(result.sections, settings.CHUNK_MIN_CHARS):
        paragraphs = [part.strip() for part in section.text.split("\n\n") if part.strip()]
        units = [
            piece
            for paragraph in paragraphs
            for piece in _split(paragraph, settings.CHUNK_MAX_CHARS)
        ]
        current = ""
        for unit in units:
            candidate = f"{current}\n\n{unit}".strip()
            if current and len(candidate) > settings.CHUNK_TARGET_CHARS:
                output.append(
                    Chunk(
                        len(output),
                        current,
                        section.heading,
                        section.page_start,
                        section.page_end,
                        _embed_text(document_title, section.heading, current),
                    )
                )
                overlap = _overlap_tail(current, settings.CHUNK_OVERLAP_CHARS)
                current = f"{overlap}\n\n{unit}".strip()
            else:
                current = candidate
        if current:
            output.append(
                Chunk(
                    len(output),
                    current,
                    section.heading,
                    section.page_start,
                    section.page_end,
                    _embed_text(document_title, section.heading, current),
                )
            )
    return output
