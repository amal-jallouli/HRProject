"""SA-67 : configuration des outils et sources de l'agent, et son application réelle."""

# ruff: noqa: F811 — fixtures partagées importées d'autres modules de test
import pytest
from app.agents.prompts import MESSAGE_OUTIL_DESACTIVE
from app.agents.tools import READ_TOOLS
from app.core.config import settings
from app.models.enums import DocumentType, UserRole
from app.services import agent_config
from app.services.embeddings import FakeEmbeddingProvider
from app.services.retrieval import search_chunks

from tests.agents.test_read_tools import (  # noqa: F401
    make_indexed,
    marker,
    provider,
    storage,
    use_fake_embedding_score_range,
)
from tests.api.test_agent_answer import URL, api, redis_test, sortie  # noqa: F401

CONFIG = "/api/v1/agent/config"
OFF, ON = {"enabled": False}, {"enabled": True}


def outil(config: dict, name: str) -> dict:
    return next(t for t in config["tools"] if t["name"] == name)


def source(config: dict, institution: str, doc_type: str) -> dict:
    cle = (institution, doc_type)
    return next(s for s in config["sources"] if (s["institution_code"], s["doc_type"]) == cle)


# ------------------------------------------------------------------------- droits
def test_la_configuration_est_reservee_aux_responsables(client, make_user, auth_headers):
    candidat = auth_headers(make_user(UserRole.candidate))
    chemin = f"{CONFIG}/tools/frais_formation"
    assert client.get(CONFIG).status_code == 401
    assert client.get(CONFIG, headers=candidat).status_code == 403
    assert client.patch(chemin, json=OFF).status_code == 401
    assert client.patch(chemin, json=OFF, headers=candidat).status_code == 403


def test_un_responsable_ne_gere_que_les_sources_de_son_institution(
    client, academic_iit, isb, auth_headers
):
    headers = auth_headers(academic_iit)
    config = client.get(CONFIG, headers=headers).json()
    assert {s["institution_code"] for s in config["sources"]} == {"IIT"}
    r = client.patch(f"{CONFIG}/sources/ISB/faq", json=OFF, headers=headers)
    assert r.status_code == 403


# ------------------------------------------------------------------------- lecture
def test_tout_est_autorise_par_defaut(client, admin, iit, isb, auth_headers):
    config = client.get(CONFIG, headers=auth_headers(admin)).json()
    assert [t["name"] for t in config["tools"]] == [spec.name for spec in READ_TOOLS]
    assert len(config["sources"]) == 2 * len(DocumentType)
    for reglage in [*config["tools"], *config["sources"]]:
        assert reglage["enabled"] is True and reglage["updated_by"] is None
    assert all(t["label"] != t["name"] for t in config["tools"])  # lisible dans le Dashboard


def test_le_nombre_de_documents_publies_est_indique(
    client,
    admin,
    auth_headers,
    make_indexed,
):
    def nombre() -> int:
        config = client.get(CONFIG, headers=auth_headers(admin)).json()
        return source(config, "IIT", "brochure")["published_documents"]

    avant = nombre()
    make_indexed()
    assert nombre() == avant + 1


# -------------------------------------------------------------------- modification
def test_desactiver_puis_reautoriser_un_outil(client, academic_iit, auth_headers):
    headers = auth_headers(academic_iit)
    chemin = f"{CONFIG}/tools/frais_formation"
    r = client.patch(chemin, json=OFF, headers=headers)
    assert r.status_code == 200 and r.json()["enabled"] is False
    assert r.json()["updated_by"] == academic_iit.email and r.json()["updated_at"]
    assert outil(client.get(CONFIG, headers=headers).json(), "frais_formation")["enabled"] is False
    assert client.patch(chemin, json=ON, headers=headers).json()["enabled"] is True


def test_desactiver_une_source_ne_touche_pas_l_autre_institution(
    client, admin, iit, isb, auth_headers
):
    headers = auth_headers(admin)
    r = client.patch(f"{CONFIG}/sources/iit/faq", json=OFF, headers=headers)
    assert r.status_code == 200 and r.json()["enabled"] is False
    config = client.get(CONFIG, headers=headers).json()
    assert source(config, "IIT", "faq")["enabled"] is False
    assert source(config, "ISB", "faq")["enabled"] is True
    assert source(config, "IIT", "brochure")["enabled"] is True


