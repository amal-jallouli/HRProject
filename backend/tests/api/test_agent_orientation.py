"""SA-66 : parcours d'orientation complet par l'API (LLM simulé, outil et mémoire réels)."""

import json
from decimal import Decimal

import pytest
from app.models.enums import ProgramLevel

from tests.api.test_agent_answer import SESSIONS, URL, api, redis_test  # noqa: F401

AUCUN = {"tool": "none"}
OUTIL = {"tool": "recommander_formations"}


def sortie(reponse="", *, intention="ORIENTATION", profil=None, action=AUCUN) -> str:
    return json.dumps(
        {
            "langue": "fr",
            "intention": intention,
            "profil": profil or {},
            "reponse": reponse,
            "action": action,
        },
        ensure_ascii=False,
    )


@pytest.fixture
def parler(api):  # noqa: F811
    """Envoie un message avec les sorties du modèle ; renvoie (réponse, résultat de l'outil)."""
    client, fake, headers = api

    def _parler(message: str, *sorties: str):
        fake.sorties, fake.appels = list(sorties), []
        r = client.post(URL, json={"message": message}, headers=headers)
        assert r.status_code == 200, r.text
        contexte = fake.appels[-1][0][-1]["content"]
        bloc = contexte.partition("<resultats_outils>")[2].partition("</resultats_outils>")[0]
        return r.json(), json.loads(bloc)[0]["data"] if bloc else None

    _parler.fiche = lambda: client.get(f"{SESSIONS}/me/memory", headers=headers).json()["facts"]
    return _parler


def test_parcours_complet_en_trois_messages(parler, tag, make_program, make_year):
    program = make_program("Licence", level=ProgramLevel.licence)
    make_year(program, min_average=Decimal("10"), bac_sections=["Mathématiques"])

    # 1. Le modèle veut conseiller sans outil : la question du parcours est posée à la place
    body, data = parler("Que me conseilles-tu ?", sortie("Fais du droit !"), sortie("D'accord."))
    assert data["champs_demandes"] == ["diplome", "section_bac", "moyenne"]
    assert body["reponse"] == data["question"]  # le modèle avait oublié de la poser

    # 2. Le candidat répond : la fiche est complétée, il reste le projet
    body, data = parler(
        "bac maths avec 14",
        sortie(intention="PROFIL", profil={"section_bac": "maths", "moyenne": 14}),
        sortie("Quels domaines t'intéressent, et quel est ton objectif ?"),
    )
    assert data["champs_demandes"] == ["domaine", "objectif"]
    assert body["reponse"].startswith("Quels domaines")
    assert parler.fiche()["bac_section"] == "maths"

    # 3. Profil complet : recommandation expliquée avec l'offre officielle
    body, data = parler(
        "j'aime ce domaine, pour devenir développeur",
        sortie(profil={"interets": [tag], "objectifs": "développeur"}, action=OUTIL),
        sortie("Je te recommande cette licence."),
    )
    assert body["reponse"] == "Je te recommande cette licence." and body["repli"] is False
    assert data["profil_complet"] is True
    assert [r["id"] for r in data["recommandations"]] == [str(program.id)]
    assert data["recommandations"][0]["offer"]["tuition_amount"] == "7500.00"
    assert "Mathématiques" in " ".join(data["recommandations"][0]["raisons"])


def test_une_information_inconnue_n_est_pas_redemandee(parler, tag, make_program, make_year):
    make_year(make_program("Licence", level=ProgramLevel.licence), min_average=Decimal("10"))
    complet = {"diplome": "bac", "section_bac": "maths", "interets": [tag], "objectifs": "web"}
    _, data = parler("Conseille-moi", sortie(profil=complet), sortie("Ta moyenne ?"))
    assert data["champs_demandes"] == ["moyenne"]

    _, data = parler("je ne sais pas encore", sortie(intention="PROFIL"), sortie("Voici."))
    assert data["profil_complet"] is False and len(data["recommandations"]) == 1
    assert "Moyenne minimale exigée : 10/20." in data["recommandations"][0]["a_verifier"]


def test_une_section_ambigue_est_precisee(parler, tag, make_program, make_year):
    make_year(make_program(), bac_sections=["Sciences expérimentales", "Sciences techniques"])
    profil = {
        "section_bac": "sciences",
        "moyenne": 12,
        "interets": [tag],
        "objectifs": "web",
    }
    _, data = parler("bac sciences, 12", sortie(profil=profil), sortie("Laquelle ?"))
    assert data["champs_demandes"] == ["section_precise"]
    assert "Sciences expérimentales ou Sciences techniques" in data["question"]


def test_le_profil_place_dans_les_arguments_est_recupere(parler):
    action = {**OUTIL, "arguments": {"section_bac": "maths", "moyenne": 14}}
    _, data = parler("bac maths 14, un conseil ?", sortie(action=action), sortie("Et tes goûts ?"))
    assert data["champs_demandes"] == ["domaine", "objectif"]
    assert float(parler.fiche()["average_grade"]) == 14


def test_une_question_factuelle_ne_declenche_pas_l_orientation(parler):
    body, data = parler("Bonjour", sortie("Bonjour !", intention="SALUTATION"))
    assert body["reponse"] == "Bonjour !" and data is None
