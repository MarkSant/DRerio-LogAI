"""Tests for ``BlockDetailDialog.start_session``.

Focused on the "deferred for zone confirmation" vs "genuine failure"
distinction so the user no longer sees a spurious
"Falha ao iniciar sessão para Animal X" popup after approving the
auto-detect polygon — that path returns False from
``start_live_project_session`` because the session is waiting for zone
confirmation, not because anything failed.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest
from docx import Document

from zebtrack.core.services import live_trial
from zebtrack.core.services.live_start_outcome import LiveStartOutcome
from zebtrack.core.services.session_duration_resolver import duration_override_key
from zebtrack.ui.dialogs.block_detail_dialog import BlockDetailDialog


def _build_dialog(
    *,
    start_session_return: bool,
    pending_zone_confirmation: bool,
    pending_external_trigger: bool = False,
) -> tuple[BlockDetailDialog, MagicMock]:
    """Construct a BlockDetailDialog bypassing Toplevel init.

    Returns (dialog, session_coordinator_mock) so callers can assert on
    the session_coordinator's call history.
    """
    dialog = cast(Any, BlockDetailDialog.__new__(BlockDetailDialog))
    dialog.day_num = 1
    dialog.group_name = "Controle"
    dialog._camera_index_override = None
    dialog._camera_friendly_name_override = None
    dialog.subjects_per_group = 3
    dialog.completed_sessions = set()
    dialog.destroy = MagicMock()  # Skip real Tk teardown
    # ``start_session`` resolve a duração da cobaia antes de delegar.
    dialog.project_manager = SimpleNamespace(
        project_data={"recording_duration_s": 300.0}, project_path=None
    )

    session_coordinator = MagicMock()
    session_coordinator.start_live_project_session.return_value = start_session_return
    session_coordinator.live_calibration_coordinator = SimpleNamespace(
        pending_zone_confirmation=pending_zone_confirmation,
    )
    # What THIS start did (round 1, item 4): the per-call outcome, never the
    # coordinator's current state. A raw MagicMock attribute counts as silent.
    if pending_zone_confirmation:
        session_coordinator.last_start_outcome = LiveStartOutcome.DEFERRED_ZONES
    elif pending_external_trigger:
        session_coordinator.last_start_outcome = LiveStartOutcome.ARMED_TRIGGER
    else:
        session_coordinator.last_start_outcome = LiveStartOutcome.FAILED_SILENT
    dialog.session_coordinator = session_coordinator

    return cast(BlockDetailDialog, dialog), session_coordinator


def _build_partial_report_dialog(tmp_path) -> BlockDetailDialog:
    dialog = cast(Any, BlockDetailDialog.__new__(BlockDetailDialog))
    dialog.day_num = 1
    dialog.group_name = "Controle"
    dialog.subjects_per_group = 1
    dialog.completed_sessions = {(1, "Controle", "1")}
    dialog.project_manager = SimpleNamespace(
        project_path=str(tmp_path), project_data={"recording_duration_s": 300.0}
    )
    dialog._find_session_folder = MagicMock(return_value=tmp_path / "session_1")
    return cast(BlockDetailDialog, dialog)


def test_start_session_does_not_show_error_when_deferred_for_zones():
    """When ``start_live_project_session`` returns False because zones are
    pending confirmation, the user is on the zone tab seeing the
    "Iniciar Gravação" banner — no error popup should appear."""
    dialog, _ = _build_dialog(start_session_return=False, pending_zone_confirmation=True)

    with patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox.showerror") as mock_error:
        dialog.start_session("1")

    mock_error.assert_not_called()


def test_start_session_shows_error_on_genuine_failure():
    """A return of False with ``pending_zone_confirmation=False`` is a real
    failure (camera missing, wrong project type, etc.) — the popup must
    still surface so the user knows the session didn't start."""
    dialog, _ = _build_dialog(start_session_return=False, pending_zone_confirmation=False)

    with patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox.showerror") as mock_error:
        dialog.start_session("1")

    mock_error.assert_called_once()
    args, _kwargs = mock_error.call_args
    # Body must reference the subject + day/group so the user can act on it.
    assert "Animal 1" in args[1]
    assert "Day 1" in args[1]
    assert "Controle" in args[1]


def test_start_session_shows_no_error_on_success():
    """Happy path: success=True → no error popup regardless of pending flag."""
    dialog, _ = _build_dialog(start_session_return=True, pending_zone_confirmation=False)

    with patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox.showerror") as mock_error:
        dialog.start_session("1")

    mock_error.assert_not_called()


def test_start_session_handles_missing_live_calibration_coordinator():
    """Older session_coordinator builds may not expose
    ``live_calibration_coordinator``. The deferred-detection probe must
    tolerate that and fall back to showing the error popup."""
    dialog, session_coordinator = _build_dialog(
        start_session_return=False, pending_zone_confirmation=False
    )
    # Strip the attribute to simulate a legacy build.
    del session_coordinator.live_calibration_coordinator

    with patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox.showerror") as mock_error:
        dialog.start_session("1")

    mock_error.assert_called_once()


def test_get_session_files_status_detects_relatorio_excel(tmp_path):
    dialog = _build_partial_report_dialog(tmp_path)
    session_folder = tmp_path / "session_1"
    session_folder.mkdir()
    (session_folder / "4_Relatorio_live_exp.xlsx").touch()

    status = dialog._get_session_files_status(session_folder)

    assert status["summary"] is True


def test_generate_partial_report_accepts_relatorio_excel(tmp_path):
    dialog = _build_partial_report_dialog(tmp_path)
    session_folder = tmp_path / "session_1"
    session_folder.mkdir()
    pd.DataFrame({"total_distance_cm": [10.0]}).to_excel(
        session_folder / "4_Relatorio_live_exp.xlsx",
        index=False,
    )
    dialog.session_coordinator = cast(Any, SimpleNamespace(event_bus=None))
    dialog.live_batch_coordinator = cast(Any, SimpleNamespace(event_bus=None))

    with (
        patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox.showwarning") as mock_warning,
        patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox.showinfo") as mock_info,
        patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox.showerror") as mock_error,
        patch(
            "zebtrack.ui.dialogs.block_detail_dialog.messagebox.askyesno",
            side_effect=[False, False],
        ),
    ):
        dialog.generate_partial_report()

    mock_warning.assert_not_called()
    mock_error.assert_not_called()
    mock_info.assert_called_once()
    assert (tmp_path / "partial_reports" / "PartialReport_Dia1_Controle.xlsx").exists()
    assert (tmp_path / "partial_reports" / "PartialReport_Dia1_Controle.docx").exists()


def test_get_partial_report_stats_columns_ignores_non_numeric_time_fields(tmp_path):
    dialog = _build_partial_report_dialog(tmp_path)
    df = pd.DataFrame(
        {
            "analysis_timestamp": ["2026-06-07 10:00:00"],
            "total_time_seconds": [12.5],
            "total_roi_entries": [3],
            "time_label": ["baseline"],
            "animal": ["1"],
        }
    )

    stats_cols = dialog._get_partial_report_stats_columns(df)

    assert stats_cols == ["total_time_seconds", "total_roi_entries"]


def test_write_partial_report_word_lists_only_successfully_parsed_sessions(tmp_path):
    dialog = _build_partial_report_dialog(tmp_path)
    session_folder = tmp_path / "session_1"
    session_folder.mkdir()

    valid_summary = session_folder / "4_Relatorio_live_exp.xlsx"
    invalid_summary = session_folder / "4_Relatorio_corrompido.xlsx"

    pd.DataFrame({"total_distance_cm": [10.0]}).to_excel(valid_summary, index=False)
    invalid_summary.write_text("not an excel file", encoding="utf-8")

    all_data, unified_df, parsed_summary_files = dialog._build_partial_report_dataset(
        [("1", valid_summary), ("2", invalid_summary)]
    )

    output_path = tmp_path / "partial.docx"
    dialog._write_partial_report_word(
        output_path,
        "partial.xlsx",
        parsed_summary_files,
        all_data,
        unified_df,
    )

    document = Document(output_path)
    session_rows = document.tables[0].rows

    assert len(session_rows) == 2
    assert session_rows[1].cells[0].text == "1"
    assert session_rows[1].cells[1].text == valid_summary.name


# ---------------------------------------------------------------------------
# Duração por bloco/cobaia + gatilho externo
# ---------------------------------------------------------------------------


def test_start_session_passes_resolved_duration():
    """A duração resolvida tem de CHEGAR ao coordinator — sem isso o override
    aparece na UI e a gravação continua usando o padrão do projeto."""
    dialog, session_coordinator = _build_dialog(
        start_session_return=True, pending_zone_confirmation=False
    )
    dialog.project_manager.project_data = {
        "recording_duration_s": 300.0,
        "session_duration_overrides": {duration_override_key(1, "Controle", "1"): 900.0},
    }

    dialog.start_session("1")

    _args, kwargs = session_coordinator.start_live_project_session.call_args
    assert kwargs["duration_s"] == 900.0


def test_start_session_falls_back_to_project_duration():
    dialog, session_coordinator = _build_dialog(
        start_session_return=True, pending_zone_confirmation=False
    )
    dialog.project_manager.project_data = {"recording_duration_s": 420.0}

    dialog.start_session("2")

    _args, kwargs = session_coordinator.start_live_project_session.call_args
    assert kwargs["duration_s"] == 420.0


def test_start_session_no_error_when_armed_for_external_trigger():
    """Sessão armada aguardando o Arduino retorna False, mas NÃO é falha:
    o usuário já vê o aviso 'Aguardando sinal externo'."""
    dialog, _ = _build_dialog(
        start_session_return=False,
        pending_zone_confirmation=False,
        pending_external_trigger=True,
    )

    with patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox.showerror") as mock_error:
        dialog.start_session("1")

    mock_error.assert_not_called()


def test_heterogeneous_duration_warning_absent_when_uniform(tmp_path):
    dialog = _build_partial_report_dialog(tmp_path)
    assert dialog._heterogeneous_duration_warning(["1", "2"]) is None


def test_heterogeneous_duration_warning_lists_distinct_durations(tmp_path):
    dialog = _build_partial_report_dialog(tmp_path)
    dialog.project_manager.project_data = {
        "recording_duration_s": 300.0,
        "session_duration_overrides": {duration_override_key(1, "Controle", "2"): 900.0},
    }

    warning = dialog._heterogeneous_duration_warning(["1", "2"])

    assert warning is not None
    assert "5 min" in warning
    assert "15 min" in warning
    assert "video_duration_s" in warning


