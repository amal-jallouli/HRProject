"""Réponse RAG dans la conversation temporaire d'un visiteur."""

from redis import Redis
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.enums import MessageRole
from app.schemas.llm import QuestionRAGIn
from app.schemas.visitor_memory import MemoryMessageIn
from app.services import agent_config, llm, visitor_memory
from app.services.embeddings import EmbeddingProvider
from app.services.retrieval import RetrievedChunk, search_chunks

MESSAGE_SANS_SOURCE = "Je ne trouve pas d'information officielle confirmée pour cette question."
ROLES_TRANSMIS = {MessageRole.user, MessageRole.assistant}


def repondre(
    db: Session,
    provider: EmbeddingProvider,
    redis: Redis,
    token: str,
    question: QuestionRAGIn,
    client: llm.LLMClient,
) -> tuple[llm.ReponseLLM, list[RetrievedChunk], bool]:
    memoire = visitor_memory.get_memory(redis, token)
    historique = [
        {"role": message.role.value, "content": message.content}
        for message in memoire.messages
        if message.role in ROLES_TRANSMIS
    ][-settings.LLM_HISTORY_MAX_MESSAGES :]
    fiche = memoire.facts.model_dump(exclude_none=True, mode="json")

    visitor_memory.add_message(
        redis, token, MemoryMessageIn(role=MessageRole.user, content=question.message)
    )
    passages = search_chunks(
        db,
        provider,
        question.message,
        k=question.k,
        institution_code=question.institution_code,
        program_id=question.program_id,
        doc_types=question.doc_types,
        min_score=question.min_score,
        include_general=True,
        include_unpublished=False,
        excluded_sources=agent_config.sources_exclues(db),  # SA-67
    )
    # SA-54 : le contexte transmis au modèle est borné ; les sources renvoyées sont exactement
    # celles effectivement utilisées, pour que la citation reste cohérente.
    passages = llm.limiter_contexte(passages)
    if not passages:
        resultat = llm.ReponseLLM(
            reponse=MESSAGE_SANS_SOURCE,
            intention=None,
            langue=None,
            repli=True,
            modele=client.config.LLM_MODEL,
        )
    else:
        messages = llm.construire_messages_rag(
            question.message, passages, historique=historique, fiche=fiche
        )
        resultat = llm.generer(client, messages)

    visitor_memory.add_message(
        redis,
        token,
        MemoryMessageIn(role=MessageRole.assistant, content=resultat.reponse),
    )
    return resultat, passages, bool(passages)
