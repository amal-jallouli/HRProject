"""SA-65 : l'agent consulte formations, conditions et tarifs publiés, sans rien inventer."""

import json
from datetime import date
from decimal import Decimal

import pytest
from app.agents import orchestrator
from app.agents.state import AgentState
from app.agents.tools import build_read_registry
from app.agents.tools.base import ToolContext
from app.agents.tools.catalogue_tools import _resoudre_section
from app.models import Subject
from app.models.enums import ProgramLevel, PublicationStatus
from app.services import llm

TODAY = date(2026, 11, 23)
API = "/api/v1/catalogue/programs"
SECTIONS = [
    "Informatique",
    "Lettres",
    "Mathématiques",
    "Sciences expérimentales",
    "Sciences techniques",
    "Économie et gestion",
]


@pytest.fixture
def ctx(db) -> ToolContext:
    return ToolContext(db=db, provider=None, today=TODAY)  # type: ignore[arg-type]


def run(name: str, ctx: ToolContext, arguments: dict):
    return build_read_registry().execute(name, ctx, arguments)


# ------------------------------------------------------------ cohérence avec l'API publique
def test_les_frais_de_l_outil_sont_ceux_de_l_api(client, ctx, make_program, make_year):
    program = make_program()
    make_year(program, min_average=Decimal("12.50"), payment_terms="3 tranches")
    officiel = client.get(f"{API}/{program.id}/offer").json()
    result = run("frais_formation", ctx, {"program_id": str(program.id)})
    assert result.ok is True
    assert result.data == {**officiel, "devise": "TND"}


def test_la_liste_reprend_les_valeurs_de_l_api(client, ctx, tag, make_program, make_year):
    program = make_program()
    make_year(program, registration_fee=Decimal("300"), bac_sections=["Mathématiques"])
    officiel = client.get(API, params={"q": tag}).json()["items"][0]
    item = run("rechercher_formations", ctx, {"q": tag}).data["results"][0]
    assert item["id"] == officiel["id"] and item["institution"] == "IIT"
    assert item["offer"].pop("devise") == "TND"
    assert item["offer"] == {cle: officiel["offer"][cle] for cle in item["offer"]}


# ----------------------------------------------------------------- rien n'est inventé
def test_une_offre_non_publiee_est_signalee_sans_montant(ctx, tag, make_program, make_year):
    program = make_program()
    make_year(program, status=PublicationStatus.draft, tuition_amount=Decimal("9876"))
    item = run("rechercher_formations", ctx, {"q": tag}).data["results"][0]
    details = run("details_formation", ctx, {"program_id": str(program.id)}).data
    for donnees in (item, details):
        assert donnees["offer"] is None
        assert "officiellement publiés" in donnees["avertissement"]
        assert "9876" not in json.dumps(donnees)
    assert run("frais_formation", ctx, {"program_id": str(program.id)}).ok is False


def test_une_liste_partielle_est_signalee(ctx, tag, make_program):
    for numero in range(3):
        make_program(f"Parcours {numero}")
    data = run("rechercher_formations", ctx, {"q": tag, "limit": 2}).data
    assert data["total"] == 3 and len(data["results"]) == 2
    assert "2 formations affichées sur 3" in data["avertissements"][0]
    assert "avertissements" not in run("rechercher_formations", ctx, {"q": tag}).data


# -------------------------------------------------------------- formulations du candidat
@pytest.mark.parametrize(
    ("saisie", "attendu"),
    [
        ("Mathématiques", ["Mathématiques"]),
        ("maths", ["Mathématiques"]),
        ("bac math", ["Mathématiques"]),
        ("info", ["Informatique"]),
        ("Sciences de l'informatique", ["Informatique"]),
        ("sciences ex", ["Sciences expérimentales"]),
        ("technique", ["Sciences techniques"]),
        ("eco", ["Économie et gestion"]),
        ("lettres", ["Lettres"]),
        ("sciences", ["Sciences expérimentales", "Sciences techniques"]),  # ambigu
        ("Sport", []),
        ("bac", []),
    ],
)
def test_resolution_de_la_section_de_bac(saisie, attendu):
    assert _resoudre_section(saisie, SECTIONS) == attendu


