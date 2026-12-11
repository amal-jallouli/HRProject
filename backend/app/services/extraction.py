"""Extraction locale et tolérante aux erreurs des PDF et DOCX."""

import re
import unicodedata
import zipfile
from dataclasses import dataclass
from enum import StrEnum
from io import BytesIO
from pathlib import Path


class ExtractionStatus(StrEnum):
    ok = "ok"
    partial = "partial"
    unreadable = "unreadable"


@dataclass(frozen=True)
class ExtractedSection:
    heading: str | None
    level: int
    text: str
    page_start: int | None
    page_end: int | None


@dataclass(frozen=True)
class ExtractionResult:
    status: ExtractionStatus
    sections: list[ExtractedSection]
    page_count: int | None
    char_count: int
    warnings: list[str]

    @property
    def text(self) -> str:
        parts = []
        for section in self.sections:
            if section.heading:
                parts.append(section.heading)
            if section.text:
                parts.append(section.text)
        return "\n\n".join(parts)


def _normalise(value: str) -> str:
    value = unicodedata.normalize("NFC", value).replace("\xa0", " ")
    value = "".join(char for char in value if char in "\n\t" or ord(char) >= 32)
    return re.sub(r"\n{3,}", "\n\n", value).strip()


def _result(sections, pages, warnings):
    chars = sum(len(section.text) + len(section.heading or "") for section in sections)
    status = ExtractionStatus.ok if chars >= 50 else ExtractionStatus.unreadable
    if status == ExtractionStatus.ok and warnings:
        status = ExtractionStatus.partial
    return ExtractionResult(
        status,
        sections if status != ExtractionStatus.unreadable else [],
        pages,
        chars,
        warnings
        if warnings
        else (["Aucun texte extractible."] if status == ExtractionStatus.unreadable else []),
    )


def _body_size(lines: list[dict]) -> float:
    """Taille du corps de texte : médiane pondérée des lignes de paragraphe.

    On écarte les lignes de tableau, les marges (en-têtes, pieds de page) et les lignes courtes :
    ces éléments sont souvent en petits caractères et fausseraient la taille du corps, ce qui
    ferait passer du texte normal pour des titres.
    """

    def in_margin(line: dict) -> bool:
        return line["y0"] <= line["page_height"] * 0.05 or line["y1"] >= line["page_height"] * 0.93

    candidates = [
        line
        for line in lines
        if not line.get("row") and len(line["text"]) >= 40 and not in_margin(line)
    ]
    chosen = candidates or lines
    return _weighted_median([(line["size"], max(len(line["text"]), 1)) for line in chosen])


def _weighted_median(sizes: list[tuple[float, int]]) -> float:
    ordered = sorted(sizes)
    midpoint = sum(weight for _, weight in ordered) / 2
    current = 0
    for size, weight in ordered:
        current += weight
        if current >= midpoint:
            return size
    return 0


def _merge_rows(lines: list[dict]) -> list[dict]:
    """Réunit en une ligne « a | b | c » les cellules courtes situées à la même hauteur."""
    result: list[dict] = []
    index = 0
    while index < len(lines):
        group = [lines[index]]
        probe = index + 1
        while (
            probe < len(lines)
            and lines[probe]["page"] == group[0]["page"]
            and abs(lines[probe]["y0"] - group[0]["y0"]) < 2
        ):
            group.append(lines[probe])
            probe += 1
        short = all(len(line["text"]) < 80 for line in group)
        if len(group) > 1 and short:
            ordered = sorted(group, key=lambda line: line["x0"])
            joined = " | ".join(line["text"] for line in ordered)
            result.append({**ordered[0], "text": joined, "row": True})
        else:
            result.extend(group)
        index = probe
    return result