def test_partial_report_stats_columns_include_duration():
    """``video_duration_s`` não casa com nenhum dos keywords antigos; sem ela o
    agregado esconde o dado que torna as métricas comparáveis (ou não)."""
    df = pd.DataFrame(
        {
            "video_duration_s": [300.0, 900.0],
            "total_distance": [1.0, 2.0],
            "analysis_timestamp": [1, 2],
        }
    )

    columns = BlockDetailDialog._get_partial_report_stats_columns(df)

    assert "video_duration_s" in columns
    assert "analysis_timestamp" not in columns


# ---------------------------------------------------------------------------
# Notas experimentais (bloco e cobaia)
# ---------------------------------------------------------------------------


def _build_note_dialog(tmp_path, project_data: dict | None = None):
    """Dialog wired just enough to drive the note flow headless.

    Returns ``(dialog, calls)`` where ``calls`` records save/popup ORDER, which
    is the contract under test: success may only be announced after the save.
    """
    calls = MagicMock()
    dialog = cast(Any, BlockDetailDialog.__new__(BlockDetailDialog))
    dialog.day_num = 1
    dialog.group_name = "Controle"
    dialog.subjects_per_group = 3
    dialog.completed_sessions = set()
    dialog.project_manager = SimpleNamespace(
        project_path=str(tmp_path),
        project_data=project_data if project_data is not None else {},
        save_project=calls.save_project,
    )
    dialog.session_coordinator = SimpleNamespace(event_bus=calls.event_bus)
    dialog.live_batch_coordinator = SimpleNamespace(event_bus=None)
    dialog._block_note_label = MagicMock()
    dialog._note_button = MagicMock()
    dialog.refresh_subject_rows = calls.refresh_subject_rows
    return cast(BlockDetailDialog, dialog), calls


_MB = "zebtrack.ui.dialogs.block_detail_dialog.messagebox"


def test_add_note_saves_before_announcing_success(tmp_path):
    dialog, calls = _build_note_dialog(tmp_path)
    dialog._ask_note_text = MagicMock(return_value="  luz piscou\nno minuto 3 ")

    with (
        patch(f"{_MB}.showinfo", calls.showinfo),
        patch(f"{_MB}.showerror", calls.showerror),
    ):
        dialog.add_note()

    names = [c[0] for c in calls.mock_calls]
    assert names.index("save_project") < names.index("showinfo")
    calls.showerror.assert_not_called()
    stored = dialog.project_manager.project_data["experiment_notes"]["Dia_1|Controle|*"]
    assert stored["text"] == "luz piscou\nno minuto 3"
    dialog._block_note_label.config.assert_called_once()
    dialog._note_button.config.assert_called_once_with(text="📝 Edit Note")


def test_add_note_save_failure_reports_error_and_rolls_back(tmp_path):
    previous = {"Dia_1_Controle": "nota antiga"}
    dialog, calls = _build_note_dialog(tmp_path, {"experiment_notes": dict(previous)})
    calls.save_project.side_effect = OSError("disk full")
    dialog._ask_note_text = MagicMock(return_value="nova")

    with (
        patch(f"{_MB}.showinfo", calls.showinfo),
        patch(f"{_MB}.showerror", calls.showerror),
    ):
        dialog.add_note()

    calls.showinfo.assert_not_called()
    calls.showerror.assert_called_once()
    assert "note could not be written" in calls.showerror.call_args[0][1]
    # Nothing half-written stays in memory for an unrelated save to persist later.
    assert dialog.project_manager.project_data["experiment_notes"] == previous
    calls.event_bus.publish.assert_not_called()


def test_add_note_rollback_removes_container_that_did_not_exist(tmp_path):
    dialog, calls = _build_note_dialog(tmp_path)
    calls.save_project.side_effect = OSError("disk full")
    dialog._ask_note_text = MagicMock(return_value="nova")

    with patch(f"{_MB}.showerror"):
        dialog.add_note()

    assert "experiment_notes" not in dialog.project_manager.project_data


def test_add_note_without_project_path_does_not_save(tmp_path):
    dialog, calls = _build_note_dialog(tmp_path)
    dialog.project_manager.project_path = None
    dialog._ask_note_text = MagicMock(return_value="nova")

    with (
        patch(f"{_MB}.showinfo", calls.showinfo),
        patch(f"{_MB}.showerror", calls.showerror),
    ):
        dialog.add_note()

    calls.save_project.assert_not_called()
    calls.showinfo.assert_not_called()
    assert "no path defined, so the note" in calls.showerror.call_args[0][1]


def test_add_note_cancel_changes_nothing(tmp_path):
    dialog, calls = _build_note_dialog(tmp_path, {"experiment_notes": {"Dia_1_Controle": "x"}})
    dialog._ask_note_text = MagicMock(return_value=None)

    dialog.add_note()

    calls.save_project.assert_not_called()
    assert dialog.project_manager.project_data == {"experiment_notes": {"Dia_1_Controle": "x"}}


def test_add_note_prefills_legacy_note_and_blank_removes_it(tmp_path):
    dialog, calls = _build_note_dialog(tmp_path, {"experiment_notes": {"Dia_1_Controle": "antiga"}})
    dialog._ask_note_text = MagicMock(return_value="")

    with patch(f"{_MB}.showinfo", calls.showinfo):
        dialog.add_note()

    assert dialog._ask_note_text.call_args[0][2] == "antiga"
    assert dialog.project_manager.project_data["experiment_notes"] == {}
    assert calls.showinfo.call_args[0][0] == "Note Removed"
    dialog._note_button.config.assert_called_once_with(text="📝 Add Note")


def test_subject_note_is_saved_and_rows_redrawn(tmp_path):
    dialog, calls = _build_note_dialog(tmp_path)
    dialog._ask_note_text = MagicMock(return_value="pulou do aquario")

    dialog._edit_subject_note("2")

    stored = dialog.project_manager.project_data["experiment_notes"]["Dia_1|Controle|2"]
    assert stored["text"] == "pulou do aquario"
    calls.save_project.assert_called_once()
    calls.refresh_subject_rows.assert_called_once()
    calls.event_bus.publish.assert_called_once()


def test_subject_note_not_redrawn_when_save_fails(tmp_path):
    dialog, calls = _build_note_dialog(tmp_path)
    calls.save_project.side_effect = OSError("disk full")
    dialog._ask_note_text = MagicMock(return_value="pulou")

    with patch(f"{_MB}.showerror"):
        dialog._edit_subject_note("2")

    calls.refresh_subject_rows.assert_not_called()
    assert "experiment_notes" not in dialog.project_manager.project_data


def test_format_block_note_shows_preview_and_date(tmp_path):
    dialog, _calls = _build_note_dialog(
        tmp_path,
        {
            "experiment_notes": {
                "Dia_1|Controle|*": {
                    "text": "primeira linha\nsegunda",
                    "updated_at": "2026-10-22T14:30:05",
                }
            }
        },
    )

    assert dialog._format_block_note() == "primeira linha …  (22/10/2026 14:30)"
    assert dialog._note_button_text() == "📝 Edit Note"


def test_format_block_note_without_note(tmp_path):
    dialog, _calls = _build_note_dialog(tmp_path)

    assert dialog._format_block_note() == "(none)"
    assert dialog._note_button_text() == "📝 Add Note"


def test_note_preview_truncates_long_first_line():
    from zebtrack.core.services.experiment_notes import ExperimentNote
    from zebtrack.ui.dialogs.block_detail_dialog import _note_preview

    assert _note_preview(ExperimentNote("curta")) == "curta"
    assert _note_preview(ExperimentNote("x" * 200), limit=10) == "x" * 9 + " …"


def _notes_project_data() -> dict:
    return {
        "recording_duration_s": 300.0,
        "experiment_notes": {
            "Dia_1|Controle|*": {"text": "luz piscou", "updated_at": "2026-10-22T14:30:05"},
            "Dia_1|Controle|1": {"text": "nadou pouco", "updated_at": "2026-10-22T15:00:00"},
            "Dia_1|Controle|3": {"text": "camera caiu, sessao perdida"},
            "Dia_1|CBD|1": {"text": "outro grupo"},
        },
    }


def _write_partial_word(tmp_path, dialog) -> Any:
    session_folder = tmp_path / "session_1"
    session_folder.mkdir()
    summary = session_folder / "4_Relatorio_live_exp.xlsx"
    pd.DataFrame({"total_distance_cm": [10.0]}).to_excel(summary, index=False)
    all_data, unified_df, parsed = dialog._build_partial_report_dataset([("1", summary)])
    output_path = tmp_path / "partial.docx"
    dialog._write_partial_report_word(output_path, "partial.xlsx", parsed, all_data, unified_df)
    return Document(output_path)


def test_partial_word_report_includes_block_and_subject_notes(tmp_path):
    dialog = _build_partial_report_dialog(tmp_path)
    dialog.project_manager.project_data = _notes_project_data()

    document = _write_partial_word(tmp_path, dialog)

    paragraphs = [p.text for p in document.paragraphs]
    assert any("see 'Experimental notes' at the end" in p for p in paragraphs)
    assert "Experimental notes" in paragraphs
    assert "Block note (last edited 22/10/2026 14:30):" in paragraphs
    assert "luz piscou" in paragraphs

    rows = [[cell.text for cell in row.cells] for row in document.tables[-1].rows]
    assert rows == [
        ["Animal", "Note", "Last edited"],
        ["1", "nadou pouco", "22/10/2026 15:00"],
        ["3 (not in this report)", "camera caiu, sessao perdida", "-"],
    ]
    # The session table stays the first table, untouched by the notes section.
    assert document.tables[0].rows[0].cells[1].text == "Source file"


def test_partial_word_report_without_notes_has_no_notes_section(tmp_path):
    dialog = _build_partial_report_dialog(tmp_path)

    document = _write_partial_word(tmp_path, dialog)

    paragraphs = [p.text for p in document.paragraphs]
    assert "Experimental notes" not in paragraphs
    assert not any("see 'Experimental notes'" in p for p in paragraphs)


def test_partial_excel_report_has_notes_sheet_only_with_notes(tmp_path):
    dialog = _build_partial_report_dialog(tmp_path)
    unified_df = pd.DataFrame({"animal": ["1"], "total_distance_cm": [10.0]})

    without_notes = tmp_path / "sem_notas.xlsx"
    dialog._write_partial_report_excel(without_notes, [unified_df], unified_df)
    with pd.ExcelFile(without_notes) as workbook:
        assert "Notas" not in workbook.sheet_names

    dialog.project_manager.project_data = _notes_project_data()
    with_notes = tmp_path / "com_notas.xlsx"
    dialog._write_partial_report_excel(with_notes, [unified_df], unified_df)

    notes = pd.read_excel(with_notes, sheet_name="Notas", dtype=str, keep_default_na=False)
    assert notes.to_dict("records") == [
        {
            "day": "Dia_1",
            "group": "Controle",
            "scope": "block",
            "subject": "",
            "note": "luz piscou",
            "updated_at": "2026-10-22T14:30:05",
        },
        {
            "day": "Dia_1",
            "group": "Controle",
            "scope": "subject",
            "subject": "1",
            "note": "nadou pouco",
            "updated_at": "2026-10-22T15:00:00",
        },
        {
            "day": "Dia_1",
            "group": "Controle",
            "scope": "subject",
            "subject": "3",
            "note": "camera caiu, sessao perdida",
            "updated_at": "",
        },
    ]