@pytest.mark.parametrize("saisie", ["Mathématiques", "mathématiques", "maths", "bac math"])
def test_la_section_de_bac_filtre_malgre_la_formulation(ctx, tag, make_program, make_year, saisie):
    acceptee = make_program("Parcours A")
    make_year(acceptee, bac_sections=["Mathématiques"])
    make_year(make_program("Parcours B"), bac_sections=["Lettres"])
    data = run("rechercher_formations", ctx, {"q": tag, "bac_section": saisie}).data
    assert [item["id"] for item in data["results"]] == [str(acceptee.id)]


def test_une_section_inconnue_est_signalee(ctx, tag, make_program, make_year):
    make_year(make_program("Parcours A"), bac_sections=["Mathématiques"])
    libre = make_program("Parcours B")
    make_year(libre, bac_sections=None)
    data = run("rechercher_formations", ctx, {"q": tag, "bac_section": "Sport"}).data
    assert [item["id"] for item in data["results"]] == [str(libre.id)]
    assert "Sport" in data["avertissements"][0] and "Mathématiques" in data["avertissements"][0]


@pytest.mark.parametrize("niveau", ["ingenierie", "Ingénierie", "ingénieur", "Cycle ingénieur"])
def test_le_niveau_est_normalise(ctx, tag, make_program, niveau):
    program = make_program("Parcours A")
    make_program("Parcours B", level=ProgramLevel.licence)
    data = run("rechercher_formations", ctx, {"q": tag, "niveau": niveau}).data
    assert [item["id"] for item in data["results"]] == [str(program.id)]


def test_un_niveau_inconnu_reste_refuse(ctx):
    result = run("rechercher_formations", ctx, {"niveau": "doctorat"})
    assert result.ok is False and result.error == "arguments invalides"


def test_une_competence_sans_accent_est_trouvee(ctx, tag, make_program):
    program = make_program("Parcours A", skills_tags=["sécurité", tag])
    make_program("Parcours B", skills_tags=["réseaux"])
    data = run("rechercher_formations", ctx, {"competence": f"securite {tag}"}).data
    assert [item["id"] for item in data["results"]] == [str(program.id)]


def test_les_arguments_vides_sont_ignores(ctx, tag, make_program):
    make_program()
    arguments = {"q": tag, "niveau": "", "institution": "", "frais_max": None, "limit": None}
    result = run("rechercher_formations", ctx, arguments)
    assert result.ok is True and result.data["total"] == 1


# ---------------------------------------------------------------------- bout en bout
class FakeLLMClient(llm.LLMClient):
    """Cherche la formation, reprend son `id` pour lire les matières, puis répond."""

    def __init__(self, tag: str) -> None:
        super().__init__()
        self.tag = tag
        self.contextes: list[str] = []

    def chat(self, messages, response_format=None) -> str:
        contexte = messages[-1]["content"]
        self.contextes.append(contexte)
        action, reponse = {"tool": "none"}, ""
        if len(self.contextes) == 1:
            action = {"tool": "rechercher_formations", "arguments": {"q": self.tag}}
        elif len(self.contextes) == 2:
            bloc = contexte.split("<resultats_outils>")[1].split("</resultats_outils>")[0]
            program_id = json.loads(bloc)[0]["data"]["results"][0]["id"]
            action = {"tool": "matieres_formation", "arguments": {"program_id": program_id}}
        else:
            reponse = "Voici les matières."
        return json.dumps(
            {
                "langue": "fr",
                "intention": "INFO_FORMATION",
                "profil": {},
                "reponse": reponse,
                "action": action,
            }
        )


def test_l_agent_enchaine_recherche_puis_matieres(ctx, db, tag, make_program, make_year):
    program = make_program()
    make_year(program, tuition_amount=Decimal("7500"))
    db.add(Subject(program_id=program.id, name=f"Algo {tag}", semester=1, credits=3))
    db.commit()
    client = FakeLLMClient(tag)
    state = orchestrator.run(
        AgentState(question="Quelles matières ?"),
        client=client,
        registry=build_read_registry(),
        tool_context=ctx,
    )
    assert state.repli is False and state.reponse == "Voici les matières."
    assert [call.name for call in state.tool_calls] == [
        "rechercher_formations",
        "matieres_formation",
    ]
    assert "7500.00" in client.contextes[-1] and f"Algo {tag}" in client.contextes[-1]
