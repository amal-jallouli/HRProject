"""Authentification (SA-28) : mots de passe, jetons JWT, connexion et inscription.

- Les mots de passe sont hachés avec bcrypt (comme les comptes de démonstration de seed.py).
- Un jeton JWT signé contient l'identifiant de l'utilisateur (`sub`), son rôle et sa date
  d'expiration. Le backend vérifie la signature à chaque requête : un jeton modifié ou
  expiré est refusé (401).
"""

import uuid
from datetime import UTC, datetime, timedelta

import bcrypt
import jwt
from fastapi import status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import AppError
from app.models import Candidate, User
from app.models.enums import UserRole


def _invalid_token() -> AppError:
    return AppError(
        "Jeton d'authentification invalide ou expiré.",
        code="invalid_token",
        status_code=status.HTTP_401_UNAUTHORIZED,
    )


# ------------------------------------------------------------------ mots de passe
def hash_password(password: str) -> str:
    """Hache un mot de passe avec bcrypt (jamais stocké en clair)."""
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, password_hash: str) -> bool:
    """Vérifie qu'un mot de passe correspond à son hash bcrypt."""
    try:
        return bcrypt.checkpw(password.encode(), password_hash.encode())
    except ValueError:  # hash mal formé
        return False


# ------------------------------------------------------------------ jetons JWT
def create_access_token(user: User) -> str:
    """Crée un jeton JWT signé pour cet utilisateur."""
    now = datetime.now(UTC)
    payload = {
        "sub": str(user.id),
        "role": user.role.value,
        "iat": now,
        "exp": now + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES),
    }
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def decode_access_token(token: str) -> uuid.UUID:
    """Vérifie la signature et l'expiration du jeton ; renvoie l'identifiant de l'utilisateur."""
    try:
        payload = jwt.decode(token, settings.JWT_SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])
        return uuid.UUID(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        raise _invalid_token() from None


# ------------------------------------------------------------------ connexion
def _find_user_by_email(db: Session, email: str) -> User | None:
    return db.scalar(select(User).where(func.lower(User.email) == email.strip().lower()))


def authenticate(db: Session, email: str, password: str) -> User:
    """Vérifie l'e-mail et le mot de passe ; 401 sans préciser lequel est faux."""
    user = _find_user_by_email(db, email)
    if user is None or not verify_password(password, user.password_hash):
        raise AppError(
            "E-mail ou mot de passe incorrect.",
            code="invalid_credentials",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    return user


# ------------------------------------------------------------------ inscription
def register_candidate(db: Session, email: str, password: str, full_name: str) -> User:
    """Crée un compte candidat : un `User` (rôle candidate) relié à une fiche `Candidate`."""
    email = email.strip().lower()
    if _find_user_by_email(db, email) is not None:
        raise AppError(
            "Un compte existe déjà avec cet e-mail.",
            code="email_already_used",
            status_code=status.HTTP_409_CONFLICT,
        )

    user = User(
        email=email,
        password_hash=hash_password(password),
        full_name=full_name,
        role=UserRole.candidate,
    )
    db.add(user)
    db.flush()  # attribue l'identifiant du compte avant de créer la fiche candidat
    db.add(Candidate(user_id=user.id, full_name=full_name, email=email))
    db.commit()
    db.refresh(user)
    return user
