"""SA-60 : API de l'agent (orchestrateur + outils + mémoire de session).

Le visiteur s'identifie avec l'en-tête `X-Visitor-Token` (comme `/llm/conversation`). Une requête
compte pour **une seule** requête dans le rate limit visiteur, quel que soit le nombre
d'allers-retours LLM <-> outil internes (SA-61 §5).
"""

import time

from fastapi import APIRouter

from app.agents import orchestrator
from app.api.deps import DbSession, Today
from app.api.embeddings_dep import Provider
from app.api.v1.llm import LLMClientDep
from app.api.v1.visitor_sessions import VisitorToken
from app.core.redis_client import RedisClient
from app.schemas.agent import AgentAnswerOut, AgentQuestionIn

router = APIRouter(prefix="/agent", tags=["agent"])


@router.post(
    "/answer",
    response_model=AgentAnswerOut,
    summary="Poser une question à l'agent (outils + mémoire de session)",
)
def answer(
    question: AgentQuestionIn,
    token: VisitorToken,
    redis: RedisClient,
    db: DbSession,
    provider: Provider,
    client: LLMClientDep,
    today: Today,
) -> AgentAnswerOut:
    debut = time.perf_counter()
    state = orchestrator.repondre(
        redis, db, provider, token, question.message, client, today=today
    )
    return AgentAnswerOut(
        reponse=state.reponse,
        intention=state.intention,
        langue=state.langue,
        repli=state.repli,
        needs_human=state.needs_human,
        sources=state.sources,
        modele=client.config.LLM_MODEL,
        latence_s=round(time.perf_counter() - debut, 2),
    )
