"""Dépendances FastAPI partagées : session DB, pagination, utilisateur courant et rôles.

Authentification (SA-28) : l'utilisateur envoie son jeton JWT dans l'en-tête
`Authorization: Bearer <jeton>` (obtenu avec POST /auth/login).

L'ancien en-tête `X-User-Email` (SA-19) reste accepté UNIQUEMENT en environnement
`development` / `test`, pour ne pas casser les tests existants. Hors de ces
environnements, il est ignoré. Seule `get_current_user_optional` a changé ;
`get_current_user` et `require_roles` sont identiques.
"""

from collections.abc import Callable
from datetime import date
from typing import Annotated

from fastapi import Depends, HTTPException, Query, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import get_db
from app.models import User
from app.models.enums import UserRole
from app.services import auth as auth_service

_email_header = APIKeyHeader(name="X-User-Email", auto_error=False)
_bearer = HTTPBearer(
    auto_error=False,
    scheme_name="BearerJWT",
    description="Jeton JWT obtenu avec POST /auth/login",
)
_STAND_IN_ENVIRONMENTS = {"development", "test"}


DbSession = Annotated[Session, Depends(get_db)]


def get_today() -> date:
    """Date du jour (dépendance séparée pour pouvoir la fixer dans les tests)."""
    return date.today()


Today = Annotated[date, Depends(get_today)]


def get_current_user_optional(
    db: DbSession,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    email: Annotated[str | None, Depends(_email_header)],
) -> User | None:
    # 1. Jeton JWT (SA-28) : vérifie la signature et l'expiration (401 sinon)
    if credentials is not None:
        user = db.get(User, auth_service.decode_access_token(credentials.credentials))
        if user is None:  # compte supprimé depuis la création du jeton
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Authentification requise")
        return user

    # 2. Ancien en-tête X-User-Email (SA-19) : développement et tests uniquement
    if not email or settings.ENVIRONMENT not in _STAND_IN_ENVIRONMENTS:
        return None
    return db.scalar(select(User).where(User.email == email))


def get_current_user(
    user: Annotated[User | None, Depends(get_current_user_optional)],
) -> User:
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Authentification requise")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def require_roles(*roles: UserRole) -> Callable[[User], User]:
    """Autorise uniquement les rôles donnés (sinon 403)."""

    def checker(user: CurrentUser) -> User:
        if user.role not in roles:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Accès refusé pour ce rôle")
        return user

    return checker


# Gestion du catalogue : responsable académique (de son institution) et admin
CatalogueManager = Annotated[User, Depends(require_roles(UserRole.academic, UserRole.admin))]

# Espace candidat (SA-28) : réservé aux candidats connectés
CandidateUser = Annotated[User, Depends(require_roles(UserRole.candidate))]


class PageParams:
    def __init__(
        self,
        page: Annotated[int, Query(ge=1)] = 1,
        size: Annotated[int, Query(ge=1, le=100)] = 20,
    ) -> None:
        self.page = page
        self.size = size

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.size


Pagination = Annotated[PageParams, Depends()]
