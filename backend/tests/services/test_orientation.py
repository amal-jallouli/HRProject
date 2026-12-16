"""SA-66 : informations à demander et comparaison du profil aux prérequis (sans base ni LLM)."""

import uuid
from decimal import Decimal

import pytest
from app.models import Institution, Program, ProgramYear
from app.models.enums import ProgramLevel
from app.schemas.visitor_memory import VisitorFacts
from app.services.candidate_profile import completer, manquants, question_suivante
from app.services.orientation import orienter

IIT = Institution(id=uuid.uuid4(), code="IIT", name="IIT")
ISB = Institution(id=uuid.uuid4(), code="ISB", name="ISB")
SCIENCES = ["Mathématiques", "Informatique"]


def formation(
    name, level, tags, *, description="", minimum="10", sections=None, institution=IIT, offre=True
):
    program = Program(
        id=uuid.uuid4(),
        institution_id=institution.id,
        institution=institution,
        name=name,
        level=level,
        description=description,
        skills_tags=tags,
    )
    offer = ProgramYear(min_average=Decimal(minimum), bac_sections=sections) if offre else None
    return program, offer


APRES_PREPA = "Accessible après le cycle préparatoire ou une licence."
CATALOGUE = [
    formation("Licence Génie Logiciel", ProgramLevel.licence, ["développement"], sections=SCIENCES),
    formation("Licence Data", ProgramLevel.licence, ["données"], minimum="13", sections=SCIENCES),
    formation(
        "Licence Droit",
        ProgramLevel.licence,
        ["droit"],
        description="Matières : droit civil",
        institution=ISB,
    ),
    formation("Cycle Préparatoire", ProgramLevel.prepa, ["physique"], minimum="12"),
    formation(
        "Cycle Ingénieur - Génie Civil",
        ProgramLevel.ingenierie,
        ["structures"],
        description=APRES_PREPA,
        minimum="12",
    ),
    formation(
        "Mastère Marketing",
        ProgramLevel.autre,
        ["marketing"],
        description="Accessible après une licence.",
        minimum="12",
        institution=ISB,
    ),
    formation("MBA", ProgramLevel.autre, ["leadership"], minimum="12", institution=ISB),
]


def profil(**champs) -> VisitorFacts:
    base = {"diploma": "bac", "bac_section": "Mathématiques", "average_grade": "12.5"}
    return VisitorFacts(**{**base, **champs})


def conseiller(section="Mathématiques", catalogue=CATALOGUE, **champs):
    return orienter(catalogue, profil(**champs), section=section)


def noms(evaluations) -> list[str]:
    return [e.program.name for e in evaluations]


# --------------------------------------------------------------------- profil incomplet
def test_toutes_les_informations_sont_demandees_en_deux_questions():
    absents = manquants(VisitorFacts())
    assert absents == ["diplome", "section_bac", "moyenne", "domaine", "objectif"]
    champs, question = question_suivante(absents)
    assert champs == ["diplome", "section_bac", "moyenne"] and question.endswith("?")
    champs, question = question_suivante(["domaine", "objectif"])
    assert champs == ["domaine", "objectif"] and "intéressent" in question
    assert question_suivante([]) is None


def test_la_section_de_bac_suffit_a_connaitre_le_diplome():
    assert manquants(VisitorFacts(bac_section="maths")) == ["moyenne", "domaine", "objectif"]


def test_la_section_de_bac_n_est_pas_demandee_apres_une_licence():
    assert "section_bac" not in manquants(VisitorFacts(diploma="licence"))


# --------------------------------------------------------------------- lecture du profil
def test_le_profil_du_llm_complete_la_fiche():
    lu = {
        "diplome": "bac",
        "section_bac": "maths",
        "moyenne": 14.5,
        "interets": ["IA"],
        "objectifs": "développeur",
    }
    facts = completer(VisitorFacts(), lu, "bac maths, 14,5 de moyenne, j'aime l'IA")
    assert facts.diploma == "bac" and facts.bac_section == "maths"
    assert facts.average_grade == Decimal("14.5")
    facts = completer(facts, {"interets": ["ia", "robots"]}, "les robots aussi")
    assert facts.interests == ["IA", "robots"] and facts.goals == "développeur"


def test_une_moyenne_jamais_ecrite_par_le_candidat_est_ignoree():
    assert completer(VisitorFacts(), {"moyenne": 14}, "j'ai un bac maths").average_grade is None


