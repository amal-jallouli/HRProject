"""SA-60 : état de l'agent, transmis de tour en tour à `advance`.

`ToolCall` et `ToolResult` vivent dans `app.agents.tools.base` (contrats des outils, SA-62)
et sont réutilisés ici pour ne pas dupliquer les définitions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.agents.tools.base import ToolCall, ToolResult
from app.schemas.llm import SourceOut


@dataclass
class AgentState:
    """Contexte d'un échange avec l'agent (voir SA-61 §4)."""

    question: str
    historique: list[dict[str, str]] = field(default_factory=list)
    fiche: dict[str, Any] = field(default_factory=dict)
    intention: str | None = None
    langue: str | None = None
    action: ToolCall | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_results: list[ToolResult] = field(default_factory=list)
    reponse: str = ""
    sources: list[SourceOut] = field(default_factory=list)
    needs_human: bool = False
    rounds: int = 0
    repli: bool = False
    error: str | None = None
