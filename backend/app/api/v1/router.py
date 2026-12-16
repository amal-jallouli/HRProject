"""Agrégation des routes de l'API v1."""

from fastapi import APIRouter

from app.api.v1 import (
    agent,
    agent_config,
    auth,
    catalogue,
    documents,
    equivalences,
    health,
    llm,
    programs,
    rag,
    sync,
    visitor_sessions,
)

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(catalogue.router)
api_router.include_router(programs.router)
api_router.include_router(documents.router)
api_router.include_router(rag.router)
api_router.include_router(visitor_sessions.router)
api_router.include_router(llm.router)
api_router.include_router(agent.router)
api_router.include_router(agent_config.router)
api_router.include_router(equivalences.router)
api_router.include_router(auth.router)
api_router.include_router(sync.router)
