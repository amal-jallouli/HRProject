"""SA-70 : lecture locale (OCR) des relevés scannés ou photographiés.

L'image n'est envoyée à aucun service externe : RapidOCR tourne sur le serveur avec ses modèles
inclus. Le résultat est un PDF de travail contenant le texte reconnu et les traits des tableaux,
aux mêmes endroits que sur l'image : les règles de lecture habituelles s'appliquent ensuite.
"""

from __future__ import annotations

import logging
import math
import threading
from functools import lru_cache
from statistics import median
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import numpy as np

logger = logging.getLogger(__name__)

_PDF = "application/pdf"
TYPES_LUS = {_PDF, "image/jpeg", "image/png"}

MAX_PAGES = 12
_DPI = 200
_COTE_MAX = 3000  # pixels : au-delà, une photo est réduite (plus rapide, aussi lisible)
_PIXELS_MAX = 60_000_000
_CONFIANCE_MIN = 0.5
_TEXTE_MIN = 20  # une page avec moins de caractères est considérée comme une image
_LARGEUR_PAGE = 595.0

#: Les 4 coins de la zone (haut gauche, haut droit, bas droit, bas gauche) et son texte.
_Zone = tuple[list[tuple[float, float]], str]

_verrou = threading.Lock()


@lru_cache(maxsize=1)
def _moteur() -> Any:
    from rapidocr import RapidOCR

    return RapidOCR(params={"Global.log_level": "warning"})


def _reconnaitre(image: np.ndarray) -> list[_Zone]:
    """Zones de texte (4 coins, texte) dont la lecture est suffisamment sûre."""
    with _verrou:  # une seule lecture à la fois : le calcul utilise déjà tous les cœurs
        resultat = _moteur()(image)
    if resultat.boxes is None or resultat.txts is None:
        return []
    return [
        ([(float(x), float(y)) for x, y in coins], texte.strip())
        for coins, texte, score in zip(resultat.boxes, resultat.txts, resultat.scores, strict=True)
        if score >= _CONFIANCE_MIN and texte.strip()
    ]


def _inclinaison(zones: list[_Zone]) -> float:
    """Angle médian des lignes assez longues, en degrés."""
    angles = [
        math.degrees(math.atan2(coins[1][1] - coins[0][1], coins[1][0] - coins[0][0]))
        for coins, texte in zones
        if len(texte) >= 8
    ]
    return median(angles) if angles else 0.0


def _redresser(image: np.ndarray, angle: float) -> np.ndarray:
    import cv2

    hauteur, largeur = image.shape[:2]
    matrice = cv2.getRotationMatrix2D((largeur / 2, hauteur / 2), angle, 1.0)
    return cv2.warpAffine(image, matrice, (largeur, hauteur), borderValue=(255, 255, 255))


