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

from zebtrack.core.services import live_trial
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


class _Var:
    """A StringVar stand-in whose ``set`` fires its write traces."""

    def __init__(self, value: str = "") -> None:
        self.v = value
        self._traces: list = []

    def get(self) -> str:
        return self.v

    def set(self, value: str) -> None:
        self.v = value
        for callback in self._traces:
            callback()

    def trace_add(self, _mode: str, callback) -> None:
        self._traces.append(callback)


class _Menu:
    def __init__(self) -> None:
        self.items: list[tuple[str, Any]] = []

    def delete(self, _first: object, _last: object) -> None:
        self.items.clear()

    def add_command(self, *, label: str, command) -> None:
        self.items.append((label, command))


class _OptionMenu:
    def __init__(self, _master: object, _var: object, *_values: object) -> None:
        self.menu = _Menu()

    def __getitem__(self, key: str) -> _Menu:
        assert key == "menu"
        return self.menu

    def grid(self, **_kwargs: object) -> None:
        return None


def _trial_dialog(project_data: dict, recorded: set | None = None) -> Any:
    dialog = cast(Any, StartRecordingDialog.__new__(StartRecordingDialog))
    done = set(recorded or ())
    dialog.pm = SimpleNamespace(project_data=project_data, get_completed_trials=lambda: done)
    dialog.trial_var = None
    dialog.day_var = _Var("1")
    dialog.group_var = _Var("Controle")
    dialog.subject_var = _Var("2")
    return dialog


def _built_options(dialog) -> list[str]:
    """Run the real dropdown builder with fake widgets; return the options offered."""
    with (
        patch(f"{_MODULE}.Label", MagicMock()),
        patch(f"{_MODULE}.StringVar", side_effect=lambda value: _Var(value)),
        patch(f"{_MODULE}.OptionMenu", _OptionMenu),
    ):
        dialog._build_trial_choice(MagicMock(), row=4)
    return _offered(dialog)


def _offered(dialog) -> list[str]:
    if dialog.trial_var is None:
        return []
    return [label for label, _command in dialog._trial_menu.menu.items]


def test_a_project_without_trials_gets_no_trial_dropdown():
    dialog = _trial_dialog({"recording_duration_s": 300})

    assert _built_options(dialog) == []
    assert dialog.trial_var is None
    assert dialog.chosen_trial() is None


def test_the_trial_dropdown_offers_automatic_then_every_trial():
    dialog = _trial_dialog({"trials_per_day": 3})

    assert _built_options(dialog) == ["Next missing trial", "1", "2", "3"]
    assert dialog.trial_var.v == "Next missing trial"


def test_a_recorded_trial_is_marked_and_still_chosen_by_number():
    """Round 1, item 2: "2 (recorded — replaces)" in the list, trial 2 in the result."""
    dialog = _trial_dialog({"trials_per_day": 3}, {(1, "Controle", "2", 2)})

    options = _built_options(dialog)

    marked = live_trial.recorded_trials_label(2, True)
    assert options == ["Next missing trial", "1", marked, "3"]
    dict(dialog._trial_menu.menu.items)[marked]()
    assert dialog.trial_var.v == marked
    assert dialog.chosen_trial() == 2


def test_the_marks_follow_the_selected_animal_and_keep_the_trial():
    dialog = _trial_dialog({"trials_per_day": 3}, {(1, "Controle", "2", 2)})
    _built_options(dialog)
    dialog.trial_var.set(live_trial.recorded_trials_label(2, True))

    dialog.subject_var.set("3")

    assert _offered(dialog) == ["Next missing trial", "1", "2", "3"]
    assert dialog.trial_var.v == "2"
    assert dialog.chosen_trial() == 2


def _validated(dialog, picked: str, answer: bool) -> tuple[bool, MagicMock]:
    dialog.trial_var.set(picked)
    with (
        patch(f"{_MODULE}.messagebox.askyesno", return_value=answer) as ask,
        patch(f"{_MODULE}.messagebox.showerror"),
    ):
        return dialog.validate(), ask


def test_re_recording_a_recorded_trial_asks_and_no_starts_nothing():
    dialog = _trial_dialog({"trials_per_day": 3}, {(1, "Controle", "2", 2)})
    _built_options(dialog)
    marked = live_trial.recorded_trials_label(2, True)

    ok, ask = _validated(dialog, marked, False)
    assert ok is False
    assert ask.call_args.args[1] == live_trial.replace_trial_question("2", 2)

    ok, _ask = _validated(dialog, marked, True)
    assert ok is True


def test_a_missing_or_automatic_trial_never_asks():
    dialog = _trial_dialog({"trials_per_day": 3}, {(1, "Controle", "2", 2)})
    _built_options(dialog)

    for picked in ("3", "Next missing trial"):
        ok, ask = _validated(dialog, picked, False)
        assert ok is True
        ask.assert_not_called()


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
