"""SA-60 : orchestrateur de l'agent — boucle bornée, actions, liste blanche, replis."""

import json
from datetime import date
from typing import Any

from app.agents import orchestrator
from app.agents.prompts import AGENT_OUTPUT_SCHEMA
from app.agents.state import AgentState
from app.agents.tools import ToolContext, ToolRegistry, build_read_registry
from app.agents.tools.base import ToolResult, ToolSpec
from app.services import llm

JOUR = date(2026, 11, 23)


class FakeLLMClient(llm.LLMClient):
    """Renvoie les sorties préparées dans l'ordre et garde (messages, schéma) reçus."""

    def __init__(self, sorties: list[str | Exception]) -> None:
        super().__init__()
        self.sorties = list(sorties)
        self.appels: list[tuple[list[dict[str, str]], dict[str, Any] | None]] = []

    def chat(
        self, messages: list[dict[str, str]], response_format: dict[str, Any] | None = None
    ) -> str:
        self.appels.append((messages, response_format))
        sortie = self.sorties.pop(0)
        if isinstance(sortie, Exception):
            raise sortie
        return sortie


def sortie(reponse: str = "", *, intention: str = "INFO_FORMATION", action=None) -> str:
    payload: dict[str, Any] = {
        "langue": "fr",
        "intention": intention,
        "profil": {},
        "reponse": reponse,
    }
    if action is not None:
        payload["action"] = action
    return json.dumps(payload, ensure_ascii=False)


def echo(context: ToolContext, arguments: dict) -> ToolResult:
    return ToolResult(tool="echo", ok=True, data={"count": 1, "results": [{"x": 1}]})


def registry_echo() -> ToolRegistry:
    registry = ToolRegistry()
    spec = ToolSpec(name="echo", description="outil de test", parameters={}, handler=echo)
    registry.register(spec)
    return registry


def contexte() -> ToolContext:
    return ToolContext(db=None, provider=None, today=JOUR)  # type: ignore[arg-type]


def etat(question: str = "Bonjour") -> AgentState:
    return AgentState(question=question)


# --------------------------------------------------------------------------- advance
def test_sans_action_la_reponse_est_finale():
    client = FakeLLMClient([sortie("Voici la réponse.")])
    resultat = orchestrator.advance(
        etat(), client=client, registry=registry_echo(), tool_context=contexte()
    )
    assert resultat.action is None
    assert resultat.reponse == "Voici la réponse."
    assert resultat.rounds == 1
    assert resultat.tool_results == []


def test_le_schema_envoye_rend_action_obligatoire():
    client = FakeLLMClient([sortie("ok")])
    orchestrator.advance(etat(), client=client, registry=registry_echo(), tool_context=contexte())
    _, response_format = client.appels[0]
    assert response_format is AGENT_OUTPUT_SCHEMA
    assert "action" in response_format["properties"]
    assert "action" in response_format["required"]  # obligatoire : force le modèle à trancher


def test_action_sentinelle_none_est_une_reponse_finale():
    client = FakeLLMClient([sortie("Bonjour !", action={"tool": "none"})])
    resultat = orchestrator.advance(
        etat(), client=client, registry=registry_echo(), tool_context=contexte()
    )
    assert resultat.action is None
    assert resultat.reponse == "Bonjour !"
    assert resultat.tool_results == []


def test_une_action_execute_l_outil():
    client = FakeLLMClient([sortie(action={"tool": "echo", "arguments": {"a": 1}})])
    resultat = orchestrator.advance(
        etat(), client=client, registry=registry_echo(), tool_context=contexte()
    )
    assert resultat.action is not None and resultat.action.name == "echo"
    assert len(resultat.tool_results) == 1 and resultat.tool_results[0].ok is True
    assert resultat.tool_calls[0].arguments == {"a": 1}