def _masques(image: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Pixels appartenant à de longs traits horizontaux, puis verticaux."""
    import cv2

    gris = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    encre = cv2.adaptiveThreshold(
        gris, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 25, 10
    )
    hauteur, largeur = gris.shape
    epaissir = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
    horizontaux, verticaux = (
        cv2.dilate(
            cv2.morphologyEx(
                encre, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, noyau)
            ),
            epaissir,
        )
        for noyau in ((largeur // 20, 1), (1, max(hauteur // 60, 25)))
    )
    return horizontaux, verticaux


def _corriger_perspective(image: np.ndarray) -> np.ndarray:
    """Photo prise de biais : ramène le plus grand tableau à un rectangle."""
    import cv2
    import numpy as np

    horizontaux, verticaux = _masques(image)
    grille = cv2.morphologyEx(
        cv2.bitwise_or(horizontaux, verticaux), cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8)
    )
    contours, _ = cv2.findContours(grille, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return image
    points = max(contours, key=lambda c: cv2.boundingRect(c)[2] * cv2.boundingRect(c)[3])
    points = points.reshape(-1, 2).astype(np.float32)
    hauteur, largeur = image.shape[:2]
    somme, ecart = points.sum(axis=1), points[:, 0] - points[:, 1]
    coins = np.array(
        [
            points[somme.argmin()],
            points[ecart.argmax()],
            points[somme.argmax()],
            points[ecart.argmin()],
        ]
    )
    gauche, droite = coins[[0, 3], 0].mean(), coins[[1, 2], 0].mean()
    haut, bas = coins[[0, 1], 1].mean(), coins[[2, 3], 1].mean()
    if droite - gauche < largeur * 0.3 or bas - haut < hauteur * 0.05:
        return image
    cible = np.array(
        [[gauche, haut], [droite, haut], [droite, bas], [gauche, bas]], dtype=np.float32
    )
    deformation = np.abs(coins - cible).max()
    if not 3 < deformation < largeur * 0.15:  # déjà droit, ou contour qui n'est pas un tableau
        return image
    matrice = cv2.getPerspectiveTransform(coins, cible)
    return cv2.warpPerspective(image, matrice, (largeur, hauteur), borderMode=cv2.BORDER_REPLICATE)


def _traits(image: np.ndarray) -> list[tuple[float, float, float, float]]:
    """Traits horizontaux et verticaux des tableaux."""
    import cv2

    traits = []
    for masque, horizontal in zip(_masques(image), (True, False), strict=True):
        contours, _ = cv2.findContours(masque, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            x, y, w, h = cv2.boundingRect(contour)
            if horizontal and h <= 12:
                traits.append((x, y + h / 2, x + w, y + h / 2))
            elif not horizontal and w <= 12:
                traits.append((x + w / 2, y, x + w / 2, y + h))
    return traits


def _ajouter_page(sortie: Any, image: np.ndarray) -> None:
    """Ajoute une page contenant le texte reconnu et les traits, à l'échelle de l'image."""
    import pymupdf

    zones = _reconnaitre(image)
    angle = _inclinaison(zones)
    if 0.4 < abs(angle) < 20:
        image = _redresser(image, angle)
    droite = _corriger_perspective(image)
    if droite is not image or 0.4 < abs(angle) < 20:
        image = droite
        zones = _reconnaitre(image)

    hauteur, largeur = image.shape[:2]
    echelle = _LARGEUR_PAGE / largeur
    page = sortie.new_page(width=_LARGEUR_PAGE, height=hauteur * echelle)
    for x0, y0, x1, y1 in _traits(image):
        page.draw_line((x0 * echelle, y0 * echelle), (x1 * echelle, y1 * echelle), width=0.5)
    police = pymupdf.Font("helv")
    ecriture = pymupdf.TextWriter(page.rect)
    for coins, texte in zones:
        x0, x1 = min(c[0] for c in coins) * echelle, max(c[0] for c in coins) * echelle
        y0, y1 = min(c[1] for c in coins) * echelle, max(c[1] for c in coins) * echelle
        longueur = police.text_length(texte, fontsize=1) or 1
        # Le texte doit tenir dans sa zone, sinon il déborderait dans la cellule voisine
        taille = max(min((y1 - y0) * 0.85, (x1 - x0) / longueur), 1)
        ecriture.append((x0, y1 - (y1 - y0) * 0.22), texte, font=police, fontsize=taille)
    ecriture.write_text(page)


def _image(donnees: bytes) -> np.ndarray | None:
    import cv2
    import numpy as np

    image = cv2.imdecode(np.frombuffer(donnees, np.uint8), cv2.IMREAD_COLOR)  # suit l'EXIF
    if image is None:
        return None
    reduction = _COTE_MAX / max(image.shape[:2])
    if reduction < 1:
        image = cv2.resize(image, None, fx=reduction, fy=reduction, interpolation=cv2.INTER_AREA)
    return image


def rendre_lisible(content: bytes, content_type: str) -> bytes | None:
    """PDF de travail avec le texte reconnu ; None si l'OCR est inutile ou impossible.

    Dans un PDF, seules les pages sans texte passent par l'OCR : les autres sont gardées intactes.
    """
    import pymupdf

    try:
        if content_type != _PDF:
            pages = pymupdf.Pixmap(content)
            if pages.width * pages.height > _PIXELS_MAX:
                return None
            image = _image(content)
            if image is None:
                return None
            with pymupdf.open() as sortie:
                _ajouter_page(sortie, image)
                return sortie.tobytes()

        with pymupdf.open(stream=content, filetype="pdf") as source, pymupdf.open() as sortie:
            scannees = {
                page.number
                for page in source
                if len(page.get_text().strip()) < _TEXTE_MIN and page.get_images()
            }
            if not scannees or len(scannees) > MAX_PAGES:
                return None
            for numero in range(source.page_count):
                if numero not in scannees:
                    sortie.insert_pdf(source, from_page=numero, to_page=numero)
                    continue
                rect = source[numero].rect
                dpi = min(_DPI, int(_COTE_MAX * 72 / max(rect.width, rect.height, 1)))
                image = _image(source[numero].get_pixmap(dpi=max(dpi, 1)).tobytes("png"))
                if image is not None:
                    _ajouter_page(sortie, image)
            return sortie.tobytes()
    except ImportError:
        logger.warning("OCR non installé : relancer pip install -e backend[dev]")
    except Exception:  # noqa: BLE001 - un scan illisible devient un message pour le candidat
        logger.exception("Échec de la lecture OCR")
    return None
