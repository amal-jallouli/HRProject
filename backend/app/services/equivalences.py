"""SA-70 : dossier de demande d'équivalence (dépôt, extraction, correction, envoi).

- Un candidat ne voit et ne modifie que ses propres dossiers (404 sinon).
- Le dossier n'est modifiable qu'en brouillon ; une fois envoyé, il est « à examiner ».
- Les fichiers sont privés : ils ne deviennent jamais des documents officiels ni des sources du
  chat. La décision appartient toujours à un responsable.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import BinaryIO

from fastapi import HTTPException, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.models import (
    EquivalenceFile,
    EquivalenceRequest,
    EquivalenceSubject,
    Program,
    Subject,
    User,
)
from app.models.enums import EquivalenceFileKind, EquivalenceStatus, ProgramLevel
from app.schemas.equivalences import (
    RequestCreate,
    RequestOut,
    RequestSummaryOut,
    RequestUpdate,
    SubjectIn,
    SubjectPatch,
    TargetProgramOut,
    TrackOut,
)
from app.services import transcripts
from app.services.candidates import candidate_for_user
from app.services.documents import store_pdf_upload
from app.services.storage import FileStorage

logger = logging.getLogger(__name__)

MAX_FICHIERS = 10
MAX_MATIERES = 200


def _error(code: int, message: str) -> HTTPException:
    return HTTPException(code, message)


def _invalide(message: str) -> HTTPException:
    return _error(status.HTTP_422_UNPROCESSABLE_ENTITY, message)


# ------------------------------------------------------------------ programmes proposés
def _tracks(db: Session, program_id: uuid.UUID) -> dict[str, list[str]]:
    """Spécialités d'une formation et leurs options, d'après son programme officiel."""
    rows = db.execute(
        select(Subject.track, Subject.option_name)
        .where(Subject.program_id == program_id, Subject.track.is_not(None))
        .distinct()
        .order_by(Subject.track, Subject.option_name)
    )
    tracks: dict[str, list[str]] = {}
    for track, option in rows:
        options = tracks.setdefault(track, [])
        if option:
            options.append(option)
    return tracks


def list_targets(db: Session) -> list[TargetProgramOut]:
    programs = db.scalars(
        select(Program)
        .where(Program.level == ProgramLevel.ingenierie, Program.is_active)
        .order_by(Program.name)
    )
    return [
        TargetProgramOut(
            id=program.id,
            name=program.name,
            tracks=[
                TrackOut(name=name, options=options)
                for name, options in _tracks(db, program.id).items()
            ],
        )
        for program in programs
    ]


def _verifier_choix(
    db: Session, program_id: uuid.UUID, track: str | None, option_name: str | None
) -> None:
    tracks = _tracks(db, program_id)
    if tracks and track is None:
        raise _invalide(f"Choisis une spécialité : {', '.join(tracks)}")
    if track is not None and track not in tracks:
        raise _invalide("Cette spécialité n'existe pas dans la formation choisie")
    if option_name is not None and option_name not in tracks.get(track or "", []):
        raise _invalide("Cette option n'existe pas dans la spécialité choisie")


# --------------------------------------------------------------------------- dossier
def _summary(request: EquivalenceRequest) -> dict:
    champs = (
        "id",
        "program_id",
        "track",
        "option_name",
        "source_diploma",
        "source_institution",
        "status",
        "created_at",
        "submitted_at",
    )
    return {
        **{champ: getattr(request, champ) for champ in champs},
        "program_name": request.program.name,
    }


def _own(
    db: Session, user: User, request_id: uuid.UUID, *, lock: bool = False
) -> EquivalenceRequest:
    """Dossier du candidat connecté. Celui d'un autre « n'existe pas » : rien n'est révélé."""
    stmt = select(EquivalenceRequest).where(
        EquivalenceRequest.id == request_id,
        EquivalenceRequest.candidate_id == candidate_for_user(db, user).id,
    )
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    request = db.scalar(stmt)
    if request is None:
        raise _error(status.HTTP_404_NOT_FOUND, "Dossier d'équivalence introuvable")
    return request


def _draft(db: Session, user: User, request_id: uuid.UUID) -> EquivalenceRequest:
    """Dossier modifiable, verrouillé jusqu'à la fin de la transaction."""
    request = _own(db, user, request_id, lock=True)
    if request.status != EquivalenceStatus.draft:
        raise _error(
            status.HTTP_409_CONFLICT, "Ce dossier a été envoyé : il ne peut plus être modifié"
        )
    return request


def get_request(db: Session, user: User, request_id: uuid.UUID) -> RequestOut:
    request = _own(db, user, request_id)
    db.refresh(request, ["files", "subjects"])
    return RequestOut.model_validate(
        {**_summary(request), "files": request.files, "subjects": request.subjects}
    )


def list_requests(db: Session, user: User) -> list[RequestSummaryOut]:
    requests = db.scalars(
        select(EquivalenceRequest)
        .where(EquivalenceRequest.candidate_id == candidate_for_user(db, user).id)
        .options(selectinload(EquivalenceRequest.program))
        .order_by(EquivalenceRequest.created_at.desc())
    )
    return [RequestSummaryOut.model_validate(_summary(request)) for request in requests]


