"""SA-62 : registre d'outils — liste blanche des outils appelables par l'agent.

Source de vérité : **un nom d'outil non enregistré n'est jamais exécutable**. `execute` renvoie
toujours un `ToolResult` (jamais d'exception) afin que l'orchestrateur décide ensuite de réessayer
ou de replier (voir SA-61 §7).

SA-63 durcit l'**exécution des actions** : un outil `requires_consent` n'est exécutable que si
son nom figure dans `ToolContext.consent` (consentement recueilli côté serveur), et l'exécution
d'un outil est bornée par `AGENT_TOOL_TIMEOUT_SECONDS`.
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError

from app.agents.tools.base import ToolContext, ToolResult, ToolSpec
from app.core.config import settings


class ToolRegistry:
    """Registre central des outils disponibles."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> ToolSpec:
        """Ajoute un outil ; refuse les doublons et les écritures non gardées."""
        if spec.name in self._tools:
            raise ValueError(f"Outil déjà enregistré : {spec.name}")
        if spec.kind == "write" and not spec.requires_consent:
            # Garde-fou de conception (SA-63) : toute action d'écriture exige un consentement.
            raise ValueError(f"Un outil d'écriture doit exiger un consentement : {spec.name}")
        self._tools[spec.name] = spec
        return spec

    def register_all(self, specs: Iterable[ToolSpec]) -> None:
        for spec in specs:
            self.register(spec)

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def specs(self) -> list[ToolSpec]:
        return [self._tools[name] for name in self.names()]

    def describe_json(self) -> list[dict[str, Any]]:
        """Descriptions sérialisables des outils, destinées au prompt du LLM."""
        return [
            {"name": spec.name, "description": spec.description, "parameters": spec.parameters}
            for spec in self.specs()
        ]

    def execute(self, name: str, context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
        """Exécute un outil de la liste blanche, sous consentement et budget de temps.

        Un nom inconnu, un consentement manquant, des arguments invalides, un délai dépassé ou
        une erreur métier produisent `ok=False` (sans lever d'exception) : la boucle de l'agent
        reste maîtrisée.
        """
        spec = self._tools.get(name)
        if spec is None:
            return ToolResult(tool=name, ok=False, error="outil inconnu")
        if spec.requires_consent and spec.name not in context.consent:
            # SA-63 : l'écriture est refusée faute de consentement explicite (jamais du LLM).
            return ToolResult(tool=name, ok=False, error="consentement requis")

        start = time.perf_counter()
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            result = pool.submit(spec.handler, context, arguments or {}).result(
                timeout=settings.AGENT_TOOL_TIMEOUT_SECONDS
            )
        except FuturesTimeout:
            # Le handler bloqué ne peut pas être tué : on borne l'attente et on replie.
            result = ToolResult(tool=name, ok=False, error="délai d'exécution dépassé")
        except ValidationError:
            result = ToolResult(tool=name, ok=False, error="arguments invalides")
        except HTTPException as exc:
            result = ToolResult(tool=name, ok=False, error=str(exc.detail))
        except Exception:  # noqa: BLE001 — un outil ne doit jamais faire échouer la boucle
            result = ToolResult(tool=name, ok=False, error="erreur d'exécution de l'outil")
        finally:
            pool.shutdown(wait=False)
        result.latency_ms = int((time.perf_counter() - start) * 1000)
        return result