@pytest.mark.parametrize(
    ("chemin", "corps", "code"),
    [
        ("tools/outil_inexistant", OFF, 404),  # seuls les outils prédéfinis existent
        ("sources/ENIS/faq", OFF, 404),
        ("sources/IIT/inconnu", OFF, 422),
        ("tools/frais_formation", {}, 422),
        ("tools/frais_formation", {"enabled": "non"}, 422),
        ("tools/frais_formation", {"enabled": False, "name": "x"}, 422),
    ],
)
def test_une_modification_invalide_est_refusee(
    client, admin, iit, auth_headers, chemin, corps, code
):
    r = client.patch(f"{CONFIG}/{chemin}", json=corps, headers=auth_headers(admin))
    assert r.status_code == code


# ---------------------------------------------------------------- effet sur l'agent
def test_un_outil_desactive_disparait_de_l_agent(api, db, admin):
    client, fake, headers = api
    agent_config.modifier_outil(db, admin, "frais_formation", False)
    appel = sortie(action={"tool": "frais_formation", "arguments": {}})
    fake.sorties = [appel, appel]

    body = client.post(URL, json={"message": "Combien ?"}, headers=headers).json()

    liste = fake.appels[0][0][0]["content"].split("Outils disponibles (JSON) :")[1]
    assert '"name": "rechercher_formations"' in liste
    assert '"name": "frais_formation"' not in liste
    assert body["repli"] is True and body["reponse"] == MESSAGE_OUTIL_DESACTIVE


def test_sans_outil_d_orientation_le_modele_ne_conseille_pas(api, db, admin):
    client, fake, headers = api
    question = {"message": "Que choisir ?"}
    agent_config.modifier_outil(db, admin, "recommander_formations", False)
    fake.sorties = [sortie("Choisis le droit !", intention="ORIENTATION")]
    body = client.post(URL, json=question, headers=headers).json()
    assert body["reponse"] == MESSAGE_OUTIL_DESACTIVE

    # Réautorisé : effet immédiat, sans redémarrage
    agent_config.modifier_outil(db, admin, "recommander_formations", True)
    fake.sorties = [sortie("Choisis le droit !", intention="ORIENTATION"), sortie("Ton bac ?")]
    assert client.post(URL, json=question, headers=headers).json()["reponse"] == "Ton bac ?"


def test_une_source_desactivee_n_est_plus_citee(
    api,
    db,
    admin,
    marker,
    make_indexed,
):
    client, fake, headers = api
    document = make_indexed()
    question = f"{marker} dépôt dossier"
    recherche = {"tool": "search_official_documents", "arguments": {"query": question}}

    def documents_cites(url: str, *sorties: str) -> set[str]:
        fake.sorties = list(sorties)
        r = client.post(url, json={"message": question}, headers=headers)
        assert r.status_code == 200, r.text
        return {s["document_id"] for s in r.json()["sources"]}

    agent = (URL, sortie(action=recherche), sortie("Voilà."))
    chat = ("/api/v1/llm/answer", sortie("Voilà."))
    assert str(document.id) in documents_cites(*agent)
    assert str(document.id) in documents_cites(*chat)

    agent_config.modifier_source(db, admin, "IIT", DocumentType.brochure, False)
    assert str(document.id) not in documents_cites(*agent)
    assert str(document.id) not in documents_cites(*chat)


def test_seul_le_couple_institution_et_type_est_exclu(
    db,
    iit,
    isb,
    marker,
    make_indexed,
    monkeypatch,
):
    monkeypatch.setattr(settings, "RAG_MIN_SCORE", 0.0)
    document = make_indexed()  # brochure de l'IIT

    def trouve(*exclues) -> bool:
        resultats = search_chunks(
            db, FakeEmbeddingProvider(), f"{marker} dépôt", excluded_sources=exclues
        )
        return document.id in {r.document_id for r in resultats}

    assert trouve(("ISB", DocumentType.brochure), ("IIT", DocumentType.faq)) is True
    assert trouve(("ISB", DocumentType.faq), ("IIT", DocumentType.brochure)) is False