def _pdf_lines(document):
    lines = []
    for page_number, page in enumerate(document, 1):
        page_height = page.rect.height
        # Ordre de lecture : de haut en bas, puis de gauche à droite (les blocs PyMuPDF
        # suivent l'ordre de création du PDF, pas la lecture).
        raw_lines = [
            line for block in page.get_text("dict")["blocks"] for line in block.get("lines", [])
        ]
        raw_lines.sort(key=lambda line: (round(line["bbox"][1]), line["bbox"][0]))
        for line in raw_lines:
            spans = line.get("spans", [])
            text = _normalise("".join(span["text"] for span in spans))
            if not text:
                continue
            weight = max(len(text), 1)
            size = sum(span["size"] * len(span["text"]) for span in spans) / weight
            bold = any("bold" in span.get("font", "").lower() for span in spans)
            lines.append(
                {
                    "text": text,
                    "size": size,
                    "bold": bold,
                    "page": page_number,
                    "x0": line["bbox"][0],
                    "y0": line["bbox"][1],
                    "y1": line["bbox"][3],
                    "height": max(line["bbox"][3] - line["bbox"][1], 1),
                    "page_height": page_height,
                    "edge": line["bbox"][1] < page_height * 0.15
                    or line["bbox"][3] > page_height * 0.85,
                }
            )
    lines = _merge_rows(lines)
    return lines, _body_size(lines)


def _pdf_sections(lines, body_size: float) -> list[ExtractedSection]:
    sizes = sorted(
        {round(line["size"], 1) for line in lines if _is_heading(line, body_size)},
        reverse=True,
    )

    def level(line) -> int:
        return min(sizes.index(round(line["size"], 1)) + 1, 3)

    sections, heading, heading_level, start, end, paragraphs, previous, last_heading = (
        [],
        None,
        0,
        None,
        None,
        [],
        None,
        None,
    )

    def close() -> None:
        if heading is not None or paragraphs:
            sections.append(
                ExtractedSection(heading, heading_level, "\n\n".join(paragraphs), start, end)
            )

    for line in lines:
        if _is_heading(line, body_size):
            candidate_level = level(line)
            can_merge = (
                heading is not None
                and last_heading is not None
                and line["page"] == last_heading["page"]
                and candidate_level == heading_level
                and round(line["size"], 1) == round(last_heading["size"], 1)
                and line["y0"] - last_heading["y1"] < last_heading["height"] * 1.5
                and len(f"{heading} {line['text']}") <= 120
            )
            if can_merge:
                heading = f"{heading} {line['text']}"
                last_heading = line
                continue
            close()
            heading, heading_level, start, end, paragraphs, previous, last_heading = (
                line["text"],
                candidate_level,
                line["page"],
                line["page"],
                [],
                None,
                line,
            )
            continue
        if start is None:
            start = line["page"]
        end = line["page"]
        text = line["text"]
        is_bullet = bool(re.match(r"(?:[-•]|\d+[.)])\s+", text)) or " | " in text
        gap = (
            previous
            and line["page"] == previous["page"]
            and line["y0"] - previous["y1"] > previous["height"] * 1.5
        )
        if not paragraphs or gap or is_bullet:
            paragraphs.append(text)
        elif paragraphs[-1].endswith("-") and text[:1].islower():
            paragraphs[-1] = f"{paragraphs[-1][:-1]}{text}"
        else:
            paragraphs[-1] = f"{paragraphs[-1]} {text}"
        previous = line
        last_heading = None
    close()
    return sections


def _is_heading(line, body_size: float) -> bool:
    text = line["text"]
    is_document_label = text.startswith("Fiche formation :")
    return (
        len(text) <= 120
        and not text.endswith(".")
        and (" : " not in text or is_document_label)
        and (
            line["size"] >= body_size * 1.15 or (line["bold"] and line["size"] >= body_size * 1.05)
        )
    )


