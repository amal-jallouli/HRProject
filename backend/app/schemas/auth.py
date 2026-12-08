"""Schémas Pydantic de l'authentification (SA-28) : inscription, connexion, jeton, profil."""

import uuid
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.enums import UserRole

# bcrypt ne prend en compte que les 72 premiers octets d'un mot de passe
Password = Annotated[str, Field(min_length=8, max_length=72)]


def _normalize_email(value: str) -> str:
    value = value.strip().lower()
    local, _, domain = value.partition("@")
    if not local or "." not in domain or " " in value:
        raise ValueError("adresse e-mail invalide")
    return value


class RegisterIn(BaseModel):
    """Inscription d'un candidat."""

    email: Annotated[str, Field(max_length=255)]
    password: Password
    full_name: Annotated[str, Field(min_length=2, max_length=150)]

    _check_email = field_validator("email")(_normalize_email)


class LoginIn(BaseModel):
    """Connexion (tous les rôles)."""

    email: Annotated[str, Field(max_length=255)]
    password: Annotated[str, Field(min_length=1, max_length=72)]

    _check_email = field_validator("email")(_normalize_email)


class UserOut(BaseModel):
    """Profil de l'utilisateur connecté (jamais le mot de passe)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    full_name: str | None
    role: UserRole
    institution_id: uuid.UUID | None


class TokenOut(BaseModel):
    """Réponse de connexion : le jeton à envoyer ensuite dans `Authorization: Bearer ...`."""

    access_token: str
    token_type: str = "bearer"
    expires_in: int = Field(description="Durée de validité du jeton, en secondes")
    user: UserOut
