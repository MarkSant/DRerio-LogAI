"""VideoFrameManager: loading a zone frame and showing the analysed one."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock

import cv2
import numpy as np
import pytest

from zebtrack.ui.components.canvas.video_frame_manager import VideoFrameManager


def _manager() -> tuple[Any, Any]:
    root = MagicMock()
    root.winfo_screenwidth.return_value = 1920
    root.winfo_screenheight.return_value = 1080
    gui = SimpleNamespace(
        root=root,
        controller=MagicMock(),
        roi_template_manager=MagicMock(),
        analysis_display_widget=MagicMock(),
        analysis_active=True,
        _original_image=None,
    )
    canvas_manager = MagicMock()
    canvas_manager.gui = gui
    return VideoFrameManager(canvas_manager, dialog_manager=MagicMock()), gui


def _image(path, colour=(10, 20, 30)):
    ok, data = cast(Any, cv2).imencode(".png", np.full((40, 60, 3), colour, dtype=np.uint8))
    assert ok
    path.write_bytes(data.tobytes())
    return path


def _video(path):
    writer = cv2.VideoWriter(str(path), cast(Any, cv2).VideoWriter_fourcc(*"MJPG"), 10, (64, 48))
    for value in (0, 255):
        writer.write(np.full((48, 64, 3), value, dtype=np.uint8))
    writer.release()
    return path


@pytest.mark.parametrize("as_type", [str, lambda p: p], ids=["str", "Path"])
class TestEveryDeclaredPathType:
    """Both loaders declare ``Path | str``; a Path used to die on ``.lower()``."""

    def test_an_image_with_an_accent_in_its_name_is_shown(self, tmp_path, as_type):
        manager, gui = _manager()
        path = _image(tmp_path / "referência.png")

        manager.display_roi_video_frame(as_type(path))

        manager.dialog_manager.show_error.assert_not_called()
        assert gui._original_image.size == (60, 40)
        assert gui._original_image.getpixel((0, 0)) == (30, 20, 10)  # BGR -> RGB

    def test_the_first_frame_of_a_video_is_shown(self, tmp_path, as_type):
        manager, gui = _manager()

        manager.display_roi_video_frame(as_type(_video(tmp_path / "v.avi")))

        manager.dialog_manager.show_error.assert_not_called()
        assert gui._original_image.size == (64, 48)
        assert max(gui._original_image.getpixel((5, 5))) < 40

    def test_the_requested_frame_is_loaded_to_the_canvas(self, tmp_path, as_type):
        manager, gui = _manager()
        path = as_type(_video(tmp_path / "v.avi"))

        assert manager.load_video_frame_to_canvas(path, frame_number=1) is True
        assert min(gui._original_image.getpixel((5, 5))) > 200

    def test_an_image_is_loaded_to_the_canvas(self, tmp_path, as_type):
        manager, gui = _manager()

        assert manager.load_video_frame_to_canvas(as_type(_image(tmp_path / "r.png"))) is True
        assert gui._original_image.size == (60, 40)


def test_a_missing_video_clears_the_active_one_and_says_so(tmp_path):
    manager, gui = _manager()

    manager.display_roi_video_frame(str(tmp_path / "gone.mp4"))

    gui.controller.project_manager.set_active_zone_video.assert_called_once_with(None)
    manager.dialog_manager.show_error.assert_called_once_with(
        "Error", "The selected video was not found or is inaccessible."
    )


@pytest.mark.parametrize(
    ("name", "message"),
    [("bad.png", "Could not read the image."), ("bad.avi", "Could not open the video.")],
)
def test_an_unreadable_file_is_reported_and_not_drawn(tmp_path, name, message):
    manager, gui = _manager()
    path = tmp_path / name
    path.write_bytes(b"not media")

    manager.display_roi_video_frame(str(path))
    assert manager.load_video_frame_to_canvas(str(path)) is False

    manager.dialog_manager.show_error.assert_called_once_with("Error", message)
    assert gui._original_image is None


def test_the_analysed_frame_fits_the_container_without_touching_the_original():
    manager, gui = _manager()
    container = gui.analysis_display_widget.video_container
    container.winfo_width.return_value = 320
    container.winfo_height.return_value = 300
    frame = np.zeros((480, 640, 3), dtype=np.uint8)

    manager.update_video_frame(frame, [])

    (shown,) = gui.analysis_display_widget.update_frame.call_args.args
    assert shown.size == (320, 240)
    assert frame.shape == (480, 640, 3)


def test_a_container_not_laid_out_yet_uses_the_default_size():
    manager, gui = _manager()
    container = gui.analysis_display_widget.video_container
    container.winfo_width.return_value = container.winfo_height.return_value = 1

    manager.update_video_frame(np.zeros((960, 1280, 3), dtype=np.uint8), [])

    (shown,) = gui.analysis_display_widget.update_frame.call_args.args
    assert shown.size == (640, 480)


def test_no_frame_is_shown_outside_the_analysis():
    manager, gui = _manager()
    gui.analysis_active = False

    manager.update_video_frame(np.zeros((48, 64, 3), dtype=np.uint8), [])

    gui.analysis_display_widget.update_frame.assert_not_called()
