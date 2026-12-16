"""When a video was recorded: the clock of "the most recent video wins" (TASK-089)."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

import pytest

from zebtrack.core.services import video_recency
from zebtrack.core.services.video_recency import Recency, video_recorded_at

MTIME = 1_900_000_000  # 2030: a copy made long after the session


def _video(folder: Path, name: str = "clip.mp4", *, mtime: int = MTIME) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(b"")
    os.utime(path, (mtime, mtime))
    return path


def _stamp(text: str) -> float:
    return datetime.strptime(text, "%Y%m%d_%H%M%S").timestamp()


def test_a_plain_video_is_dated_by_its_file_time(tmp_path: Path) -> None:
    assert video_recorded_at(_video(tmp_path)) == Recency(at=MTIME, source="file_time")


def test_a_missing_video_has_no_time(tmp_path: Path) -> None:
    assert video_recorded_at(tmp_path / "gone.mp4") is None
    assert video_recorded_at("") is None


def test_a_live_session_folder_outranks_the_file_time(tmp_path: Path) -> None:
    path = _video(tmp_path / "Grupo_A" / "Dia_1" / "Sujeito_01" / "live_20260310_141516")
    assert video_recorded_at(path) == Recency(at=_stamp("20260310_141516"), source="session_folder")


def test_a_legacy_live_session_folder_is_dated_too(tmp_path: Path) -> None:
    path = _video(tmp_path / "live_analysis_sessions" / "day1_A_1_20260311_090000")
    assert video_recorded_at(path) == Recency(at=_stamp("20260311_090000"), source="session_folder")


def test_a_timestamp_like_folder_outside_live_sessions_is_not_a_session(tmp_path: Path) -> None:
    path = _video(tmp_path / "exports" / "copy_20200101_000000")
    assert video_recorded_at(path) == Recency(at=MTIME, source="file_time")


def test_the_ledger_capture_time_outranks_everything(tmp_path: Path) -> None:
    folder = tmp_path / "live_20260310_141516"
    path = _video(folder, "live_20260310_141516.mp4")
    anchor = folder / "6_FrameLedger_live_20260310_141516_anchor.json"
    anchor.write_text(json.dumps({"t0_perf": 12.5, "t0_wall": 1_773_000_000.25}), "utf-8")
    assert video_recorded_at(path) == Recency(at=1_773_000_000.25, source="ledger")


def test_an_anchor_without_a_first_frame_falls_through(tmp_path: Path) -> None:
    folder = tmp_path / "live_20260310_141516"
    path = _video(folder, "live_20260310_141516.mp4")
    (folder / "6_FrameLedger_live_20260310_141516_anchor.json").write_text(
        json.dumps({"t0_perf": None, "t0_wall": None}), "utf-8"
    )
    (folder / "6_FrameLedger_other_anchor.json").write_text("{not json", "utf-8")
    assert video_recorded_at(path) == Recency(at=_stamp("20260310_141516"), source="session_folder")


def test_another_videos_anchor_is_never_borrowed(tmp_path: Path) -> None:
    """Two anchors in one folder, none named after the video: no ledger time."""
    folder = tmp_path / "shared"
    path = _video(folder)
    for base in ("a", "b"):
        (folder / f"6_FrameLedger_{base}_anchor.json").write_text(
            json.dumps({"t0_wall": 1.0}), "utf-8"
        )
    assert video_recorded_at(path) == Recency(at=MTIME, source="file_time")


def test_the_only_anchor_of_the_folder_is_the_videos(tmp_path: Path) -> None:
    folder = tmp_path / "session"
    path = _video(folder, "renamed.mp4")
    (folder / "6_FrameLedger_session_anchor.json").write_text(
        json.dumps({"t0_wall": 42.0}), "utf-8"
    )
    assert video_recorded_at(path) == Recency(at=42.0, source="ledger")


# --- never raises: a bad clock degrades to the next source (hub re-review, fix 4)


def test_an_unreadable_anchor_path_falls_through_to_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _video(tmp_path / "live_20260310_141516")

    def _denied(self: Path) -> bool:
        raise PermissionError(13, "denied", str(self))

    monkeypatch.setattr(Path, "is_file", _denied)
    assert video_recorded_at(path) == Recency(at=_stamp("20260310_141516"), source="session_folder")


@pytest.mark.parametrize("error", [OSError(22, "Invalid argument"), OverflowError("stamp")])
def test_a_folder_stamp_the_platform_cannot_convert_falls_through_to_the_file_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    class _Stamp:
        def timestamp(self) -> float:
            raise error

    class _Clock:
        @staticmethod
        def strptime(text: str, fmt: str) -> _Stamp:
            return _Stamp()

    monkeypatch.setattr(video_recency, "datetime", _Clock)
    path = _video(tmp_path / "live_20260310_141516")
    assert video_recorded_at(path) == Recency(at=MTIME, source="file_time")


def test_a_year_1900_session_folder_never_raises(tmp_path: Path) -> None:
    # Windows raises OSError [Errno 22] converting 1900 to epoch seconds; other
    # platforms return a negative stamp. Either way the caller gets an answer.
    path = _video(tmp_path / "live_19000101_000000")
    assert video_recorded_at(path) is not None
