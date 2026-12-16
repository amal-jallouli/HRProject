"""SA-66 : compare le profil du candidat aux prérequis publiés et explique chaque résultat.

Calcul déterministe, sans LLM : diplôme, section de bac et moyenne sont comparés à l'offre
officielle valide, puis les formations accessibles sont classées selon le domaine et l'objectif.
Ce n'est jamais une décision d'admission.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from app.models import Program, ProgramYear
from app.models.enums import ProgramLevel
from app.schemas.visitor_memory import Diploma, VisitorFacts
from app.services.candidate_profile import diplome_retenu

#: Diplômes permettant d'accéder à un niveau (les niveaux absents sont ouverts dès le bac).
_ACCES = {
    ProgramLevel.ingenierie: {Diploma.prepa, Diploma.licence, Diploma.master},
    ProgramLevel.autre: {Diploma.licence, Diploma.master},  # mastères et MBA
}
_ACCES_TEXTE = {
    ProgramLevel.ingenierie: "un cycle préparatoire ou une licence",
    ProgramLevel.autre: "une licence",
}
#: Suite d'études logique après chaque diplôme.
_SUITE = {
    Diploma.bac: {ProgramLevel.licence, ProgramLevel.prepa},
    Diploma.prepa: {ProgramLevel.ingenierie},
    Diploma.licence: {ProgramLevel.ingenierie, ProgramLevel.autre},
    Diploma.master: {ProgramLevel.ingenierie, ProgramLevel.autre},
}

# Mots sans information sur le domaine (normalisés, sans accents)
_MOTS_VIDES = re.compile(
    r"(le|la|les|un|une|des|du|de|en|et|ou|au|aux|pour|par|dans|sur|avec|sans|que|qui|"
    r"mon|ma|mes|je|veux|voudrais|aime|aimerais|etre|devenir|faire|travailler|"
    r"etudier|etudes|etude|domaine|domaines|metier|metiers|secteur|matiere|matieres|"
    r"formation|formations|cycle|licence|genie|bien|tout|tous|plus|tres)"
)
_MOTS_NIVEAU = {"ingenieur", "ingenierie"}  # objectif utile, mais pas un domaine
#: Formulations équivalentes fréquentes chez les candidats.
_SYNONYMES = [
    {"programmation", "programmer", "developpement", "logiciel", "coding", "code", "coder"},
    {"ia", "ai"},
    {"data", "donnees"},
    {"business", "affaires", "commerce", "gestion"},
    {"robot", "robotique"},
]


@dataclass
class Evaluation:
    """Résultat de la comparaison d'une formation avec le profil."""

    program: Program
    offer: ProgramYear | None
    raisons: list[str] = field(default_factory=list)
    obstacles: list[str] = field(default_factory=list)
    a_verifier: list[str] = field(default_factory=list)
    diplome_manquant: bool = False
    lien_fort: bool = False  # le domaine figure dans le nom ou les compétences
    score_domaine: int = 0
    score_objectif: int = 0


@dataclass
class Orientation:
    recommandees: list[Evaluation]
    non_retenues: list[Evaluation]
    avertissements: list[str]


# --------------------------------------------------------------------- domaine / objectif
def _mots(texte: str) -> set[str]:
    decompose = unicodedata.normalize("NFD", texte.lower())
    sans_accents = "".join(char for char in decompose if not unicodedata.combining(char))
    # « IA » et « intelligence artificielle » : même domaine, sans lien avec « intelligents »
    sans_accents = sans_accents.replace("intelligence artificielle", "ia")
    return {m for m in re.findall(r"[a-z0-9]{2,}", sans_accents) if not _MOTS_VIDES.fullmatch(m)}


def _proches(a: str, b: str) -> bool:
    """« robots » ~ « robotique », « développeur » ~ « développement »."""
    a, b = a.rstrip("sx"), b.rstrip("sx")
    court, long = sorted((a, b), key=len)
    return a == b or (len(court) >= 4 and long.startswith(court)) or (a[:7] == b[:7] != court)


