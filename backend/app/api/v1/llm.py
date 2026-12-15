"""SA-36 / SA-37 : API de dialogue avec le LLM sélectionné."""

from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import DbSession
from app.api.embeddings_dep import Provider
from app.api.v1.visitor_sessions import VisitorToken
from app.core.redis_client import RedisClient
from app.schemas.llm import (
    QuestionIn,
    QuestionRAGIn,
    ReponseOut,
    ReponseRAGOut,
    SourceOut,
    StatutLLMOut,
)
from app.services import llm as service
from app.services import llm_conversation, rag_answer
from app.services.embeddings import EmbeddingError

router = APIRouter(prefix="/llm", tags=["llm"])


def get_llm_client() -> service.LLMClient:
    """Dépendance remplaçable dans les tests."""
    return service.LLMClient()


LLMClientDep = Annotated[service.LLMClient, Depends(get_llm_client)]


@router.post("/chat", response_model=ReponseOut, summary="Envoyer une question au LLM")
def chat(question: QuestionIn, client: LLMClientDep) -> ReponseOut:
    messages = service.construire_messages(question.message.strip())
    return ReponseOut(**asdict(service.generer(client, messages)))


@router.post(
    "/conversation",
    response_model=ReponseOut,
    summary="Poser une question dans la conversation du visiteur (avec mémoire)",
)
def conversation(
    question: QuestionIn, token: VisitorToken, redis: RedisClient, client: LLMClientDep
) -> ReponseOut:
    """Le modèle reçoit les messages récents de la session (en-tête X-Visitor-Token)."""
    resultat = llm_conversation.repondre(redis, token, question.message.strip(), client)
    return ReponseOut(**asdict(resultat))


@router.post(
    "/answer",
    response_model=ReponseRAGOut,
    summary="Répondre à une question avec des sources officielles",
)
def answer(
    question: QuestionRAGIn,
    token: VisitorToken,
    redis: RedisClient,
    db: DbSession,
    provider: Provider,
    client: LLMClientDep,
) -> ReponseRAGOut:
    try:
        resultat, passages, found = rag_answer.repondre(
            db, provider, redis, token, question, client
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except EmbeddingError:
        raise HTTPException(503, "Le service d'embeddings est indisponible.") from None

    sources = [
        SourceOut(
            chunk_id=passage.chunk_id,
            document_id=passage.document_id,
            document_title=passage.document_title,
            institution_code=passage.institution_code,
            section_title=passage.section_title,
            page_start=passage.page_start,
            page_end=passage.page_end,
            score=passage.score,
        )
        for passage in passages
    ]
    return ReponseRAGOut(**asdict(resultat), found=found, sources=sources)


@router.get("/status", response_model=StatutLLMOut, summary="État du serveur LLM et du modèle")
def statut(client: LLMClientDep) -> StatutLLMOut:
    return StatutLLMOut(**client.statut())
