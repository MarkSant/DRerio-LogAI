"""
Tests for AnalysisDisplayWidget component.

Covers widget initialization, event emission, public API methods, and error handling
as required by CLAUDE.md for all public API changes (minimum 70% coverage).
"""

from unittest.mock import MagicMock

import pytest
from PIL import Image, ImageTk

from zebtrack.ui import payloads
from zebtrack.ui.components.analysis_display import AnalysisDisplayWidget
from zebtrack.ui.event_bus_v2 import EventBusV2, UIEvents


@pytest.mark.gui
class TestAnalysisDisplayWidget:
    """Test suite for AnalysisDisplayWidget component."""

    @pytest.fixture
    def event_bus(self):
        """Create a mock event bus for testing."""
        bus = MagicMock(spec=EventBusV2)
        bus.subscribe = MagicMock()
        return bus

    @pytest.fixture
    def widget(self, tkinter_root, event_bus):
        """Create an AnalysisDisplayWidget instance for testing."""
        widget = AnalysisDisplayWidget(
            tkinter_root,
            event_bus=event_bus,
            available_track_options=["All", "1", "2"],
        )
        tkinter_root.update_idletasks()
        return widget

    # --- Initialization Tests ---

    def test_widget_initialization(self, tkinter_root, event_bus):
        """Test widget initializes with correct default values."""
        widget = AnalysisDisplayWidget(
            tkinter_root,
            event_bus=event_bus,
        )
        tkinter_root.update_idletasks()

        # Verify default state variables
        assert widget.status_var.get() == "No analysis in progress."
        assert widget.task_var.get() == "No task in progress."
        assert widget.group_var.get() == "Group: --"
        assert widget.day_var.get() == "Day: --"
        assert widget.subject_var.get() == "Individual: --"
        assert widget.profile_var.get() == "Analysis configuration: default"
        assert widget.tracking_mode_var.get() == "Tracking mode: --"
        assert widget.track_selector_var.get() == "All"

        # Verify widget references are created
        assert widget.status_label is not None
        assert widget.task_label is not None
        assert widget.profile_help_label is not None
        assert widget.profile_help_label.cget("text") == "ⓘ"
        assert widget.track_selector_widget is not None
        assert widget.progress_bar is not None
        assert widget.video_label is not None

    def test_widget_with_custom_track_options(self, tkinter_root, event_bus):
        """Test widget accepts custom track options."""
        custom_tracks = ["All", "1", "2", "3", "4"]
        widget = AnalysisDisplayWidget(
            tkinter_root,
            event_bus=event_bus,
            available_track_options=custom_tracks,
        )
        tkinter_root.update_idletasks()

        assert widget._available_track_options == custom_tracks
        assert widget.track_selector_widget is not None
        assert widget.track_selector_widget["values"] == tuple(custom_tracks)

    def test_widget_without_event_bus(self, tkinter_root):
        """Test widget can be created without event bus (no crashes)."""
        widget = AnalysisDisplayWidget(tkinter_root, event_bus=None)
        tkinter_root.update_idletasks()

        assert widget.event_bus is None
        # Should not crash when emitting events
        widget._on_cancel_clicked()

    # --- Public API Tests ---

    def test_set_status(self, widget):
        """Test set_status updates status label."""
        widget.set_status("Analisando vídeo...")
        assert widget.status_var.get() == "Analisando vídeo..."

    def test_set_task(self, widget):
        """Test set_task updates task label."""
        widget.set_task("Processando: video1.mp4")
        assert widget.task_var.get() == "Processando: video1.mp4"

    def test_set_metadata(self, widget):
        """Test set_metadata updates all metadata labels."""
        widget.set_metadata(
            group="Grupo A",
            day="Dia 1",
            subject="Peixe 1",
            profile="custom_profile",
        )

        assert widget.group_var.get() == "Group: Grupo A"
        assert widget.day_var.get() == "Day: Dia 1"
        assert widget.subject_var.get() == "Individual: Peixe 1"
        assert widget.profile_var.get() == "Analysis configuration: custom_profile"

    def test_set_metadata_without_profile(self, widget):
        """Test set_metadata works without profile parameter."""
        widget.set_metadata(group="Grupo B", day="Dia 2", subject="Peixe 2")

        assert widget.group_var.get() == "Group: Grupo B"
        assert widget.day_var.get() == "Day: Dia 2"
        assert widget.subject_var.get() == "Individual: Peixe 2"
        # Profile should not change
        assert "Analysis configuration:" in widget.profile_var.get()

    def test_the_trial_is_beside_the_subject_only_when_there_is_one(self, widget):
        assert widget.trial_label.winfo_manager() == ""

        widget.set_metadata(group="GC", day="1", subject="1", trial=2)
        assert widget.trial_var.get() == "Trial: 2"
        assert widget.trial_label.winfo_manager() == "pack"
        assert widget.trial_label.master is widget.subject_label.master

        widget.set_metadata(group="GC", day="1", subject="1")
        assert widget.trial_var.get() == ""
        assert widget.trial_label.winfo_manager() == ""

    def test_reset_to_defaults_clears_the_trial(self, widget):
        widget.set_trial(3)
        widget.reset_to_defaults()
        assert widget.trial_var.get() == ""
        assert widget.trial_label.winfo_manager() == ""

    def test_set_tracking_mode(self, widget):
        """Test set_tracking_mode updates tracking mode label."""
        widget.set_tracking_mode("Single-subject")
        assert widget.tracking_mode_var.get() == "Tracking mode: Single-subject"

    def test_set_profile(self, widget):
        """Test set_profile updates profile label."""
        widget.set_profile("advanced")
        assert widget.profile_var.get() == "Analysis configuration: advanced"

    def test_set_social_summary(self, widget):
        """Test set_social_summary updates social summary text."""
        widget.set_social_summary("3 interações detectadas")
        assert widget.social_summary_var.get() == "3 interações detectadas"

    def test_update_track_options(self, widget):
        """Test update_track_options updates combobox values."""
        new_tracks = ["All", "10", "20", "30"]
        widget.update_track_options(new_tracks)

        assert widget._available_track_options == new_tracks
        assert widget.track_selector_widget["values"] == tuple(new_tracks)

    def test_show_progress(self, widget):
        """Test show_progress packs progress frame."""
        # Verify progress frame exists
        assert widget.progress_frame is not None

        # Call show_progress (it uses pack())
        widget.show_progress()

        # Verify the method doesn't crash
        # Note: In tests, we can't reliably test winfo_ismapped() without a visible window
        assert widget.progress_frame.winfo_exists()

    def test_hide_progress(self, widget):
        """Test hide_progress unpacks progress frame."""
        widget.show_progress()

        # Call hide_progress (it uses pack_forget())
        widget.hide_progress()

        # Verify the method doesn't crash
        assert widget.progress_frame.winfo_exists()

    def test_update_progress(self, widget):
        """Test update_progress updates progress bar value."""
        widget.update_progress(0.5)
        assert widget.progress_bar["value"] == 50.0

        widget.update_progress(0.75)
        assert widget.progress_bar["value"] == 75.0

        widget.update_progress(1.0)
        assert widget.progress_bar["value"] == 100.0

    def test_update_progress_stats(self, widget):
        """Test update_progress_stats updates all statistics labels."""
        widget.update_progress_stats(
            total_frames=1000,
            processed_frames=500,
            detected_frames=480,
            percent="50%",
            elapsed="00:02:30",
            eta="00:02:30",
        )

        assert widget.progress_labels["total"].get() == "1000"
        assert widget.progress_labels["processed"].get() == "500"
        assert widget.progress_labels["detected"].get() == "480"
        assert widget.progress_labels["percent"].get() == "50%"
        assert widget.progress_labels["elapsed"].get() == "00:02:30"
        assert widget.progress_labels["eta"].get() == "00:02:30"

    def test_update_progress_stats_partial(self, widget):
        """Test update_progress_stats with only some parameters."""
        widget.update_progress_stats(
            processed_frames=250,
            percent="25%",
        )

        assert widget.progress_labels["processed"].get() == "250"
        assert widget.progress_labels["percent"].get() == "25%"
        # Other values should remain at default "-"
        assert widget.progress_labels["total"].get() == "-"

    def test_reset_progress_stats_zeroes_labels_and_bar(self, widget):
        """Regressão: ao preparar nova sessão live, a BARRA também deve zerar.

        O stop da sessão anterior publica ``progress_fraction=1.0`` (barra
        cheia); sem o reset, a 2ª gravação começava com a barra em 100% mesmo
        com as estatísticas zeradas.
        """
        widget.update_progress_stats(
            total_frames=1000,
            processed_frames=500,
            detected_frames=480,
            percent="50%",
            elapsed="00:02:30",
            eta="00:02:30",
        )
        widget.update_progress(1.0)
        assert widget.progress_bar["value"] == 100.0

        widget.reset_progress_stats()

        assert widget.progress_bar["value"] == 0.0
        assert widget.progress_labels["total"].get() == "0"
        assert widget.progress_labels["processed"].get() == "0"
        assert widget.progress_labels["detected"].get() == "0"
        assert widget.progress_labels["percent"].get() == "-"
        assert widget.progress_labels["elapsed"].get() == "-"
        assert widget.progress_labels["eta"].get() == "-"

    def test_enable_cancel_button(self, widget):
        """Test enable_cancel_button enables the cancel button."""
        widget.enable_cancel_button()
        assert str(widget.cancel_btn["state"]) == "normal"

    def test_disable_cancel_button(self, widget):
        """Test disable_cancel_button disables the cancel button."""
        widget.enable_cancel_button()
        widget.disable_cancel_button()
        assert str(widget.cancel_btn["state"]) == "disabled"

    def test_clear_video_display(self, widget):
        """Test clear_video_display clears the video label."""
        # Set a mock image attribute (not actual Tk image)
        widget.video_label.image = "mock_image"

        widget.clear_video_display()

        assert widget.video_label.cget("image") == ""
        assert widget.video_label.image is None

    def test_update_frame_with_pil_image(self, widget):
        """Test update_frame accepts a PIL Image and stores a PhotoImage."""
        image = Image.new("RGB", (16, 12), color=(120, 10, 10))

        widget.update_frame(image)

        assert isinstance(widget.video_label.image, ImageTk.PhotoImage)

    def test_update_frame_with_photoimage(self, widget):
        """Test update_frame accepts an ImageTk.PhotoImage directly."""
        image = Image.new("RGB", (16, 12), color=(10, 120, 10))
        photo = ImageTk.PhotoImage(image)

        widget.update_frame(photo)

        assert widget.video_label.image is photo

    def test_reset_to_defaults(self, widget):
        """Test reset_to_defaults resets all values to initial state."""
        # Change some values first
        widget.set_status("Custom status")
        widget.set_task("Custom task")
        widget.set_metadata("GroupX", "DayX", "SubjectX", "ProfileX")
        widget.show_progress()
        widget.enable_cancel_button()
        widget.update_progress(0.5)

        # Reset to defaults
        widget.reset_to_defaults()
        widget.winfo_toplevel().update_idletasks()

        # Verify all defaults
        assert widget.status_var.get() == "No analysis in progress."
        assert widget.task_var.get() == "No task in progress."
        assert widget.group_var.get() == "Group: --"
        assert widget.day_var.get() == "Day: --"
        assert widget.subject_var.get() == "Individual: --"
        assert widget.tracking_mode_var.get() == "Tracking mode: --"
        assert widget.profile_var.get() == "Analysis configuration: default"
        assert widget.track_selector_var.get() == "All"
        assert not widget.progress_frame.winfo_ismapped()
        assert str(widget.cancel_btn["state"]) == "disabled"

        # Progress stats should be reset
        for var in widget.progress_labels.values():
            assert var.get() == "-"

    # --- Event Emission Tests ---

    def test_track_selection_emits_event(self, widget, event_bus):
        """Test track selection emits analysis.track_selected event."""
        widget.track_selector_var.set("2")
        widget._on_track_selection_changed()

        event_bus.publish.assert_called_once_with(
            UIEvents.ANALYSIS_TRACK_SELECTED,
            payloads.TrackIdPayload(track_id=2),
        )

    def test_cancel_button_emits_event(self, widget, event_bus):
        """Test cancel button emits analysis.cancel_requested event."""
        widget._on_cancel_clicked()

        event_bus.publish.assert_called_once_with(
            UIEvents.ANALYSIS_CANCEL_REQUESTED,
            payloads.EmptyPayload(),
        )

    def test_event_emission_without_bus(self, tkinter_root):
        """Test events don't crash when event bus is None."""
        widget = AnalysisDisplayWidget(tkinter_root, event_bus=None)
        tkinter_root.update_idletasks()

        # Should not raise exceptions
        widget._on_track_selection_changed()
        widget._on_cancel_clicked()
        widget._on_finish_clicked()

    def test_finish_button_emits_live_finish_event(self, widget, event_bus):
        """ "Encerrar e Salvar" nao pode compartilhar o evento do cancelar."""
        widget._on_finish_clicked()

        event_bus.publish.assert_called_once_with(
            UIEvents.LIVE_SESSION_FINISH_REQUESTED,
            payloads.EmptyPayload(),
        )

    # --- Live session controls ---

    def test_live_controls_hidden_by_default(self, widget):
        """Pre-recorded analysis has nothing to "save early" — no finish button."""
        assert widget.finish_btn is not None
        assert widget.finish_btn.winfo_manager() == ""
        assert str(widget.finish_btn["state"]) == "disabled"

    def test_live_controls_enable_both_buttons(self, widget, tkinter_root):
        widget.set_live_session_controls(True)
        tkinter_root.update_idletasks()

        assert widget.finish_btn.winfo_manager() == "pack"
        assert str(widget.finish_btn["state"]) == "normal"
        # Sem isto o fluxo ad-hoc ao vivo ficava SEM nenhum controle de parada:
        # o cancelar so e habilitado pelo caminho pre-gravado.
        assert str(widget.cancel_btn["state"]) == "normal"

    def test_live_controls_are_removed_when_the_session_ends(self, widget, tkinter_root):
        widget.set_live_session_controls(True)
        tkinter_root.update_idletasks()

        widget.set_live_session_controls(False)
        tkinter_root.update_idletasks()

        assert widget.finish_btn.winfo_manager() == ""
        assert str(widget.finish_btn["state"]) == "disabled"

    def test_live_controls_toggle_is_idempotent(self, widget, tkinter_root):
        for _ in range(3):
            widget.set_live_session_controls(True)
        tkinter_root.update_idletasks()

        assert widget.finish_btn.winfo_manager() == "pack"

        widget.set_live_session_controls(False)
        widget.set_live_session_controls(False)
        tkinter_root.update_idletasks()

        assert widget.finish_btn.winfo_manager() == ""

    # --- Error Handling Tests ---

    def test_handles_none_values_gracefully(self, widget):
        """Test widget handles None values in update methods."""
        # Should not crash with None values
        widget.update_progress_stats(
            total_frames=None,
            processed_frames=None,
        )
        # Values should remain unchanged
        assert widget.progress_labels["total"].get() == "-"

    def test_handles_empty_track_list(self, tkinter_root, event_bus):
        """Test widget handles empty track list (gets defaulted to ['Todos'])."""
        widget = AnalysisDisplayWidget(
            tkinter_root,
            event_bus=event_bus,
            available_track_options=[],
        )
        tkinter_root.update_idletasks()

        # Empty list gets defaulted to ["All"] by the `or` operator in constructor
        assert widget._available_track_options == ["All"]
        # Widget should still be functional
        widget.update_track_options(["All", "1", "2"])
        assert widget._available_track_options == ["All", "1", "2"]

    def test_progress_updates_with_invalid_values(self, widget):
        """Test progress bar handles edge case values."""
        # Test boundary values
        widget.update_progress(0.0)
        assert widget.progress_bar["value"] == 0.0

        widget.update_progress(1.0)
        assert widget.progress_bar["value"] == 100.0

        # Should clamp or handle values outside [0, 1]
        widget.update_progress(1.5)
        assert widget.progress_bar["value"] >= 0.0  # Should not crash

    def test_multiple_show_hide_progress(self, widget):
        """Test multiple show/hide operations don't break widget."""
        for i in range(3):
            widget.show_progress()
            widget.winfo_toplevel().update_idletasks()
            # Frame should still exist after show
            assert widget.progress_frame.winfo_exists(), f"Show iteration {i} failed"

            widget.hide_progress()
            widget.winfo_toplevel().update_idletasks()
            # Frame should still exist after hide (just not packed)
            assert widget.progress_frame.winfo_exists(), f"Hide iteration {i} failed"

    # --- Integration Tests ---

    def test_complete_analysis_workflow(self, widget, event_bus):
        """Test a complete analysis workflow simulation."""
        # Start analysis
        widget.set_status("Iniciando análise...")
        widget.set_task("Processando: test_video.mp4")
        widget.set_metadata("Grupo A", "Dia 1", "Peixe 1", "default")
        widget.show_progress()
        widget.enable_cancel_button()

        # Progress updates
        widget.update_progress(0.25)
        widget.update_progress_stats(
            total_frames=1000,
            processed_frames=250,
            detected_frames=240,
            percent="25%",
            elapsed="00:01:00",
            eta="00:03:00",
        )

        # Continue to completion
        widget.update_progress(1.0)
        widget.update_progress_stats(
            total_frames=1000,
            processed_frames=1000,
            detected_frames=960,
            percent="100%",
            elapsed="00:04:00",
            eta="00:00:00",
        )

        # Finish
        widget.set_status("Análise concluída")
        widget.disable_cancel_button()

        # Verify final state
        assert widget.progress_bar["value"] == 100.0
        assert str(widget.cancel_btn["state"]) == "disabled"
        assert widget.status_var.get() == "Análise concluída"

        # Reset for next analysis
        widget.reset_to_defaults()
        assert widget.status_var.get() == "No analysis in progress."