# ----------------------------------------------------------------------
# A6-04: "Change camera" enumerates cameras off the Tk thread
# ----------------------------------------------------------------------


def _chooser_dialog():
    """Dialog stub with a deferring Tk loop and a recording chooser."""
    import threading as _threading

    from tests.utils.deferring_tk import bind_deferring_tk

    dialog = cast(Any, BlockDetailDialog.__new__(BlockDetailDialog))
    dialog._camera_detection_pending = False
    dialog._camera_index_override = None
    dialog._camera_friendly_name_override = None
    dialog.project_manager = SimpleNamespace(project_data={"camera_index": 0})
    dialog._camera_label = MagicMock()
    shown: list = []
    dialog._show_camera_chooser = lambda cams: shown.append((cams, _threading.current_thread()))
    tk_loop = bind_deferring_tk(dialog)
    return dialog, tk_loop, shown


def test_camera_chooser_detects_off_tk_and_opens_the_chooser_on_tk():
    import threading as _threading

    from zebtrack.core.services.wizard_service import WizardService

    dialog, tk_loop, shown = _chooser_dialog()
    calls: list = []
    cameras = [{"index": 1, "description": "USB", "friendly_name": "USB"}]

    def _detect(use_cache=True):
        calls.append((use_cache, _threading.current_thread()))
        return cameras

    with patch.object(WizardService, "detect_available_cameras", side_effect=_detect):
        dialog._open_camera_chooser()
        dialog._open_camera_chooser()  # second click while in flight: ignored
        assert shown == []  # nothing until the Tk loop turns
        dialog._camera_label.config.assert_called_with(text="Detecting...")
        tk_loop.run_until_idle()

    assert len(calls) == 1
    use_cache, thread = calls[0]
    assert use_cache is False
    assert thread is not _threading.main_thread()
    assert shown == [(cameras, _threading.main_thread())]
    assert dialog._camera_detection_pending is False
    dialog._camera_label.config.assert_called_with(text="Index 0")


def test_camera_chooser_reports_detection_failure_on_tk():
    import threading as _threading

    from zebtrack.core.services.wizard_service import WizardService

    dialog, tk_loop, shown = _chooser_dialog()
    errors: list = []

    with (
        patch.object(WizardService, "detect_available_cameras", side_effect=OSError("dshow down")),
        patch(
            "zebtrack.ui.dialogs.block_detail_dialog.messagebox.showerror",
            side_effect=lambda *a, **k: errors.append((a, _threading.current_thread())),
        ),
    ):
        dialog._open_camera_chooser()
        tk_loop.run_until_idle()

    assert shown == []
    assert len(errors) == 1
    (title, message), thread = errors[0]
    assert title == "Detection failed"
    assert "dshow down" in message
    assert thread is _threading.main_thread()
    assert dialog._camera_detection_pending is False


# ---------------------------------------------------------------------------
# Barnes protocol (#633): per-animal results and aggregates in the partial report
# ---------------------------------------------------------------------------


def _barnes_summary(tmp_path, name: str, **fields) -> Any:
    """An individual ``.xlsx`` as the Excel reporter writes it (display column names)."""
    from tests.analysis.reporters.barnes_report_builders import tidy_row

    from zebtrack.analysis.data_transformer import DataTransformer

    summary = tmp_path / name
    summary.parent.mkdir(exist_ok=True)
    row = tidy_row("Controle", "Dia_1", "1", **fields)
    DataTransformer().prepare_for_display(pd.DataFrame([row])).to_excel(summary, index=False)
    return summary


def test_partial_word_report_has_barnes_results_per_animal_and_aggregates(tmp_path):
    dialog = _build_partial_report_dialog(tmp_path)
    first = _barnes_summary(tmp_path, "s1/4_Relatorio_a.xlsx", encounter=20.0)
    second = _barnes_summary(
        tmp_path,
        "s2/4_Relatorio_b.xlsx",
        encounter=240.0,
        encounter_censored=True,
        strategy="random",
        strategy_source="manual",
    )
    all_data, unified_df, parsed = dialog._build_partial_report_dataset(
        [("R1", first), ("R2", second)]
    )
    output = tmp_path / "partial.docx"

    dialog._write_partial_report_word(output, "partial.xlsx", parsed, all_data, unified_df)

    document = Document(output)
    headings = [
        p.text
        for p in document.paragraphs
        if p.style is not None and p.style.name.startswith("Heading")
    ]
    assert "Barnes Maze Results per Animal" in headings
    assert "Barnes Maze Results" in headings
    rows = {
        r.cells[0].text: [c.text for c in r.cells]
        for table in document.tables
        for r in table.rows
        if r.cells[0].text in {"R1", "R2"} and len(r.cells) == 8
    }
    # Animal, Trial type, Encounter, Entry, Primary, Total, First hole score, Strategy
    assert rows["R1"][2] == "20.00"
    assert rows["R2"][2] == "≥ 240.00 s (censored)"
    assert rows["R2"][7] == "Random (corrected)"
    # a censored latency is never averaged into the generic per-animal means
    cells = [c.text for table in document.tables for r in table.rows for c in r.cells]
    assert not [text for text in cells if "Barnes Encounter Latency" in text]


def test_partial_stats_columns_skip_the_barnes_columns(tmp_path):
    dialog = _build_partial_report_dialog(tmp_path)
    summary = _barnes_summary(tmp_path, "s1/4_Relatorio_a.xlsx")
    _all, unified_df, _parsed = dialog._build_partial_report_dataset([("R1", summary)])

    stats_cols = dialog._get_partial_report_stats_columns(unified_df)

    assert "Barnes Visits at Distance 3" in unified_df.columns  # it says "distance", but is Barnes
    assert not [c for c in stats_cols if c.startswith("Barnes ")]


def test_partial_excel_has_the_barnes_aggregate_sheets_only_for_barnes(tmp_path):
    dialog = _build_partial_report_dialog(tmp_path)
    barnes = _barnes_summary(tmp_path, "s1/4_Relatorio_a.xlsx")
    all_data, unified_df, _parsed = dialog._build_partial_report_dataset([("R1", barnes)])
    out = tmp_path / "partial.xlsx"

    dialog._write_partial_report_excel(out, all_data, unified_df)

    with pd.ExcelFile(out) as workbook:
        assert "barnes_learning_curves" in workbook.sheet_names
        assert "Dados Consolidados" in workbook.sheet_names


def test_partial_report_of_a_generic_block_has_no_barnes_content(tmp_path):
    dialog = _build_partial_report_dialog(tmp_path)
    document = _write_partial_word(tmp_path, dialog)

    headings = [
        p.text
        for p in document.paragraphs
        if p.style is not None and p.style.name.startswith("Heading")
    ]

    assert not [h for h in headings if "Barnes" in h]

    plain = tmp_path / "plain.xlsx"
    pd.DataFrame({"total_distance_cm": [10.0]}).to_excel(plain, index=False)
    all_data, unified_df, _parsed = dialog._build_partial_report_dataset([("1", plain)])
    out = tmp_path / "plain_partial.xlsx"
    dialog._write_partial_report_excel(out, all_data, unified_df)
    with pd.ExcelFile(out) as workbook:
        assert not [s for s in workbook.sheet_names if s.startswith("barnes_")]


# ---------------------------------------------------------------------------
# TASK-089 (S4): the Trial dimension in the block dialog, and bug B9
# ---------------------------------------------------------------------------

_TRIAL_PROJECT = {"trials_per_day": 3}


def _lab_block(tmp_path, *, trials: bool, subjects: int = 2, recorded=None):
    """A live block (Dia 1 x Controle) with real result folders, one per recorded session.

    ``recorded`` maps a subject to the trials recorded for it; without trials a subject
    has exactly one session. Every folder holds a summary workbook.
    """
    recorded = recorded if recorded is not None else {"1": [1, 2, 3], "2": [1, 2]}
    videos = []
    done = set()
    for subject, session_trials in recorded.items():
        for trial in session_trials if trials else [None]:
            parts = ["Grupo_Controle", "Dia_01", f"Sujeito_0{subject}"]
            if trial is not None:
                parts.append(f"Tentativa_{trial}")
            folder = tmp_path.joinpath(*parts)
            folder.mkdir(parents=True, exist_ok=True)
            pd.DataFrame({"total_distance_cm": [float(subject) * 10 + (trial or 0)]}).to_excel(
                folder / f"4_Relatorio_s{subject}_t{trial}.xlsx", index=False
            )
            entry: dict[str, Any] = {
                "path": f"C:/rec/s{subject}_t{trial}.mp4",
                "results_dir": str(folder),
                "metadata": {"group": "Controle", "day": "Dia_1", "subject": subject},
            }
            if trial is not None:
                entry["metadata"]["trial"] = trial
                done.add((1, "Controle", subject, trial))
            videos.append(entry)
    project_data: dict = {"batches": [{"videos": videos}], "recording_duration_s": 300.0}
    if trials:
        project_data.update(_TRIAL_PROJECT)
    dialog = cast(Any, BlockDetailDialog.__new__(BlockDetailDialog))
    dialog.day_num = 1
    dialog.group_name = "Controle"
    dialog.subjects_per_group = subjects
    dialog.completed_trials = done
    dialog.completed_sessions = {
        (1, "Controle", subject)
        for subject, got in recorded.items()
        if (len(got) >= 3 or not trials)
    }
    dialog._camera_index_override = None
    dialog._camera_friendly_name_override = None
    dialog.destroy = MagicMock()
    dialog.project_manager = SimpleNamespace(project_data=project_data, project_path=str(tmp_path))
    return cast(BlockDetailDialog, dialog)


def _started(dialog) -> MagicMock:
    coordinator = MagicMock()
    coordinator.start_live_project_session.return_value = True
    coordinator.live_calibration_coordinator = SimpleNamespace(pending_zone_confirmation=False)
    coordinator.last_start_outcome = LiveStartOutcome.STARTED
    cast(Any, dialog).session_coordinator = coordinator
    return coordinator


