"""Tests unitaires du stockage local des fichiers de documents."""

import uuid
from pathlib import Path

import pytest
from app.services.storage import LocalFileStorage, build_document_key


def test_save_open_delete_round_trip(tmp_path: Path) -> None:
    storage = LocalFileStorage(tmp_path)
    key = "documents/family/v1-file.pdf"

    assert storage.save(key, [b"bonjour", b" monde"]) == 13
    assert storage.exists(key)
    with storage.open(key) as stored_file:
        assert stored_file.read() == b"bonjour monde"

    storage.delete(key)
    assert not storage.exists(key)


def test_delete_missing_key_is_silent(tmp_path: Path) -> None:
    LocalFileStorage(tmp_path).delete("documents/missing.pdf")


@pytest.mark.parametrize("key", ["../outside.pdf", "a/../../outside.pdf", "/outside.pdf"])
def test_rejects_keys_outside_base_dir(tmp_path: Path, key: str) -> None:
    storage = LocalFileStorage(tmp_path)

    with pytest.raises(ValueError):
        storage.save(key, [b"content"])


def test_save_removes_temporary_file_when_chunk_iterator_fails(tmp_path: Path) -> None:
    storage = LocalFileStorage(tmp_path)

    def failing_chunks():
        yield b"partial"
        raise RuntimeError("échec de lecture")

    with pytest.raises(RuntimeError, match="échec de lecture"):
        storage.save("documents/family/file.pdf", failing_chunks())

    assert list(tmp_path.rglob("*.tmp")) == []
    assert not storage.exists("documents/family/file.pdf")


def test_document_key_is_opaque_and_unique() -> None:
    family_id = uuid.uuid4()

    first_key = build_document_key(family_id, 1)
    second_key = build_document_key(family_id, 1)

    assert first_key != second_key
    assert first_key.startswith(f"documents/{family_id}/v1-")
    assert first_key.endswith(".pdf")
    assert "rapport utilisateur.pdf" not in first_key