def create_request(db: Session, user: User, data: RequestCreate) -> RequestOut:
    program = db.get(Program, data.program_id)
    if program is None or not program.is_active:
        raise _error(status.HTTP_404_NOT_FOUND, "Formation introuvable")
    if program.level != ProgramLevel.ingenierie:
        raise _invalide("L'équivalence n'est étudiée que pour les cycles ingénieur")
    _verifier_choix(db, program.id, data.track, data.option_name)
    request = EquivalenceRequest(candidate_id=candidate_for_user(db, user).id, **data.model_dump())
    db.add(request)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise _error(
            status.HTTP_409_CONFLICT, "Tu as déjà un dossier en cours pour cette formation"
        ) from None
    return get_request(db, user, request.id)


def update_request(
    db: Session, user: User, request_id: uuid.UUID, data: RequestUpdate
) -> RequestOut:
    request = _draft(db, user, request_id)
    changes = data.model_dump(exclude_unset=True)
    if "track" in changes and changes["track"] != request.track:
        changes.setdefault("option_name", None)  # l'option dépend de la spécialité
    _verifier_choix(
        db,
        request.program_id,
        changes.get("track", request.track),
        changes.get("option_name", request.option_name),
    )
    for champ, valeur in changes.items():
        setattr(request, champ, valeur)
    db.commit()
    return get_request(db, user, request_id)


def _supprimer_fichiers(storage: FileStorage, keys: list[str]) -> None:
    for key in keys:
        try:
            storage.delete(key)
        except Exception:  # noqa: BLE001 - la base fait foi, le fichier orphelin est journalisé
            logger.exception("Impossible de supprimer le fichier %s", key)


def delete_request(db: Session, user: User, storage: FileStorage, request_id: uuid.UUID) -> None:
    request = _draft(db, user, request_id)
    keys = [fichier.storage_key for fichier in request.files]
    db.delete(request)
    db.commit()
    _supprimer_fichiers(storage, keys)


def submit_request(db: Session, user: User, request_id: uuid.UUID) -> RequestOut:
    request = _draft(db, user, request_id)
    if not any(fichier.kind == EquivalenceFileKind.transcript for fichier in request.files):
        raise _invalide("Dépose au moins un relevé de notes avant d'envoyer le dossier")
    if not request.subjects:
        raise _invalide("Ajoute au moins une matière avant d'envoyer le dossier")
    if a_verifier := sum(matiere.to_verify for matiere in request.subjects):
        raise _invalide(
            f"{a_verifier} matière(s) lues dans un scan sont à vérifier avant d'envoyer le dossier"
        )
    request.status = EquivalenceStatus.to_review
    request.submitted_at = datetime.now(UTC)
    db.commit()
    return get_request(db, user, request_id)


# -------------------------------------------------------------------------- fichiers
def _ajouter_matieres(
    db: Session, request: EquivalenceRequest, fichier: EquivalenceFile, lecture: transcripts.Lecture
) -> None:
    """Ajoute les matières lues. Une ligne déjà corrigée par le candidat n'est jamais écrasée."""
    existantes = list(
        db.scalars(
            select(EquivalenceSubject)
            .where(EquivalenceSubject.request_id == request.id)
            .order_by(EquivalenceSubject.position)
        )
    )
    par_nom: dict[str, EquivalenceSubject] = {}
    for existante in existantes:
        par_nom.setdefault(transcripts.cle_matiere(existante.name), existante)
    identiques = {(transcripts.cle_matiere(m.name), m.grade, m.credits) for m in existantes}
    position = max((existante.position for existante in existantes), default=0)
    total = len(existantes)
    for lue in lecture.matieres:
        nom = transcripts.cle_matiere(lue.name)
        connue = par_nom.get(nom)
        if fichier.kind == EquivalenceFileKind.syllabus and connue is not None:
            # Le descriptif complète le relevé : il ne remplit que les cases vides
            if not connue.edited:
                for champ in ("content", "hours", "credits"):
                    if getattr(connue, champ) is None and getattr(lue, champ) is not None:
                        setattr(connue, champ, getattr(lue, champ))
                        connue.to_verify = connue.to_verify or lecture.ocr
            continue
        if (nom, lue.grade, lue.credits) in identiques:
            continue  # même relevé déposé deux fois
        if total >= MAX_MATIERES:
            fichier.warnings = [
                *fichier.warnings,
                f"Seules {MAX_MATIERES} matières sont conservées par dossier.",
            ]
            break
        position, total = position + 1, total + 1
        db.add(
            EquivalenceSubject(
                request_id=request.id,
                file_id=fichier.id,
                position=position,
                name=lue.name,
                credits=lue.credits,
                hours=lue.hours,
                grade=lue.grade,
                content=lue.content,
                to_verify=lecture.ocr,
            )
        )