def test_b9_every_session_of_a_subject_is_listed_not_only_the_first(tmp_path):
    dialog = _lab_block(tmp_path, trials=False)
    second = tmp_path / "Grupo_Controle" / "Dia_01" / "Sujeito_01" / "retake"
    second.mkdir(parents=True)
    dialog.project_manager.project_data["batches"][0]["videos"].append(
        {
            "path": "C:/rec/s1_again.mp4",
            "results_dir": str(second),
            "metadata": {"group": "Controle", "day": "Dia_1", "subject": "1"},
        }
    )

    folders = dialog._session_folders_for_subject("1")

    assert [folder.name for _trial, folder in folders] == ["Sujeito_01", "retake"]
    assert {trial for trial, _folder in folders} == {None}
    # the folder to OPEN is still the first one, as before
    assert dialog._results_dir_for_subject("1") == folders[0][1]


def test_one_folder_registered_by_two_entries_is_listed_once(tmp_path):
    dialog = _lab_block(tmp_path, trials=False)
    videos = dialog.project_manager.project_data["batches"][0]["videos"]
    videos.append(dict(videos[0], path="C:/rec/duplicate.mp4"))

    assert len(dialog._session_folders_for_subject("1")) == 1


def test_a_folder_that_does_not_exist_is_not_listed(tmp_path):
    dialog = _lab_block(tmp_path, trials=False)
    dialog.project_manager.project_data["batches"][0]["videos"][0]["results_dir"] = str(
        tmp_path / "gone"
    )

    assert dialog._session_folders_for_subject("1") == []
    assert dialog._results_dir_for_subject("1") is None


def test_the_sessions_of_a_subject_come_with_their_trial_in_numeric_order(tmp_path):
    dialog = _lab_block(tmp_path, trials=True, recorded={"1": [3, 1, 2]})

    folders = dialog._session_folders_for_subject("1")

    assert [(trial, folder.name) for trial, folder in folders] == [
        (1, "Tentativa_1"),
        (2, "Tentativa_2"),
        (3, "Tentativa_3"),
    ]


def test_a_session_without_a_stored_trial_takes_it_from_its_folder(tmp_path):
    folder = tmp_path / "Sujeito_01" / "Tentativa_2"
    folder.mkdir(parents=True)

    trial = BlockDetailDialog._trial_of_session({"path": "x.mp4"}, folder, dict(_TRIAL_PROJECT))

    assert trial == 2  # not the default 1


def test_a_stored_trial_beats_the_folder_and_without_either_it_is_one(tmp_path):
    folder = tmp_path / "Tentativa_2"
    folder.mkdir()
    bare = tmp_path / "live_session"
    bare.mkdir()

    assert (
        BlockDetailDialog._trial_of_session(
            {"metadata": {"trial": 3}}, folder, dict(_TRIAL_PROJECT)
        )
        == 3
    )
    assert BlockDetailDialog._trial_of_session({}, bare, dict(_TRIAL_PROJECT)) == 1


def test_the_partial_report_reads_every_trial_of_every_subject(tmp_path):
    dialog = _lab_block(tmp_path, trials=True)

    files = dialog._collect_partial_report_summary_files(["1", "2"])

    assert [(subject, trial) for subject, _path, trial in files] == [
        ("1", 1),
        ("1", 2),
        ("1", 3),
        ("2", 1),
        ("2", 2),
    ]
    assert [path.name for _subject, path, _trial in files] == [
        f"4_Relatorio_s{subject}_t{trial}.xlsx"
        for subject, trial in [("1", 1), ("1", 2), ("1", 3), ("2", 1), ("2", 2)]
    ]


def test_without_trials_a_subject_with_two_videos_contributes_both(tmp_path):
    dialog = _lab_block(tmp_path, trials=False)
    second = tmp_path / "second_take"
    second.mkdir()
    pd.DataFrame({"total_distance_cm": [99.0]}).to_excel(
        second / "4_Relatorio_again.xlsx", index=False
    )
    dialog.project_manager.project_data["batches"][0]["videos"].append(
        {
            "path": "C:/rec/s1_again.mp4",
            "results_dir": str(second),
            "metadata": {"group": "Controle", "day": "Dia_1", "subject": "1"},
        }
    )

    files = dialog._collect_partial_report_summary_files(["1"])

    assert [(item[0], item[1].name) for item in files] == [
        ("1", "4_Relatorio_s1_tNone.xlsx"),
        ("1", "4_Relatorio_again.xlsx"),
    ]
    assert all(len(item) == 2 for item in files)  # no trial in the tuple without trials


def test_a_subject_with_no_registered_folder_falls_back_to_the_legacy_lookup(tmp_path):
    dialog = _lab_block(tmp_path, trials=False)
    dialog.project_manager.project_data["batches"] = []
    legacy = tmp_path / "day1_Controle_1_20260101_101500"
    legacy.mkdir()
    pd.DataFrame({"total_distance_cm": [1.0]}).to_excel(
        legacy / "4_Relatorio_old.xlsx", index=False
    )

    files = dialog._collect_partial_report_summary_files(["1"])

    assert [(item[0], item[1].name) for item in files] == [("1", "4_Relatorio_old.xlsx")]


def test_the_dataset_gets_a_trial_column_only_when_the_sessions_have_one(tmp_path):
    (tmp_path / "t").mkdir()
    with_trials = _lab_block(tmp_path / "t", trials=True)
    files = with_trials._collect_partial_report_summary_files(["1", "2"])

    _all, unified, parsed = with_trials._build_partial_report_dataset(files)

    assert list(unified["trial"]) == [1, 2, 3, 1, 2]
    assert list(unified["animal"]) == ["1", "1", "1", "2", "2"]
    assert parsed == files

    (tmp_path / "n").mkdir()
    without = _lab_block(tmp_path / "n", trials=False)
    _all, unified, _parsed = without._build_partial_report_dataset(
        without._collect_partial_report_summary_files(["1", "2"])
    )
    assert "trial" not in unified.columns


def test_the_word_report_lists_each_session_with_its_trial(tmp_path):
    dialog = _lab_block(tmp_path, trials=True)
    files = dialog._collect_partial_report_summary_files(["1", "2"])
    all_data, unified, parsed = dialog._build_partial_report_dataset(files)
    out = tmp_path / "partial.docx"

    dialog._write_partial_report_word(out, "partial.xlsx", parsed, all_data, unified)

    rows = Document(out).tables[0].rows
    assert [cell.text for cell in rows[0].cells][-1] == "Trial"
    assert [(row.cells[0].text, row.cells[-1].text) for row in rows[1:]] == [
        ("1", "1"),
        ("1", "2"),
        ("1", "3"),
        ("2", "1"),
        ("2", "2"),
    ]


def test_the_word_report_without_trials_has_no_trial_column(tmp_path):
    dialog = _lab_block(tmp_path, trials=False)
    files = dialog._collect_partial_report_summary_files(["1", "2"])
    all_data, unified, parsed = dialog._build_partial_report_dataset(files)
    out = tmp_path / "partial.docx"

    dialog._write_partial_report_word(out, "partial.xlsx", parsed, all_data, unified)

    assert len(Document(out).tables[0].rows[0].cells) == 2


def test_repeated_sessions_are_those_with_no_trial_to_tell_them_apart(tmp_path):
    # two sessions of one TRIAL are not a repetition any more: the most recent replaces
    # the earlier one before the report is written
    parsed = [
        ("1", tmp_path / "a.xlsx", 1),
        ("1", tmp_path / "b.xlsx", 1),
        ("2", tmp_path / "c.xlsx", 1),
    ]

    assert BlockDetailDialog._subjects_with_repeated_sessions(parsed) == []
    # one session per trial is the design, not a repetition
    assert (
        BlockDetailDialog._subjects_with_repeated_sessions(
            [("1", tmp_path / "a.xlsx", 1), ("1", tmp_path / "b.xlsx", 2)]
        )
        == []
    )
    # without trials, two sessions of an animal are a repetition
    assert BlockDetailDialog._subjects_with_repeated_sessions(
        [("3", tmp_path / "a.xlsx"), ("3", tmp_path / "b.xlsx")]
    ) == ["3"]


def test_the_word_report_carries_the_repetition_note(tmp_path):
    dialog = _lab_block(tmp_path, trials=False)
    second = tmp_path / "again"
    second.mkdir()
    pd.DataFrame({"total_distance_cm": [5.0]}).to_excel(second / "4_Relatorio_x.xlsx", index=False)
    dialog.project_manager.project_data["batches"][0]["videos"].append(
        {
            "path": "C:/rec/again.mp4",
            "results_dir": str(second),
            "metadata": {"group": "Controle", "day": "Dia_1", "subject": "1"},
        }
    )
    files = dialog._collect_partial_report_summary_files(["1", "2"])
    all_data, unified, parsed = dialog._build_partial_report_dataset(files)
    out = tmp_path / "partial.docx"

    dialog._write_partial_report_word(out, "partial.xlsx", parsed, all_data, unified)

    notes = [p.text for p in Document(out).paragraphs if "more than one session" in p.text]
    assert len(notes) == 1 and "1" in notes[0]


def test_a_subject_with_only_some_trials_still_enters_the_partial_report(tmp_path):
    dialog = _lab_block(tmp_path, trials=True, subjects=3)

    assert dialog._get_completed_subjects_for_partial_report() == ["1", "2"]  # 3 has none


def test_without_trials_only_completed_subjects_enter_the_partial_report(tmp_path):
    dialog = _lab_block(tmp_path, trials=False, subjects=3, recorded={"1": [1]})

    assert dialog._get_completed_subjects_for_partial_report() == ["1"]


def test_the_next_trial_is_the_first_one_not_yet_recorded(tmp_path):
    dialog = _lab_block(tmp_path, trials=True, subjects=3)

    assert dialog._next_trial_for("1") is None  # 3 of 3 done
    assert dialog._next_trial_for("2") == 3
    assert dialog._next_trial_for("3") == 1
    assert dialog._subject_trials_done("2") == {1, 2}


def test_a_gap_in_the_recorded_trials_is_filled_first(tmp_path):
    dialog = _lab_block(tmp_path, trials=True, recorded={"1": [1, 3]})

    assert dialog._next_trial_for("1") == 2


def test_start_session_does_not_send_a_trial_the_coordinator_cannot_take(tmp_path):
    """Every keyword the dialog sends is one the live start path accepts (S5: ``trial``)."""
    import inspect

    from zebtrack.coordinators.live_camera_session_coordinator import (
        LiveCameraSessionCoordinator,
    )

    dialog = _lab_block(tmp_path, trials=True, subjects=3)
    coordinator = _started(dialog)

    with patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox.showerror"):
        dialog.start_session("2")

    sent = set(coordinator.start_live_project_session.call_args.kwargs)
    accepted = set(
        inspect.signature(LiveCameraSessionCoordinator.start_live_project_session).parameters
    )
    assert sent <= accepted
    assert coordinator.start_live_project_session.call_args.kwargs["trial"] == 3


def test_start_session_without_trials_has_no_trial_argument(tmp_path):
    dialog = _lab_block(tmp_path, trials=False, subjects=3)
    coordinator = _started(dialog)

    with patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox.showerror"):
        dialog.start_session("2")

    assert "trial" not in coordinator.start_live_project_session.call_args.kwargs


