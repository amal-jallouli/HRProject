"""SA-62 : outils de l'agent.

Expose le registre et les outils en **lecture seule** (RAG, catalogue, orientation SA-66).
Les outils d'écriture (escalade humaine, préinscription, rendez-vous) sont hors de ce périmètre
(voir SA-61 §8).
"""

from __future__ import annotations

from app.agents.tools import catalogue_tools, orientation_tools, rag_tools
from app.agents.tools.base import (
    ToolCall,
    ToolContext,
    ToolHandler,
    ToolKind,
    ToolResult,
    ToolSpec,
)
from app.agents.tools.registry import ToolRegistry

#: Outils en lecture seule disponibles pour l'agent.
READ_TOOLS: list[ToolSpec] = [rag_tools.SPEC, *catalogue_tools.SPECS, orientation_tools.SPEC]

__all__ = [
    "READ_TOOLS",
    "ToolCall",
    "ToolContext",
    "ToolHandler",
    "ToolKind",
    "ToolRegistry",
    "ToolResult",
    "ToolSpec",
    "build_read_registry",
]


def build_read_registry() -> ToolRegistry:
    """Construit un registre ne contenant que les outils en lecture seule."""
    registry = ToolRegistry()
    registry.register_all(READ_TOOLS)
    return registry