async def add_file(
    db: Session,
    user: User,
    storage: FileStorage,
    request_id: uuid.UUID,
    kind: EquivalenceFileKind,
    upload: UploadFile,
) -> RequestOut:
    request = _draft(db, user, request_id)
    if len(request.files) >= MAX_FICHIERS:
        raise _invalide(f"Un dossier contient au maximum {MAX_FICHIERS} fichiers")
    stored = await store_pdf_upload(
        upload,
        storage,
        request.id,
        1,
        build_key=lambda extension: f"equivalences/{request_id}/{uuid.uuid4().hex}{extension}",
        images=True,
    )
    try:
        if any(fichier.checksum == stored.checksum for fichier in request.files):
            raise _error(status.HTTP_409_CONFLICT, "Ce fichier est déjà dans le dossier")
        with storage.open(stored.key) as file:
            content = file.read()
        lecture = await run_in_threadpool(transcripts.lire, content, stored.content_type, kind)
        fichier = EquivalenceFile(
            request_id=request.id,
            kind=kind,
            storage_key=stored.key,
            original_filename=stored.original_filename,
            content_type=stored.content_type,
            size_bytes=stored.size_bytes,
            checksum=stored.checksum,
            extraction_status=lecture.status,
            warnings=lecture.warnings,
        )
        db.add(fichier)
        db.flush()
        _ajouter_matieres(db, request, fichier, lecture)
        db.commit()
    except Exception:
        db.rollback()
        _supprimer_fichiers(storage, [stored.key])
        raise
    return get_request(db, user, request_id)


def _file(db: Session, request: EquivalenceRequest, file_id: uuid.UUID) -> EquivalenceFile:
    fichier = db.get(EquivalenceFile, file_id)
    if fichier is None or fichier.request_id != request.id:
        raise _error(status.HTTP_404_NOT_FOUND, "Fichier introuvable dans ce dossier")
    return fichier


def open_file(
    db: Session, user: User, storage: FileStorage, request_id: uuid.UUID, file_id: uuid.UUID
) -> tuple[EquivalenceFile, Iterator[bytes]]:
    fichier = _file(db, _own(db, user, request_id), file_id)
    try:
        handle: BinaryIO = storage.open(fichier.storage_key)
    except FileNotFoundError:
        raise _error(status.HTTP_404_NOT_FOUND, "Fichier absent du stockage") from None

    def stream() -> Iterator[bytes]:
        with handle:
            while chunk := handle.read(64 * 1024):
                yield chunk

    return fichier, stream()


def delete_file(
    db: Session, user: User, storage: FileStorage, request_id: uuid.UUID, file_id: uuid.UUID
) -> RequestOut:
    """Retire un fichier et ses matières, sauf celles que le candidat a corrigées."""
    request = _draft(db, user, request_id)
    fichier = _file(db, request, file_id)
    key = fichier.storage_key
    for matiere in db.scalars(
        select(EquivalenceSubject).where(
            EquivalenceSubject.file_id == fichier.id, EquivalenceSubject.edited.is_(False)
        )
    ):
        db.delete(matiere)
    db.flush()
    db.delete(fichier)
    db.commit()
    _supprimer_fichiers(storage, [key])
    db.expire_all()
    return get_request(db, user, request_id)


# -------------------------------------------------------------------------- matières
def _subject(db: Session, request: EquivalenceRequest, subject_id: uuid.UUID) -> EquivalenceSubject:
    matiere = db.get(EquivalenceSubject, subject_id)
    if matiere is None or matiere.request_id != request.id:
        raise _error(status.HTTP_404_NOT_FOUND, "Matière introuvable dans ce dossier")
    return matiere


def add_subject(
    db: Session, user: User, request_id: uuid.UUID, data: SubjectIn
) -> EquivalenceSubject:
    request = _draft(db, user, request_id)
    nombre, derniere = db.execute(
        select(func.count(), func.coalesce(func.max(EquivalenceSubject.position), 0)).where(
            EquivalenceSubject.request_id == request.id
        )
    ).one()
    if nombre >= MAX_MATIERES:
        raise _invalide(f"Un dossier contient au maximum {MAX_MATIERES} matières")
    matiere = EquivalenceSubject(
        request_id=request.id, position=derniere + 1, edited=True, **data.model_dump()
    )
    db.add(matiere)
    db.commit()
    db.refresh(matiere)
    return matiere


def update_subject(
    db: Session, user: User, request_id: uuid.UUID, subject_id: uuid.UUID, data: SubjectPatch
) -> EquivalenceSubject:
    matiere = _subject(db, _draft(db, user, request_id), subject_id)
    for champ, valeur in data.model_dump(exclude_unset=True).items():
        setattr(matiere, champ, valeur)
    matiere.edited, matiere.to_verify = True, False
    db.commit()
    db.refresh(matiere)
    return matiere


def confirm_subjects(db: Session, user: User, request_id: uuid.UUID) -> RequestOut:
    """Le candidat déclare avoir vérifié toutes les matières lues dans un scan."""
    request = _draft(db, user, request_id)
    for matiere in request.subjects:
        matiere.to_verify = False
    db.commit()
    return get_request(db, user, request_id)


def delete_subject(db: Session, user: User, request_id: uuid.UUID, subject_id: uuid.UUID) -> None:
    db.delete(_subject(db, _draft(db, user, request_id), subject_id))
    db.commit()
