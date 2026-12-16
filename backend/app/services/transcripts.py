"""SA-70 : lecture des matières dans un relevé de notes ou un descriptif (PDF ou DOCX).

Lecture par règles, sans LLM : le même fichier donne toujours le même résultat et aucune valeur
n'est inventée. Une colonne absente ou illisible reste vide ; le candidat corrige ensuite.
Un scan ou une photo passe d'abord par l'OCR local (`services.ocr`), puis par les mêmes règles.
"""

from __future__ import annotations

import io
import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from app.models.enums import EquivalenceFileKind
from app.services import ocr
from app.services.extraction import ExtractedSection, ExtractionStatus, extract_document

_PDF = "application/pdf"
MAX_MATIERES = 150
MAX_CONTENU = 5000

SCAN = (
    "Le texte de ce document n'a pas pu être lu. Dépose une version plus nette, un PDF ou un DOCX "
    "original, ou saisis tes matières à la main."
)
SCAN_LU = (
    "Document scanné : les matières ont été lues automatiquement et peuvent contenir des erreurs. "
    "Vérifie chaque ligne avant d'envoyer le dossier."
)
AUCUNE_MATIERE = "Aucune matière n'a été reconnue dans ce document. Tu peux les saisir à la main."
SANS_CREDITS = (
    "Les crédits ne figurent pas dans ce document (les coefficients ne sont pas des crédits) : "
    "ajoute-les si tu les connais."
)


@dataclass
class MatiereLue:
    name: str
    credits: Decimal | None = None
    hours: int | None = None
    grade: Decimal | None = None
    content: str | None = None


@dataclass
class Lecture:
    status: str
    matieres: list[MatiereLue] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    ocr: bool = False  # lu dans un scan ou une photo : à vérifier par le candidat


# ------------------------------------------------------------------------------- texte
def normaliser(texte: str) -> str:
    """Minuscules, sans accents ni ponctuation : sert à comparer des intitulés."""
    decompose = unicodedata.normalize("NFD", texte.lower())
    sans_accents = "".join(char for char in decompose if not unicodedata.combining(char))
    return " ".join(re.findall(r"[a-z0-9+#./]+", sans_accents))


def cle_matiere(nom: str) -> str:
    """Clé de comparaison de deux intitulés ; l'OCR colle parfois deux mots (« Génielogiciel »)."""
    return normaliser(nom).replace(" ", "")


def _propre(cellule: object) -> str:
    return re.sub(r"\s+", " ", str(cellule or "").replace("\xa0", " ")).strip()


def _nombre(texte: str, maximum: int) -> Decimal | None:
    """Premier nombre de la cellule (« 14,50/20 » -> 14.50), None s'il est hors limites."""
    trouve = re.search(r"\d+(?:[.,]\d+)?", texte)
    if trouve is None or re.search(r"-\s*\d", texte):
        return None
    try:
        valeur = Decimal(trouve[0].replace(",", "."))
    except InvalidOperation:
        return None
    return valeur if 0 <= valeur <= maximum else None


# --------------------------------------------------------------------- tableau des matières
#: Pour chaque donnée, en-têtes reconnus, du plus précis au plus général.
_ENTETES: dict[str, list[str]] = {
    "name": [
        r"\b(matieres?|subjects?|courses?|ecue|elements? constitutifs?)\b",
        r"\b(intitules?|libelles?|designation|cours)\b",
        r"\b(modules?|unites?|ue)\b",
    ],
    "credits": [r"\b(credits?|ects)\b"],
    "hours": [r"\b(volume horaire|vh|contact hours|hours|heures|volume)\b"],
    "grade": [
        r"\bmoyenne( generale)?\b|\bmoy\b|\baverage\b",
        r"\bnote finale\b|\bfinal grade\b",
        r"\b(notes?|grades?|marks?)\b",
    ],
}
_NOTE_PARTIELLE = re.compile(r"\b(ds|tp|cc|examen|exam|controle|rattrapage|coef\w*)\b")
_LIGNE_IGNOREE = re.compile(
    r"^(total|sous total|moyenne|resultat|mention|semestre|semester|annee|decision|credits?|rang|"
    r"coefficient|signature|session|unite d enseignement)\b"
)


def _colonnes(ligne: list[str]) -> dict[str, int] | None:
    """Associe chaque donnée à sa colonne si la ligne est l'en-tête d'un tableau de matières."""
    titres = [normaliser(cellule) for cellule in ligne]
    if any(len(titre) > 60 for titre in titres):
        return None
    colonnes: dict[str, int] = {}
    for donnee, motifs in _ENTETES.items():
        for motif in motifs:
            trouvees = [
                index
                for index, titre in enumerate(titres)
                if re.search(motif, titre)
                and index not in colonnes.values()
                and not (donnee == "grade" and _NOTE_PARTIELLE.search(titre))
            ]
            if trouvees:
                # « Crédit » matière puis « Crédit » module : la matière vient en premier ;
                # pour les notes, la moyenne de la matière suit les notes partielles
                colonnes[donnee] = trouvees[0]
                break
    return colonnes if "name" in colonnes and len(colonnes) > 1 else None


