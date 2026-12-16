"""SA-70 : dossier de demande d'équivalence du candidat (droits, fichiers, corrections, envoi)."""

from decimal import Decimal
from pathlib import Path

import pytest
from app.main import app
from app.models import Document, EquivalenceRequest, Subject
from app.models.enums import EquivalenceStatus, ProgramLevel, UserRole
from app.services import equivalences as service
from app.services.storage import LocalFileStorage, get_storage
from app.services.transcripts import SCAN, SCAN_LU, Lecture, MatiereLue
from sqlalchemy import func, select

URL = "/api/v1/equivalences"
EXEMPLES = Path(__file__).resolve().parents[2] / "sample_equivalences"
RELEVE = "releve_mastere_exemple.pdf"
DESCRIPTIF = "descriptif_matieres_exemple.docx"


@pytest.fixture
def storage(tmp_path: Path):
    backend = LocalFileStorage(tmp_path)
    app.dependency_overrides[get_storage] = lambda: backend
    yield backend
    app.dependency_overrides.pop(get_storage, None)


@pytest.fixture
def programme(db, make_program):
    program = make_program("Cycle Ingénieur")
    for track, option in (("GLID", None), ("GLID", "IA"), ("ARSI", None), ("ARSI", "Data")):
        db.add(
            Subject(
                program_id=program.id,
                semester=5,
                name=f"Matière {option}",
                track=track,
                option_name=option,
            )
        )
    db.commit()
    return program


@pytest.fixture
def h(make_user, auth_headers):
    return auth_headers(make_user(UserRole.candidate))


