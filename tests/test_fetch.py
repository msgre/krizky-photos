"""Tests for krizky_photos.fetch."""

import json
import logging
from unittest.mock import MagicMock, patch

import pytest

from krizky_photos.fetch import PhotosFetchError, fetch_gdrive_metadata


def test_missing_photos_section_raises(tmp_path):
    with pytest.raises(PhotosFetchError, match=r"sources\.photos"):
        fetch_gdrive_metadata({}, tmp_path)


def test_skipped_files_are_reported(tmp_path, caplog):
    names = ["007.jpg", "007-1.JPG", "IMG_1.jpg", "IMG_2.jpg", "a.jpg", "b.jpg", "c.jpg", "d.jpg"]
    files = [{"id": n, "name": n, "modifiedTime": "t", "mimeType": "image/jpeg"} for n in names]
    files.append(
        {
            "id": "x",
            "name": "staré",
            "modifiedTime": "t",
            "mimeType": "application/vnd.google-apps.folder",
        }
    )
    service = MagicMock()
    service.files().list().execute.return_value = {"files": files}
    config = {
        "sources": {
            "output": "sources",
            "photos": {"source": {"folder_id": "f", "account_key": "k"}},
        }
    }
    with (
        patch("krizky_photos.fetch._resolve_gdrive_credentials"),
        patch("googleapiclient.discovery.build", return_value=service),
        caplog.at_level(logging.WARNING),
    ):
        result = fetch_gdrive_metadata(config, tmp_path)

    assert [r["title"] for r in result] == ["007.jpg", "007-1.JPG"]
    saved = tmp_path / "sources" / "photos" / "gdrive_metadata.json"
    assert json.loads(saved.read_text(encoding="utf-8")) == result
    assert "Skipped 6 files" in caplog.text
    assert "IMG_1.jpg, IMG_2.jpg, a.jpg, b.jpg, c.jpg, …" in caplog.text
    assert "staré" not in caplog.text