def _matiere(ligne: list[str], colonnes: dict[str, int]) -> MatiereLue | None:
    def cellule(donnee: str) -> str:
        index = colonnes.get(donnee)
        return ligne[index] if index is not None and index < len(ligne) else ""

    nom = cellule("name").strip(" -•:|")
    if len(re.findall(r"[^\W\d_]", nom)) < 2 or _LIGNE_IGNOREE.match(normaliser(nom)):
        return None
    credits = _nombre(cellule("credits"), 60)
    heures = _nombre(cellule("hours"), 1000)
    note = _nombre(cellule("grade"), 20)
    if credits is None and heures is None and note is None:
        return None  # titre de module ou de semestre, sans donnée
    return MatiereLue(
        name=nom[:200],
        credits=credits.quantize(Decimal("0.1")) if credits is not None else None,
        hours=int(heures) if heures else None,
        grade=note.quantize(Decimal("0.01")) if note is not None else None,
    )


def _lire_tableaux(tableaux: list[list[list[str]]]) -> tuple[list[MatiereLue], bool]:
    """Matières de tous les tableaux ; second résultat : une colonne « crédits » existe."""
    matieres: list[MatiereLue] = []
    avec_credits = False
    precedent: tuple[dict[str, int], int] | None = None
    for tableau in tableaux:
        largeur = max((len(ligne) for ligne in tableau), default=0)
        # Tableau coupé par un saut de page : il garde les colonnes du précédent
        colonnes = precedent[0] if precedent and precedent[1] == largeur else None
        for ligne in tableau:
            entete = _colonnes(ligne)
            if entete:
                colonnes, precedent = entete, (entete, largeur)
                avec_credits = avec_credits or "credits" in entete
            elif colonnes:
                matiere = _matiere(ligne, colonnes)
                if matiere:
                    matieres.append(matiere)
    return matieres, avec_credits


def _tableaux(content: bytes, content_type: str) -> list[list[list[str]]]:
    if content_type == _PDF:
        import pymupdf

        with pymupdf.open(stream=content, filetype="pdf") as document:
            return [
                [[_propre(cellule) for cellule in ligne] for ligne in tableau.extract()]
                for page in document
                for tableau in page.find_tables().tables
            ]
    from docx import Document

    return [
        [[_propre(cellule.text) for cellule in ligne.cells] for ligne in tableau.rows]
        for tableau in Document(io.BytesIO(content)).tables
    ]


# ------------------------------------------------------------------- descriptif des matières
_RUBRIQUE = re.compile(
    r"^(objectifs?|contenus?|programme|plan du cours|prerequis|pre requis|competences?|evaluation|"
    r"bibliographie|references?|certifications?|nb|description|introduction|volume|credits?|"
    r"modalites|acquis|outcomes|content|table des matieres|sommaire)\b"
)
_TITRE_DOCUMENT = re.compile(
    r"\b(universite|institut|faculte|ecole|descriptifs?|description des|plan d etudes|catalogue|"
    r"syllabus|releve|annee universitaire|fiches?)\b"
)
_PREFIXE = re.compile(
    r"^(?:(?:matière|module|cours|ue|unité)\s*(?:n°\s*)?\d*\s*[:\-–]\s*|\d+(?:\.\d+)*\s*[.)\-]\s*)+",
    re.IGNORECASE,
)
#: Une puce prise pour un titre à cause de sa mise en forme reste du contenu.
_PUCE = re.compile(r"^[•◦▪\-]")
_CREDITS_TEXTE = re.compile(
    r"(?:cr[ée]dits?|ects)\s*(?:ects)?\s*[:=]\s*(\d+(?:[.,]\d)?)"
    r"|(\d+(?:[.,]\d)?)\s*(?:cr[ée]dits?|ects)\b",
    re.IGNORECASE,
)
_HEURES_TEXTE = re.compile(
    r"(?:volume horaire|dur[ée]e|heures)\s*[:=]\s*(\d{1,4})|(\d{1,4})\s*(?:h\b|heures?\b)",
    re.IGNORECASE,
)


def _sections_numerotees(content: bytes) -> list[ExtractedSection]:
    """Scan : les tailles de police sont perdues, seules les lignes numérotées sont des titres."""
    import pymupdf

    sections: list[ExtractedSection] = []
    with pymupdf.open(stream=content, filetype="pdf") as document:
        # Lignes de haut en bas : l'OCR ne les renvoie pas toujours dans l'ordre de lecture
        lignes = [
            _propre(ligne) for page in document for ligne in page.get_text(sort=True).split("\n")
        ]
    titre, texte = "", []
    for ligne in [*lignes, "0. fin"]:
        if _PREFIXE.match(ligne) and len(ligne) <= 120 and not ligne.endswith("."):
            if titre:
                sections.append(ExtractedSection(titre, 1, "\n".join(texte), None, None))
            titre, texte = ligne, []
        elif ligne:
            texte.append(ligne)
    return sections


