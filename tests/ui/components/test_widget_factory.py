"""Tests for WidgetFactory utility helpers."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from zebtrack.ui.components.widget_factory import WidgetFactory


class _ValidationManagerStub:
    def _format_day_display(self, value):
        if value in (None, ""):
            return ""
        return str(value)


@pytest.fixture
def factory():
    gui = SimpleNamespace(validation_manager=_ValidationManagerStub())
    return WidgetFactory(gui)


@pytest.mark.parametrize(
    ("day_value", "metadata", "expected"),
    [
        # "Day Dia Especial" keeps a pre-existing quirk: unlike
        # validation_manager._build_day_title, this builder does not check
        # whether the label already starts with the day prefix.
        ("1", {"day_label": "Dia Especial"}, "Day Dia Especial"),
        ("2", {"day": "2"}, "Day 2"),
        ("", {}, "No Day"),
        (None, {}, "No Day"),
        # Legacy metadata still says "sem dia"; it must still be recognized.
        ("sem dia", {}, "No Day"),
    ],
)
def test_build_day_title(factory, day_value, metadata, expected):
    assert factory.build_day_title(day_value, metadata) == expected


def test_build_processing_report_artifact_id(factory):
    artifact_a = factory.build_processing_report_artifact_id("parent", "a.csv")
    artifact_b = factory.build_processing_report_artifact_id("parent", "a.csv")
    artifact_c = factory.build_processing_report_artifact_id("parent", "b.csv")

    assert artifact_a == artifact_b
    assert artifact_a != artifact_c
    assert artifact_a.startswith("file_")


def test_build_track_options(factory):
    detections = [
        (0, 0, 0, 0, 0, 2),
        (0, 0, 0, 0, 0, "3"),
        (0, 0, 0, 0, 0, None),
        (0, 0, 0, 0, 0, " "),
        (0, 0, 0, 0, 0),
    ]

    options = factory.build_track_options(detections)

    assert options == ["All", "2", "3"]


def test_build_project_actions_calls_button_factory(monkeypatch):
    gui = SimpleNamespace(
        _open_global_model_configuration_window=Mock(),
        _open_global_model_diagnostics_window=Mock(),
        single_video_workflow=SimpleNamespace(on_analyze_single_video_clicked=Mock()),
        project_initializer=SimpleNamespace(
            create_project_workflow=Mock(),
            open_project_workflow=Mock(),
        ),
        controller=SimpleNamespace(start_live_camera_analysis=Mock()),
        validation_manager=_ValidationManagerStub(),
    )
    factory = WidgetFactory(gui)
    create_buttons = Mock()
    monkeypatch.setattr(
        "zebtrack.ui.builders.project_widgets.ButtonFactory.create_project_action_buttons",
        create_buttons,
    )

    factory.build_project_actions(parent=Mock())

    create_buttons.assert_called_once()
    commands = create_buttons.call_args.args[1]
    assert set(commands) == {
        "model_configuration",
        "diagnostics",
        "single_analysis",
        "live_camera",
        "create_project",
        "open_project",
    }


def test_build_model_status_calls_panel_builder(monkeypatch):
    gui = SimpleNamespace(
        _active_weight_display_var=Mock(),
        _openvino_display_var=Mock(),
        _gpu_hardware_display_var=Mock(),
        validation_manager=_ValidationManagerStub(),
    )
    factory = WidgetFactory(gui)
    build_panel = Mock()
    monkeypatch.setattr(
        "zebtrack.ui.builders.project_widgets.PanelBuilder.build_model_status_panel",
        build_panel,
    )

    factory.build_model_status(parent=Mock())

    build_panel.assert_called_once()


def test_create_drawing_buttons_builds_and_positions(monkeypatch):
    gui = SimpleNamespace(
        _drawing_buttons_frame=None,
        drawing_state_manager=SimpleNamespace(undo=Mock(return_value=True), redo=Mock()),
        canvas_manager=SimpleNamespace(renderer=SimpleNamespace(redraw_polygon_in_progress=Mock())),
        video_display=Mock(),
        viz_frame=Mock(),
        validation_manager=_ValidationManagerStub(),
    )
    factory = WidgetFactory(gui)
    frame = Mock()
    create_buttons = Mock(return_value=frame)
    monkeypatch.setattr(
        "zebtrack.ui.builders.zone_widgets.ButtonFactory.create_floating_drawing_buttons",
        create_buttons,
    )

    factory.create_drawing_buttons()

    create_buttons.assert_called_once()
    frame.place.assert_called_once_with(relx=1.0, rely=0.0, anchor="ne", x=-10, y=10)


def _render_grid_cells(monkeypatch, project_data, sessions=(), trials=()):
    """Render the progress grid with Tk stubbed out; return each cell's (text, colour)."""
    import tkinter

    from zebtrack.ui.builders import project_widgets
    from zebtrack.ui.builders.project_widgets import ProjectWidgetsBuilder

    cells: list[list[str]] = []

    def _fake_button(*_args, **kwargs):
        cell = [kwargs["text"], ""]
        cells.append(cell)
        button = Mock()
        button.configure.side_effect = lambda **opts: cell.__setitem__(1, opts["background"])
        return button

    monkeypatch.setattr(tkinter, "Button", _fake_button)
    monkeypatch.setattr(project_widgets, "ttk", Mock())

    pm = Mock()
    pm.get_project_type.return_value = "live"
    pm.project_data = project_data
    pm.get_completed_sessions.return_value = list(sessions)
    pm.get_completed_trials.return_value = set(trials)
    pm.get_batch_reports.return_value = {}
    container = Mock()
    container.winfo_children.return_value = []
    gui = SimpleNamespace(
        grid_container=container,
        controller=SimpleNamespace(project_manager=pm),
        dialog_manager=Mock(),
    )
    common = Mock()
    common.build_day_title.side_effect = lambda day: f"Dia {day}"

    ProjectWidgetsBuilder(gui, common, None, None).render_progress_grid()
    return [tuple(cell) for cell in cells]


