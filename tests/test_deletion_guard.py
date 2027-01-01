"""Tests of the guard against deleting many photos from R2. R2 and Drive are mocks."""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import click
import pytest
from click.testing import CliRunner

from krizky_photos.build import PhotoError, build_photos, deletion_limit
from krizky_photos.context import PhotoContext
from krizky_photos.plugin import PhotosPlugin

CONFIG = {
    "sources": {
        "output": "sources",
        "photos": {
            "source": {"folder_id": "f", "account_key": "key.json"},
            "destination": {"bucket": "b"},
            "sizes": [{"name": "thumb", "max_width": 10}],
            "formats": [{"format": "jpg", "mime": "image/jpeg"}],
        },
    }
}


class Project:
    """Project with *on_r2* photos, of which *on_drive* are in the list from Drive."""

    def __init__(self, root: Path, on_r2: int, on_drive: int | None, new: int = 0) -> None:
        self.root = root
        self.r2 = MagicMock()
        photos = root / "sources" / "photos"
        photos.mkdir(parents=True)
        self.cf_path = photos / "cf_metadata.json"
        entry = {"_last_modified": "t", "thumb": {"w": 1, "h": 1}}
        self.cf_path.write_text(json.dumps({f"{n:03d}": entry for n in range(1, on_r2 + 1)}))
        if on_drive is not None:
            numbers = [*range(1, on_drive + 1), *range(5000, 5000 + new)]
            listed = [
                {"title": f"{n:03d}.jpg", "row_number": n, "last_modified": "t", "file_id": "x"}
                for n in numbers
            ]
            (photos / "gdrive_metadata.json").write_text(json.dumps(listed))

    def build(self, **options) -> None:
        with (
            patch("krizky_photos.build._get_drive_service"),
            patch("krizky_photos.build._get_r2_client", return_value=self.r2),
            patch("krizky_photos.build._process_photo", side_effect=self._process),
        ):
            build_photos(CONFIG, self.root, **options)

    def _process(self, entry, _service, _cfg, cf_client, _work_dir, dry_run, **_):
        if not dry_run:
            cf_client.upload_file(entry["title"])
        return {} if dry_run else {"_last_modified": "t", "thumb": {"w": 1, "h": 1}}

    @property
    def deleted(self) -> int:
        return self.r2.delete_objects.call_count


@pytest.mark.parametrize(
    ("total", "limit"), [(1, 5), (50, 5), (59, 5), (60, 6), (199, 19), (200, 20), (1743, 20)]
)
def test_deletion_limit(total, limit):
    assert deletion_limit(total) == limit


@pytest.mark.parametrize("on_drive", [0, None])
@pytest.mark.parametrize("options", [{}, {"force": True}, {"confirm_delete": 3}])
def test_empty_or_missing_list_never_deletes(tmp_path, on_drive, options):
    project = Project(tmp_path, on_r2=3, on_drive=on_drive)
    before = project.cf_path.read_bytes()
    with pytest.raises(PhotoError, match="empty or missing, but 3 photos"):
        project.build(**options)
    assert project.r2.mock_calls == []
    assert project.cf_path.read_bytes() == before


@pytest.mark.parametrize(("on_r2", "on_drive"), [(1743, 1722), (1743, 1000), (60, 53), (8, 2)])
def test_many_deletions_stop_before_any_change(tmp_path, on_r2, on_drive):
    project = Project(tmp_path, on_r2, on_drive, new=2)
    before = project.cf_path.read_bytes()
    count = on_r2 - on_drive
    with pytest.raises(PhotoError, match=f"--confirm-delete {count}'") as info:
        project.build()
    assert f"{count} of {on_r2} photos" in str(info.value)
    assert project.r2.mock_calls == []
    assert project.cf_path.read_bytes() == before


@pytest.mark.parametrize(("on_r2", "on_drive"), [(1743, 1723), (60, 54), (8, 3), (2, 1)])
def test_common_deletion_needs_no_confirmation(tmp_path, on_r2, on_drive):
    project = Project(tmp_path, on_r2, on_drive, new=1)
    project.build()
    assert project.deleted == on_r2 - on_drive
    assert project.r2.upload_file.call_count == 1
    assert len(json.loads(project.cf_path.read_text())) == on_drive + 1


