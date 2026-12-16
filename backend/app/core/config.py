"""Paramètres de l'application, chargés depuis les variables d'environnement."""

import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# backend/app/core/config.py -> backend/ -> racine du dépôt
BACKEND_DIR = Path(__file__).resolve().parents[2]
ROOT_DIR = BACKEND_DIR.parent


class Settings(BaseSettings):
    """Configuration typée de l'API, alimentée par le fichier `.env`."""

    model_config = SettingsConfigDict(
        env_file=(ROOT_DIR / ".env", BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- Application ---
    PROJECT_NAME: str = "SmartCampus AI"
    VERSION: str = "0.1.0"
    ENVIRONMENT: str = "development"
    DEBUG: bool = True

    # --- API ---
    API_V1_PREFIX: str = "/api/v1"
    BACKEND_CORS_ORIGINS: Annotated[list[str], NoDecode] = ["http://localhost:3000"]

    # --- Base de données ---
    DATABASE_URL: str = (
        "postgresql+psycopg://smartcampus_app:smartcampus_app@localhost:5432/smartcampus"
    )

    # --- Stockage local des documents (SA-41 / SA-42) ---
    # Les chemins relatifs sont résolus depuis le répertoire backend/.
    STORAGE_DIR: str = "storage"
    DOCUMENT_MAX_SIZE_MB: int = 10

    # --- Indexation RAG (SA-45) ---
    EMBEDDING_PROVIDER: str = "sentence-transformers"
    EMBEDDING_MODEL: str = "BAAI/bge-m3"
    EMBEDDING_DIM: int = 1024
    EMBEDDING_MAX_TOKENS: int = 512
    EMBEDDING_BATCH_SIZE: int = 16
    EMBEDDING_DEVICE: str = "cpu"
    CHUNK_TARGET_CHARS: int = 1000
    CHUNK_MAX_CHARS: int = 1500
    CHUNK_OVERLAP_CHARS: int = 150
    CHUNK_MIN_CHARS: int = 200
    RAG_MIN_SCORE: float = Field(default=0.5, ge=0.0, le=1.0)
    RAG_MAX_CHUNKS_PER_FAMILY: int = Field(default=1, ge=1, le=20)
    # Budget total du contexte documentaire transmis au LLM, en caractères (SA-54)
    RAG_MAX_CONTEXT_CHARS: int = Field(default=8000, ge=500)

    # --- Automatic documents -> vector DB sync (SA-47) ---
    SYNC_POLL_SECONDS: float = 5.0
    SYNC_MAX_ATTEMPTS: int = 3
    SYNC_RETRY_BACKOFF_SECONDS: int = 30
    SYNC_STALE_AFTER_SECONDS: int = 600

    # --- Réordonnancement de la recherche (SA-58) ---
    # Recherche hybride : mélange de la similarité vectorielle et du recouvrement lexical
    RAG_RERANK_ENABLED: bool = False
    RAG_RERANK_ALPHA: float = Field(default=0.5, ge=0.0, le=1.0)
    RAG_RERANK_CANDIDATES: int = Field(default=20, ge=1, le=200)

    # --- Redis ---
    REDIS_URL: str = "redis://localhost:6379/0"

    # --- Sessions visiteurs (SA-25) ---
    # Durée de vie d'une session visiteur, en minutes (expiration automatique par Redis)
    VISITOR_SESSION_TTL_MINUTES: int = 60
    # Nombre maximal de requêtes par minute pour une même session
    VISITOR_RATE_LIMIT_PER_MINUTE: int = 30
    # Nombre maximal de messages qu'un visiteur peut envoyer dans une session
    VISITOR_MAX_MESSAGES_PER_SESSION: int = 50
    # Nombre maximal de sessions créées par adresse IP et par heure
    VISITOR_MAX_SESSIONS_PER_IP_PER_HOUR: int = 10

    # --- Mémoire temporaire des conversations (SA-26) ---
    # Nombre de derniers messages conservés par session (les plus anciens sont supprimés)
    VISITOR_MEMORY_MAX_MESSAGES: int = 20
    # Longueur maximale d'un message enregistré, en caractères
    VISITOR_MESSAGE_MAX_LENGTH: int = 2000

    # --- Authentification JWT (SA-28) ---
    # Clé de signature des jetons : À REMPLACER par une vraie clé secrète en production
    JWT_SECRET_KEY: str = "dev-only-smartcampus-change-me-in-production-2026"
    # Algorithme de signature
    JWT_ALGORITHM: str = "HS256"
    # Durée de validité d'un jeton de connexion, en minutes
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60

    # --- LLM (SA-36) ---
    # Modèle retenu à l'issue du benchmark SA-33, servi en local par Ollama.
    LLM_BASE_URL: str = "http://localhost:11434"
    LLM_MODEL: str = "gemma4:e2b-it-qat"
    LLM_TEMPERATURE: float = 0.2
    LLM_MAX_TOKENS: int = 400
    LLM_CONTEXT_SIZE: int = 8192
    LLM_TIMEOUT_SECONDS: float = 120.0
    # Clé d'accès facultative (fournisseur distant). Jamais affichée ni renvoyée par l'API.
    LLM_API_KEY: SecretStr | None = None
    # Nombre de messages récents de la session transmis au modèle (SA-37)
    LLM_HISTORY_MAX_MESSAGES: int = 10

    # --- Agent (SA-60) ---
    # Nom de l'agent, tracé dans agent_runs.agent_name
    AGENT_NAME: str = "smartcampus-orientation"
    # Nombre maximal d'allers-retours outil <-> LLM dans une même requête
    AGENT_MAX_TOOL_ROUNDS: int = Field(default=3, ge=1, le=10)
    # Délai maximal d'exécution d'UN outil, en secondes (garde-fou SA-63)
    AGENT_TOOL_TIMEOUT_SECONDS: float = Field(default=10.0, gt=0)
    # Budget de temps TOTAL d'une requête agent (LLM + outils), en secondes
    AGENT_TOTAL_TIMEOUT_SECONDS: float = Field(default=60.0, gt=0)

    @field_validator("BACKEND_CORS_ORIGINS", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        """Accepte une liste JSON ou une chaîne d'origines séparées par des virgules."""
        if isinstance(value, str):
            value = value.strip()
            if value.startswith("["):
                return json.loads(value)
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value


@lru_cache
def get_settings() -> Settings:
    """Retourne une instance unique (mise en cache) des settings."""
    return Settings()


settings = get_settings()
