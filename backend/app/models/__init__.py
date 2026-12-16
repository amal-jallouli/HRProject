"""Modèles ORM de SmartCampus AI.

Tous les modèles sont importés ici : Alembic doit les connaître pour générer les migrations.
"""

from app.models.agent_config import AgentSourceSetting, AgentToolSetting
from app.models.candidatures import (
    Appointment,
    Candidate,
    Conversation,
    InterviewerSlot,
    Message,
    Notification,
    Preregistration,
    Qcm,
    Recommendation,
    User,
)
from app.models.catalogue import Institution, Program, ProgramYear, Subject
from app.models.documents import AgentRun, Document, DocumentChunk, SyncJob
from app.models.equivalences import EquivalenceFile, EquivalenceRequest, EquivalenceSubject

__all__ = [
    "AgentRun",
    "AgentSourceSetting",
    "AgentToolSetting",
    "Appointment",
    "Candidate",
    "Conversation",
    "Document",
    "DocumentChunk",
    "EquivalenceFile",
    "EquivalenceRequest",
    "EquivalenceSubject",
    "Institution",
    "InterviewerSlot",
    "Message",
    "Notification",
    "Preregistration",
    "Program",
    "ProgramYear",
    "Subject",
    "Qcm",
    "Recommendation",
    "SyncJob",
    "User",
    "DocumentChange",
    "DocumentChangeType",
]
from app.models.document_changes import DocumentChange, DocumentChangeType