@pytest.mark.parametrize("lu", [{"moyenne": 45}, {"objectifs": "x" * 500}, {"diplome": "?"}, "?"])
def test_une_valeur_invalide_n_efface_rien(lu):
    facts = profil(goals="juriste")
    assert completer(facts, lu, "45") == facts


@pytest.mark.parametrize(
    ("saisie", "attendu"),
    [("Terminale", "bac"), ("prépa", "prepa"), ("bac+3", "licence"), ("Mastère", "master")],
)
def test_le_diplome_est_normalise(saisie, attendu):
    assert completer(VisitorFacts(), {"diplome": saisie}, "").diploma == attendu


# -------------------------------------------------------------------------- comparaison
def test_une_recommandation_est_expliquee():
    resultat = conseiller(interests=["programmation"])
    assert noms(resultat.recommandees) == ["Licence Génie Logiciel"]
    raisons = " ".join(resultat.recommandees[0].raisons)
    for attendu in ("programmation", "développement", "Mathématiques", "12.5/20", "10/20"):
        assert attendu in raisons


def test_une_moyenne_insuffisante_est_un_obstacle_explique():
    resultat = conseiller(interests=["data"])
    assert resultat.recommandees == []
    assert resultat.non_retenues[0].obstacles == [
        "Ta moyenne (12.5/20) est inférieure au minimum (13/20)."
    ]


def test_la_moyenne_egale_au_minimum_suffit():
    assert noms(conseiller(interests=["data"], average_grade="13").recommandees) == ["Licence Data"]


def test_une_section_non_acceptee_est_un_obstacle():
    resultat = conseiller("Lettres", bac_section="Lettres", interests=["programmation"])
    assert resultat.recommandees == []
    assert "Section Lettres non acceptée" in resultat.non_retenues[0].obstacles[0]


def test_un_bachelier_passe_par_la_prepa_avant_le_cycle_ingenieur():
    """« génie civil » ne doit pas mener à une licence de droit à cause de « droit civil »."""
    resultat = conseiller(interests=["génie civil"], goals="ingénieur")
    assert noms(resultat.recommandees) == ["Cycle Préparatoire"]
    assert "Génie Civil" in resultat.recommandees[0].raisons[0]
    assert "Accessible après" in resultat.non_retenues[0].obstacles[0]


def test_apres_la_prepa_le_cycle_ingenieur_est_recommande():
    resultat = conseiller(diploma="prepa", interests=["génie civil"])
    assert noms(resultat.recommandees) == ["Cycle Ingénieur - Génie Civil"]


def test_un_mastere_exige_une_licence():
    assert conseiller(interests=["marketing"]).recommandees == []
    resultat = conseiller(diploma="licence", interests=["marketing"])
    assert noms(resultat.recommandees) == ["Mastère Marketing"]


def test_un_diplome_d_acces_non_publie_n_est_pas_affirme():
    obstacle = conseiller(interests=["leadership"]).non_retenues[0].obstacles[0]
    assert "à confirmer" in obstacle and "licence" not in obstacle


def test_un_domaine_absent_du_catalogue_ne_recommande_rien():
    resultat = conseiller(interests=["médecine"], goals="chirurgien")
    assert resultat.recommandees == [] and "médecine" in resultat.avertissements[0]


def test_l_institution_preferee_passe_en_premier():
    catalogue = [
        formation("Gestion A", ProgramLevel.licence, ["finance"], institution=IIT),
        formation("Gestion B", ProgramLevel.licence, ["finance"], institution=ISB),
    ]
    resultat = conseiller(catalogue=catalogue, interests=["finance"], preferred_institution="ISB")
    assert noms(resultat.recommandees) == ["Gestion B", "Gestion A"]


def test_ce_qui_manque_est_signale_comme_a_verifier():
    facts = VisitorFacts(diploma="bac", interests=["programmation"])
    evaluation = orienter(CATALOGUE, facts).recommandees[0]
    assert any("Sections de bac acceptées" in point for point in evaluation.a_verifier)
    assert any("Moyenne minimale exigée : 10/20" in point for point in evaluation.a_verifier)


def test_une_offre_non_publiee_est_signalee():
    catalogue = [formation("Licence Web", ProgramLevel.licence, ["web"], offre=False)]
    evaluation = conseiller(catalogue=catalogue, interests=["web"]).recommandees[0]
    assert "non publiés" in evaluation.a_verifier[0]
