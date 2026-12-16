"""SA-62 : outil de recherche dans les documents officiels (RAG, lecture seule).

L'outil est une **fine enveloppe** autour de `retrieval.search_chunks` : la recherche vectorielle
et les filtres de publication ne sont jamais contournés. Le budget de contexte (SA-54,
`llm.limiter_contexte`) s'applique comme dans `rag_answer`.
"""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import BaseModel, Field

from app.agents.tools.base import ToolContext, ToolResult, ToolSpec
from app.models.enums import DocumentType
from app.schemas.llm import SourceOut
from app.services import llm
from app.services.retrieval import RetrievedChunk, search_chunks

NAME = "search_official_documents"


class _SearchIn(BaseModel):
    """Arguments acceptés pour la recherche documentaire."""

    query: str = Field(min_length=1, max_length=2000)
    k: int = Field(default=5, ge=1, le=20)
    institution_code: str | None = Field(default=None, min_length=2, max_length=20)
    program_id: uuid.UUID | None = None
    doc_types: list[DocumentType] | None = None


def _to_source(passage: RetrievedChunk) -> SourceOut:
    return SourceOut(
        chunk_id=passage.chunk_id,
        document_id=passage.document_id,
        document_title=passage.document_title,
        institution_code=passage.institution_code,
        section_title=passage.section_title,
        page_start=passage.page_start,
        page_end=passage.page_end,
        score=passage.score,
    )


def search_official_documents(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    params = _SearchIn.model_validate(arguments)
    passages = search_chunks(
        context.db,
        context.provider,
        params.query,
        k=params.k,
        viewer=context.viewer,
        institution_code=params.institution_code,
        program_id=params.program_id,
        doc_types=params.doc_types,
        include_unpublished=context.include_unpublished,
        include_general=True,
        excluded_sources=context.sources_exclues,
    )
    passages = llm.limiter_contexte(passages)  # SA-54 : bornage du contexte transmis au LLM
    data = [
        {
            "document_title": p.document_title,
            "institution_code": p.institution_code,
            "section_title": p.section_title,
            "page_start": p.page_start,
            "page_end": p.page_end,
            "score": p.score,
            "content": p.content,
        }
        for p in passages
    ]
    return ToolResult(
        tool=NAME,
        ok=True,
        data={"count": len(data), "results": data},
        sources=[_to_source(p) for p in passages],
    )


PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "Question ou mots-clés à rechercher dans les documents officiels.",
        },
        "k": {
            "type": "integer",
            "minimum": 1,
            "maximum": 20,
            "description": "Nombre de passages à retourner (défaut 5).",
        },
        "institution_code": {
            "type": "string",
            "description": "Restreindre à une institution, ex. « IIT » ou « ISB ».",
        },
        "program_id": {
            "type": "string",
            "description": "Restreindre à une formation (identifiant UUID).",
        },
        "doc_types": {
            "type": "array",
            "items": {"type": "string", "enum": [t.value for t in DocumentType]},
            "description": "Restreindre à certains types de documents.",
        },
    },
    "required": ["query"],
}

SPEC = ToolSpec(
    name=NAME,
    label="Recherche dans les documents officiels",
    description=(
        "Recherche dans les documents officiels PUBLIÉS (brochures, FAQ, conditions, procédures) "
        "de l'IIT et de l'ISB. À utiliser pour toute information administrative ou factuelle "
        "(frais, conditions d'admission, procédures). Renvoie des passages sourcés."
    ),
    parameters=PARAMETERS,
    handler=search_official_documents,
    kind="read",
)