def _render_grid_texts(monkeypatch, project_data, sessions=(), trials=()):
    """Render the progress grid with Tk stubbed out; return each cell's text."""
    return [
        text for text, _colour in _render_grid_cells(monkeypatch, project_data, sessions, trials)
    ]


def test_progress_grid_marks_blocks_with_experiment_notes(monkeypatch):
    from zebtrack.core.services.experiment_notes import set_note
    from zebtrack.core.services.session_duration_resolver import SUBJECT_WILDCARD

    project_data = {"experiment_days": 2, "groups": ["Controle", "CBD"], "subjects_per_group": 3}
    set_note(project_data, 1, "CBD", SUBJECT_WILDCARD, "luz piscou")
    set_note(project_data, 2, "Controle", "2", "pulou")

    texts = _render_grid_texts(monkeypatch, project_data)

    # Row-major: (Dia 1, Controle), (Dia 1, CBD), (Dia 2, Controle), (Dia 2, CBD).
    assert texts == ["0/3", "0/3 📝", "0/3 📝", "0/3"]


def test_progress_grid_without_notes_is_unmarked(monkeypatch):
    project_data = {"experiment_days": 1, "groups": ["Controle"], "subjects_per_group": 2}

    assert _render_grid_texts(monkeypatch, project_data) == ["0/2"]


def test_progress_grid_never_counts_more_animals_than_the_block_has(monkeypatch):
    """TASK-089 S5 (B8 side effect): only the block's planned animals count."""
    project_data = {"experiment_days": 1, "groups": ["Controle"], "subjects_per_group": 2}
    sessions = [
        (1, "Controle", "1"),
        (1, "Controle", "01"),  # the same animal, spelled padded
        (1, "Controle", "Indefinido"),
        (1, "Controle", "7"),  # not an animal of this block
        (2, "Controle", "2"),  # another day
    ]

    assert _render_grid_texts(monkeypatch, project_data, sessions) == ["1/2"]


def test_progress_grid_shows_the_trials_of_a_trials_project(monkeypatch):
    project_data = {
        "experiment_days": 1,
        "groups": ["GC", "GT"],
        "subjects_per_group": 2,
        "trials_per_day": 3,
    }
    trials = {
        (1, "GC", "1", 1),
        (1, "GC", "1", 2),
        (1, "GC", "1", 3),
        (1, "GC", "01", 3),  # the same trial, spelled padded
        (1, "GC", "2", 1),
        (1, "GC", "2", 9),  # beyond trials_per_day
        (1, "GC", "5", 1),  # not an animal of this block
    }
    sessions = [(1, "GC", "1")]

    cells = _render_grid_cells(monkeypatch, project_data, sessions, trials)

    assert cells == [
        ("1/2\nTrials: 4/6", "#FFFACD"),
        ("0/2\nTrials: 0/6", "#E0E0E0"),
    ]


def test_progress_grid_colours_a_block_with_only_some_trials_as_started(monkeypatch):
    project_data = {
        "experiment_days": 1,
        "groups": ["GC"],
        "subjects_per_group": 1,
        "trials_per_day": 3,
    }

    cells = _render_grid_cells(monkeypatch, project_data, (), {(1, "GC", "1", 1)})

    assert cells == [("0/1\nTrials: 1/3", "#FFFACD")]


def test_progress_grid_without_trials_never_scans_trial_folders(monkeypatch):
    project_data = {"experiment_days": 1, "groups": ["Controle"], "subjects_per_group": 2}

    cells = _render_grid_cells(monkeypatch, project_data, [(1, "Controle", "1")])

    assert cells == [("1/2", "#FFFACD")]