def test_outil_hors_liste_blanche_n_est_pas_execute():
    client = FakeLLMClient([sortie(action={"tool": "supprimer_tout", "arguments": {}})])
    resultat = orchestrator.advance(
        etat(), client=client, registry=registry_echo(), tool_context=contexte()
    )
    assert resultat.tool_results[0].ok is False
    assert resultat.tool_results[0].error == "outil inconnu"


# ------------------------------------------------------------------------------- run
def test_run_s_arrete_sur_la_reponse_finale():
    client = FakeLLMClient([sortie("Direct.")])
    resultat = orchestrator.run(
        etat(), client=client, registry=registry_echo(), tool_context=contexte()
    )
    assert resultat.repli is False and resultat.reponse == "Direct."
    assert resultat.rounds == 1


def test_run_action_puis_reponse_finale():
    client = FakeLLMClient(
        [sortie(action={"tool": "echo", "arguments": {}}), sortie("Terminé.")]
    )
    resultat = orchestrator.run(
        etat(), client=client, registry=registry_echo(), tool_context=contexte()
    )
    assert resultat.repli is False and resultat.reponse == "Terminé."
    assert len(resultat.tool_results) == 1
    # Le 2e appel contient le bloc de résultats, marqué comme données non fiables.
    assert "resultats_outils" in client.appels[1][0][-1]["content"]


def test_run_replie_apres_deux_echecs_d_outil():
    client = FakeLLMClient(
        [
            sortie(action={"tool": "inexistant", "arguments": {}}),
            sortie(action={"tool": "inexistant", "arguments": {}}),
            sortie("ne doit pas être appelé"),
        ]
    )
    resultat = orchestrator.run(
        etat(), client=client, registry=registry_echo(), tool_context=contexte()
    )
    assert resultat.repli is True and resultat.error == "outil_indisponible"
    assert len(client.appels) == 2  # une seule nouvelle tentative


def test_run_borne_par_max_rounds():
    client = FakeLLMClient(
        [
            sortie(action={"tool": "echo", "arguments": {"a": 1}}),
            sortie(action={"tool": "echo", "arguments": {"a": 2}}),
        ]
    )
    resultat = orchestrator.run(
        etat(), client=client, registry=registry_echo(), tool_context=contexte(), max_rounds=2
    )
    assert resultat.repli is True and resultat.error == "budget_rounds"
    assert len(client.appels) == 2


def test_run_un_appel_identique_est_clos_par_une_reponse_finale():
    """Le modèle qui redemande le même outil ne le réexécute pas : pas de repli, pas de doublon."""
    appel = sortie(action={"tool": "echo", "arguments": {"a": 1}})
    client = FakeLLMClient([appel, appel, sortie("Réponse finale.")])
    resultat = orchestrator.run(
        etat(), client=client, registry=registry_echo(), tool_context=contexte()
    )
    assert resultat.repli is False and resultat.reponse == "Réponse finale."
    assert len(resultat.tool_calls) == 1  # appel unique enregistré dans la trace
    assert len(resultat.tool_results) == 1
    assert len(client.appels) == 3  # décision, décision, tour final forcé


def test_run_un_appel_identique_avec_reponse_n_exige_pas_de_tour_supplementaire():
    appel = sortie(action={"tool": "echo", "arguments": {"a": 1}})
    final = sortie("Terminé.", action={"tool": "echo", "arguments": {"a": 1}})
    client = FakeLLMClient([appel, final])
    resultat = orchestrator.run(
        etat(), client=client, registry=registry_echo(), tool_context=contexte()
    )
    assert resultat.repli is False and resultat.reponse == "Terminé."
    assert len(client.appels) == 2
    assert len(resultat.tool_results) == 1


def test_run_borne_par_budget_de_temps():
    client = FakeLLMClient([sortie("jamais appelé")])
    resultat = orchestrator.run(
        etat(), client=client, registry=registry_echo(), tool_context=contexte(), total_timeout=0.0
    )
    assert resultat.repli is True and resultat.error == "budget_temps"
    assert client.appels == []


def test_le_registre_par_defaut_offre_les_outils_lecture():
    assert "search_official_documents" in build_read_registry().names()