def test_a_dialog_built_before_trials_existed_reads_as_no_trials(tmp_path):
    dialog = _lab_block(tmp_path, trials=False)
    del dialog.completed_trials

    assert dialog._subject_trials_done("1") == set()
    assert dialog._next_trial_for("1") is None


def test_view_results_opens_the_subject_folder_not_one_trial(tmp_path):
    dialog = _lab_block(tmp_path, trials=True)

    with patch("zebtrack.utils.os_opener.open_path") as opener:
        dialog.view_results("1")

    opener.assert_called_once_with(tmp_path / "Grupo_Controle" / "Dia_01" / "Sujeito_01")


def test_view_results_without_trials_opens_the_session_folder(tmp_path):
    dialog = _lab_block(tmp_path, trials=False)

    with patch("zebtrack.utils.os_opener.open_path") as opener:
        dialog.view_results("1")

    opener.assert_called_once_with(tmp_path / "Grupo_Controle" / "Dia_01" / "Sujeito_01")


def _word_text(path) -> str:
    return "\n".join(p.text for p in Document(path).paragraphs)


def _barnes_block_with_a_repeated_animal(tmp_path):
    dialog = _build_partial_report_dialog(tmp_path)
    files = [
        ("R1", _barnes_summary(tmp_path, "s1/4_Relatorio_a.xlsx", encounter=20.0)),
        ("R1", _barnes_summary(tmp_path, "s1b/4_Relatorio_a2.xlsx", encounter=40.0)),
        ("R2", _barnes_summary(tmp_path, "s2/4_Relatorio_b.xlsx", encounter=60.0)),
    ]
    all_data, unified_df, parsed = dialog._build_partial_report_dataset(files)
    out = tmp_path / "partial.docx"
    dialog._write_partial_report_word(out, "partial.xlsx", parsed, all_data, unified_df)
    return unified_df, out


def test_a_barnes_block_counts_a_repeated_animal_once_per_session_and_says_so(tmp_path):
    from zebtrack.analysis.reporters.barnes_aggregates import learning_curves

    unified_df, out = _barnes_block_with_a_repeated_animal(tmp_path)

    # What the Barnes sections really do: one observation per session, not per animal.
    from zebtrack.analysis.reporters.barnes_aggregates import to_internal_columns

    curves = learning_curves(to_internal_columns(unified_df), group_col="grupo", day_col="dia")
    latency = curves[curves["metric"] == "encounter_latency_s"]
    # Metrics v2 (TASK-089 S6): n is the number of animals; the three sessions stay as trials.
    assert latency["n"].tolist() == [2]
    assert latency["n_trials"].tolist() == [3]

    text = _word_text(out)
    assert "R1" in text and "more than one session and no trial to tell them apart" in text
    # Metrics v2 (TASK-089 S6, Part C): the Barnes aggregates average each animal's
    # sessions first, so the note says n counts animals, never that sessions weigh more.
    assert "so n counts animals" in text
    assert "average each animal's sessions first" in text
    assert "separate observation" not in text
    assert "summary table averages them per animal" in text


def test_a_generic_block_note_does_not_talk_about_barnes(tmp_path):
    dialog = _lab_block(tmp_path, trials=False)
    second = tmp_path / "again"
    second.mkdir()
    pd.DataFrame({"total_distance_cm": [5.0]}).to_excel(second / "4_Relatorio_x.xlsx", index=False)
    dialog.project_manager.project_data["batches"][0]["videos"].append(
        {
            "path": "C:/rec/again.mp4",
            "results_dir": str(second),
            "metadata": {"group": "Controle", "day": "Dia_1", "subject": "1"},
        }
    )
    files = dialog._collect_partial_report_summary_files(["1", "2"])
    all_data, unified, parsed = dialog._build_partial_report_dataset(files)
    out = tmp_path / "partial.docx"

    dialog._write_partial_report_word(out, "partial.xlsx", parsed, all_data, unified)

    text = _word_text(out)
    assert "more than one session and no trial to tell them apart" in text
    assert "summary table averages them per animal" in text
    assert "Barnes" not in text


def _word_of(dialog, tmp_path):
    files = dialog._collect_partial_report_summary_files(
        dialog._get_completed_subjects_for_partial_report()
    )
    all_data, unified, parsed = dialog._build_partial_report_dataset(files)
    out = tmp_path / "partial.docx"
    dialog._write_partial_report_word(out, "partial.xlsx", parsed, all_data, unified)
    return _word_text(out)


def test_the_report_names_the_animals_that_are_missing_trials(tmp_path):
    dialog = _lab_block(tmp_path, trials=True, subjects=3, recorded={"1": [1, 2, 3], "2": [1, 2]})

    text = _word_of(dialog, tmp_path)

    note = next(line for line in text.splitlines() if "have not recorded every trial" in line)
    assert "2 (2 of 3)" in note
    assert "1 (" not in note  # the complete animal is not named


def test_a_block_with_every_trial_recorded_has_no_incomplete_note(tmp_path):
    dialog = _lab_block(
        tmp_path, trials=True, subjects=2, recorded={"1": [1, 2, 3], "2": [1, 2, 3]}
    )

    assert "have not recorded every trial" not in _word_of(dialog, tmp_path)


def test_a_block_without_trials_has_no_incomplete_note(tmp_path):
    dialog = _lab_block(tmp_path, trials=False, subjects=2)

    assert "have not recorded every trial" not in _word_of(dialog, tmp_path)


def test_missing_trials_are_counted_by_distinct_trial_not_by_session(tmp_path):
    parsed = [("2", tmp_path / "a.xlsx", 1), ("2", tmp_path / "b.xlsx", 1)]  # trial 1 twice

    assert BlockDetailDialog._subjects_missing_trials(parsed, 3) == [("2", 1)]
    assert BlockDetailDialog._subjects_missing_trials(parsed, None) == []
    assert BlockDetailDialog._subjects_missing_trials([("2", tmp_path / "a.xlsx")], 3) == []


# ---------------------------------------------------------------------------
# TASK-089 (S4, user decision): a trial recorded twice keeps its MOST RECENT video
# ---------------------------------------------------------------------------


def _stamp_video(tmp_path, entry: dict, at: float) -> None:
    """Give ``entry`` a real video file whose modification time is ``at`` (its recency)."""
    import os

    video = tmp_path / "rec" / (entry["path"].rsplit("/", 1)[-1])
    video.parent.mkdir(exist_ok=True)
    video.write_bytes(b"x")
    os.utime(video, (at, at))
    entry["path"] = str(video)


def _lab_block_with_a_retake(tmp_path, *, retake_is_newer: bool = True, retake_rows: int = 1):
    """Subject 1 has trials 1-3; trial 2 was recorded AGAIN (distance 999) in ``retake``."""
    dialog = _lab_block(tmp_path, trials=True, subjects=2, recorded={"1": [1, 2, 3], "2": [1]})
    videos = dialog.project_manager.project_data["batches"][0]["videos"]
    original = next(v for v in videos if v["path"].endswith("s1_tNone.mp4".replace("None", "2")))
    folder = tmp_path / "Grupo_Controle" / "Dia_01" / "Sujeito_01" / "Tentativa_2_retake"
    folder.mkdir(parents=True)
    pd.DataFrame({"total_distance_cm": [999.0] * retake_rows}).to_excel(
        folder / "4_Relatorio_retake.xlsx", index=False
    )
    retake = {
        "path": "C:/rec/s1_retake.mp4",
        "results_dir": str(folder),
        "metadata": {"group": "Controle", "day": "Dia_1", "subject": "1", "trial": 2},
    }
    videos.append(retake)
    _stamp_video(tmp_path, original, 2_000_000_000.0 if not retake_is_newer else 1_000_000_000.0)
    _stamp_video(tmp_path, retake, 1_000_000_000.0 if not retake_is_newer else 2_000_000_000.0)
    return dialog, original, retake


def _built(dialog):
    files = dialog._collect_partial_report_summary_files(
        dialog._get_completed_subjects_for_partial_report()
    )
    return dialog._build_partial_report_dataset(files)


def test_a_retaken_trial_keeps_only_its_most_recent_video(tmp_path):
    dialog, original, retake = _lab_block_with_a_retake(tmp_path)

    _all, unified, _parsed = _built(dialog)

    replaced = unified[unified["superseded_by"].notna() & (unified["superseded_by"] != "")]
    assert list(replaced["total_distance_cm"]) == [12.0]  # the ORIGINAL trial 2 of subject 1
    assert set(replaced["superseded_by"]) == {"s1_retake.mp4"}
    assert unified["total_distance_cm"].tolist().count(999.0) == 1  # the retake is not replaced
    assert len(unified) == 5  # recorded, never deleted


def test_the_most_recent_video_wins_whatever_the_listing_order(tmp_path):
    dialog, original, retake = _lab_block_with_a_retake(tmp_path, retake_is_newer=False)

    _all, unified, _parsed = _built(dialog)

    replaced = unified[unified["superseded_by"].notna() & (unified["superseded_by"] != "")]
    assert list(replaced["total_distance_cm"]) == [999.0]  # the retake is the OLDER one now
    assert set(replaced["superseded_by"]) == {"s1_t2.mp4"}


def test_the_replaced_video_enters_no_statistic_of_the_excel_report(tmp_path):
    dialog, _original, _retake = _lab_block_with_a_retake(tmp_path)
    all_data, unified, _parsed = _built(dialog)
    out = tmp_path / "partial.xlsx"

    dialog._write_partial_report_excel(out, all_data, unified)

    with pd.ExcelFile(out) as workbook:
        per_animal = workbook.parse("Resumo por Animal", index_col=0)
        consolidated = workbook.parse("Dados Consolidados")
        notes = workbook.parse("Notas")
    # subject 1: trials 1 (11), 2 (retake 999), 3 (13) -> the replaced 12 is not averaged in
    assert per_animal.loc[1, "total_distance_cm"] == (11.0 + 999.0 + 13.0) / 3
    assert len(consolidated) == 5 and "superseded_by" in consolidated.columns
    assert "superseded_by" in set(notes["subject"].astype(str))  # the rule is in the workbook
    assert notes["note"].astype(str).str.contains("s1_t2.mp4").any()
    # the rule is the one of THIS workbook (its sheet is "consolidated spreadsheet")
    assert notes["note"].astype(str).str.contains("consolidated spreadsheet").any()


def test_a_retake_that_produced_no_rows_replaces_nothing(tmp_path):
    dialog, _original, _retake = _lab_block_with_a_retake(tmp_path, retake_rows=0)

    _all, unified, _parsed = _built(dialog)

    assert not (unified["superseded_by"].fillna("") != "").any()
    assert 12.0 in unified["total_distance_cm"].tolist()


