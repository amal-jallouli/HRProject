"""Fiche candidat d'un compte connecté, commune aux démarches (équivalence, préinscription...)."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Candidate, User


def candidate_for_user(db: Session, user: User) -> Candidate:
    """Fiche du candidat connecté ; créée si le compte n'en a pas encore (sans commit)."""
    candidate = db.scalar(select(Candidate).where(Candidate.user_id == user.id))
    if candidate is None:
        candidate = Candidate(user_id=user.id, full_name=user.full_name, email=user.email)
        db.add(candidate)
        db.flush()
    return candidate
