"""SA-66 : profil du candidat — informations à demander et lecture du « profil » du LLM.

Informations nécessaires à une orientation : diplôme, niveau (section du bac et moyenne), domaine
et objectif. Chaque information n'est demandée qu'une fois : un candidat qui ne sait pas répondre
reçoit quand même une orientation, avec les points à vérifier.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from pydantic import ValidationError

from app.schemas.visitor_memory import Diploma, VisitorFacts

#: Clé du « profil » produit par le LLM -> champ de la fiche du visiteur.
CHAMPS = {
    "diplome": "diploma",
    "section_bac": "bac_section",
    "moyenne": "average_grade",
    "interets": "interests",
    "objectifs": "goals",
    "contraintes": "constraints",
    "institution": "preferred_institution",
}

#: Questions posées ensemble, dans l'ordre : le parcours d'abord, le projet ensuite.
GROUPES: list[dict[str, str]] = [
    {
        "diplome": "ton dernier diplôme (bac, prépa, licence, mastère)",
        "section_bac": "ta section de bac",
        "moyenne": "la moyenne générale obtenue (sur 20)",
    },
    {
        "domaine": "les domaines ou matières qui t'intéressent",
        "objectif": "ton objectif (métier visé ou poursuite d'études)",
    },
]

_NOMBRE = re.compile(r"\d+(?:[.,]\d+)?")
_MAX_INTERETS = 10


def _sans_accents(texte: str) -> str:
    decompose = unicodedata.normalize("NFD", texte.lower())
    return "".join(char for char in decompose if not unicodedata.combining(char))


# ------------------------------------------------------------------ lecture du profil
def _diplome(valeur: Any) -> str | None:
    texte = _sans_accents(str(valeur))
    niveau = re.search(r"bac\s*\+\s*(\d)", texte)
    if niveau:
        annees = int(niveau[1])
        return "master" if annees >= 5 else "licence" if annees >= 3 else None
    for mot, diplome in (
        ("master", Diploma.master),
        ("ingenieur", Diploma.master),
        ("licence", Diploma.licence),
        ("prepa", Diploma.prepa),
        ("bac", Diploma.bac),
        ("terminale", Diploma.bac),
    ):
        if mot in texte.replace("mastere", "master"):
            return diplome.value
    return None


def _moyenne(valeur: Any, texte_candidat: str) -> str | None:
    """Une moyenne n'est retenue que si le candidat a lui-même écrit ce nombre."""
    trouve = _NOMBRE.search(str(valeur))
    if trouve is None:
        return None
    nombre = float(trouve[0].replace(",", "."))
    ecrits = {float(n.replace(",", ".")) for n in _NOMBRE.findall(texte_candidat)}
    return str(round(nombre, 2)) if nombre in ecrits else None


def _interets(valeur: Any, connus: list[str] | None) -> list[str]:
    nouveaux = valeur if isinstance(valeur, list) else re.split(r"[,;]", str(valeur))
    resultat = list(connus or [])
    for interet in (str(v).strip() for v in nouveaux):
        if interet and _sans_accents(interet) not in {_sans_accents(i) for i in resultat}:
            resultat.append(interet)
    return resultat[-_MAX_INTERETS:]


def completer(facts: VisitorFacts, profil: Any, texte_candidat: str) -> VisitorFacts:
    """Ajoute à la fiche ce que le LLM a compris ; une valeur invalide est ignorée."""
    if not isinstance(profil, dict):
        return facts
    for cle, champ in CHAMPS.items():
        valeur = profil.get(cle)
        if valeur in (None, "", [], {}):
            continue
        if cle == "diplome":
            valeur = _diplome(valeur)
        elif cle == "moyenne":
            valeur = _moyenne(valeur, texte_candidat)
        elif cle == "interets":
            valeur = _interets(valeur, facts.interests)
        elif isinstance(valeur, list):
            valeur = ", ".join(str(v) for v in valeur)
        if valeur is None:
            continue
        actuel = facts.model_dump(exclude_none=True)
        try:
            facts = VisitorFacts.model_validate({**actuel, champ: valeur})
        except ValidationError:
            continue
    return facts


# --------------------------------------------------------------- informations manquantes
def diplome_retenu(facts: VisitorFacts) -> Diploma | None:
    """Diplôme annoncé ; à défaut, une section de bac suffit à situer le candidat au bac."""
    return facts.diploma or (Diploma.bac if facts.bac_section else None)


def manquants(facts: VisitorFacts) -> list[str]:
    """Informations d'orientation absentes de la fiche, dans l'ordre où les demander."""
    diplome = diplome_retenu(facts)
    absents = {
        "diplome": diplome is None,
        # La section du bac ne compte que pour un bachelier
        "section_bac": facts.bac_section is None and diplome in (None, Diploma.bac),
        "moyenne": facts.average_grade is None,
        "domaine": not facts.interests,
        "objectif": facts.goals is None,
    }
    return [champ for champ, absent in absents.items() if absent]


def question_suivante(champs: list[str]) -> tuple[list[str], str] | None:
    """Prochaine question : les champs manquants du premier groupe incomplet."""
    for groupe in GROUPES:
        demandes = [champ for champ in groupe if champ in champs]
        if demandes:
            libelles = [groupe[champ] for champ in demandes]
            texte = " et ".join([", ".join(libelles[:-1]), libelles[-1]][len(libelles) == 1 :])
            return demandes, f"Pour bien t'orienter, peux-tu me préciser {texte} ?"
    return None
