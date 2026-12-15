"""Schémas de l'API de l'agent (SA-60)."""

from pydantic import BaseModel, field_validator

from app.schemas.llm import QuestionIn, SourceOut


class AgentQuestionIn(QuestionIn):
    """Question posée à l'agent (même contrainte de longueur que la conversation)."""

    @field_validator("message")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Le message ne peut pas être vide.")
        return value


class AgentAnswerOut(BaseModel):
    """Réponse finale de l'agent, ses sources et quelques indicateurs d'exécution."""

    reponse: str
    intention: str | None
    langue: str | None
    repli: bool
    needs_human: bool
    sources: list[SourceOut]
    modele: str
    latence_s: float
