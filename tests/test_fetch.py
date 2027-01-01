"""Tests for krizky_photos.fetch."""

import json
import logging
from unittest.mock import MagicMock, patch

import pytest
from google.auth.exceptions import RefreshError
from googleapiclient.errors import HttpError

from krizky_photos.build import PhotoError, build_photos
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


CONFIG = {
    "sources": {
        "output": "sources",
        "photos": {"source": {"folder_id": "f", "account_key": "key.json"}},
    }
}


def _photo(name):
    return {"id": name, "name": name, "modifiedTime": "t", "mimeType": "image/jpeg"}


def _fetch(tmp_path, *responses):
    service = MagicMock()
    service.files().list().execute.side_effect = responses
    with (
        patch("krizky_photos.fetch._resolve_gdrive_credentials"),
        patch("googleapiclient.discovery.build", return_value=service),
    ):
        return fetch_gdrive_metadata(CONFIG, tmp_path)


def _saved_list(tmp_path, content='[{"title": "007.jpg"}]'):
    path = tmp_path / "sources" / "photos" / "gdrive_metadata.json"
    path.parent.mkdir(parents=True)
    path.write_text(content, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "response",
    [
        {"files": []},
        {},
        {"files": [_photo("IMG_1.jpg")]},
        {"files": [_photo("007.jpg")], "incompleteSearch": True},
        ConnectionResetError("Connection reset by peer"),
        HttpError(MagicMock(status=404, reason="Not Found"), b"{}"),
        RefreshError("invalid_grant"),
    ],
)
def test_bad_answer_keeps_the_previous_list(tmp_path, response):
    path = _saved_list(tmp_path)
    before = path.read_bytes()
    with pytest.raises(PhotosFetchError):
        _fetch(tmp_path, response)
    assert path.read_bytes() == before


def test_failure_on_the_second_page_keeps_the_previous_list(tmp_path):
    path = _saved_list(tmp_path)
    before = path.read_bytes()
    first = {"files": [_photo("007.jpg")], "nextPageToken": "2"}
    with pytest.raises(PhotosFetchError, match="timed out"):
        _fetch(tmp_path, first, TimeoutError("timed out"))
    assert path.read_bytes() == before


@pytest.mark.parametrize("content", [None, "", "[]"])
def test_first_empty_list_only_warns(tmp_path, caplog, content):
    if content is not None:
        _saved_list(tmp_path, content)
    assert _fetch(tmp_path, {"files": []}) == []
    assert "shared with the service account" in caplog.text


def test_all_pages_are_saved(tmp_path):
    pages = [{"files": [_photo("007.jpg")], "nextPageToken": "2"}, {"files": [_photo("008.jpg")]}]
    assert [p["title"] for p in _fetch(tmp_path, *pages)] == ["007.jpg", "008.jpg"]


@pytest.mark.parametrize("command", [fetch_gdrive_metadata, build_photos])
@pytest.mark.parametrize(
    ("account_key", "text"),
    [("chybi.json", "chybi.json"), (".", "value not shown"), ("c2VjcmV0" * 100, "value not shown")],
)
def test_unreadable_key_file(tmp_path, command, account_key, text):
    photos = {"source": {"folder_id": "f", "account_key": account_key}}
    config = {"sources": {"output": "sources", "photos": photos}}
    _saved_list(tmp_path, json.dumps([{"title": "007.jpg", "row_number": 7}]))
    with pytest.raises((PhotosFetchError, PhotoError), match=r"source\.account_key") as info:
        command(config, tmp_path)
    assert text in str(info.value)
    assert "c2VjcmV0" not in str(info.value)
