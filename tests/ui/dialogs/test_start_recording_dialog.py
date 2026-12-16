"""Tests for ``StartRecordingDialog`` (live session start: day/group/subject + camera).

A6-04: the "Trocar..." button asks the injected ``camera_provider`` for the
current camera list. The provider enumerates hardware (up to 3 s per index), so
the dialog calls it on a background worker and opens the chooser on Tk.
"""

from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

from tests.utils.deferring_tk import bind_deferring_tk

from zebtrack.ui.dialogs.start_recording_dialog import StartRecordingDialog


def _dialog(provider):
    dialog = cast(Any, StartRecordingDialog.__new__(StartRecordingDialog))
    dialog.camera_provider = provider
    dialog.pm = SimpleNamespace(project_data={"camera_index": 2, "camera_friendly_name": "Rig"})
    dialog._camera_detection_pending = False
    dialog._camera_index_override = None
    dialog._camera_friendly_name_override = None
    dialog._camera_label = MagicMock()
    opened: list = []
    dialog._show_camera_chooser = lambda cams: opened.append((cams, threading.current_thread()))
    return dialog, bind_deferring_tk(dialog), opened


def test_camera_provider_runs_off_tk_and_the_chooser_opens_on_tk():
    provider_threads: list = []
    cameras = [{"index": 0, "description": "Webcam"}]

    def provider():
        provider_threads.append(threading.current_thread())
        return cameras

    dialog, tk_loop, opened = _dialog(provider)
    dialog._open_camera_chooser()

    assert opened == []
    dialog._camera_label.config.assert_called_once_with(text="Detecting...")

    tk_loop.run_until_idle()

    assert len(provider_threads) == 1
    assert provider_threads[0] is not threading.main_thread()
    assert opened == [(cameras, threading.main_thread())]
    # The label goes back to the project camera once detection settles.
    dialog._camera_label.config.assert_called_with(text="Rig (index 2)")


def test_second_click_while_detecting_does_not_start_another_scan():
    release = threading.Event()
    calls: list = []

    def provider():
        calls.append(1)
        release.wait(5)
        return []

    dialog, tk_loop, opened = _dialog(provider)
    dialog._open_camera_chooser()
    dialog._open_camera_chooser()
    release.set()
    with patch("zebtrack.ui.dialogs.start_recording_dialog.messagebox.showwarning"):
        tk_loop.run_until_idle()

    assert calls == [1]
    assert opened == [([], threading.main_thread())]
    assert dialog._camera_detection_pending is False


def test_provider_failure_shows_the_error_on_tk():
    errors: list = []

    def provider():
        raise OSError("no dshow")

    dialog, tk_loop, opened = _dialog(provider)
    with patch(
        "zebtrack.ui.dialogs.start_recording_dialog.messagebox.showerror",
        side_effect=lambda *a, **k: errors.append((a, threading.current_thread())),
    ):
        dialog._open_camera_chooser()
        tk_loop.run_until_idle()

    assert opened == []
    assert len(errors) == 1
    (title, message), thread = errors[0]
    assert title == "Detection failed"
    assert "no dshow" in message
    assert thread is threading.main_thread()


def test_no_provider_means_no_detection():
    dialog, tk_loop, opened = _dialog(None)
    dialog._open_camera_chooser()

    assert tk_loop.pending == []
    assert opened == []
    dialog._camera_label.config.assert_not_called()


# ---------------------------------------------------------------------------
# TASK-089 (S5): the trial of a session started from this dialog
# ---------------------------------------------------------------------------

_MODULE = "zebtrack.ui.dialogs.start_recording_dialog"


def _trial_dialog(project_data: dict) -> Any:
    dialog = cast(Any, StartRecordingDialog.__new__(StartRecordingDialog))
    dialog.pm = SimpleNamespace(project_data=project_data)
    dialog.trial_var = None
    return dialog


def _built_options(dialog) -> list[str]:
    """Run the real dropdown builder with fake widgets; return the options offered."""
    menu = MagicMock()
    with (
        patch(f"{_MODULE}.Label", MagicMock()),
        patch(f"{_MODULE}.StringVar", side_effect=lambda value: SimpleNamespace(v=value)),
        patch(f"{_MODULE}.OptionMenu", menu),
    ):
        dialog._build_trial_choice(MagicMock(), row=4)
    if not menu.called:
        return []
    return list(menu.call_args.args[2:])


def test_a_project_without_trials_gets_no_trial_dropdown():
    dialog = _trial_dialog({"recording_duration_s": 300})

    assert _built_options(dialog) == []
    assert dialog.trial_var is None
    assert dialog.chosen_trial() is None


def test_the_trial_dropdown_offers_automatic_then_every_trial():
    dialog = _trial_dialog({"trials_per_day": 3})

    assert _built_options(dialog) == ["Next missing trial", "1", "2", "3"]
    assert dialog.trial_var.v == "Next missing trial"


def _applied(dialog, picked: str | None) -> dict:
    dialog.day_var = SimpleNamespace(get=lambda: "1")
    dialog.group_var = SimpleNamespace(get=lambda: "Controle")
    dialog.subject_var = SimpleNamespace(get=lambda: "2")
    dialog._persist_camera_var = None
    dialog._camera_index_override = None
    dialog._camera_friendly_name_override = None
    if picked is not None:
        dialog.trial_var = SimpleNamespace(get=lambda: picked)
    dialog.apply()
    return dialog.result


def test_a_picked_trial_reaches_the_session_details():
    dialog = _trial_dialog({"trials_per_day": 3})

    result = _applied(dialog, "2")

    assert result["trial"] == 2
    assert result["cobaia"] == "2"


def test_the_automatic_choice_leaves_the_trial_to_the_coordinator():
    dialog = _trial_dialog({"trials_per_day": 3})

    assert "trial" not in _applied(dialog, "Next missing trial")


def test_without_trials_the_details_are_what_they_always_were():
    dialog = _trial_dialog({})

    assert _applied(dialog, None) == {
        "day": 1,
        "group": "Controle",
        "cobaia": "2",
        "camera_index_override": None,
        "camera_friendly_name_override": None,
        "persist_camera": False,
    }
