"""SA-67 : configuration de l'agent (outils et sources autorisés).

Réservée aux responsables académiques et aux admins : elle alimentera le Dashboard responsable.
"""

from fastapi import APIRouter

from app.api.deps import CatalogueManager, DbSession
from app.models.enums import DocumentType
from app.schemas.agent_config import (
    AgentConfigOut,
    SettingUpdate,
    SourceSettingOut,
    ToolSettingOut,
)
from app.services import agent_config as service

router = APIRouter(prefix="/agent/config", tags=["agent (configuration)"])


@router.get("", response_model=AgentConfigOut, summary="Outils et sources de l'agent")
def read_config(db: DbSession, user: CatalogueManager) -> AgentConfigOut:
    return service.lire(db, user)


@router.patch(
    "/tools/{name}", response_model=ToolSettingOut, summary="Autoriser ou désactiver un outil"
)
def update_tool(
    name: str, body: SettingUpdate, db: DbSession, user: CatalogueManager
) -> ToolSettingOut:
    return service.modifier_outil(db, user, name, body.enabled)


@router.patch(
    "/sources/{institution_code}/{doc_type}",
    response_model=SourceSettingOut,
    summary="Autoriser ou désactiver une source",
)
def update_source(
    institution_code: str,
    doc_type: DocumentType,
    body: SettingUpdate,
    db: DbSession,
    user: CatalogueManager,
) -> SourceSettingOut:
    return service.modifier_source(db, user, institution_code, doc_type, body.enabled)
