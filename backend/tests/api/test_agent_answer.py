"""SA-60 : tests de l'API de l'agent (`POST /api/v1/agent/answer`).

Le LLM est simulé (Ollama n'est pas nécessaire) et les outils s'exécutent réellement sur la
base de test. Comme `/llm/conversation`, ces tests utilisent Redis (base n°15), vidé avant et
après chaque test, et sont ignorés si Redis n'est pas joignable.
"""

import json
from collections.abc import Iterator

import pytest
from app.api.embeddings_dep import embedding_provider
from app.api.v1.llm import get_llm_client
from app.core.config import settings
from app.core.redis_client import get_redis
from app.db.session import get_db
from app.main import app
from app.models import AgentRun
from app.services import llm as service
from app.services.embeddings import FakeEmbeddingProvider
from app.services.llm_prompt import MESSAGE_REPLI
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import select

URL = "/api/v1/agent/answer"
SESSIONS = "/api/v1/visitor-sessions"

#: Outils en lecture seule que l'agent doit voir dans son prompt (SA-62).
OUTILS = (
    "search_official_documents",
    "rechercher_formations",
    "details_formation",
    "matieres_formation",
    "frais_formation",
)


class FakeLLMClient(service.LLMClient):
    """Renvoie les sorties préparées, dans l'ordre, et garde (messages, schéma) reçus."""

    def __init__(self) -> None:
        super().__init__()
        self.sorties: list[str | Exception] = []
        self.appels: list[tuple[list[dict[str, str]], dict | None]] = []

    def chat(
        self, messages: list[dict[str, str]], response_format: dict | None = None
    ) -> str:
        self.appels.append((messages, response_format))
        sortie = self.sorties.pop(0)
        if isinstance(sortie, Exception):
            raise sortie
        return sortie


def sortie(reponse: str = "", *, intention: str = "INFO_FORMATION", action=None) -> str:
    """Sortie du modèle : `action` absente = réponse finale."""
    payload: dict = {"langue": "fr", "intention": intention, "profil": {}, "reponse": reponse}
    if action is not None:
        payload["action"] = action
    return json.dumps(payload, ensure_ascii=False)


@pytest.fixture
def redis_test() -> Iterator[Redis]:
    client = Redis.from_url(settings.REDIS_URL, db=15, decode_responses=True)
    try:
        client.ping()
    except Exception:  # noqa: BLE001
        pytest.skip("Redis indisponible (docker compose up -d)")
    client.flushdb()
    yield client
    client.flushdb()


@pytest.fixture
def api(redis_test: Redis, db) -> Iterator[tuple[TestClient, FakeLLMClient, dict[str, str]]]:
    fake = FakeLLMClient()
    app.dependency_overrides[get_redis] = lambda: redis_test
    app.dependency_overrides[get_llm_client] = lambda: fake
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[embedding_provider] = lambda: FakeEmbeddingProvider()
    client = TestClient(app)
    token = client.post(SESSIONS).json()["token"]
    yield client, fake, {"X-Visitor-Token": token}
    app.dependency_overrides.clear()


def memoire(client: TestClient, headers: dict[str, str]) -> list[dict]:
    return client.get(f"{SESSIONS}/me/memory", headers=headers).json()["messages"]


# ------------------------------------------------------------------ réponse finale
def test_reponse_finale_sans_outil(api) -> None:
    client, fake, headers = api
    fake.sorties = [sortie("Bonjour ! Comment puis-je aider ?")]

    r = client.post(URL, json={"message": "Bonjour"}, headers=headers)

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["reponse"] == "Bonjour ! Comment puis-je aider ?"
    assert body["repli"] is False
    assert body["needs_human"] is False
    assert body["intention"] == "INFO_FORMATION"
    assert body["langue"] == "fr"
    assert body["sources"] == []
    assert len(fake.appels) == 1  # une seule décision : pas d'outil


def test_le_schema_et_les_outils_sont_envoyes_au_modele(api) -> None:
    client, fake, headers = api
    fake.sorties = [sortie("ok")]

    client.post(URL, json={"message": "Bonjour"}, headers=headers)

    messages, response_format = fake.appels[0]
    assert response_format is not None
    assert "action" in response_format["properties"]
    assert "action" in response_format["required"]  # obligatoire : {"tool": "none"} = fin
    prompt = "\n".join(message["content"] for message in messages)
    for outil in OUTILS:
        assert outil in prompt