def _etendre(mots: set[str]) -> set[str]:
    return mots.union(*(groupe for groupe in _SYNONYMES if groupe & mots))


def _communs(recherche: set[str], texte: str) -> int:
    return sum(any(_proches(mot, r) for r in recherche) for mot in _mots(texte))


def _evaluer_projet(evaluation: Evaluation, facts: VisitorFacts) -> None:
    program = evaluation.program
    etiquettes = program.skills_tags or []
    retenus: list[str] = []
    competences: set[str] = set()
    for interet in facts.interests or []:
        recherche = _etendre(_mots(interet) - _MOTS_NIVEAU)
        touches = {tag for tag in etiquettes if _communs(recherche, tag)}
        fort = 2 * len(touches) + 2 * _communs(recherche, program.name)
        score = fort + _communs(recherche, program.description or "")
        if score:
            evaluation.lien_fort = evaluation.lien_fort or fort > 0
            evaluation.score_domaine += score
            retenus.append(interet)
            competences |= touches
    if retenus:
        detail = f" (compétences : {', '.join(sorted(competences))})" if competences else ""
        evaluation.raisons.append(f"En lien avec tes intérêts : {', '.join(retenus)}{detail}.")
    if facts.goals:
        recherche = _etendre(_mots(facts.goals))
        evaluation.score_objectif = _communs(
            recherche, f"{program.name} {program.career_outcomes or ''}"
        )
        if evaluation.score_objectif and program.career_outcomes:
            evaluation.raisons.append(
                f"En lien avec ton objectif. Débouchés publiés : {program.career_outcomes}"
            )


# -------------------------------------------------------------------------- prérequis
def _evaluer_prerequis(evaluation: Evaluation, facts: VisitorFacts, section: str | None) -> None:
    program, offer = evaluation.program, evaluation.offer
    diplome = diplome_retenu(facts)
    requis = _ACCES.get(program.level)
    if requis and diplome is None:
        evaluation.a_verifier.append(
            f"Formation accessible après {_ACCES_TEXTE[program.level]} : diplôme non précisé."
        )
    elif requis and diplome not in requis:
        evaluation.diplome_manquant = True
        # La fiche publiée doit citer ce diplôme ; sinon on ne l'affirme pas
        publie = re.search("préparatoire|licence", program.description or "", re.IGNORECASE)
        evaluation.obstacles.append(
            f"Accessible après {_ACCES_TEXTE[program.level]}."
            if publie
            else "Formation de niveau supérieur : diplôme d'accès à confirmer par les admissions."
        )
    if offer is None:
        evaluation.a_verifier.append("Conditions d'admission et tarif non publiés à ce jour.")
        return

    if offer.bac_sections:
        acceptees = ", ".join(offer.bac_sections)
        if facts.bac_section is None:
            evaluation.a_verifier.append(f"Sections de bac acceptées : {acceptees}.")
        elif section in offer.bac_sections:
            evaluation.raisons.append(f"Ta section de bac ({section}) est acceptée.")
        elif section:
            evaluation.obstacles.append(
                f"Section {section} non acceptée (sections acceptées : {acceptees})."
            )
        else:
            evaluation.a_verifier.append(
                f"Section « {facts.bac_section} » non reconnue parmi les sections acceptées : "
                f"{acceptees}."
            )

    if offer.min_average is not None:
        minimum = f"{offer.min_average.normalize():f}/20"
        if facts.average_grade is None:
            evaluation.a_verifier.append(f"Moyenne minimale exigée : {minimum}.")
        else:
            moyenne = f"{facts.average_grade.normalize():f}/20"
            if facts.average_grade >= offer.min_average:
                evaluation.raisons.append(f"Ta moyenne ({moyenne}) atteint le minimum ({minimum}).")
            else:
                evaluation.obstacles.append(
                    f"Ta moyenne ({moyenne}) est inférieure au minimum ({minimum})."
                )


