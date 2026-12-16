"""SA-62 : registre d'outils — liste blanche, sélection et exécution sûre.

SA-63 : consentement des actions d'écriture et délai maximal d'un outil.
"""

import time
from datetime import date

import pytest
from app.agents.tools import READ_TOOLS, build_read_registry
from app.agents.tools.base import ToolContext, ToolResult, ToolSpec
from app.core.config import settings
from fastapi import HTTPException
from pydantic import BaseModel

TODAY = date(2026, 11, 23)


@pytest.fixture
def context() -> ToolContext:
    # Aucune base n'est nécessaire pour ces tests de registre.
    return ToolContext(db=None, provider=None, today=TODAY)  # type: ignore[arg-type]


def echo(context: ToolContext, arguments: dict) -> ToolResult:
    return ToolResult(tool="echo", ok=True, data=arguments)


class _Required(BaseModel):
    query: str


def needs_query(context: ToolContext, arguments: dict) -> ToolResult:
    _Required.model_validate(arguments)
    return ToolResult(tool="needs_query", ok=True, data=arguments)


def boom(context: ToolContext, arguments: dict) -> ToolResult:
    raise HTTPException(404, "ressource introuvable")


def crash(context: ToolContext, arguments: dict) -> ToolResult:
    raise RuntimeError("bug inattendu")


def lent(context: ToolContext, arguments: dict) -> ToolResult:
    time.sleep(0.3)
    return ToolResult(tool="lent", ok=True)


def _spec(name: str, handler) -> ToolSpec:
    return ToolSpec(name=name, description="outil de test", parameters={}, handler=handler)


def _write_spec(name: str, handler, *, requires_consent: bool = True) -> ToolSpec:
    return ToolSpec(
        name=name,
        description="outil de test",
        parameters={},
        handler=handler,
        kind="write",
        requires_consent=requires_consent,
    )


# --------------------------------------------------------------------------- registre
def test_register_and_get():
    registry = build_read_registry()
    spec = registry.get("search_official_documents")
    assert spec is not None and spec.kind == "read"


def test_duplicate_registration_is_refused():
    from app.agents.tools.registry import ToolRegistry

    registry = ToolRegistry()
    registry.register(_spec("x", echo))
    with pytest.raises(ValueError):
        registry.register(_spec("x", echo))


def test_describe_json_exposes_name_description_parameters():
    registry = build_read_registry()
    described = {item["name"]: item for item in registry.describe_json()}
    entry = described["search_official_documents"]
    assert set(entry) == {"name", "description", "parameters"}
    assert "query" in entry["parameters"]["properties"]


# -------------------------------------------------------------------------- execution
def test_unknown_tool_is_never_executed(context):
    registry = build_read_registry()
    result = registry.execute("outil_inexistant", context, {})
    assert result.ok is False and result.error == "outil inconnu"


def test_execute_returns_the_handler_result(context):
    from app.agents.tools.registry import ToolRegistry

    registry = ToolRegistry()
    registry.register(_spec("echo", echo))
    result = registry.execute("echo", context, {"a": 1})
    assert result.ok is True and result.data == {"a": 1}
    assert result.latency_ms >= 0


def test_invalid_arguments_do_not_raise(context):
    from app.agents.tools.registry import ToolRegistry

    registry = ToolRegistry()
    registry.register(_spec("needs_query", needs_query))
    result = registry.execute("needs_query", context, {})
    assert result.ok is False and result.error == "arguments invalides"


def test_business_error_is_captured(context):
    from app.agents.tools.registry import ToolRegistry

    registry = ToolRegistry()
    registry.register(_spec("boom", boom))
    result = registry.execute("boom", context, {})
    assert result.ok is False and result.error == "ressource introuvable"


def test_unexpected_error_is_captured(context):
    from app.agents.tools.registry import ToolRegistry

    registry = ToolRegistry()
    registry.register(_spec("crash", crash))
    result = registry.execute("crash", context, {})
    assert result.ok is False and result.error == "erreur d'exécution de l'outil"


# ----------------------------------------------------------------- lire le registre
def test_read_registry_contains_only_read_tools():
    names = {spec.name for spec in READ_TOOLS}
    assert names == {
        "search_official_documents",
        "rechercher_formations",
        "details_formation",
        "matieres_formation",
        "frais_formation",
        "recommander_formations",
    }
    assert all(spec.kind == "read" for spec in READ_TOOLS)


# --------------------------------------------------------- SA-63 : consentement (écriture)
def test_une_ecriture_sans_consentement_est_refusee_a_l_enregistrement():
    from app.agents.tools.registry import ToolRegistry

    registry = ToolRegistry()
    with pytest.raises(ValueError):
        registry.register(_write_spec("ecrire", echo, requires_consent=False))


def test_une_ecriture_est_refusee_sans_consentement_du_serveur(context):
    from app.agents.tools.registry import ToolRegistry

    registry = ToolRegistry()
    registry.register(_write_spec("ecrire", echo))
    result = registry.execute("ecrire", context, {})
    assert result.ok is False and result.error == "consentement requis"


def test_une_ecriture_s_execute_avec_consentement_du_serveur():
    from app.agents.tools.registry import ToolRegistry

    registry = ToolRegistry()
    registry.register(_write_spec("ecrire", echo))
    context = ToolContext(
        db=None, provider=None, today=TODAY, consent=frozenset({"ecrire"})
    )  # type: ignore[arg-type]
    result = registry.execute("ecrire", context, {"a": 1})
    assert result.ok is True and result.data == {"a": 1}


# ------------------------------------------------------------- SA-63 : délai d'un outil
def test_un_outil_trop_long_est_interrompu(context, monkeypatch):
    from app.agents.tools.registry import ToolRegistry

    registry = ToolRegistry()
    registry.register(_spec("lent", lent))
    monkeypatch.setattr(settings, "AGENT_TOOL_TIMEOUT_SECONDS", 0.05)
    result = registry.execute("lent", context, {})
    assert result.ok is False and result.error == "délai d'exécution dépassé"