def test_la_reponse_finale_est_ecrite_dans_la_memoire(api) -> None:
    client, fake, headers = api
    fake.sorties = [sortie("Réponse mémorisée.")]

    client.post(URL, json={"message": "Bonjour"}, headers=headers)

    assert [m["role"] for m in memoire(client, headers)] == ["user", "assistant"]
    assert memoire(client, headers)[-1]["content"] == "Réponse mémorisée."


# ------------------------------------------------------------------ boucle d'outils
def test_une_action_execute_l_outil_puis_repond(api) -> None:
    client, fake, headers = api
    fake.sorties = [
        sortie(action={"tool": "rechercher_formations", "arguments": {"q": "génie"}}),
        sortie("Voici les formations correspondantes."),
    ]

    r = client.post(URL, json={"message": "Quelles formations en génie ?"}, headers=headers)

    assert r.status_code == 200, r.text
    assert r.json()["reponse"] == "Voici les formations correspondantes."
    assert r.json()["repli"] is False
    assert len(fake.appels) == 2
    # Le 2e prompt porte les résultats de l'outil, marqués comme données non fiables.
    assert "resultats_outils" in fake.appels[1][0][-1]["content"]


def test_un_outil_hors_liste_blanche_entraine_le_repli(api) -> None:
    client, fake, headers = api
    fake.sorties = [
        sortie(action={"tool": "supprimer_tout", "arguments": {}}),
        sortie(action={"tool": "supprimer_tout", "arguments": {}}),
        sortie("ne doit pas être appelé"),
    ]

    r = client.post(URL, json={"message": "Fais quelque chose d'interdit"}, headers=headers)

    assert r.status_code == 200, r.text
    assert r.json()["repli"] is True
    assert r.json()["reponse"] == MESSAGE_REPLI
    assert len(fake.appels) == 2  # une seule nouvelle tentative avant le repli
    assert memoire(client, headers)[-1]["content"] == MESSAGE_REPLI


# ------------------------------------------------------------------ trace AgentRun
def test_la_trace_agent_run_est_persistee_sans_contenu(api, db) -> None:
    client, fake, headers = api
    avant = set(db.scalars(select(AgentRun.id)))
    fake.sorties = [
        sortie(action={"tool": "rechercher_formations", "arguments": {"q": "génie"}}),
        sortie("Terminé."),
    ]

    client.post(URL, json={"message": "Formations ?"}, headers=headers)

    nouvelles = set(db.scalars(select(AgentRun.id))) - avant
    assert len(nouvelles) == 1
    run = db.get(AgentRun, nouvelles.pop())
    assert run.agent_name == settings.AGENT_NAME
    assert run.latency_ms is not None and run.latency_ms >= 0
    assert len(run.tool_calls) == 1
    entree = run.tool_calls[0]
    assert entree["name"] == "rechercher_formations"
    assert entree["arguments"] == {"q": "génie"}
    assert entree["ok"] is True
    assert isinstance(entree["n_results"], int)
    assert isinstance(entree["latency_ms"], int)
    # La trace ne conserve JAMAIS le contenu des documents (SA-61 §6).
    assert "content" not in json.dumps(run.tool_calls)


# ------------------------------------------------------------------ session / rate limit
def test_sans_token_visiteur_refuse(api) -> None:
    client, fake, _ = api
    r = client.post(URL, json={"message": "Bonjour"})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "visitor_token_missing"
    assert fake.appels == []


def test_message_vide_refuse(api) -> None:
    client, fake, headers = api
    r = client.post(URL, json={"message": "   "}, headers=headers)
    assert r.status_code == 422
    assert fake.appels == []


def test_une_requete_agent_compte_pour_une_seule_requete(api, monkeypatch) -> None:
    client, fake, headers = api
    monkeypatch.setattr(settings, "VISITOR_RATE_LIMIT_PER_MINUTE", 1)
    fake.sorties = [
        sortie(action={"tool": "rechercher_formations", "arguments": {}}),
        sortie("Voilà."),
    ]

    # Deux allers-retours LLM <-> outil internes, mais UNE seule requête visiteur comptée.
    assert client.post(URL, json={"message": "Formations ?"}, headers=headers).status_code == 200
    assert len(fake.appels) == 2
    assert client.post(URL, json={"message": "Encore"}, headers=headers).status_code == 429