@pytest.fixture
def dossier(client, storage, programme, h) -> dict:
    r = client.post(URL, json={"program_id": str(programme.id), "track": "GLID"}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def deposer(client, headers, dossier, nom=RELEVE, kind="transcript", contenu=None):
    contenu = (EXEMPLES / nom).read_bytes() if contenu is None else contenu
    return client.post(
        f"{URL}/{dossier['id']}/files",
        data={"kind": kind},
        files={"file": (nom, contenu)},
        headers=headers,
    )


def fichiers(storage: LocalFileStorage) -> list[Path]:
    return [p for p in storage.base_dir.rglob("*") if p.is_file()]


def matiere(dossier: dict, nom: str) -> dict:
    return next(m for m in dossier["subjects"] if m["name"] == nom)


# ---------------------------------------------------------------------------- accès
def test_reserve_aux_candidats_connectes(client, academic_iit, auth_headers):
    assert client.get(URL).status_code == 401
    assert client.get(URL, headers=auth_headers(academic_iit)).status_code == 403


def test_le_dossier_d_un_autre_candidat_est_invisible(client, dossier, h, make_user, auth_headers):
    autre = auth_headers(make_user(UserRole.candidate))
    depose = deposer(client, h, dossier).json()
    url = f"{URL}/{dossier['id']}"
    fichier, ligne = depose["files"][0]["id"], depose["subjects"][0]["id"]
    assert client.get(URL, headers=autre).json() == []
    assert client.get(url, headers=autre).status_code == 404
    assert client.get(f"{url}/files/{fichier}", headers=autre).status_code == 404
    assert client.delete(f"{url}/files/{fichier}", headers=autre).status_code == 404
    r = client.patch(f"{url}/subjects/{ligne}", json={"grade": 20}, headers=autre)
    assert r.status_code == 404
    assert deposer(client, autre, dossier).status_code == 404
    assert client.post(f"{url}/submit", headers=autre).status_code == 404
    assert client.delete(url, headers=autre).status_code == 404


# -------------------------------------------------------------------------- création
def test_les_specialites_et_options_sont_proposees(client, programme, h):
    cibles = client.get(f"{URL}/programs", headers=h).json()
    cible = next(c for c in cibles if c["id"] == str(programme.id))
    assert cible["tracks"] == [
        {"name": "ARSI", "options": ["Data"]},
        {"name": "GLID", "options": ["IA"]},
    ]


@pytest.mark.parametrize(
    "choix",
    [{}, {"track": "X"}, {"track": "GLID", "option_name": "Data"}, {"option_name": "IA"}],
)
def test_un_choix_impossible_est_refuse(client, programme, h, choix):
    r = client.post(URL, json={"program_id": str(programme.id), **choix}, headers=h)
    assert r.status_code == 422


def test_seuls_les_cycles_ingenieur_actifs_sont_acceptes(client, make_program, h):
    licence = make_program("Licence", level=ProgramLevel.licence)
    ferme = make_program("Fermé", is_active=False)
    assert client.post(URL, json={"program_id": str(licence.id)}, headers=h).status_code == 422
    assert client.post(URL, json={"program_id": str(ferme.id)}, headers=h).status_code == 404


def test_un_seul_dossier_en_cours_par_formation(client, db, programme, dossier, h):
    corps = {"program_id": str(programme.id), "track": "ARSI"}
    assert client.post(URL, json=corps, headers=h).status_code == 409
    db.get(EquivalenceRequest, dossier["id"]).status = EquivalenceStatus.rejected
    db.commit()
    assert client.post(URL, json=corps, headers=h).status_code == 201  # après un refus


def test_changer_de_specialite_efface_l_option(client, dossier, h):
    url = f"{URL}/{dossier['id']}"
    assert client.patch(url, json={"option_name": "IA"}, headers=h).json()["option_name"] == "IA"
    r = client.patch(url, json={"track": "ARSI"}, headers=h).json()
    assert (r["track"], r["option_name"]) == ("ARSI", None)
    assert client.patch(url, json={"option_name": "IA"}, headers=h).status_code == 422


# ------------------------------------------------------------------ dépôt et extraction
def test_le_descriptif_complete_le_releve(client, dossier, h):
    r = deposer(client, h, dossier)
    assert r.status_code == 201, r.text
    assert len(r.json()["subjects"]) == 14
    ia = matiere(r.json(), "Intelligence artificielle")
    assert (ia["grade"], ia["credits"], ia["hours"], ia["content"]) == ("14.90", "4.0", None, None)

    complet = deposer(client, h, dossier, DESCRIPTIF, "syllabus").json()
    assert len(complet["subjects"]) == 14  # complétées, pas dupliquées
    ia = matiere(complet, "Intelligence artificielle")
    assert ia["hours"] == 42 and "apprentissage supervisé" in ia["content"]
    assert ia["grade"] == "14.90"


def test_une_correction_n_est_jamais_ecrasee(client, dossier, h):
    ia = matiere(deposer(client, h, dossier).json(), "Intelligence artificielle")
    url = f"{URL}/{dossier['id']}/subjects/{ia['id']}"
    r = client.patch(url, json={"hours": 30}, headers=h)
    assert r.status_code == 200 and r.json()["edited"] is True
    complet = deposer(client, h, dossier, DESCRIPTIF, "syllabus").json()
    ia = matiere(complet, "Intelligence artificielle")
    assert ia["hours"] == 30 and ia["content"] is None


def scan(monkeypatch, *matieres: MatiereLue) -> None:
    """Remplace la lecture par celle d'un scan contenant ces matières (OCR testé à part)."""
    statut = "partial" if matieres else "unreadable"
    lecture = Lecture(statut, list(matieres), [SCAN_LU if matieres else SCAN], ocr=bool(matieres))
    monkeypatch.setattr(service.transcripts, "lire", lambda *_: lecture)


def test_un_scan_illisible_est_conserve_et_signale(client, dossier, h, monkeypatch):
    scan(monkeypatch)
    r = deposer(client, h, dossier)
    assert r.status_code == 201
    (fichier,) = r.json()["files"]
    assert fichier["extraction_status"] == "unreadable" and fichier["warnings"] == [SCAN]
    assert r.json()["subjects"] == []


def test_les_matieres_d_un_scan_sont_confirmees_avant_l_envoi(client, dossier, h, monkeypatch):
    scan(monkeypatch, MatiereLue("Réseaux", grade=Decimal("11")), MatiereLue("Compilation"))
    reseaux, compilation = deposer(client, h, dossier).json()["subjects"]
    assert reseaux["to_verify"] is True
    url = f"{URL}/{dossier['id']}"

    r = client.post(f"{url}/submit", headers=h)
    assert r.status_code == 422 and "2 matière(s)" in r.json()["error"]["message"]
    r = client.patch(f"{url}/subjects/{reseaux['id']}", json={"grade": 14}, headers=h)
    assert r.json()["to_verify"] is False  # corriger une ligne la confirme
    assert client.post(f"{url}/submit", headers=h).status_code == 422

    r = client.post(f"{url}/subjects/confirm", headers=h)
    assert not any(m["to_verify"] for m in r.json()["subjects"])
    assert client.post(f"{url}/submit", headers=h).status_code == 200


def test_une_photo_est_acceptee_seulement_ici(
    client, dossier, h, admin, iit, auth_headers, monkeypatch
):
    scan(monkeypatch)
    photo = (EXEMPLES / "releve_photo_exemple.jpg").read_bytes()
    assert deposer(client, h, dossier, "releve.jpg", contenu=photo).status_code == 201
    r = client.post(  # les documents officiels restent en PDF ou DOCX
        "/api/v1/documents",
        data={"title": "Guide", "doc_type": "brochure", "institution_code": "IIT"},
        files={"file": ("guide.jpg", photo)},
        headers=auth_headers(admin),
    )
    assert r.status_code == 415


def test_les_fichiers_refuses_ne_laissent_aucune_trace(client, storage, dossier, h):
    assert deposer(client, h, dossier, "x.pdf", contenu=b"MZ programme").status_code == 415
    assert deposer(client, h, dossier, "x.pdf", contenu=b"").status_code == 422
    assert fichiers(storage) == []
    assert deposer(client, h, dossier).status_code == 201
    assert deposer(client, h, dossier).status_code == 409  # même fichier
    assert len(fichiers(storage)) == 1


def test_un_fichier_prive_n_est_pas_un_document_du_chat(client, db, dossier, h):
    avant = db.scalar(select(func.count()).select_from(Document))
    depose = deposer(client, h, dossier).json()
    assert db.scalar(select(func.count()).select_from(Document)) == avant
    r = client.get(f"{URL}/{dossier['id']}/files/{depose['files'][0]['id']}", headers=h)
    assert r.content == (EXEMPLES / RELEVE).read_bytes()
    assert RELEVE in r.headers["content-disposition"]
    assert "storage_key" not in depose["files"][0]


def test_retirer_un_fichier_garde_les_matieres_corrigees(client, storage, dossier, h):
    depose = deposer(client, h, dossier).json()
    url = f"{URL}/{dossier['id']}"
    ia = matiere(depose, "Intelligence artificielle")
    client.patch(f"{url}/subjects/{ia['id']}", json={"grade": "15.5"}, headers=h)
    r = client.delete(f"{url}/files/{depose['files'][0]['id']}", headers=h)
    assert r.status_code == 200, r.text
    assert [(m["name"], m["file_id"]) for m in r.json()["subjects"]] == [(ia["name"], None)]
    assert r.json()["files"] == [] and fichiers(storage) == []


# -------------------------------------------------------------------------- matières
def test_ajouter_corriger_et_supprimer_une_matiere(client, dossier, h):
    url = f"{URL}/{dossier['id']}/subjects"
    r = client.post(url, json={"name": "Compilation", "credits": 3, "grade": "12.5"}, headers=h)
    assert r.status_code == 201 and r.json()["file_id"] is None
    ligne = f"{url}/{r.json()['id']}"
    r = client.patch(ligne, json={"credits": None, "content": "Analyse lexicale"}, headers=h)
    assert r.json()["credits"] is None and r.json()["grade"] == "12.50"
    assert client.delete(ligne, headers=h).status_code == 204
    assert client.delete(ligne, headers=h).status_code == 404


@pytest.mark.parametrize(
    "erreur", [{"grade": 21}, {"grade": -1}, {"credits": 61}, {"hours": 0}, {"name": "A"}]
)
def test_une_valeur_impossible_est_refusee(client, dossier, h, erreur):
    url = f"{URL}/{dossier['id']}/subjects"
    assert client.post(url, json={"name": "Réseaux", **erreur}, headers=h).status_code == 422


# ----------------------------------------------------------------------------- envoi
def test_envoyer_le_dossier_le_verrouille(client, dossier, h):
    url = f"{URL}/{dossier['id']}"
    client.post(f"{url}/subjects", json={"name": "Réseaux"}, headers=h)
    assert client.post(f"{url}/submit", headers=h).status_code == 422  # aucun relevé
    depose = deposer(client, h, dossier).json()

    r = client.post(f"{url}/submit", headers=h)
    assert r.status_code == 200
    assert r.json()["status"] == "to_review" and r.json()["submitted_at"]

    ligne = depose["subjects"][0]["id"]
    refus = [
        client.post(f"{url}/submit", headers=h),
        client.patch(url, json={"track": "ARSI"}, headers=h),
        client.post(f"{url}/subjects", json={"name": "Ajout"}, headers=h),
        client.patch(f"{url}/subjects/{ligne}", json={"grade": 20}, headers=h),
        client.delete(f"{url}/subjects/{ligne}", headers=h),
        client.delete(f"{url}/files/{depose['files'][0]['id']}", headers=h),
        deposer(client, h, dossier, DESCRIPTIF, "syllabus"),
        client.delete(url, headers=h),
    ]
    assert {reponse.status_code for reponse in refus} == {409}


def test_un_dossier_sans_matiere_ne_peut_pas_etre_envoye(client, dossier, h, monkeypatch):
    scan(monkeypatch)
    deposer(client, h, dossier)
    assert client.post(f"{URL}/{dossier['id']}/submit", headers=h).status_code == 422


def test_supprimer_un_brouillon_efface_ses_fichiers(client, storage, dossier, h):
    deposer(client, h, dossier)
    assert client.delete(f"{URL}/{dossier['id']}", headers=h).status_code == 204
    assert client.get(f"{URL}/{dossier['id']}", headers=h).status_code == 404
    assert fichiers(storage) == []


def test_un_vrai_compte_candidat_peut_creer_un_dossier(client, programme, tag):
    """Avec l'inscription et le jeton réels, sans l'en-tête de test."""
    compte = {"email": f"{tag}@test.tn", "password": "Motdepasse@1", "full_name": "Candidat Test"}
    jeton = client.post("/api/v1/auth/register", json=compte).json()["access_token"]
    headers = {"Authorization": f"Bearer {jeton}"}
    corps = {"program_id": str(programme.id), "track": "GLID"}
    assert client.post(URL, json=corps, headers=headers).status_code == 201
    assert len(client.get(URL, headers=headers).json()) == 1
