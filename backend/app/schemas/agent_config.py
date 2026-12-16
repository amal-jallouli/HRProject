"""Schémas de la configuration de l'agent (SA-67)."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import DocumentType


class SettingUpdate(BaseModel):
    """Autorise (true) ou désactive (false) un outil ou une source."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(strict=True)


class _SettingOut(BaseModel):
    enabled: bool
    updated_at: datetime | None = Field(description="null : réglage par défaut, jamais modifié")
    updated_by: str | None = Field(description="Nom du responsable qui a modifié le réglage")


class ToolSettingOut(_SettingOut):
    name: str = Field(description="Identifiant technique de l'outil")
    label: str = Field(description="Nom à afficher dans le Dashboard")
    description: str
    kind: Literal["read", "write"]


class SourceSettingOut(_SettingOut):
    institution_code: str
    doc_type: DocumentType
    published_documents: int = Field(description="Documents publiés concernés par ce réglage")


class AgentConfigOut(BaseModel):
    tools: list[ToolSettingOut]
    sources: list[SourceSettingOut]