def test_without_trials_nothing_is_replaced_and_no_column_appears(tmp_path):
    dialog = _lab_block(tmp_path, trials=False)
    second = tmp_path / "again"
    second.mkdir()
    pd.DataFrame({"total_distance_cm": [5.0]}).to_excel(second / "4_Relatorio_x.xlsx", index=False)
    dialog.project_manager.project_data["batches"][0]["videos"].append(
        {
            "path": "C:/rec/again.mp4",
            "results_dir": str(second),
            "metadata": {"group": "Controle", "day": "Dia_1", "subject": "1"},
        }
    )

    _all, unified, _parsed = _built(dialog)

    assert "superseded_by" not in unified.columns
    assert len(unified) == 3  # both sessions of animal 1, as before


def test_the_word_report_names_each_replaced_video_and_its_replacement(tmp_path):
    dialog, _original, _retake = _lab_block_with_a_retake(tmp_path)
    all_data, unified, parsed = _built(dialog)
    out = tmp_path / "partial.docx"

    dialog._write_partial_report_word(out, "partial.xlsx", parsed, all_data, unified)

    text = _word_text(out)
    assert "s1_t2.mp4 was replaced by the more recent s1_retake.mp4" in text
    assert "MOST RECENT" in text
    # the old repetition note must not claim every session is included
    assert "Every session is included" not in text
    table = Document(out).tables[0]
    marked = [
        [cell.text for cell in row.cells] for row in table.rows[1:] if "s1_t2" in row.cells[1].text
    ]
    assert marked and "s1_retake.mp4" in marked[0][-1]


def test_the_partial_report_warns_before_it_replaces_a_video(tmp_path):
    dialog, _original, _retake = _lab_block_with_a_retake(tmp_path)
    dialog.winfo_exists = MagicMock(return_value=True)
    dialog._publish_project_views_refresh = MagicMock()
    dialog._notify_partial_report_success = MagicMock()
    dialog._prompt_open_partial_report_files = MagicMock()

    with patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox.showwarning") as warn:
        dialog.generate_partial_report()

    assert warn.call_count == 1
    title, message = warn.call_args.args
    assert title == "Trials recorded more than once"
    assert "s1_t2.mp4" in message and "s1_retake.mp4" in message


def test_a_block_without_a_retake_shows_no_replacement_warning(tmp_path):
    dialog = _lab_block(tmp_path, trials=True)
    dialog._publish_project_views_refresh = MagicMock()
    dialog._notify_partial_report_success = MagicMock()
    dialog._prompt_open_partial_report_files = MagicMock()

    with patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox.showwarning") as warn:
        dialog.generate_partial_report()

    warn.assert_not_called()


def test_a_barnes_block_counts_a_retaken_trial_once(tmp_path):
    from zebtrack.analysis.reporters.barnes_aggregates import learning_curves, to_internal_columns

    dialog, _original, _retake = _lab_block_with_a_retake(tmp_path)
    for subject, trial in [(1, 1), (1, 2), (1, 3), (2, 1)]:
        _barnes_summary(
            tmp_path,
            f"Grupo_Controle/Dia_01/Sujeito_0{subject}/Tentativa_{trial}/"
            f"4_Relatorio_s{subject}_t{trial}.xlsx",
            encounter=10.0 * trial,
        )
    _barnes_summary(
        tmp_path,
        "Grupo_Controle/Dia_01/Sujeito_01/Tentativa_2_retake/4_Relatorio_retake.xlsx",
        encounter=99.0,
    )
    all_data, unified, parsed = _built(dialog)
    out = tmp_path / "partial.xlsx"

    dialog._write_partial_report_excel(out, all_data, unified)

    from zebtrack.analysis.reporters.trial_aggregates import drop_superseded

    curves = learning_curves(
        to_internal_columns(drop_superseded(unified)), group_col="grupo", day_col="dia"
    )
    latency = curves[curves["metric"] == "encounter_latency_s"]
    assert latency["n_trials"].tolist() == [4]  # not 5: the retake replaced trial 2
    assert latency["n"].tolist() == [2]  # two animals
    with pd.ExcelFile(out) as workbook:
        sheet = next(name for name in workbook.sheet_names if "learning" in name.lower())
        counted = workbook.parse(sheet)
    assert 5 not in counted.select_dtypes("number").to_numpy().tolist()


def test_the_repetition_note_now_only_covers_sessions_with_no_trial_to_tell_them_apart(tmp_path):
    _unified_df, out = _barnes_block_with_a_repeated_animal(tmp_path)

    text = _word_text(out)

    assert "no trial to tell them apart" in text
    assert "in the same trial" not in text


def test_the_word_summary_table_does_not_average_the_replaced_video(tmp_path):
    dialog, _original, _retake = _lab_block_with_a_retake(tmp_path)
    all_data, unified, parsed = _built(dialog)
    out = tmp_path / "partial.docx"

    dialog._write_partial_report_word(out, "partial.xlsx", parsed, all_data, unified)

    cells = [c.text for table in Document(out).tables for row in table.rows for c in row.cells]
    # animal 1: (11 + 999 + 13) / 3 = 341; with the replaced 12 it would be 258.75
    assert "341" in cells
    assert "258.75" not in cells


# ---------------------------------------------------------------------------
# TASK-089 (S4): the block report carries S3's aggregation levels
# ---------------------------------------------------------------------------

_LEVEL_SHEETS = {"animal_day", "group_day_trial", "group_day", "learning_curve", "wide_by_animal"}


def _excel_of(dialog, tmp_path):
    all_data, unified, _parsed = _built(dialog)
    out = tmp_path / "partial.xlsx"
    dialog._write_partial_report_excel(out, all_data, unified)
    return out


def test_the_excel_report_of_a_trials_block_has_every_aggregation_level(tmp_path):
    dialog = _lab_block(tmp_path, trials=True)

    with pd.ExcelFile(_excel_of(dialog, tmp_path)) as workbook:
        assert _LEVEL_SHEETS <= set(workbook.sheet_names)
        per_animal_day = workbook.parse("animal_day")
        group_day_trial = workbook.parse("group_day_trial")

    # identity columns keep the dialog's own names: grupo, animal, dia
    assert {"grupo", "animal", "dia", "n_trials", "total_distance_cm"} <= set(
        per_animal_day.columns
    )
    assert dict(zip(per_animal_day["animal"], per_animal_day["n_trials"], strict=True)) == {
        1: 3,
        2: 2,
    }
    assert dict(
        zip(per_animal_day["animal"], per_animal_day["total_distance_cm"], strict=True)
    ) == {
        1: 12.0,  # (11 + 12 + 13) / 3
        2: 21.5,
    }
    assert sorted(group_day_trial["trial"]) == [1, 2, 3]


def test_a_retaken_trial_is_one_trial_of_the_aggregation_levels(tmp_path):
    dialog, _original, _retake = _lab_block_with_a_retake(tmp_path)

    with pd.ExcelFile(_excel_of(dialog, tmp_path)) as workbook:
        per_animal_day = workbook.parse("animal_day")

    first = per_animal_day[per_animal_day["animal"] == 1].iloc[0]
    assert first["n_trials"] == 3  # not 4: the replaced video is out
    assert first["total_distance_cm"] == (11.0 + 999.0 + 13.0) / 3


def test_the_excel_report_without_trials_has_no_aggregation_sheet(tmp_path):
    dialog = _lab_block(tmp_path, trials=False)

    with pd.ExcelFile(_excel_of(dialog, tmp_path)) as workbook:
        assert not _LEVEL_SHEETS & set(workbook.sheet_names)
        assert "Notas" not in workbook.sheet_names


def test_only_the_levels_the_project_enabled_are_written(tmp_path):
    from zebtrack.analysis.aggregation_policy import AGGREGATION_KEY, AGGREGATION_VERSION

    dialog = _lab_block(tmp_path, trials=True)
    dialog.project_manager.project_data[AGGREGATION_KEY] = {
        "version": AGGREGATION_VERSION,
        "levels": {
            "per_animal_day": False,
            "group_day_trial": False,
            "learning_curve": False,
            "wide": False,
        },
    }

    with pd.ExcelFile(_excel_of(dialog, tmp_path)) as workbook:
        assert _LEVEL_SHEETS & set(workbook.sheet_names) == {"group_day"}


def test_the_notes_sheet_says_what_each_level_is(tmp_path):
    dialog = _lab_block(tmp_path, trials=True)

    with pd.ExcelFile(_excel_of(dialog, tmp_path)) as workbook:
        notes = workbook.parse("Notas")

    rows = notes[notes["scope"] == "aggregation"]
    assert {"animal_day", "group_day_trial", "group_day"} <= set(rows["subject"].astype(str))


def test_the_word_report_of_a_trials_block_has_the_levels_section(tmp_path):
    dialog = _lab_block(tmp_path, trials=True)
    all_data, unified, parsed = _built(dialog)
    out = tmp_path / "partial.docx"

    dialog._write_partial_report_word(out, "partial.xlsx", parsed, all_data, unified)

    headings = [
        p.text
        for p in Document(out).paragraphs
        if p.style is not None and p.style.name.startswith("Heading")
    ]
    assert "Trials: aggregation levels" in headings
    assert "Per animal and day (animal_day)" in headings


def test_the_word_report_without_trials_has_no_levels_section(tmp_path):
    dialog = _lab_block(tmp_path, trials=False)
    all_data, unified, parsed = _built(dialog)
    out = tmp_path / "partial.docx"

    dialog._write_partial_report_word(out, "partial.xlsx", parsed, all_data, unified)

    assert "aggregation levels" not in _word_text(out)


def _unresolved_duplicate_frame(dialog):
    """Two videos of one cell that reach the report unmarked (nothing replaced them)."""
    all_data, unified, parsed = _built(_lab_block_with_a_retake_unmarked(dialog))
    return all_data, unified, parsed


def _lab_block_with_a_retake_unmarked(dialog):
    # No ``recorded_at`` means no entry resolves: patch the candidate lookup so neither
    # video is a candidate and the duplicate is NOT resolved by ``latest_per_cell``.
    dialog._session_candidate = lambda *args, **kwargs: None
    return dialog


def test_an_unresolved_duplicate_loses_the_levels_never_the_report(tmp_path):
    dialog, _original, _retake = _lab_block_with_a_retake(tmp_path)
    all_data, unified, parsed = _unresolved_duplicate_frame(dialog)
    xlsx, docx = tmp_path / "partial.xlsx", tmp_path / "partial.docx"

    dialog._write_partial_report_excel(xlsx, all_data, unified)
    dialog._write_partial_report_word(docx, "partial.xlsx", parsed, all_data, unified)

    with pd.ExcelFile(xlsx) as workbook:
        assert not _LEVEL_SHEETS & set(workbook.sheet_names)
        assert "Dados Consolidados" in workbook.sheet_names
        notes = workbook.parse("Notas")
    assert notes["note"].astype(str).str.contains("Trial aggregation").any()
    assert "Trial aggregation:" in _word_text(docx)