# ------------------------------------------------------------------------ orientation
def _etape_prepa(evaluations: list[Evaluation], cibles: list[Evaluation]) -> Evaluation | None:
    """Cycle préparatoire menant aux cycles ingénieur visés, encore inaccessibles au bachelier."""
    for etape in evaluations:
        if etape.program.level != ProgramLevel.prepa:
            continue
        vises = [
            c.program.name
            for c in cibles
            if c.program.institution_id == etape.program.institution_id
        ]
        if vises:
            etape.raisons.insert(0, f"Première étape vers : {', '.join(vises)}.")
            return etape
    return None


def orienter(
    formations: list[tuple[Program, ProgramYear | None]],
    facts: VisitorFacts,
    *,
    section: str | None = None,
    maximum: int = 3,
) -> Orientation:
    """Classe les formations accessibles ; `section` est la section officielle reconnue."""
    evaluations = []
    for program, offer in formations:
        evaluation = Evaluation(program, offer)
        _evaluer_projet(evaluation, facts)
        _evaluer_prerequis(evaluation, facts, section)
        evaluations.append(evaluation)

    avertissements: list[str] = []
    projet = [*(facts.interests or []), *([facts.goals] if facts.goals else [])]
    pertinentes = evaluations
    if projet:
        # Une simple mention dans la description ne compte que si rien de mieux n'existe
        pertinentes = [e for e in evaluations if e.score_domaine] or [
            e for e in evaluations if e.score_objectif
        ]
        if not pertinentes:
            avertissements.append(
                f"Aucune formation publiée ne correspond à « {', '.join(projet)} ». Propose au "
                "candidat d'indiquer un autre domaine."
            )
    else:
        avertissements.append("Domaine et objectif inconnus : classement peu personnalisé.")
    fortes = [e for e in pertinentes if e.lien_fort] or pertinentes

    preferee = (facts.preferred_institution or "").strip().upper()

    def rang(evaluation: Evaluation) -> tuple:
        return (
            evaluation.offer is None,
            bool(preferee) and evaluation.program.institution.code != preferee,
            -(evaluation.score_domaine + evaluation.score_objectif),
            evaluation.program.name,
        )

    diplome = diplome_retenu(facts)
    accessibles = sorted((e for e in fortes if not e.obstacles), key=rang)
    bloquees = sorted((e for e in fortes if e.obstacles), key=rang) if projet else []

    # Bachelier qui vise un cycle ingénieur : le chemin passe par le cycle préparatoire
    cibles = [
        e for e in bloquees if e.program.level == ProgramLevel.ingenierie and e.diplome_manquant
    ]
    vise_ingenieur = bool(_mots(facts.goals or "") & _MOTS_NIVEAU)
    if diplome == Diploma.bac and (vise_ingenieur or not accessibles):
        etape = _etape_prepa(evaluations, cibles)
        if etape and etape.obstacles:
            bloquees = [etape, *(e for e in bloquees if e is not etape)]
        elif etape:
            accessibles = [etape, *(e for e in accessibles if e is not etape)]

    if not accessibles:
        accessibles = sorted((e for e in pertinentes if not e.obstacles), key=rang)
        if accessibles:
            avertissements.append(
                "Aucune formation centrée sur ce domaine n'est accessible : ces formations ne "
                "l'abordent que partiellement."
            )
    if diplome:
        suite = [e for e in accessibles if e.program.level in _SUITE[diplome]]
        if accessibles and not suite:
            avertissements.append(
                "Aucune formation de niveau supérieur au diplôme du candidat n'est accessible dans "
                "ce domaine : le signaler."
            )
        accessibles = suite or accessibles
    if pertinentes and not accessibles:
        avertissements.append(
            "Aucune formation de ce domaine n'est accessible avec le profil indiqué : explique "
            "les obstacles et propose de contacter le service des admissions."
        )
    return Orientation(accessibles[:maximum], bloquees[:2], avertissements)
