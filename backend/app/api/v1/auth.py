"""Authentification (SA-28) : inscription des candidats, connexion de tous les rôles, profil.

Après la connexion, le client envoie le jeton dans l'en-tête `Authorization: Bearer <jeton>`.
Le chat des visiteurs sans compte (/visitor-sessions) reste accessible sans connexion.
"""

from fastapi import APIRouter, status

from app.api.deps import CurrentUser, DbSession
from app.core.config import settings
from app.models import User
from app.schemas.auth import LoginIn, RegisterIn, TokenOut, UserOut
from app.services import auth as service

router = APIRouter(prefix="/auth", tags=["authentification"])


def _token_response(user: User) -> TokenOut:
    return TokenOut(
        access_token=service.create_access_token(user),
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        user=UserOut.model_validate(user),
    )


@router.post(
    "/register",
    response_model=TokenOut,
    status_code=status.HTTP_201_CREATED,
    summary="Créer un compte candidat",
)
def register(data: RegisterIn, db: DbSession) -> TokenOut:
    user = service.register_candidate(db, data.email, data.password, data.full_name)
    return _token_response(user)  # le candidat est connecté directement après l'inscription


@router.post("/login", response_model=TokenOut, summary="Se connecter")
def login(data: LoginIn, db: DbSession) -> TokenOut:
    user = service.authenticate(db, data.email, data.password)
    return _token_response(user)


@router.get("/me", response_model=UserOut, summary="Mon profil (utilisateur connecté)")
def read_me(user: CurrentUser) -> User:
    return user
