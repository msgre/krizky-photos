"""Google Drive photo metadata fetching for krizky-photos."""

import json
import logging
import re
from pathlib import Path

_log = logging.getLogger(__name__)

_FOLDER_MIME = "application/vnd.google-apps.folder"


class PhotosFetchError(Exception):
    """Raised when fetching Google Drive metadata fails."""


def _parse_row_number(filename: str) -> int | None:
    """Return the row number from a photo filename, or None if not a photo file."""
    stem = Path(filename).stem
    m = re.match(r"^(\d+)(-\d+)?$", stem, re.IGNORECASE)
    return int(m.group(1)) if m else None


def _resolve_gdrive_credentials(account_key: str, config_dir: Path, scopes: list[str]):
    """Return Google Drive credentials from a JSON key string or a file path.

    Raises:
        ValueError: If account_key is not a valid key or its file cannot be read.
    """
    from google.oauth2.service_account import Credentials

    if account_key.strip().startswith("{"):
        try:
            key_data = json.loads(account_key)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"account_key looks like JSON but failed to parse: {exc}\n"
                "Tip: store the JSON in a file and set account_key to the file path instead."
            ) from exc
        return Credentials.from_service_account_info(key_data, scopes=scopes)
    else:
        key_path = Path(account_key)
        if not key_path.is_absolute():
            key_path = (config_dir / account_key).resolve()
        try:
            return Credentials.from_service_account_file(str(key_path), scopes=scopes)
        except OSError as exc:
            # Anything else may be the key itself, which must not get into a log.
            shown = key_path if key_path.suffix == ".json" else "value not shown, not a .json path"
            raise ValueError(
                "Cannot read the Google service account key set in "
                f"sources.photos.source.account_key ({shown}): {exc.strerror}"
            ) from None


def _list_files(service, folder_id: str) -> list[dict]:
    """Return all files in the Drive folder.

    Raises:
        PhotosFetchError: If Google says that the list is incomplete.
    """
    files: list[dict] = []
    page_token = None
    while True:
        response = (
            service.files()
            .list(
                q=f"'{folder_id}' in parents and trashed = false",
                fields="nextPageToken, incompleteSearch, files(id, name, modifiedTime, mimeType)",
                pageToken=page_token,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
                pageSize=1000,
            )
            .execute()
        )
        if response.get("incompleteSearch"):
            raise PhotosFetchError("Google Drive returned an incomplete list, try again later.")
        files += response.get("files", [])
        page_token = response.get("nextPageToken")
        if not page_token:
            return files


def fetch_gdrive_metadata(config: dict, config_dir: Path) -> list[dict]:
    """Fetch the list of photo files from a Google Drive folder.

    An empty list never replaces a list with photos.

    Requires: google-api-python-client, google-auth (installed with krizky-photos)

    Reads ``sources.photos.source`` from *config*, lists all files in the
    configured Drive folder, and saves the result to
    ``<sources.output>/photos/gdrive_metadata.json``.

    Args:
        config: Parsed krizky configuration dict.
        config_dir: Directory of the config file.

    Returns:
        List of photo metadata dicts with keys: title, last_modified,
        file_id, row_number.

    Raises:
        PhotosFetchError: If Google Drive access fails, the list is empty or
            incomplete, or optional deps are missing.
    """
    try:
        from google.auth.exceptions import GoogleAuthError
        from googleapiclient.discovery import build as _build
        from googleapiclient.errors import HttpError
        from httplib2 import HttpLib2Error
    except ImportError as err:
        raise PhotosFetchError(
            "google-api-python-client and google-auth are required. "
            "Install with: pip install krizky-photos"
        ) from err

    photos_cfg = config.get("sources", {}).get("photos")
    if not photos_cfg:
        raise PhotosFetchError("No 'sources.photos' section found in config")

    source_cfg = photos_cfg["source"]
    folder_id: str = source_cfg["folder_id"]
    account_key: str = source_cfg["account_key"]
    scopes = ["https://www.googleapis.com/auth/drive.readonly"]

    try:
        creds = _resolve_gdrive_credentials(account_key, config_dir, scopes)
    except ValueError as exc:
        raise PhotosFetchError(str(exc)) from exc

    try:
        files = _list_files(_build("drive", "v3", credentials=creds), folder_id)
    except (HttpError, GoogleAuthError, HttpLib2Error, OSError) as exc:
        reason = exc.reason if isinstance(exc, HttpError) else exc
        raise PhotosFetchError(f"Cannot list photos on Google Drive: {reason}") from exc

    results: list[dict] = []
    skipped: list[str] = []
    for f in files:
        row_number = _parse_row_number(f["name"])
        if row_number is None:
            if f.get("mimeType") != _FOLDER_MIME:
                skipped.append(f["name"])
            continue
        results.append(
            {
                "title": f["name"],
                "last_modified": f["modifiedTime"],
                "file_id": f["id"],
                "row_number": row_number,
            }
        )

    if skipped:
        _log.warning(
            "Skipped %d files not named like 007.jpg or 007-1.jpg: %s%s",
            len(skipped),
            ", ".join(skipped[:5]),
            ", …" if len(skipped) > 5 else "",
        )

    sources_output = (config_dir / config["sources"]["output"]).resolve()
    out_path = sources_output / "photos" / "gdrive_metadata.json"
    if not results:
        problem = (
            "No photos found in the Google Drive folder. Check sources.photos.source.folder_id "
            "and that the folder is shared with the service account"
        )
        if out_path.exists() and out_path.read_text(encoding="utf-8").strip() not in ("", "[]"):
            raise PhotosFetchError(f"{problem}. The previous list was kept: {out_path}")
        _log.warning("%s.", problem)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    return results