def test_confirmation_must_match_the_count(tmp_path):
    project = Project(tmp_path, on_r2=100, on_drive=60)
    with pytest.raises(PhotoError, match="40 of 100"):
        project.build(confirm_delete=39)
    assert project.deleted == 0
    project.build(confirm_delete=40)
    assert project.deleted == 40


def _add_by_hand(project: Project, *names: str) -> dict:
    """Add photos that did not come from Drive and return their metadata."""
    by_hand = {name: {"thumb": {"w": 330, "h": 220}} for name in names}
    project.cf_path.write_text(json.dumps({**json.loads(project.cf_path.read_text()), **by_hand}))
    return by_hand


def test_photos_added_by_hand_stay(tmp_path):
    project = Project(tmp_path, on_r2=10, on_drive=8, new=1)
    names = ["hrad-bouzov", "hrad-bouzov-1", "kaple-2", "7", "0007", "rok-1950", "007a", "1-2-3"]
    by_hand = _add_by_hand(project, *names)
    project.build()

    keys = [
        key["Key"]
        for call in project.r2.delete_objects.call_args_list
        for key in call.kwargs["Delete"]["Objects"]
    ]
    assert keys == ["009_thumb.jpg", "010_thumb.jpg"]
    saved = json.loads(project.cf_path.read_text())
    assert {name: saved[name] for name in names} == by_hand
    assert "5000" in saved

    photos = PhotoContext(saved, {}, "https://cdn", [{"format": "jpg"}], [{"name": "thumb"}])
    shown = photos("hrad-bouzov")
    assert shown["count"] == 2
    assert shown["primary"]["variants"]["thumb"] == {
        "url": "https://cdn/hrad-bouzov_thumb.jpg",
        "w": 330,
        "h": 220,
    }


def test_photos_added_by_hand_do_not_raise_the_limit(tmp_path):
    project = Project(tmp_path, on_r2=10, on_drive=4)
    _add_by_hand(
        project, *(f"hrad-{chr(97 + i)}" for i in range(26)), *(f"k{i}" for i in range(99))
    )
    with pytest.raises(PhotoError, match="6 of 10 photos"):
        project.build()
    assert project.r2.mock_calls == []


@pytest.mark.parametrize("on_drive", [0, None])
@pytest.mark.parametrize("options", [{}, {"force": True}, {"dry_run": True}])
def test_empty_list_with_only_photos_added_by_hand(tmp_path, capsys, on_drive, options):
    project = Project(tmp_path, on_r2=0, on_drive=on_drive)
    by_hand = _add_by_hand(project, "hrad-bouzov")
    project.build(**options)
    assert "Žádné změny fotek." in capsys.readouterr().out
    assert project.r2.mock_calls == []
    assert json.loads(project.cf_path.read_text()) == by_hand


def test_empty_r2_and_empty_drive_is_not_an_error(tmp_path, capsys):
    Project(tmp_path, on_r2=0, on_drive=0).build()
    assert "Žádné změny fotek." in capsys.readouterr().out


@pytest.mark.parametrize(("on_drive", "text"), [(0, "empty or missing"), (60, "40 of 100")])
def test_dry_run_lists_changes_and_warns(tmp_path, capsys, on_drive, text):
    project = Project(tmp_path, on_r2=100, on_drive=on_drive)
    project.build(dry_run=True)
    out = capsys.readouterr().out
    assert f"{100 - on_drive} ke smazání" in out
    assert "mazání 100..." in out
    assert "WARNING: The real run would stop" in out
    assert text in out
    assert project.r2.mock_calls == []


def test_dry_run_without_a_problem_does_not_warn(tmp_path, capsys):
    Project(tmp_path, on_r2=100, on_drive=97).build(dry_run=True)
    assert "WARNING" not in capsys.readouterr().out


@pytest.mark.parametrize("command", [["build-photos"], ["build", "photos"]])
@pytest.mark.parametrize(("args", "expected"), [([], None), (["--confirm-delete", "40"], 40)])
def test_cli_option(tmp_path, command, args, expected):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(json.dumps(CONFIG))  # JSON is valid YAML

    @click.group()
    @click.pass_context
    def cli(ctx):
        ctx.obj = {"config": str(config_path)}

    cli.add_command(click.Group("build"))
    PhotosPlugin().register_commands(cli)
    with patch("krizky_photos.build.build_photos") as build:
        result = CliRunner().invoke(cli, [*command, *args])
    assert result.exit_code == 0, result.output
    assert build.call_args.kwargs["confirm_delete"] == expected