def _lire_descriptif(content: bytes, content_type: str, scan: bool) -> list[MatiereLue]:
    """Une matière par titre ; les rubriques (Objectifs, Contenu...) complètent la matière."""
    matieres: list[MatiereLue] = []
    courante: MatiereLue | None = None
    sections = (
        _sections_numerotees(content) if scan else extract_document(content, content_type).sections
    )
    # « 1. Réseaux », « Matière : Réseaux » : si le document numérote ses matières, les titres
    # sans numéro ne sont que des titres de partie
    numerote = sum(bool(_PREFIXE.match(section.heading or "")) for section in sections) >= 2
    for section in sections:
        brut = section.heading or ""
        titre = _PREFIXE.sub("", brut).strip(" :-–")
        cle = normaliser(titre)
        if _PUCE.match(brut):
            texte = f"{brut}\n{section.text}".replace(" | ", " ")
        elif titre and not _RUBRIQUE.match(cle):
            courante = None
            if (
                (_PREFIXE.match(brut) or not numerote)
                and not _TITRE_DOCUMENT.search(cle)
                and len(titre) >= 2
            ):
                courante = MatiereLue(name=titre[:200], content="")
                matieres.append(courante)
            texte = section.text
        else:
            texte = f"{titre} : {section.text}" if titre else section.text
        if courante is not None and texte:
            courante.content = f"{courante.content}\n{texte}".strip()
    for matiere in matieres:
        texte = matiere.content or ""
        credits = _CREDITS_TEXTE.search(texte)
        heures = _HEURES_TEXTE.search(texte)
        if credits:
            matiere.credits = _nombre(credits[1] or credits[2], 60)
        if heures:
            matiere.hours = int(heures[1] or heures[2]) or None
            if matiere.hours and matiere.hours > 1000:
                matiere.hours = None
        matiere.content = re.sub(r"([•◦▪]) \| ", r"\1 ", texte)[:MAX_CONTENU]
    # Un titre sans texte est un titre de partie, pas une matière
    return [matiere for matiere in matieres if matiere.content]


# ------------------------------------------------------------------------------- entrée
def lire(content: bytes, content_type: str, kind: EquivalenceFileKind) -> Lecture:
    """Lit les matières d'un fichier. Ne lève jamais d'erreur : un échec devient un message."""
    if content_type in ocr.TYPES_LUS:
        texte = ocr.rendre_lisible(content, content_type)
        if texte is not None:
            lecture = _lire_texte(texte, _PDF, kind, scan=True)
            lecture.ocr = True
            if lecture.matieres:
                lecture.status, lecture.warnings = "partial", [SCAN_LU, *lecture.warnings]
            return lecture
    if content_type != _PDF and content_type in ocr.TYPES_LUS:
        return Lecture("unreadable", warnings=[SCAN])
    return _lire_texte(content, content_type, kind)


def _lire_texte(
    content: bytes, content_type: str, kind: EquivalenceFileKind, scan: bool = False
) -> Lecture:
    extraction = extract_document(content, content_type)
    if extraction.status == ExtractionStatus.unreadable:
        illisible = any("illisible" in warning for warning in extraction.warnings)
        return Lecture("unreadable", warnings=extraction.warnings if illisible else [SCAN])
    warnings = list(extraction.warnings)
    try:
        matieres, avec_credits = _lire_tableaux(_tableaux(content, content_type))
    except Exception:  # noqa: BLE001 - tableau atypique : le reste du document reste utilisable
        matieres, avec_credits = [], False
    if not matieres and content_type == _PDF:
        # Tableau sans traits : `extraction` réunit les cellules alignées en « a | b | c »
        lignes = [
            [_propre(cellule) for cellule in ligne.split(" | ")]
            for section in extraction.sections
            for ligne in section.text.split("\n")
            if " | " in ligne
        ]
        matieres, avec_credits = _lire_tableaux([lignes])
    if matieres and not avec_credits:
        warnings.append(SANS_CREDITS)
    if kind == EquivalenceFileKind.syllabus:
        connues = {cle_matiere(matiere.name): matiere for matiere in matieres}
        for decrite in _lire_descriptif(content, content_type, scan):
            tableau = connues.get(cle_matiere(decrite.name))
            if tableau:
                tableau.content = decrite.content
            else:
                matieres.append(decrite)
    if not matieres:
        warnings.append(AUCUNE_MATIERE)
    statut = "partial" if warnings else "ok"
    return Lecture(statut, matieres[:MAX_MATIERES], warnings)