def _pdf(content: bytes) -> ExtractionResult:
    try:
        import fitz

        document = fitz.open(stream=content, filetype="pdf")
        if document.page_count > 500:
            return ExtractionResult(
                ExtractionStatus.unreadable,
                [],
                document.page_count,
                0,
                ["Document trop long."],
            )
        lines, body_size = _pdf_lines(document)
        page_text = dict.fromkeys(range(1, document.page_count + 1), 0)
        for line in lines:
            page_text[line["page"]] += len(line["text"])
        missing = [number for number, count in page_text.items() if count < 20]
        lines = [
            line
            for line in lines
            if not (
                (
                    line["y0"] <= line["page_height"] * 0.05
                    or line["y1"] >= line["page_height"] * 0.93
                )
                and line["size"] <= body_size * 0.9
            )
            and not re.fullmatch(r"(?:Page\s+)?\d+", line["text"], re.IGNORECASE)
        ]
        if document.page_count >= 3:
            repeated = {}
            for line in lines:
                if line["edge"] and len(line["text"]) <= 80:
                    repeated.setdefault(line["text"], set()).add(line["page"])
            blocked = {
                text for text, pages in repeated.items() if len(pages) / document.page_count >= 0.5
            }
            lines = [
                line
                for line in lines
                if line["text"] not in blocked and not re.fullmatch(r"\d+", line["text"])
            ]
        sections = _pdf_sections(lines, body_size) if lines else []
        warnings = (
            [f"Pages {', '.join(map(str, missing))} : aucun texte extractible (page scannée ?)"]
            if missing and sections
            else []
        )
        return _result(sections, document.page_count, warnings)
    except Exception:
        return ExtractionResult(
            ExtractionStatus.unreadable, [], None, 0, ["PDF illisible ou chiffré."]
        )


def _unique_cells(row):
    """Cellules d'une ligne sans doublon (une cellule fusionnée apparaît plusieurs fois)."""
    seen, cells = set(), []
    for cell in row.cells:
        if id(cell._tc) not in seen:
            seen.add(id(cell._tc))
            cells.append(cell)
    return cells


def _docx(content: bytes) -> ExtractionResult:
    try:
        with zipfile.ZipFile(BytesIO(content)) as archive:
            names = set(archive.namelist())
            if "word/document.xml" not in names:
                raise ValueError
        from docx import Document
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        document = Document(BytesIO(content))
        sections, heading, level, body = [], None, 0, []

        def close() -> None:
            if heading is not None or body:
                sections.append(ExtractedSection(heading, level, "\n\n".join(body), None, None))

        # Parcours dans l'ordre du document : paragraphes ET tableaux, à leur place.
        for element in document.element.body.iterchildren():
            if element.tag.endswith("}tbl"):
                table = Table(element, document)
                body.extend(
                    " | ".join(_normalise(cell.text) for cell in _unique_cells(row))
                    for row in table.rows
                )
                continue
            if not element.tag.endswith("}p"):
                continue
            paragraph = Paragraph(element, document)
            text = _normalise(paragraph.text)
            if not text:
                continue
            style = paragraph.style.name if paragraph.style is not None else ""
            match = re.match(r"Heading (\d+)", style)
            if style == "Title" or match:
                close()
                heading, level, body = (
                    text,
                    min(int(match.group(1)) if match else 1, 3),
                    [],
                )
            else:
                body.append(f"- {text}" if style in {"List Bullet", "List Number"} else text)
        close()
        return _result(sections, None, [])
    except Exception:
        return ExtractionResult(
            ExtractionStatus.unreadable, [], None, 0, ["DOCX illisible ou corrompu."]
        )


def extract_document(content: bytes, content_type: str) -> ExtractionResult:
    if content_type == "application/pdf":
        return _pdf(content)
    if content_type == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        return _docx(content)
    return ExtractionResult(
        ExtractionStatus.unreadable,
        [],
        None,
        0,
        ["Type de document non pris en charge."],
    )


def extract_from_path(path: Path, content_type: str) -> ExtractionResult:
    return extract_document(path.read_bytes(), content_type)


def extract_from_storage(storage, key: str, content_type: str) -> ExtractionResult:
    with storage.open(key) as file:
        return extract_document(file.read(), content_type)
