"""SA-62 : contrats des outils de l'agent (Tool Registry) — durcis par SA-63.

Un outil est décrit par un `ToolSpec` : nom, description (injectée dans le prompt), paramètres
au format JSON Schema, gestionnaire, et type (`read` / `write`). Le contexte d'exécution
(`ToolContext`) est **construit par l'application** : le LLM ne fournit jamais l'identité, le
rôle, le périmètre de publication ni le **consentement** (SA-63).

Voir `docs/architecture/SA-61_architecture_agentique.md` (§3.2, §4, §6).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.models import User
from app.models.enums import DocumentType
from app.schemas.llm import SourceOut
from app.schemas.visitor_memory import VisitorFacts
from app.services.embeddings import EmbeddingProvider

ToolKind = Literal["read", "write"]


@dataclass
class ToolContext:
    """Contexte d'exécution — fourni par le serveur, jamais par le LLM."""

    db: Session
    provider: EmbeddingProvider
    today: date
    viewer: User | None = None
    include_unpublished: bool = False
    visitor_token: str | None = None
    #: Noms d'outils pour lesquels le serveur a recueilli un consentement explicite (SA-63).
    #: Un outil `requires_consent` n'est exécutable que si son nom y figure.
    consent: frozenset[str] = frozenset()
    #: Fiche du candidat et informations déjà demandées, tenues par le serveur (SA-66).
    facts: VisitorFacts = field(default_factory=VisitorFacts)
    champs_demandes: frozenset[str] = frozenset()
    #: Sources désactivées par un responsable : (code institution, type de document) (SA-67).
    sources_exclues: frozenset[tuple[str, DocumentType]] = frozenset()


@dataclass(frozen=True)
class ToolCall:
    """Demande d'outil décidée par le LLM (nom + arguments)."""

    name: str
    arguments: dict[str, Any]


@dataclass
class ToolResult:
    """Résultat d'un outil. `data` contient des données non fiables pour le LLM."""

    tool: str
    ok: bool
    data: Any = None
    sources: list[SourceOut] = field(default_factory=list)
    error: str | None = None
    latency_ms: int = 0


ToolHandler = Callable[[ToolContext, dict[str, Any]], ToolResult]


@dataclass(frozen=True)
class ToolSpec:
    """Description d'un outil appelable."""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: ToolHandler
    kind: ToolKind = "read"
    requires_consent: bool = False
    label: str = ""  # nom affiché aux responsables (SA-67)
