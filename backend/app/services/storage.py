"""Stockage local des fichiers de documents, remplaçable par un fournisseur distant."""

import os
import tempfile
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import BinaryIO, Protocol

from app.core.config import BACKEND_DIR, settings


class FileStorage(Protocol):
    """Interface de stockage des fichiers de documents."""

    def save(self, key: str, chunks: Iterable[bytes]) -> int:
        """Enregistre des morceaux et renvoie le nombre total d'octets écrits."""

    def open(self, key: str) -> BinaryIO:
        """Ouvre un fichier existant en lecture binaire."""

    def delete(self, key: str) -> None:
        """Supprime un fichier, sans erreur s'il est déjà absent."""

    def exists(self, key: str) -> bool:
        """Indique si le fichier existe."""


class LocalFileStorage:
    """Stockage atomique de fichiers sous un répertoire local maîtrisé."""

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir.resolve()

    def _path_for_key(self, key: str) -> Path:
        key_path = Path(key)
        if key_path.is_absolute():
            raise ValueError("La clé de stockage doit être relative.")

        path = (self.base_dir / key_path).resolve()
        try:
            path.relative_to(self.base_dir)
        except ValueError as exc:
            raise ValueError("La clé de stockage sort du répertoire configuré.") from exc
        return path

    def save(self, key: str, chunks: Iterable[bytes]) -> int:
        path = self._path_for_key(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path: Path | None = None
        bytes_written = 0

        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", prefix=f".{path.name}.", suffix=".tmp", dir=path.parent, delete=False
            ) as temp_file:
                temp_path = Path(temp_file.name)
                for chunk in chunks:
                    bytes_written += temp_file.write(chunk)
            os.replace(temp_path, path)
        except Exception:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
            raise

        return bytes_written

    def open(self, key: str) -> BinaryIO:
        return self._path_for_key(key).open("rb")

    def delete(self, key: str) -> None:
        self._path_for_key(key).unlink(missing_ok=True)

    def exists(self, key: str) -> bool:
        return self._path_for_key(key).is_file()


def build_document_key(family_id: uuid.UUID, version: int, extension: str = ".pdf") -> str:
    """Construit une clé opaque, sans réutiliser le nom fourni par l'utilisateur."""
    if extension not in {".pdf", ".docx"}:
        raise ValueError("Extension de document non autorisée.")
    return f"documents/{family_id}/v{version}-{uuid.uuid4().hex}{extension}"


def get_storage() -> FileStorage:
    """Construit le stockage local configuré, surchargeable par FastAPI en test."""
    storage_dir = Path(settings.STORAGE_DIR)
    base_dir = storage_dir if storage_dir.is_absolute() else BACKEND_DIR / storage_dir
    return LocalFileStorage(base_dir)
