"""Point d'entrée de l'application FastAPI SmartCampus AI."""

import contextlib
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import api_router
from app.core.config import settings
from app.core.exceptions import register_exception_handlers
from app.services.embeddings import get_embedding_provider


def _precharger_embeddings() -> None:
    """Charge le modèle d'embeddings en tâche de fond.

    Le premier chargement (bge-m3 sur CPU) dure ~20-30 s. Le faire au démarrage évite que le
    premier appel RAG dépasse le délai par outil de l'agent (SA-63).
    """
    with contextlib.suppress(Exception):
        # Un échec de préchargement ne doit pas bloquer le démarrage : le repli RAG s'appliquera.
        get_embedding_provider().embed_query("préchauffage")


@asynccontextmanager
async def lifespan(_: FastAPI):
    if settings.EMBEDDING_PROVIDER != "fake":
        threading.Thread(target=_precharger_embeddings, daemon=True).start()
    yield


app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    description="Plateforme agentique d'orientation universitaire (IIT / ISB).",
    openapi_url=f"{settings.API_V1_PREFIX}/openapi.json",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

# CORS : autorise le frontend Next.js en développement.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.BACKEND_CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Format d'erreur uniforme pour toute l'API.
register_exception_handlers(app)

# Routes versionnées.
app.include_router(api_router, prefix=settings.API_V1_PREFIX)


@app.get("/", tags=["root"])
async def root() -> dict[str, str]:
    """Racine de l'API : indique où trouver la documentation et le health check."""
    return {
        "service": settings.PROJECT_NAME,
        "version": settings.VERSION,
        "docs": "/docs",
        "health": f"{settings.API_V1_PREFIX}/health",
    }