@pytest.mark.gui
class TestAnalysisWindowIndicator:
    """The badge and the marks say when the video on screen entered its window."""

    @pytest.fixture
    def widget(self, tkinter_root):
        widget = AnalysisDisplayWidget(tkinter_root, event_bus=MagicMock(spec=EventBusV2))
        widget.update_progress_stats(total_frames=1000, processed_frames=70, detected_frames=60)
        return widget

    @staticmethod
    def _badge(widget):
        return widget.window_badge.cget("text") if widget.window_badge.winfo_manager() else None

    @staticmethod
    def _marks(widget):
        """``{name: position on the bar}``, read from what Tk was told to draw."""
        lines = [m for m in widget._window_marks if m.winfo_class() == "Frame"]
        labels = [m for m in widget._window_marks if m.winfo_class() != "Frame"]
        return {
            str(label.cget("text")): float(line.place_info()["relx"])
            for line, label in zip(lines, labels, strict=True)
        }

    def _counters(self, widget):
        return [widget.progress_labels[key].get() for key in ("processed", "detected")]

    def test_waiting_starts_the_counters_at_zero(self, widget):
        widget.set_window_state("waiting_start", video_index=0)

        assert self._badge(widget) == "◷ Waiting for START"
        assert self._marks(widget) == {}
        assert self._counters(widget) == ["0", "0"]

    def test_start_is_dated_and_marked(self, widget):
        widget.set_window_state("waiting_start", video_index=0)
        widget.set_window_state(
            "in_analysis", video_index=0, t_s=72.44, frame=250, start_t_s=72.44, start_frame=250
        )

        assert self._badge(widget) == "▶ START at 01:12.4 (frame 250)"
        assert self._marks(widget) == {"START": 0.25}
        assert widget.window_marks_frame.winfo_manager() == "grid"

    def test_stop_keeps_the_start_and_gives_the_reason(self, widget):
        widget.set_window_state(
            "finished",
            video_index=0,
            t_s=119.96,
            frame=800,
            reason="burrow_entry",
            start_t_s=12.4,
            start_frame=100,
        )

        assert (
            self._badge(widget) == "✓ START 00:12.4 · STOP 02:00.0 (frame 800): entered the burrow"
        )
        assert self._marks(widget) == {"START": 0.1, "STOP": 0.8}

    def test_a_reason_it_does_not_know_is_left_out(self, widget):
        widget.set_window_state(
            "finished", t_s=2.0, frame=20, reason="brand_new", start_t_s=1.0, start_frame=10
        )

        assert self._badge(widget) == "✓ START 00:01.0 · STOP 00:02.0 (frame 20)"

    @pytest.mark.parametrize(
        ("state", "text"),
        [
            ("start_not_met", "START did not happen in this video"),
            ("unavailable", "Window state unavailable"),
        ],
    )
    def test_the_states_without_a_window_have_no_marks(self, widget, state, text):
        widget.set_window_state("in_analysis", video_index=0, start_t_s=1.0, start_frame=10)
        widget.set_window_state(state, video_index=0, reason="inputs_missing")

        assert self._badge(widget) == text
        assert self._marks(widget) == {}
        assert self._counters(widget) == ["70", "60"]

    def test_the_next_video_without_a_window_shows_nothing(self, widget):
        widget.set_window_state("in_analysis", video_index=0, start_t_s=1.0, start_frame=10)
        widget.set_window_state("none", video_index=1)

        assert self._badge(widget) is None
        assert self._marks(widget) == {}
        assert widget.window_marks_frame.winfo_manager() == ""

    def test_the_next_video_forgets_the_last_ones_aquariums(self, widget):
        for aquarium in (0, 1):
            widget.set_window_state("waiting_start", video_index=0, aquarium_id=aquarium)
        widget.set_window_state("waiting_start", video_index=1, aquarium_id=0)

        assert self._badge(widget) == "◷ Aquarium 1: Waiting for START"

    def test_each_aquarium_has_its_own_line_and_marks(self, widget):
        widget.set_window_state("waiting_start", video_index=0, aquarium_id=1)
        widget.set_window_state(
            "in_analysis", video_index=0, aquarium_id=0, start_t_s=1.0, start_frame=500
        )

        assert self._badge(widget) == (
            "▶ Aquarium 1: START at 00:01.0 (frame 500)\n◷ Aquarium 2: Waiting for START"
        )
        assert self._marks(widget) == {"START 1": 0.5}
        assert widget.window_badge.cget("bg") == "#FAEEDA"  # one still waits

        widget.set_window_state("unavailable", video_index=0)
        assert self._badge(widget) == "Window state unavailable"

    def test_the_mark_follows_the_total_of_the_video_on_screen(self, widget):
        """The START can arrive before the new video's first statistics."""
        widget.set_window_state("in_analysis", video_index=1, start_t_s=1.0, start_frame=100)
        widget.update_progress_stats(total_frames=200)

        assert self._marks(widget) == {"START": 0.5}

    @pytest.mark.parametrize("reset", ["reset_progress_stats", "reset_to_defaults"])
    def test_a_reset_removes_it(self, widget, reset):
        widget.set_window_state("in_analysis", video_index=0, start_t_s=1.0, start_frame=100)

        getattr(widget, reset)()

        assert self._badge(widget) is None
        assert self._marks(widget) == {}

    def test_an_unknown_start_is_not_shown_as_zero(self, widget):
        widget.set_window_state("finished", video_index=0, t_s=5.0, frame=50, reason="time")

        assert self._badge(widget) == (
            "✓ START --:-- · STOP 00:05.0 (frame 50): video time reached"
        )
        assert self._marks(widget) == {"STOP": 0.05}

    def test_a_bar_that_is_gone_does_not_cost_the_badge(self, widget):
        """A late state can find the tab's progress bar already torn down."""
        widget.progress_bar = None

        widget.set_window_state("in_analysis", video_index=0, start_t_s=1.0, start_frame=100)

        assert self._badge(widget) == "▶ START at 00:01.0 (frame 100)"
        assert widget._window_marks == []

    def test_a_trial_without_its_label_is_still_stored(self, widget):
        widget.trial_label = None

        widget.set_trial(2)

        assert widget.trial_var.get() == "Trial: 2"