def _count_notifications(dialog) -> tuple[Any, Any]:
    dialog.winfo_exists = MagicMock(return_value=True)
    dialog._publish_project_views_refresh = MagicMock()
    dialog._notify_partial_report_success = MagicMock()
    dialog._prompt_open_partial_report_files = MagicMock()
    return dialog._notify_partial_report_success, dialog._publish_project_views_refresh


def test_the_word_report_counts_only_the_sessions_it_kept(tmp_path):
    dialog, _original, _retake = _lab_block_with_a_retake(tmp_path)

    text = _word_of(dialog, tmp_path)

    # Five sessions were recorded, one of them replaced by a more recent video.
    assert "Aggregated sessions: 4" in text
    assert "Sessions replaced by a more recent video: 1" in text


def test_a_block_without_a_retake_states_no_replaced_sessions(tmp_path):
    dialog = _lab_block(tmp_path, trials=True)

    text = _word_of(dialog, tmp_path)

    assert "Aggregated sessions: 5" in text
    assert "replaced by a more recent video" not in text


def test_the_partial_report_notification_counts_the_kept_sessions(tmp_path):
    dialog, _original, _retake = _lab_block_with_a_retake(tmp_path)
    notify, _refresh = _count_notifications(dialog)

    with patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox.showwarning"):
        dialog.generate_partial_report()

    assert notify.call_args.args[2] == 4


def _run_mark_batch_complete(dialog):
    """Run ``mark_batch_complete`` with its worker inline; return what each thread did.

    ``after`` callbacks are only collected, so what runs on the worker thread and what is
    deferred to the Tk thread stay distinguishable.
    """
    master = MagicMock()
    deferred: list[Any] = []
    master.after.side_effect = lambda _delay, callback: deferred.append(callback)
    dialog.master = master
    dialog.live_batch_coordinator = MagicMock()
    dialog.live_batch_coordinator.mark_block_complete.return_value = True
    dialog._publish_project_views_refresh = MagicMock()

    class _Inline:
        def __init__(self, target, **_kwargs):
            self._target = target

        def start(self):
            self._target()

    with (
        patch("zebtrack.ui.dialogs.block_detail_dialog.threading.Thread", _Inline),
        patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox") as box,
    ):
        box.askyesno.return_value = True
        dialog.mark_batch_complete()
        warned_on_worker = box.showwarning.call_count
        for callback in deferred:
            callback()
    return box, warned_on_worker


def test_marking_the_batch_complete_warns_about_replaced_videos_on_the_tk_thread(tmp_path):
    dialog, _original, _retake = _lab_block_with_a_retake(tmp_path)

    box, warned_on_worker = _run_mark_batch_complete(dialog)

    assert warned_on_worker == 0  # nothing touched Tk from the worker thread
    assert box.showwarning.call_count == 1
    title, message = box.showwarning.call_args.args
    assert title == "Trials recorded more than once"
    assert "s1_t2.mp4" in message and "s1_retake.mp4" in message
    assert box.showwarning.call_args.kwargs["parent"] is dialog.master


def test_marking_the_batch_complete_counts_only_the_kept_sessions(tmp_path):
    dialog, _original, _retake = _lab_block_with_a_retake(tmp_path)

    box, _warned = _run_mark_batch_complete(dialog)

    persisted = dialog.live_batch_coordinator.mark_block_complete.call_args.kwargs
    assert persisted["session_count"] == 4
    done = next(c for c in box.showinfo.call_args_list if c.args[0] == "Batch Complete")
    assert "🐟 4 aggregated sessions" in done.args[1]


def test_marking_a_block_without_a_retake_complete_shows_no_replacement_warning(tmp_path):
    dialog = _lab_block(tmp_path, trials=True)

    box, _warned = _run_mark_batch_complete(dialog)

    box.showwarning.assert_not_called()
    assert dialog.live_batch_coordinator.mark_block_complete.call_args.kwargs["session_count"] == 5


# ---------------------------------------------------------------------------
# TASK-089 (S5): Start Trial N and Redo trial
# ---------------------------------------------------------------------------


def _row_buttons(dialog, subject: str) -> dict[str, Any]:
    """Build ``subject``'s row with fake widgets; map each button's text to its command."""
    buttons: dict[str, Any] = {}

    def _button(*_args, text="", command=None, **_kwargs):
        buttons[text] = command
        return MagicMock()

    cast(Any, dialog)._project_has_polygon = False
    module = "zebtrack.ui.dialogs.block_detail_dialog"
    with (
        patch(f"{module}.Frame", MagicMock()),
        patch(f"{module}.Label", MagicMock()),
        patch(f"{module}.Button", side_effect=_button),
    ):
        dialog.create_subject_row(MagicMock(), subject)
    return buttons


def test_the_start_button_names_the_trial_it_records_and_sends_it(tmp_path):
    dialog = _lab_block(tmp_path, trials=True, subjects=3)
    coordinator = _started(dialog)

    buttons = _row_buttons(dialog, "2")

    assert "▶️ Start Trial 3" in buttons and "▶️ Start" not in buttons
    buttons["▶️ Start Trial 3"]()
    assert coordinator.start_live_project_session.call_args.kwargs["trial"] == 3


def test_a_subject_with_every_trial_recorded_has_no_start_button(tmp_path):
    dialog = _lab_block(tmp_path, trials=True, subjects=3)

    buttons = _row_buttons(dialog, "1")

    assert not [text for text in buttons if text.startswith("▶️")]
    assert "🔁 Redo trial…" in buttons


def test_redo_is_offered_only_once_a_trial_is_recorded(tmp_path):
    dialog = _lab_block(tmp_path, trials=True, subjects=3)

    assert "🔁 Redo trial…" in _row_buttons(dialog, "2")
    buttons = _row_buttons(dialog, "3")
    assert "🔁 Redo trial…" not in buttons
    assert "▶️ Start Trial 1" in buttons


def test_without_trials_the_row_keeps_the_plain_start_and_no_redo(tmp_path):
    dialog = _lab_block(tmp_path, trials=False, subjects=3)
    coordinator = _started(dialog)

    buttons = _row_buttons(dialog, "3")

    assert "▶️ Start" in buttons
    assert "🔁 Redo trial…" not in buttons
    buttons["▶️ Start"]()
    assert "trial" not in coordinator.start_live_project_session.call_args.kwargs


def test_an_explicit_trial_wins_over_the_suggested_one(tmp_path):
    dialog = _lab_block(tmp_path, trials=True, subjects=3)
    coordinator = _started(dialog)

    with patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox.showerror"):
        dialog.start_session("2", trial=1)

    assert coordinator.start_live_project_session.call_args.kwargs["trial"] == 1


def test_redo_trial_records_the_trial_the_user_picks(tmp_path):
    dialog = _lab_block(tmp_path, trials=True, subjects=3)
    coordinator = _started(dialog)

    with (
        patch(
            "zebtrack.ui.dialogs.block_detail_dialog.simpledialog.askinteger", return_value=2
        ) as ask,
        patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox.showerror"),
    ):
        dialog._redo_trial("1")

    kwargs = ask.call_args.kwargs
    assert (kwargs["minvalue"], kwargs["maxvalue"], kwargs["initialvalue"]) == (1, 3, 3)
    assert "1, 2, 3" in ask.call_args.args[1]
    assert coordinator.start_live_project_session.call_args.kwargs["trial"] == 2


def test_cancelling_redo_trial_starts_nothing(tmp_path):
    dialog = _lab_block(tmp_path, trials=True, subjects=3)
    coordinator = _started(dialog)

    with patch(
        "zebtrack.ui.dialogs.block_detail_dialog.simpledialog.askinteger", return_value=None
    ):
        dialog._redo_trial("1")

    coordinator.start_live_project_session.assert_not_called()


def _unreadable(dialog, *prefixes) -> None:
    """The dialog's scan, with the given ``(group, day, subject)`` prefixes unreadable."""
    cast(Any, dialog).trial_scan = live_trial.TrialScan(
        frozenset(dialog.completed_trials), readable=False, unknown_cells=frozenset(prefixes)
    )


def test_an_unreadable_folder_of_another_group_keeps_the_suggestion(tmp_path):
    """S5 review round 2, item 1: a locked Grupo_B/Dia_01 says nothing about Controle."""
    dialog = _lab_block(tmp_path, trials=True, subjects=3)
    _unreadable(dialog, ("B", 1), ("Controle", 2))

    buttons = _row_buttons(dialog, "2")

    assert "▶️ Start Trial 3" in buttons
    assert "🔁 Redo trial…" in buttons


def test_an_unreadable_cell_offers_redo_and_no_guessed_trial(tmp_path):
    """Round 2, item 2: the refusal points at "Redo trial…", so the row must show it,
    even for an animal with nothing readable recorded."""
    dialog = _lab_block(tmp_path, trials=True, subjects=3)
    _unreadable(dialog, ("Controle", 1, "03"))
    coordinator = _started(dialog)

    buttons = _row_buttons(dialog, "3")

    assert "🔁 Redo trial…" in buttons
    assert "▶️ Start" in buttons and "▶️ Start Trial 1" not in buttons
    with (
        patch(
            "zebtrack.ui.dialogs.block_detail_dialog.simpledialog.askinteger", return_value=2
        ) as ask,
        patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox.showerror"),
    ):
        buttons["🔁 Redo trial…"]()

    assert "Could not read" in ask.call_args.args[1]
    assert coordinator.start_live_project_session.call_args.kwargs["trial"] == 2


def test_an_unreadable_ancestor_makes_the_cell_unknown(tmp_path):
    dialog = _lab_block(tmp_path, trials=True, subjects=3)
    _unreadable(dialog, ("Controle",))

    assert dialog._next_trial_for("2") is None
    assert "🔁 Redo trial…" in _row_buttons(dialog, "3")


def test_redo_trial_without_trials_asks_nothing(tmp_path):
    dialog = _lab_block(tmp_path, trials=False, subjects=3)
    coordinator = _started(dialog)

    with patch("zebtrack.ui.dialogs.block_detail_dialog.simpledialog.askinteger") as ask:
        dialog._redo_trial("1")

    ask.assert_not_called()
    coordinator.start_live_project_session.assert_not_called()


def test_start_session_shows_no_error_when_a_complete_trial_cell_was_refused():
    """The coordinator already showed "Every trial is recorded"; no second popup."""
    dialog, session_coordinator = _build_dialog(
        start_session_return=False, pending_zone_confirmation=False
    )
    session_coordinator.last_start_outcome = LiveStartOutcome.REFUSED_SHOWN

    with patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox.showerror") as mock_error:
        dialog.start_session("1")

    mock_error.assert_not_called()


