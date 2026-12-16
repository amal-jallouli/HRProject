"""SA-66 : outil d'orientation personnalisée (lecture seule).

L'outil n'a aucun paramètre : il utilise la fiche du candidat tenue par le serveur
(`ToolContext.facts`). Profil incomplet -> il renvoie la question à poser ; sinon il renvoie des
recommandations expliquées, calculées par `services.orientation`.
"""

from __future__ import annotations

from typing import Any

from app.agents.tools.base import ToolContext, ToolResult, ToolSpec
from app.agents.tools.catalogue_tools import _resoudre_section, _resume_payload
from app.services import candidate_profile, catalogue, orientation

NAME = "recommander_formations"
#: Nombre maximal de formations comparées au profil.
_MAX_FORMATIONS = 200
AVIS = (
    "Comparaison avec les prérequis publiés uniquement : l'admission est décidée par un "
    "responsable académique."
)


def _a_demander(champs: list[str], question: str) -> ToolResult:
    data = {"profil_complet": False, "champs_demandes": champs, "question": question}
    return ToolResult(tool=NAME, ok=True, data=data)


def recommander_formations(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    facts = context.facts
    absents = candidate_profile.manquants(facts)
    suivante = candidate_profile.question_suivante(
        [champ for champ in absents if champ not in context.champs_demandes]
    )
    if suivante:
        return _a_demander(*suivante)

    sections = catalogue.list_bac_sections(context.db, context.today)
    trouvees = _resoudre_section(facts.bac_section, sections) if facts.bac_section else []
    if len(trouvees) > 1 and "section_precise" not in context.champs_demandes:
        return _a_demander(
            ["section_precise"], f"Quelle est ta section de bac exacte : {' ou '.join(trouvees)} ?"
        )

    formations, _ = catalogue.list_catalogue(
        context.db,
        today=context.today,
        q=None,
        level=None,
        institution=None,
        skill=None,
        bac_section=None,
        max_tuition=None,
        offset=0,
        size=_MAX_FORMATIONS,
    )
    resultat = orientation.orienter(
        formations, facts, section=trouvees[0] if len(trouvees) == 1 else None
    )
    data: dict[str, Any] = {
        "profil_complet": not absents,
        "profil_utilise": facts.model_dump(mode="json", exclude_none=True),
        "recommandations": [
            {
                **_resume_payload(e.program, e.offer),
                "raisons": e.raisons,
                "a_verifier": e.a_verifier,
            }
            for e in resultat.recommandees
        ],
        "non_retenues": [
            {"name": e.program.name, "obstacles": e.obstacles} for e in resultat.non_retenues
        ],
        "avis": AVIS,
    }
    if resultat.avertissements:
        data["avertissements"] = resultat.avertissements
    data["count"] = len(resultat.recommandees)
    return ToolResult(tool=NAME, ok=True, data=data)


SPEC = ToolSpec(
    name=NAME,
    label="Orientation personnalisée",
    description=(
        "Conseil d'orientation : compare le profil du candidat (diplôme, section de bac, moyenne, "
        "intérêts, objectif) aux prérequis officiels. Renvoie la question à poser si le profil est "
        "incomplet, sinon des recommandations expliquées. Sans argument."
    ),
    parameters={"type": "object", "properties": {}},
    handler=recommander_formations,
    kind="read",
)
