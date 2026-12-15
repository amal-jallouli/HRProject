"""SA-60 : écriture de la trace d'exécution de l'agent (table `agent_runs`).

Journal **minimal** (SA-61 §6) : nom, arguments, nombre de résultats, latence et statut de chaque
appel d'outil. Le **contenu des documents n'est jamais enregistré**.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.agents.state import AgentState
from app.core.config import settings
from app.models import AgentRun


def _n_resultats(data: Any) -> int:
    """Nombre d'éléments renvoyés par un outil (0 si non déterminable)."""
    if isinstance(data, dict):
        for cle in ("count", "total"):
            valeur = data.get(cle)
            if isinstance(valeur, int):
                return valeur
        resultats = data.get("results")
        if isinstance(resultats, list):
            return len(resultats)
        return 1
    return 0


def entrees(state: AgentState) -> list[dict[str, Any]]:
    """Traduit les appels/resultats de l'état en journal sérialisable (sans contenu)."""
    return [
        {
            "name": call.name,
            "arguments": call.arguments,
            "n_results": _n_resultats(resultat.data),
            "latency_ms": resultat.latency_ms,
            "ok": resultat.ok,
        }
        for call, resultat in zip(state.tool_calls, state.tool_results, strict=False)
    ]


def enregistrer(
    db: Session,
    state: AgentState,
    *,
    latency_ms: int,
    conversation_id: Any = None,
    agent_name: str | None = None,
) -> AgentRun:
    """Enregistre une ligne `agent_runs` pour cette requête."""
    run = AgentRun(
        conversation_id=conversation_id,
        agent_name=agent_name or settings.AGENT_NAME,
        tool_calls=entrees(state),
        latency_ms=latency_ms,
    )
    db.add(run)
    db.commit()
    return run