def test_start_session_reports_a_silent_failure_despite_stale_pending_zones():
    """Round 1, item 4: zones still pending from an EARLIER start explain nothing."""
    dialog, session_coordinator = _build_dialog(
        start_session_return=False, pending_zone_confirmation=False
    )
    session_coordinator.live_calibration_coordinator.pending_zone_confirmation = True
    session_coordinator.last_start_outcome = LiveStartOutcome.FAILED_SILENT

    with patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox.showerror") as mock_error:
        dialog.start_session("1")

    mock_error.assert_called_once()


def test_an_unreadable_scan_sends_no_guessed_trial():
    """Round 1, item 1: with an unreadable folder the dialog suggests nothing; the
    coordinator refuses with its own message instead of recording "Trial 1"."""
    dialog, session_coordinator = _build_dialog(
        start_session_return=False, pending_zone_confirmation=False
    )
    dialog.project_manager.project_data["trials_per_day"] = 3
    dialog.trial_scan = live_trial.TrialScan(frozenset(), readable=False)
    dialog.completed_trials = set()
    session_coordinator.last_start_outcome = LiveStartOutcome.REFUSED_SHOWN

    assert dialog._next_trial_for("1") is None
    with patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox.showerror") as mock_error:
        dialog.start_session("1")

    assert "trial" not in session_coordinator.start_live_project_session.call_args.kwargs
    mock_error.assert_not_called()


def test_a_trial_being_recorded_counts_for_the_next_suggestion():
    """Round 1, item 10: the block dialog reads the same scan as the coordinator."""
    dialog, _ = _build_dialog(start_session_return=True, pending_zone_confirmation=False)
    dialog.project_manager.project_data["trials_per_day"] = 3
    dialog.completed_trials = {(1, "Controle", "01", 1), ("Dia_1", "Controle", 1, 2)}
    dialog.trial_scan = live_trial.TrialScan(frozenset(dialog.completed_trials))

    assert dialog._subject_trials_done("1") == {1, 2}
    assert dialog._next_trial_for("1") == 3


# --- TASK-089 S6, Part C: Barnes in the block report -------------------------------------

_VERSION_NOTE = "zebtrack.analysis.reporters.barnes_aggregates.metrics_version_note"


def _ready_for_partial_report(dialog) -> None:
    dialog.winfo_exists = MagicMock(return_value=True)
    dialog._publish_project_views_refresh = MagicMock()
    dialog._notify_partial_report_success = MagicMock()
    dialog._prompt_open_partial_report_files = MagicMock()


def _v1_barnes_summary(tmp_path, name: str) -> Any:
    """An 8.1 individual ``.xlsx``: Barnes metrics of version 1."""
    from tests.analysis.reporters.barnes_report_builders import legacy_v1_row, tidy_row

    from zebtrack.analysis.data_transformer import DataTransformer

    summary = tmp_path / name
    summary.parent.mkdir(exist_ok=True)
    row = legacy_v1_row(tidy_row("Controle", "Dia_1", "1"))
    DataTransformer().prepare_for_display(pd.DataFrame([row])).to_excel(summary, index=False)
    return summary


def test_a_block_with_version_1_barnes_trials_has_a_version_warning(tmp_path):
    dialog = _build_partial_report_dialog(tmp_path)
    files = [
        ("R1", _barnes_summary(tmp_path, "s1/4_Relatorio_a.xlsx")),
        ("R2", _v1_barnes_summary(tmp_path, "s2/4_Relatorio_b.xlsx")),
    ]
    _all, unified_df, _parsed = dialog._build_partial_report_dataset(files)

    warning = dialog._barnes_version_warning(unified_df)

    assert warning is not None
    title, message = warning
    assert title == "Barnes metrics of an older version"
    assert message.startswith("1 of 2 Barnes trials in this report were measured with version 1")


def test_a_block_mixing_visit_rules_has_a_rule_warning(tmp_path):
    from tests.analysis.reporters.barnes_report_builders import tidy_row

    dialog = _build_partial_report_dialog(tmp_path)
    unified = pd.DataFrame(
        [
            tidy_row("Controle", "Dia_1", "1"),
            tidy_row("Controle", "Dia_1", "2", visit_rule="head_point"),
        ]
    ).rename(columns={"group_id": "grupo", "day": "dia"})

    warning = dialog._barnes_version_warning(unified)

    assert warning is not None
    title, message = warning
    assert title == "Barnes trials of different visit rules"
    assert "bbox_cover (1), head_point (1)" in message
    with_v1 = pd.concat(
        [unified, pd.DataFrame([{**unified.iloc[0].to_dict(), "barnes_metrics_version": None}])]
    )
    both = dialog._barnes_version_warning(with_v1)
    assert both is not None
    assert both[0] == "Barnes trials measured differently"
    assert both[1].count("\n\n") == 1


def test_a_generic_block_has_no_version_warning(tmp_path):
    dialog = _lab_block(tmp_path, trials=True)

    _all, unified_df, _parsed = _built(dialog)

    assert dialog._barnes_version_warning(unified_df) is None


def test_the_partial_report_button_shows_the_version_warning(tmp_path):
    dialog = _lab_block(tmp_path, trials=True)
    _ready_for_partial_report(dialog)

    with (
        patch(_VERSION_NOTE, return_value="Version 1 here."),
        patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox.showwarning") as warn,
    ):
        dialog.generate_partial_report()

    assert [c.args for c in warn.call_args_list] == [
        ("Barnes metrics of an older version", "Version 1 here.")
    ]


def test_marking_the_batch_complete_shows_the_version_warning_on_the_tk_thread(tmp_path):
    dialog = _lab_block(tmp_path, trials=True)

    with patch(_VERSION_NOTE, return_value="Version 1 here."):
        box, warned_on_worker = _run_mark_batch_complete(dialog)

    assert warned_on_worker == 0
    assert [c.args for c in box.showwarning.call_args_list] == [
        ("Barnes metrics of an older version", "Version 1 here.")
    ]
    assert box.showwarning.call_args.kwargs["parent"] is dialog.master


@pytest.mark.parametrize("path", ["button", "mark_batch_complete"])
def test_a_failing_version_check_is_said_and_never_stops_the_report(tmp_path, path):
    dialog = _lab_block(tmp_path, trials=True)

    with patch(_VERSION_NOTE, side_effect=KeyError("barnes_status")):
        if path == "button":
            _ready_for_partial_report(dialog)
            with (
                patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox.showwarning") as warn,
                # Patched so a regression fails here instead of blocking on a real box.
                patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox.showerror") as error,
            ):
                dialog.generate_partial_report()
            error.assert_not_called()
            dialog._notify_partial_report_success.assert_called_once()
        else:
            box, _warned = _run_mark_batch_complete(dialog)
            warn = box.showwarning
            dialog.live_batch_coordinator.mark_block_complete.assert_called_once()

    ((title, message),) = [c.args for c in warn.call_args_list]
    assert title == "Barnes Section Unavailable"
    assert message.startswith("Barnes section unavailable")


def _corrupt_one_summary(dialog) -> str:
    files = dialog._collect_partial_report_summary_files(
        dialog._get_completed_subjects_for_partial_report()
    )
    broken = files[0][1]
    broken.write_bytes(b"not a workbook")
    return broken.name


def test_an_unreadable_summary_is_named_in_the_word_report(tmp_path):
    dialog = _lab_block(tmp_path, trials=True)
    name = _corrupt_one_summary(dialog)

    all_data, unified, parsed = _built(dialog)
    out = tmp_path / "partial.docx"
    dialog._write_partial_report_word(out, "partial.xlsx", parsed, all_data, unified)

    (entry,) = unified.attrs["unreadable_summaries"]
    assert entry == f"1, trial 1 ({name})"
    assert (
        "NOTE — these sessions are missing from this report: their summary exists but "
        f"could not be read (the log has the details): {entry}."
    ) in _word_text(out)


def test_the_partial_report_button_names_an_unreadable_summary(tmp_path):
    dialog = _lab_block(tmp_path, trials=True)
    name = _corrupt_one_summary(dialog)
    _ready_for_partial_report(dialog)

    with patch("zebtrack.ui.dialogs.block_detail_dialog.messagebox.showwarning") as warn:
        dialog.generate_partial_report()

    ((title, message),) = [c.args for c in warn.call_args_list]
    assert title == "Sessions left out of the report"
    assert name in message


def test_marking_the_batch_complete_names_an_unreadable_summary_on_the_tk_thread(tmp_path):
    dialog = _lab_block(tmp_path, trials=True)
    name = _corrupt_one_summary(dialog)

    box, warned_on_worker = _run_mark_batch_complete(dialog)

    assert warned_on_worker == 0
    ((title, message),) = [c.args for c in box.showwarning.call_args_list]
    assert title == "Sessions left out of the report"
    assert name in message
    assert box.showwarning.call_args.kwargs["parent"] is dialog.master


def test_a_block_where_every_summary_was_read_names_none(tmp_path):
    dialog = _lab_block(tmp_path, trials=True)

    all_data, unified, parsed = _built(dialog)
    out = tmp_path / "partial.docx"
    dialog._write_partial_report_word(out, "partial.xlsx", parsed, all_data, unified)

    assert unified.attrs["unreadable_summaries"] == []
    assert "missing from this report" not in _word_text(out)


def test_a_failing_barnes_per_animal_table_costs_only_that_table(tmp_path):
    dialog = _build_partial_report_dialog(tmp_path)
    files = [
        ("R1", _barnes_summary(tmp_path, "s1/4_Relatorio_a.xlsx")),
        ("R2", _barnes_summary(tmp_path, "s2/4_Relatorio_b.xlsx")),
    ]
    all_data, unified_df, parsed = dialog._build_partial_report_dataset(files)
    out = tmp_path / "partial.docx"

    with patch(
        "zebtrack.analysis.reporters.barnes_aggregates.render_barnes_per_animal",
        side_effect=RuntimeError("boom"),
    ):
        dialog._write_partial_report_word(out, "partial.xlsx", parsed, all_data, unified_df)

    text = _word_text(out)
    assert "Barnes section unavailable" in text
    assert "Barnes Maze Results" in text  # the aggregates still follow
    assert "Sessions included" in text  # and the generic report around them


def test_a_failing_barnes_per_animal_table_never_stops_marking_the_batch(tmp_path):
    dialog = _lab_block(tmp_path, trials=True)

    with patch(
        "zebtrack.analysis.reporters.barnes_aggregates.render_barnes_per_animal",
        side_effect=RuntimeError("boom"),
    ):
        box, _warned = _run_mark_batch_complete(dialog)

    dialog.live_batch_coordinator.mark_block_complete.assert_called_once()
    box.showerror.assert_not_called()
