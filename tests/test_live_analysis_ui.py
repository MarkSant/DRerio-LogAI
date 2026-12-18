"""
Tests for LiveAnalysisDialog and LivePreviewWindow.

These tests cover the UI components for live camera analysis (v2.0 feature):
- LiveAnalysisDialog: Configuration dialog for live analysis sessions
- LivePreviewWindow: Real-time preview window with detection overlays
"""

import time
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
import pytest

from tests.utils.wait_helpers import drain_background_tasks, wait_for_condition
from zebtrack.ui.components.behavioral_config_widget import (
    animal_model_choices,
    protocol_choices,
    trial_type_choices,
)
from zebtrack.ui.dialogs.live_analysis_dialog import LiveAnalysisDialog
from zebtrack.ui.dialogs.live_preview_window import LivePreviewWindow


@pytest.fixture(autouse=True)
def prevent_dialog_blocking():
    """Prevent dialogs from blocking by patching wait_window and withdraw."""
    with (
        patch("tkinter.simpledialog.Dialog.wait_window"),
        patch("tkinter.Toplevel.withdraw"),
        patch("tkinter.Toplevel.deiconify"),
        patch("tkinter.Toplevel.wait_window"),
        patch("tkinter.messagebox.showinfo"),
        patch("tkinter.messagebox.showwarning"),
        patch("tkinter.messagebox.showerror"),
        patch("tkinter.messagebox.askyesno", return_value=True),
        patch("tkinter.messagebox.askokcancel", return_value=True),
    ):
        yield


def process_tk_events(root, iterations=10):
    """Helper to process Tkinter events including after() callbacks.

    Camera detection runs on a background worker (audit A6-04) and is delivered
    by a Tk-side poll, so finish those tasks too.
    """
    for _ in range(iterations):
        root.update()
        root.update_idletasks()
    drain_background_tasks(root)


# ==============================================================================
# Tests for LiveAnalysisDialog
# ==============================================================================


@pytest.mark.gui
class TestLiveAnalysisDialog:
    """Tests for LiveAnalysisDialog configuration interface."""

    def test_init_default_values(self, tkinter_root, test_settings):
        """Test initialization with default values from settings."""
        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.return_value = []

                dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)
                tkinter_root.update_idletasks()

                # Verify default values from settings
                expected_duration = test_settings.live_analysis.default_duration_s
                assert dialog.duration_var.get() == expected_duration
                assert dialog.analysis_interval_var.get() == 5
                assert dialog.display_interval_var.get() == 5
                assert dialog.record_video_var.get() is True
                assert dialog.experiment_id_var.get() == ""

    def test_init_without_settings(self, tkinter_root):
        """Test initialization without settings object (fallback defaults)."""
        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.return_value = []

                dialog = LiveAnalysisDialog(tkinter_root, settings_obj=None)
                tkinter_root.update_idletasks()

                # Verify fallback defaults
                assert dialog.duration_var.get() == 300.0
                assert dialog.analysis_interval_var.get() == 5

    def test_camera_detection_success(self, tkinter_root, test_settings):
        """Test successful camera detection."""
        # Mesmo formato que WizardService.detect_available_cameras() retorna
        # (campo ``description`` já formatado), igual ao wizard de projeto.
        mock_cameras = [
            {
                "index": 0,
                "width": 1920,
                "height": 1080,
                "fps": 30.0,
                "friendly_name": "720p HD Camera",
                "description": "720p HD Camera [index 0] - Full HD (1920x1080)",
            },
            {
                "index": 1,
                "width": 640,
                "height": 480,
                "fps": 30.0,
                "friendly_name": "Logi C270",
                "description": "Logi C270 [index 1] - SD (640x480)",
            },
        ]

        with patch(
            "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
        ) as mock_detect:
            mock_detect.return_value = mock_cameras

            dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)

            # Process the after() callback that calls _detect_cameras
            # Need to process Tk events first to trigger the scheduled callback
            process_tk_events(tkinter_root)

            # Verify camera index map populated
            assert len(dialog.camera_index_map) == 2

            # Verify combobox values use the WizardService ``description`` string
            values = dialog.camera_combo["values"]
            assert len(values) == 2
            assert values[0] == "720p HD Camera [index 0] - Full HD (1920x1080)"
            assert "720p HD Camera" in values[0]

            # Verify first camera auto-selected
            assert dialog.camera_selection_var.get() != ""
            assert dialog.camera_status_label.cget("text") == "✓ 2 cameras detected"
            assert dialog.camera_status_label.cget("fg") == "green"

    def test_camera_detection_no_cameras(self, tkinter_root, test_settings):
        """Test camera detection when no cameras found."""
        with patch(
            "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
        ) as mock_detect:
            mock_detect.return_value = []

            dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)
            process_tk_events(tkinter_root)

            # Verify empty state
            assert len(dialog.camera_index_map) == 0
            assert len(dialog.camera_combo["values"]) == 0  # Empty tuple or list
            assert dialog.camera_status_label.cget("text") == "✗ No camera detected"
            assert dialog.camera_status_label.cget("fg") == "red"

    def test_camera_detection_exception(self, tkinter_root, test_settings):
        """Test camera detection error handling."""
        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.side_effect = RuntimeError("Camera access failed")

                # Mock messagebox to prevent blocking
                with patch("zebtrack.ui.dialogs.live_analysis_dialog.messagebox.showerror"):
                    dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)
                    process_tk_events(tkinter_root)

                    # Verify error state
                    assert dialog.camera_status_label.cget("text") == "✗ Error detecting cameras"
                    assert dialog.camera_status_label.cget("fg") == "red"

    def test_manual_camera_detection_refresh(self, tkinter_root, test_settings):
        """Test manual camera detection refresh via detect button."""
        initial_cameras = [{"index": 0, "name": "Camera 0", "resolution": "640x480"}]
        refreshed_cameras = [
            {"index": 0, "name": "Camera 0", "resolution": "640x480"},
            {"index": 1, "name": "Camera 1", "resolution": "1920x1080"},
        ]

        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.return_value = initial_cameras

                dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)
                process_tk_events(tkinter_root)

                # Initial state
                assert len(dialog.camera_index_map) == 1

                # Mock refresh
                mock_detect.return_value = refreshed_cameras
                dialog._detect_cameras()
                process_tk_events(tkinter_root)

                # Verify updated state
                assert len(dialog.camera_index_map) == 2

    def test_validate_no_camera_selected(self, tkinter_root, test_settings):
        """Test validation fails when no camera selected."""
        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.return_value = []

                dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)
                tkinter_root.update_idletasks()

                # Clear camera selection
                dialog.camera_selection_var.set("")

                # Mock messagebox to prevent blocking
                with patch(
                    "zebtrack.ui.dialogs.live_analysis_dialog.messagebox.showwarning"
                ) as mock_warning:
                    result = dialog.validate()

                    assert result is False
                    mock_warning.assert_called_once()

    def test_validate_invalid_camera_index(self, tkinter_root, test_settings):
        """Test validation fails for invalid camera index."""
        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.return_value = []

                dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)
                tkinter_root.update_idletasks()

                # Set invalid camera selection
                dialog.camera_selection_var.set("Invalid Camera")

                with patch(
                    "zebtrack.ui.dialogs.live_analysis_dialog.messagebox.showerror"
                ) as mock_error:
                    result = dialog.validate()

                    assert result is False
                    mock_error.assert_called_once()

    def test_duration_validation_positive(self, tkinter_root, test_settings):
        """Test duration validation with valid positive value."""
        mock_cameras = [{"index": 0, "name": "Camera 0", "resolution": "640x480"}]

        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.return_value = mock_cameras

                dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)
                process_tk_events(tkinter_root)

                # Select camera
                dialog.camera_combo.current(0)

                # Set valid duration
                dialog.duration_var.set(600.0)

                # Should validate successfully
                result = dialog.validate()
                assert result is True

    def test_duration_validation_invalid_zero(self, tkinter_root, test_settings):
        """Test duration validation fails for zero/negative values."""
        mock_cameras = [{"index": 0, "name": "Camera 0", "resolution": "640x480"}]

        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.return_value = mock_cameras

                dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)
                process_tk_events(tkinter_root)

                # Select camera
                dialog.camera_combo.current(0)

                # Set invalid duration
                dialog.duration_var.set(0)

                # Should fail validation (showerror already mocked globally)
                result = dialog.validate()
                assert result is False

    def test_duration_validation_max_exceeded(self, tkinter_root, test_settings):
        """Test duration validation with value exceeding max."""
        mock_cameras = [{"index": 0, "name": "Camera 0", "resolution": "640x480"}]

        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.return_value = mock_cameras

                dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)
                process_tk_events(tkinter_root)

                # Select camera
                dialog.camera_combo.current(0)

                # Set duration exceeding max
                max_duration = test_settings.live_analysis.max_duration_s
                dialog.duration_var.set(max_duration + 1000)

                # Should still validate but adjust to max (showwarning already mocked)
                result = dialog.validate()
                assert result is True
                assert dialog.duration_var.get() == max_duration

    def test_analysis_interval_validation_invalid(self, tkinter_root, test_settings):
        """Test analysis interval validation with invalid value."""
        mock_cameras = [{"index": 0, "name": "Camera 0", "resolution": "640x480"}]

        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.return_value = mock_cameras

                dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)
                process_tk_events(tkinter_root)

                # Select camera
                dialog.camera_combo.current(0)

                # Set invalid interval
                dialog.analysis_interval_var.set(0)

                # Should fail validation (showerror already mocked)
                result = dialog.validate()
                assert result is False

    def test_display_interval_validation_invalid(self, tkinter_root, test_settings):
        """Test display interval validation with invalid value."""
        mock_cameras = [{"index": 0, "name": "Camera 0", "resolution": "640x480"}]

        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.return_value = mock_cameras

                dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)
                process_tk_events(tkinter_root)

                # Select camera
                dialog.camera_combo.current(0)

                # O intervalo de EXIBICAO nao e mais um valor proprio: ele
                # segue o de analise (ver resolve_processing_intervals). Um
                # valor invalido nele nao pode mais reprovar a validacao,
                # porque ninguem o le. Quem e validado e o de ANALISE.
                dialog.display_interval_var.set(-5)
                assert dialog.validate() is not False

                dialog.analysis_interval_var.set(-5)
                assert dialog.validate() is False

    def test_record_video_checkbox_state(self, tkinter_root, test_settings):
        """Test record video checkbox state changes."""
        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.return_value = []

                dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)
                tkinter_root.update_idletasks()

                # Initial state
                assert dialog.record_video_var.get() is True

                # Toggle
                dialog.record_video_var.set(False)
                assert dialog.record_video_var.get() is False

    def test_experiment_id_auto_generation(self, tkinter_root, test_settings):
        """Test automatic experiment ID generation when not provided."""
        mock_cameras = [{"index": 0, "name": "Camera 0", "resolution": "640x480"}]

        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.return_value = mock_cameras

                dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)
                process_tk_events(tkinter_root)

                # Select camera
                dialog.camera_combo.current(0)

                # Leave experiment ID empty
                dialog.experiment_id_var.set("")

                # Call apply to generate ID
                dialog.apply()

                # Verify auto-generated ID
                assert dialog.result is not None
                assert dialog.result["experiment_id"].startswith("camera_")
                assert len(dialog.result["experiment_id"]) > len("camera_")

    def test_experiment_id_custom(self, tkinter_root, test_settings):
        """Test custom experiment ID is preserved."""
        mock_cameras = [{"index": 0, "name": "Camera 0", "resolution": "640x480"}]

        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.return_value = mock_cameras

                dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)
                process_tk_events(tkinter_root)

                # Select camera
                dialog.camera_combo.current(0)

                # Set custom ID
                custom_id = "my_experiment_001"
                dialog.experiment_id_var.set(custom_id)

                # Call apply
                dialog.apply()

                # Verify custom ID preserved
                assert dialog.result is not None
                assert dialog.result["experiment_id"] == custom_id

    def test_ok_button_result_assembly(self, tkinter_root, test_settings):
        """Test OK button assembles result dictionary correctly."""
        mock_cameras = [{"index": 1, "name": "Test Camera", "resolution": "1920x1080"}]

        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.return_value = mock_cameras

                dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)

                # Process events to trigger camera detection callback
                tkinter_root.update_idletasks()
                tkinter_root.update()
                drain_background_tasks(tkinter_root)

                # Select camera
                dialog.camera_combo.current(0)

                # Set values
                dialog.duration_var.set(600.0)
                dialog.analysis_interval_var.set(5)
                dialog.display_interval_var.set(10)
                dialog.record_video_var.set(False)
                dialog.experiment_id_var.set("test_exp")

                # Campo de pasta em branco (o usuario apagou o default).
                dialog.output_folder_var.set("")
                dialog.apply()

                # Verify result structure
                assert dialog.result is not None
                assert dialog.result["camera_index"] == 1
                assert dialog.result["duration_s"] == 600.0
                assert dialog.result["analysis_interval_frames"] == 5
                # Espelha o de analise: o preview repinta no ritmo da analise, e
                # emitir um par divergente deixaria no config um valor que
                # nenhum leitor honra.
                assert dialog.result["display_interval_frames"] == 5
                assert dialog.result["record_video"] is False
                assert dialog.result["experiment_id"] == "test_exp"
                # Pasta de saída em branco → None (usa o padrão).
                assert dialog.result["output_folder"] is None

                # Com pasta escolhida, ela é propagada no resultado.
                dialog.output_folder_var.set("D:/saidas/ao_vivo")
                dialog.apply()
                assert dialog.result["output_folder"] == "D:/saidas/ao_vivo"

    def test_aquarium_count_is_locked_to_one(self, tkinter_root, test_settings):
        """Ao vivo e single-arena: aceitar 2 seria um campo que nao muda nada."""
        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.return_value = []
                dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)
                tkinter_root.update_idletasks()

                assert dialog.num_aquariums_var.get() == 1

                def walk(widget):
                    yield widget
                    for child in widget.winfo_children():
                        yield from walk(child)

                target = str(dialog.num_aquariums_var)
                locked = [
                    w
                    for w in walk(dialog)
                    if w.winfo_class() == "Spinbox" and str(w.cget("textvariable")) == target
                ]
                assert locked, "spinbox de numero de aquarios nao encontrado"
                assert str(locked[0].cget("state")) == "disabled"

    def test_countdown_is_opt_in_and_reaches_the_result(self, tkinter_root, test_settings):
        """O servico ja sabia fazer countdown; este fluxo nunca mandava a flag."""
        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.return_value = [{"index": 0, "description": "Cam 0"}]
                dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)
                tkinter_root.update_idletasks()
                tkinter_root.update()
                drain_background_tasks(tkinter_root)
                dialog.camera_combo.current(0)

                # Default: desligado (o laco de contagem bombeia o event loop).
                assert dialog.use_countdown_var.get() is False
                dialog.apply()
                assert dialog.result is not None
                assert dialog.result["use_countdown"] is False

                dialog.use_countdown_var.set(True)
                dialog.apply()
                assert dialog.result is not None
                assert dialog.result["use_countdown"] is True
                assert dialog.result["countdown_duration_s"] > 0

    def test_output_folder_defaults_to_a_writable_absolute_path(self, tkinter_root, test_settings):
        """Campo em branco mandava a gravacao para o CWD do processo."""
        from zebtrack.core.recording.live_output_paths import default_live_sessions_dir

        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.return_value = []
                dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)
                tkinter_root.update_idletasks()

                value = dialog.output_folder_var.get()

                assert value == str(default_live_sessions_dir())
                assert Path(value).is_absolute()

    def test_validate_rejects_an_unwritable_output_folder(
        self, tkinter_root, test_settings, tmp_path
    ):
        """O erro precisa aparecer ANTES da gravacao, nao depois dela."""
        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.return_value = []
                dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)
                tkinter_root.update_idletasks()

                # Um ARQUIVO no lugar da pasta: mkdir falha com OSError.
                blocker = tmp_path / "not_a_folder"
                blocker.write_text("x", encoding="utf-8")
                dialog.output_folder_var.set(str(blocker))

                with patch(
                    "zebtrack.ui.dialogs.live_analysis_dialog.messagebox.showerror"
                ) as mock_error:
                    assert dialog._validate_output_folder() is False
                    mock_error.assert_called_once()

    def test_validate_creates_a_missing_output_folder(self, tkinter_root, test_settings, tmp_path):
        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.return_value = []
                dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)
                tkinter_root.update_idletasks()

                target = tmp_path / "nova" / "pasta"
                dialog.output_folder_var.set(str(target))

                assert dialog._validate_output_folder() is True
                assert target.is_dir()
                # A sonda de escrita nao pode deixar lixo para tras.
                assert list(target.iterdir()) == []

    def test_blank_output_folder_stays_valid(self, tkinter_root, test_settings):
        """Em branco = "use o padrao"; nao e erro de validacao."""
        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.return_value = []
                dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)
                tkinter_root.update_idletasks()
                dialog.output_folder_var.set("   ")

                assert dialog._validate_output_folder() is True

    def test_quick_duration_buttons(self, tkinter_root, test_settings):
        """Test quick duration preset buttons."""
        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.return_value = []

                dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)
                tkinter_root.update_idletasks()

                # Test 1 min button
                dialog.duration_var.set(60)
                assert dialog.duration_var.get() == 60

                # Test 5 min button
                dialog.duration_var.set(300)
                assert dialog.duration_var.get() == 300

                # Test 10 min button
                dialog.duration_var.set(600)
                assert dialog.duration_var.get() == 600

                # Test 30 min button
                dialog.duration_var.set(1800)
                assert dialog.duration_var.get() == 1800

    def test_ok_then_cancel_preserves_result(self, tkinter_root, test_settings):
        """Regressão: Dialog.ok() chama apply() e DEPOIS cancel() no finally.

        O ``cancel()`` NÃO pode zerar o ``result`` montado por ``apply()``,
        senão o fluxo de vídeo único ao vivo trata todo clique em "Iniciar
        Análise" como cancelamento (``live_analysis.cancelled``) e volta à
        janela principal sem iniciar a sessão. Os demais testes chamam
        ``apply()`` diretamente e por isso não cobriam essa sequência.
        """
        mock_cameras = [{"index": 0, "name": "Test Camera", "resolution": "640x480"}]

        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.return_value = mock_cameras

                dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)
                tkinter_root.update_idletasks()
                tkinter_root.update()
                drain_background_tasks(tkinter_root)

                # Select camera
                dialog.camera_combo.current(0)

                # apply() é o primeiro passo de Dialog.ok()
                dialog.apply()
                assert dialog.result is not None
                assert dialog.result["camera_index"] == 0

                # cancel() é chamado por Dialog.ok() no finally; não pode
                # descartar o resultado recém-montado.
                dialog.cancel()
                assert dialog.result is not None
                assert dialog.result["camera_index"] == 0

    def test_cancel_without_apply_leaves_result_none(self, tkinter_root, test_settings):
        """Cancelamento real (sem apply) mantém ``result`` como None."""
        with patch.object(LiveAnalysisDialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect:
                mock_detect.return_value = []

                dialog = LiveAnalysisDialog(tkinter_root, settings_obj=test_settings)
                tkinter_root.update_idletasks()

                dialog.cancel()
                assert dialog.result is None


# ==============================================================================
# Tests for LivePreviewWindow
# ==============================================================================


@pytest.mark.gui
class TestLiveAnalysisDialogSettingsWrites:
    """``apply()`` mutates the SHARED ``Settings``; nothing asserted that before.

    The dialog writes nine fields into the injected settings object and never
    restores them, so a live ad-hoc run leaves its choices behind for whatever
    flow comes next. The write itself is intentional (other UI tabs read it
    back) — what must stay visible is exactly WHICH fields it touches, since
    project analysis has to be insulated from all of them. That insulation is
    proven in tests/core/test_project_settings_snapshot.py.
    """

    @pytest.fixture
    def isolated_settings(self):
        """A private Settings — ``test_settings`` is session-scoped and shared."""
        from zebtrack.settings import load_settings

        return load_settings()

    def test_apply_writes_the_documented_fields(self, tkinter_root, isolated_settings):
        with (
            patch.object(LiveAnalysisDialog, "wait_window"),
            patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras"
            ) as mock_detect,
        ):
            mock_detect.return_value = [{"index": 0, "name": "Camera 0", "resolution": "640x480"}]
            dialog = LiveAnalysisDialog(tkinter_root, settings_obj=isolated_settings)
            process_tk_events(tkinter_root)

            dialog.camera_combo.current(0)
            dialog.analysis_interval_var.set(3)
            dialog.display_interval_var.set(4)
            dialog.sharp_turn_var.set(77.0)
            dialog.freeze_thresh_var.set(0.25)
            dialog.freeze_dur_var.set(2.5)
            dialog.smoothing_window_var.set(9)
            dialog.smoothing_polyorder_var.set(2)
            dialog.aquarium_method_var.set("seg")
            dialog.animal_method_var.set("det")
            dialog.use_openvino_var.set(False)

            dialog.apply()

        assert isolated_settings.video_processing.processing_interval == 3
        # Espelha o de analise, pelo mesmo motivo: um par divergente fazia o
        # overlay repintar em quadros SEM deteccao nova.
        assert isolated_settings.video_processing.display_interval == 3
        assert isolated_settings.video_processing.sharp_turn_threshold_deg_s == 77.0
        assert isolated_settings.video_processing.freezing_velocity_threshold == 0.25
        assert isolated_settings.video_processing.freezing_min_duration_s == 2.5
        assert isolated_settings.trajectory_smoothing.window_length == 9
        assert isolated_settings.trajectory_smoothing.polyorder == 2
        assert isolated_settings.model_selection.aquarium_method == "seg"
        assert isolated_settings.model_selection.animal_method == "det"
        assert isolated_settings.model_selection.use_openvino is False


@pytest.mark.gui
class TestLivePreviewWindow:
    """Tests for LivePreviewWindow real-time display."""

    def test_window_creation(self, tkinter_root):
        """Test window creation and basic layout."""
        callback = Mock()

        window = LivePreviewWindow(
            parent=tkinter_root,
            camera_index=0,
            duration_s=300.0,
            on_stop_callback=callback,
        )
        tkinter_root.update_idletasks()

        # Verify window created
        assert window.window is not None
        assert window.camera_index == 0
        assert window.duration_s == 300.0
        assert window.on_stop_callback == callback
        assert window.is_stopped is False

        # Verify UI components exist
        assert window.canvas is not None
        assert window.timer_label is not None
        assert window.status_label is not None
        assert window.stop_button is not None

        window.destroy()

    def test_frame_update_no_detections(self, tkinter_root):
        """Test frame update without detections."""
        window = LivePreviewWindow(
            parent=tkinter_root,
            camera_index=0,
            duration_s=300.0,
        )
        tkinter_root.update_idletasks()

        # Create dummy frame
        frame = np.zeros((480, 640, 3), dtype=np.uint8)

        # Update frame
        window.update_frame(frame, detections=None)
        tkinter_root.update_idletasks()

        # Verify stats updated
        assert window.frame_count == 1
        assert window.detection_count == 0

        window.destroy()

    def test_frame_update_with_detections(self, tkinter_root):
        """Test frame update with detections."""
        window = LivePreviewWindow(
            parent=tkinter_root,
            camera_index=0,
            duration_s=300.0,
        )
        tkinter_root.update_idletasks()

        # Create dummy frame
        frame = np.zeros((480, 640, 3), dtype=np.uint8)

        # Create dummy detections [x1, y1, x2, y2, conf]
        detections = [
            [100, 100, 200, 200, 0.95],
            [300, 150, 400, 250, 0.87],
        ]

        # Update frame
        window.update_frame(frame, detections=detections)
        tkinter_root.update_idletasks()

        # Verify stats updated
        assert window.frame_count == 1
        assert window.detection_count == 2

        window.destroy()

    def test_fps_calculation(self, tkinter_root):
        """Test FPS calculation on frame updates."""
        window = LivePreviewWindow(
            parent=tkinter_root,
            camera_index=0,
            duration_s=300.0,
        )
        tkinter_root.update_idletasks()

        # Create dummy frame
        frame = np.zeros((480, 640, 3), dtype=np.uint8)

        # Update multiple frames
        window.update_frame(frame)
        tkinter_root.update_idletasks()
        window.update_frame(frame)
        tkinter_root.update_idletasks()

        # FPS should be calculated (non-zero) after multiple updates
        wait_for_condition(lambda: window.current_fps > 0, timeout=1.0)
        assert window.current_fps > 0

        window.destroy()

    def test_stats_update(self, tkinter_root):
        """Test stats labels update correctly."""
        window = LivePreviewWindow(
            parent=tkinter_root,
            camera_index=0,
            duration_s=300.0,
        )
        tkinter_root.update_idletasks()

        # Create dummy frame and detections
        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        detections = [[100, 100, 200, 200, 0.95]]

        # Update multiple times
        for _ in range(5):
            window.update_frame(frame, detections=detections)
            tkinter_root.update_idletasks()

        # Verify stats
        assert window.frames_label.cget("text") == "5"
        assert window.detections_label.cget("text") == "5"

        window.destroy()

    def test_manual_stop_button(self, tkinter_root):
        """Test manual stop button callback."""
        callback = Mock()

        window = LivePreviewWindow(
            parent=tkinter_root,
            camera_index=0,
            duration_s=300.0,
            on_stop_callback=callback,
        )
        tkinter_root.update_idletasks()

        # Click stop button
        window._on_stop_clicked()
        tkinter_root.update_idletasks()

        # Verify stopped state
        assert window.is_stopped is True
        assert callback.called is True

        # Verify status updated
        assert "Stopped" in window.status_label.cget("text")

        window.destroy()

    def test_auto_stop_on_duration_complete(self, tkinter_root):
        """Test automatic stop when duration expires."""
        callback = Mock()

        # Use very short duration
        window = LivePreviewWindow(
            parent=tkinter_root,
            camera_index=0,
            duration_s=0.1,  # 100ms
            on_stop_callback=callback,
        )
        tkinter_root.update_idletasks()

        # Start the timer
        window.start_timer()

        # Wait for auto-stop to trigger (process events while waiting)
        def check_stopped_with_events():
            for _ in range(20):  # 20 iterations x ~10ms = ~200ms
                tkinter_root.update()
                tkinter_root.update_idletasks()
                if window.is_stopped:
                    return True
                time.sleep(0.01)  # intentional Tk event loop delay
            return window.is_stopped

        assert check_stopped_with_events() is True

        # Verify auto-stopped
        assert window.is_stopped is True
        assert callback.called is True

        window.destroy()

    def test_stop_callback_invocation(self, tkinter_root):
        """Test stop callback is invoked exactly once."""
        callback = Mock()

        window = LivePreviewWindow(
            parent=tkinter_root,
            camera_index=0,
            duration_s=300.0,
            on_stop_callback=callback,
        )
        tkinter_root.update_idletasks()

        # Stop multiple times
        window._on_stop_clicked()
        window._on_stop_clicked()
        window._on_stop_clicked()
        tkinter_root.update_idletasks()

        # Callback should only be called once
        assert callback.call_count == 1

        window.destroy()

    def test_window_close_event_triggers_stop(self, tkinter_root):
        """Test window close event triggers stop callback."""
        callback = Mock()

        window = LivePreviewWindow(
            parent=tkinter_root,
            camera_index=0,
            duration_s=300.0,
            on_stop_callback=callback,
        )
        tkinter_root.update_idletasks()

        # Trigger close
        window._on_window_close()
        tkinter_root.update_idletasks()

        # Verify callback invoked
        assert callback.called is True
        assert window.is_stopped is True

    def test_frame_update_after_stop(self, tkinter_root):
        """Test frame updates are ignored after stop."""
        window = LivePreviewWindow(
            parent=tkinter_root,
            camera_index=0,
            duration_s=300.0,
        )
        tkinter_root.update_idletasks()

        # Stop window
        window._on_stop_clicked()

        # Try to update frame
        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        initial_count = window.frame_count

        window.update_frame(frame)
        tkinter_root.update_idletasks()

        # Frame count should not increase
        assert window.frame_count == initial_count

        window.destroy()

    def test_timer_updates(self, tkinter_root):
        """Test timer label updates correctly."""
        window = LivePreviewWindow(
            parent=tkinter_root,
            camera_index=0,
            duration_s=10.0,
        )
        tkinter_root.update_idletasks()

        # Start the timer
        window.start_timer()

        # Manually trigger timer update
        window._update_timer()
        tkinter_root.update_idletasks()

        # Wait for timer label to update
        wait_for_condition(lambda: "Remaining:" in window.timer_label.cget("text"), timeout=1.0)

        # Verify timer label contains expected text
        timer_text = window.timer_label.cget("text")
        assert "Time:" in timer_text
        assert "Remaining:" in timer_text

        window.destroy()

    def test_show_hide_methods(self, tkinter_root):
        """Test show and hide window methods."""
        window = LivePreviewWindow(
            parent=tkinter_root,
            camera_index=0,
            duration_s=300.0,
        )

        # Show window
        window.show()
        tkinter_root.update_idletasks()

        # Hide window
        window.hide()
        tkinter_root.update_idletasks()

        # Cleanup
        window.destroy()

    def test_destroy_method(self, tkinter_root):
        """Test destroy method stops and cleans up."""
        window = LivePreviewWindow(
            parent=tkinter_root,
            camera_index=0,
            duration_s=300.0,
        )
        tkinter_root.update_idletasks()

        # Destroy
        window.destroy()

        # Verify stopped
        assert window.is_stopped is True

    # ------------------------------------------------------------------
    # Recording progress widgets (Etapa 5)
    # ------------------------------------------------------------------

    def test_start_timer_renders_clock_in_HHMMSS(self, tkinter_root):
        """Calling start_timer() should populate start_time_label with HH:MM:SS."""
        window = LivePreviewWindow(
            parent=tkinter_root,
            camera_index=0,
            duration_s=300.0,
        )
        tkinter_root.update_idletasks()

        assert window.start_time_label.cget("text") == "--:--:--"

        window.start_timer()
        tkinter_root.update_idletasks()

        # The value label holds the clock ALONE: the "Start:" caption is the
        # separate label in the column to its left.
        clock = window.start_time_label.cget("text")
        assert len(clock.split(":")) == 3
        h, m, s = clock.split(":")
        assert h.isdigit() and m.isdigit() and s.isdigit()

        window.destroy()

    def test_update_frame_with_recorded_count_writes_recorded_label(self, tkinter_root):
        """recorded_count kwarg flows into the 'Frames gravados' label."""
        window = LivePreviewWindow(
            parent=tkinter_root,
            camera_index=0,
            duration_s=300.0,
        )
        tkinter_root.update_idletasks()

        assert window.recorded_frames_label.cget("text") == "0"

        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        window.update_frame(frame, detections=None, recorded_count=42)
        tkinter_root.update_idletasks()

        assert window.recorded_frames_label.cget("text") == "42"

        window.update_frame(frame, detections=None, recorded_count=137)
        tkinter_root.update_idletasks()
        assert window.recorded_frames_label.cget("text") == "137"

        window.destroy()

    def test_update_frame_without_recorded_count_leaves_label_untouched(self, tkinter_root):
        """Backward compatibility: legacy callers that omit recorded_count don't reset it."""
        window = LivePreviewWindow(
            parent=tkinter_root,
            camera_index=0,
            duration_s=300.0,
        )
        tkinter_root.update_idletasks()

        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        window.update_frame(frame, detections=None, recorded_count=99)
        tkinter_root.update_idletasks()
        assert window.recorded_frames_label.cget("text") == "99"

        # Subsequent call without the kwarg must not reset to 0.
        window.update_frame(frame, detections=None)
        tkinter_root.update_idletasks()
        assert window.recorded_frames_label.cget("text") == "99"

        window.destroy()

    def test_progress_bar_set_to_indeterminate_when_no_duration_configured(self, tkinter_root):
        """duration_s <= 0 should configure the progress bar in indeterminate mode."""
        window = LivePreviewWindow(
            parent=tkinter_root,
            camera_index=0,
            duration_s=0.0,
        )
        tkinter_root.update_idletasks()

        assert str(window.progress_bar.cget("mode")) == "indeterminate"
        # ETA should remain "--" because we cannot compute it.
        window.start_timer()
        window._update_timer()
        tkinter_root.update_idletasks()
        assert window.eta_label.cget("text") == "--"

        window.destroy()

    def test_progress_bar_percent_matches_elapsed_over_duration(self, tkinter_root):
        """_update_progress writes (elapsed / duration) * 100 to the bar."""
        window = LivePreviewWindow(
            parent=tkinter_root,
            camera_index=0,
            duration_s=10.0,
        )
        tkinter_root.update_idletasks()

        assert str(window.progress_bar.cget("mode")) == "determinate"

        window._update_progress(elapsed=2.5, remaining=7.5)
        tkinter_root.update_idletasks()
        assert window.progress_bar.cget("value") == pytest.approx(25.0)

        window._update_progress(elapsed=9.0, remaining=1.0)
        tkinter_root.update_idletasks()
        assert window.progress_bar.cget("value") == pytest.approx(90.0)

        window.destroy()

    def test_eta_label_shows_remaining_in_humanised_format(self, tkinter_root):
        """ETA label uses 'Xs', 'Xm Ys', or 'Xh Ym Zs' depending on magnitude."""
        window = LivePreviewWindow(
            parent=tkinter_root,
            camera_index=0,
            duration_s=3700.0,
        )
        tkinter_root.update_idletasks()

        window._update_progress(elapsed=0.0, remaining=45.0)
        assert window.eta_label.cget("text") == "45s"

        window._update_progress(elapsed=0.0, remaining=125.0)
        assert window.eta_label.cget("text") == "2m 05s"

        window._update_progress(elapsed=0.0, remaining=3661.0)
        assert window.eta_label.cget("text") == "1h 01m 01s"

        window.destroy()

    def test_stop_clicked_freezes_stop_time_label(self, tkinter_root):
        """Manual stop should record the wall-clock time into stop_time_label."""
        window = LivePreviewWindow(
            parent=tkinter_root,
            camera_index=0,
            duration_s=300.0,
        )
        tkinter_root.update_idletasks()

        assert window.stop_time_label.cget("text") == "--:--:--"

        window._on_stop_clicked()
        tkinter_root.update_idletasks()

        text = window.stop_time_label.cget("text")
        # After stop, the label should hold an HH:MM:SS clock (no prefix here).
        assert text != "--:--:--"
        assert len(text.split(":")) == 3

        # Subsequent updates while stopped must not mutate the frozen value.
        frozen = text
        window._on_stop_clicked()  # idempotent
        tkinter_root.update_idletasks()
        assert window.stop_time_label.cget("text") == frozen

        window.destroy()

    def test_auto_stop_also_freezes_stop_time_label(self, tkinter_root):
        """Expiry-driven stop should write stop_time_label exactly like the manual path."""
        window = LivePreviewWindow(
            parent=tkinter_root,
            camera_index=0,
            duration_s=300.0,
        )
        tkinter_root.update_idletasks()

        window.start_time = time.time() - 1000.0  # force "expired"
        window._update_timer()  # triggers _auto_stop branch
        tkinter_root.update_idletasks()

        assert window.is_stopped is True
        assert window.stop_time_label.cget("text") != "--:--:--"

        window.destroy()

    def test_format_eta_helper_handles_negative_and_zero(self):
        """_format_eta clamps negatives to 0 and renders 0 → '0s'."""
        assert LivePreviewWindow._format_eta(0) == "0s"
        assert LivePreviewWindow._format_eta(-5) == "0s"
        assert LivePreviewWindow._format_eta(59) == "59s"
        assert LivePreviewWindow._format_eta(60) == "1m 00s"


# ==============================================================================
# Dimensões reais do aquário: os campos precisam EXISTIR na tela
# ==============================================================================
#
# ``aquarium_width_var``/``aquarium_height_var`` existiam desde sempre, eram
# validadas e chegavam ao ``analysis_config`` — mas nenhum widget as expunha.
# Ficavam travadas no default 10,0 x 10,0, e é desse par que sai o ``pixelcm`` da
# pós-análise. Numa sessão real, um labirinto de proporção ~1,63 declarado como
# quadrado deu 95,8 px/cm em X contra 60,1 em Y, e todo o relatório em cm saiu
# errado de forma anisotrópica.


class TestAquariumDimensionFields:
    """A variável existir não basta: tem de haver campo para digitar."""

    @staticmethod
    def _dialog_source() -> str:
        import inspect

        from zebtrack.ui.dialogs import live_analysis_dialog

        return inspect.getsource(live_analysis_dialog)

    def test_both_dimensions_are_bound_to_a_widget(self):
        """Cada variável precisa aparecer como ``textvariable`` de um widget.

        Varredura no fonte, e não construção do diálogo: montar a janela exige
        display e enumeração de câmeras, enquanto a propriedade que falhou é
        estática — a variável não estava ligada a campo nenhum.
        """
        source = self._dialog_source()

        for name in ("aquarium_width_var", "aquarium_height_var"):
            assert f"textvariable=self.{name}" in source, (
                f"{name} não está ligada a nenhum widget: o operador não tem como "
                "informar a dimensão, e ela fica presa no default de 10 cm"
            )

    def test_the_typed_values_reach_the_config(self):
        """O caminho do dado, do campo ao ``analysis_config``."""

        class _Var:
            def __init__(self, value):
                self._value = value

            def get(self):
                return self._value

        dialog = object.__new__(LiveAnalysisDialog)
        for name, value in {
            "analysis_interval_var": 5,
            "display_interval_var": 5,
            "sharp_turn_var": 90.0,
            "freeze_thresh_var": 1.5,
            "freeze_dur_var": 1.0,
            "smoothing_window_var": 7,
            "smoothing_polyorder_var": 3,
            "aquarium_method_var": "seg",
            "animal_method_var": "det",
            "use_openvino_var": True,
            "preserve_real_shape_var": True,
            "num_aquariums_var": 1,
            "animals_per_aquarium_var": 1,
            "camera_selection_var": "Camera 0",
            "experiment_id_var": "dims",
            "duration_var": 30.0,
            "record_video_var": True,
            "use_countdown_var": False,
            # As dimensões reais medidas pelo operador, deliberadamente
            # diferentes entre si e do default quadrado.
            "aquarium_width_var": 32.5,
            "aquarium_height_var": 19.0,
            "output_folder_var": "",
        }.items():
            setattr(dialog, name, _Var(value))
        dialog.settings = None
        dialog.camera_index_map = {"Camera 0": 0}
        dialog.behavioral_config_widget = None
        dialog._countdown_seconds = 0
        dialog.result = None

        dialog.apply()

        assert dialog.result is not None, "apply() nao montou o resultado"
        assert dialog.result["aquarium_width_cm"] == 32.5
        assert dialog.result["aquarium_height_cm"] == 19.0


# ==============================================================================
# #634 — analysis-window editor in the ad-hoc live dialog
# ==============================================================================


def _end_of_video_row():
    from zebtrack.ui.components.analysis_window_panel import ConditionRow

    return ConditionRow(kind="end_of_video")


def _load_drafts(dialog, spec) -> None:
    """What a researcher typing ``spec`` into the editor leaves behind."""
    from zebtrack.ui.components.analysis_window_panel import (
        drafts_from_spec,
        on_start_not_met_labels,
        on_stop_labels,
    )

    drafts = drafts_from_spec(spec)
    assert drafts is not None
    panel = dialog.analysis_window_panel
    panel.drafts = {"start": drafts[0], "stop": drafts[1]}
    panel.on_start_not_met.set(on_start_not_met_labels()[spec.on_start_not_met])
    panel.on_stop.set(on_stop_labels()[spec.on_stop])


@pytest.mark.gui
class TestLiveAnalysisDialogAnalysisWindow:
    """The dialog carries the compact Start/Stop editor and emits its window."""

    @staticmethod
    def _open(tkinter_root, settings, **kwargs):
        with (
            patch.object(LiveAnalysisDialog, "wait_window"),
            patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras",
                return_value=[{"index": 0, "description": "Camera 0"}],
            ),
        ):
            dialog = LiveAnalysisDialog(tkinter_root, settings_obj=settings, **kwargs)
            process_tk_events(tkinter_root)
        dialog.camera_combo.current(0)
        dialog.output_folder_var.set("")
        return dialog

    @staticmethod
    def _accept(dialog) -> bool:
        if not dialog.validate():
            return False
        dialog.apply()
        return True

    def test_no_window_keeps_todays_result(self, tkinter_root, test_settings):
        dialog = self._open(tkinter_root, test_settings)

        assert self._accept(dialog) is True

        assert dialog.result is not None
        assert dialog.result["analysis_window"] is None

    def test_barnes_window_reaches_the_condition_runtime(self, tkinter_root, test_settings):
        from zebtrack.core.conditions.presets import barnes_maze_preset
        from zebtrack.core.recording.condition_runtime import (
            ConditionRuntime,
            WindowPhase,
            parse_window_spec,
        )

        dialog = self._open(tkinter_root, test_settings, roi_names_provider=lambda: ["Toca"])
        panel = dialog.analysis_window_panel
        assert panel._session_only is True

        panel.apply_barnes_preset()
        assert self._accept(dialog) is True

        raw = dialog.result["analysis_window"]
        assert isinstance(raw, dict)
        spec = parse_window_spec(raw)
        assert spec == barnes_maze_preset(burrow_roi="Toca")
        runtime = ConditionRuntime(spec, role_names={})
        assert runtime.phase is WindowPhase.WAITING_START

    def test_window_is_sent_by_argument_never_through_settings(self, tkinter_root):
        from zebtrack.core.conditions import EndOfStream, WindowSpec
        from zebtrack.settings import load_settings
        from zebtrack.ui.components.analysis_window_panel import SectionDraft

        settings = load_settings()
        before = settings.model_dump()
        dialog = self._open(tkinter_root, settings)
        dialog.analysis_window_panel.drafts["stop"] = SectionDraft(rows=(_end_of_video_row(),))

        assert self._accept(dialog) is True

        assert dialog.result["analysis_window"] == WindowSpec(stop=EndOfStream()).model_dump(
            mode="json", by_alias=True
        )
        after = settings.model_dump()
        changed = {key for key in before if before[key] != after[key]}
        # Only the documented legacy writes (tests/integration/test_flow_isolation.py).
        assert changed <= {
            "video_processing",
            "trajectory_smoothing",
            "model_selection",
            "analysis_config",
            "tracking",
        }

    def test_invalid_window_blocks_the_start(self, tkinter_root, test_settings):
        from zebtrack.ui.components.analysis_window_panel import ConditionRow, SectionDraft

        dialog = self._open(tkinter_root, test_settings)
        dialog.analysis_window_panel.drafts["start"] = SectionDraft(
            rows=(ConditionRow(kind="hold", value=1.0),)
        )

        with patch("zebtrack.ui.dialogs.live_analysis_dialog.messagebox.showerror") as error:
            assert dialog.validate() is False

        error.assert_called_once()
        assert dialog.result is None

    def test_external_trigger_with_an_arduino_window_is_refused(self, tkinter_root, test_settings):
        from zebtrack.core.conditions.presets import external_trigger_preset
        from zebtrack.core.services.external_trigger_gate import conflicting_triggers_message

        dialog = self._open(
            tkinter_root,
            test_settings,
            trigger_context={"external_trigger_mode": True, "use_arduino": True},
        )
        _load_drafts(dialog, external_trigger_preset())

        with patch("zebtrack.ui.dialogs.live_analysis_dialog.messagebox.showerror") as error:
            assert dialog.validate() is False

        error.assert_called_once()
        assert error.call_args.args[1] == conflicting_triggers_message()

    def test_external_trigger_alone_is_left_to_the_coordinator(self, tkinter_root, test_settings):
        """Trigger on, window not waiting for the Arduino: the coordinator asks, not us."""
        from zebtrack.ui.components.analysis_window_panel import SectionDraft

        dialog = self._open(
            tkinter_root,
            test_settings,
            trigger_context={"external_trigger_mode": True, "use_arduino": True},
        )
        dialog.analysis_window_panel.drafts["stop"] = SectionDraft(rows=(_end_of_video_row(),))

        assert self._accept(dialog) is True
        assert dialog.result["analysis_window"] is not None

    def test_arduino_window_without_an_arduino_is_refused(self, tkinter_root, test_settings):
        from zebtrack.core.conditions.presets import external_trigger_preset

        dialog = self._open(tkinter_root, test_settings)
        _load_drafts(dialog, external_trigger_preset())

        with patch("zebtrack.ui.dialogs.live_analysis_dialog.messagebox.showerror") as error:
            assert dialog.validate() is False

        assert "no Arduino is enabled" in error.call_args.args[1]

    def test_arduino_window_with_the_arduino_offline_is_refused(self, tkinter_root, test_settings):
        from zebtrack.core.conditions.presets import external_trigger_preset

        arduino = Mock()
        arduino.is_connected.return_value = False
        dialog = self._open(
            tkinter_root,
            test_settings,
            trigger_context={"use_arduino": True, "arduino_port": "COM3"},
            arduino_manager=arduino,
        )
        _load_drafts(dialog, external_trigger_preset())

        with patch("zebtrack.ui.dialogs.live_analysis_dialog.messagebox.showerror") as error:
            assert dialog.validate() is False

        assert "not connected (port COM3)" in error.call_args.args[1]

    def test_arduino_window_with_a_ready_arduino_is_accepted(self, tkinter_root, test_settings):
        from zebtrack.core.conditions.presets import external_trigger_preset

        arduino = Mock()
        arduino.is_connected.return_value = True
        dialog = self._open(
            tkinter_root,
            test_settings,
            trigger_context={"use_arduino": True},
            arduino_manager=arduino,
        )
        _load_drafts(dialog, external_trigger_preset())

        assert self._accept(dialog) is True
        assert dialog.result["analysis_window"] == external_trigger_preset().model_dump(
            mode="json", by_alias=True
        )


class TestWindowTriggerRejection:
    """The dialog's reading of ``decide_external_trigger`` (fast: no Tk)."""

    def test_allowed_decisions_have_no_reason(self):
        from zebtrack.core.services.external_trigger_gate import ExternalTriggerDecision
        from zebtrack.ui.dialogs.live_analysis_dialog import window_trigger_rejection

        assert window_trigger_rejection(ExternalTriggerDecision.PROCEED, {}) is None
        # The legacy trigger alone is the coordinator's confirmation, not a refusal.
        assert window_trigger_rejection(ExternalTriggerDecision.ARM_AND_WAIT, {}) is None

    def test_conflicting_triggers_reuse_the_gate_message(self):
        from zebtrack.core.services.external_trigger_gate import (
            ExternalTriggerDecision,
            conflicting_triggers_message,
        )
        from zebtrack.ui.dialogs.live_analysis_dialog import window_trigger_rejection

        reason = window_trigger_rejection(ExternalTriggerDecision.REJECT_CONFLICTING_TRIGGERS, {})

        assert reason == conflicting_triggers_message()

    def test_no_arduino_is_explained(self):
        from zebtrack.core.services.external_trigger_gate import ExternalTriggerDecision
        from zebtrack.ui.dialogs.live_analysis_dialog import window_trigger_rejection

        reason = window_trigger_rejection(ExternalTriggerDecision.REJECT_NO_ARDUINO, {})

        assert reason is not None and "no Arduino is enabled" in reason

    def test_offline_names_the_port_when_known(self):
        from zebtrack.core.services.external_trigger_gate import ExternalTriggerDecision
        from zebtrack.ui.dialogs.live_analysis_dialog import window_trigger_rejection

        offline = ExternalTriggerDecision.REJECT_ARDUINO_OFFLINE
        with_port = window_trigger_rejection(offline, {"arduino_port": " COM3 "})
        without_port = window_trigger_rejection(offline, {})

        assert with_port is not None and "not connected (port COM3)." in with_port
        assert without_port is not None and "not connected." in without_port

    def test_dialog_keeps_only_the_trigger_keys(self):
        """The open project's data reaches the gate filtered and copied, never aliased."""
        from zebtrack.ui.dialogs.live_analysis_dialog import TRIGGER_CONTEXT_KEYS

        assert TRIGGER_CONTEXT_KEYS == ("external_trigger_mode", "use_arduino", "arduino_port")


# ==============================================================================
# A6-04: camera detection on dialog open runs off the Tk thread
# ==============================================================================


class TestBarnesCeilingBeforeStart:
    """Round 1 of the hub review: a live session the window stops early is lost for
    good, so a Barnes window whose ceiling is not the trial ceiling asks first."""

    @staticmethod
    def _dialog(protocol: str, ceiling: float | None):
        from types import SimpleNamespace

        from zebtrack.core.services.experiment_profile import ProtocolId
        from zebtrack.ui.dialogs.live_analysis_dialog import LiveAnalysisDialog

        dialog = object.__new__(LiveAnalysisDialog)
        dialog.behavioral_config_widget = SimpleNamespace(  # type: ignore[assignment]
            current_profile=lambda: SimpleNamespace(protocol=ProtocolId(protocol)),
            trial_ceiling_s=lambda: ceiling,
        )
        return dialog

    @staticmethod
    def _window(max_s: float) -> dict:
        from zebtrack.core.conditions.presets import barnes_maze_preset_v2

        return barnes_maze_preset_v2(max_s=max_s).model_dump(mode="json", by_alias=True)

    def test_a_sooner_window_asks_and_a_no_keeps_the_dialog_open(self):
        dialog = self._dialog("barnes", 240.0)

        with patch(
            "zebtrack.ui.dialogs.live_analysis_dialog.messagebox.askyesno", return_value=False
        ) as ask:
            started = dialog._confirm_barnes_ceiling(self._window(180.0))

        assert started is False
        title, message = ask.call_args[0]
        assert title == "Barnes Trial Ceiling"
        assert message.startswith(
            "The analysis window stops the session at most 180 s after the start, before "
            "the Barnes trial ceiling of 240 s. A live session that stops early cannot be "
            "recorded again"
        )

    def test_a_later_window_asks_too_and_a_yes_starts(self):
        dialog = self._dialog("barnes", 240.0)

        with patch(
            "zebtrack.ui.dialogs.live_analysis_dialog.messagebox.askyesno", return_value=True
        ) as ask:
            started = dialog._confirm_barnes_ceiling(self._window(300.0))

        assert started is True
        assert "past the Barnes trial ceiling of 240 s" in ask.call_args[0][1]

    @pytest.mark.parametrize(
        ("protocol", "ceiling", "window"),
        [("barnes", 240.0, 240.0), ("generic", 240.0, 180.0), ("barnes", None, 180.0)],
    )
    def test_nothing_to_ask(self, protocol, ceiling, window):
        dialog = self._dialog(protocol, ceiling)

        with patch("zebtrack.ui.dialogs.live_analysis_dialog.messagebox.askyesno") as ask:
            started = dialog._confirm_barnes_ceiling(self._window(window))

        assert started is True
        ask.assert_not_called()

    @pytest.mark.parametrize("answer", [False, True])
    def test_start_validation_asks_and_honours_the_answer(self, answer):
        from types import SimpleNamespace

        from zebtrack.core.conditions.presets import barnes_maze_preset_v2

        dialog = self._dialog("barnes", 240.0)
        spec = barnes_maze_preset_v2(max_s=180.0)
        dialog.analysis_window_panel = SimpleNamespace(  # type: ignore[assignment]
            current_spec=lambda: spec
        )
        dialog._trigger_context = {}
        dialog._arduino_manager = None

        with patch(
            "zebtrack.ui.dialogs.live_analysis_dialog.messagebox.askyesno", return_value=answer
        ) as ask:
            accepted = dialog._validate_analysis_window()

        ask.assert_called_once()
        assert accepted is answer
        assert dialog._analysis_window_spec is (spec if answer else None)

    def test_a_window_without_a_ceiling_asks_nothing(self):
        dialog = self._dialog("barnes", 240.0)

        with patch("zebtrack.ui.dialogs.live_analysis_dialog.messagebox.askyesno") as ask:
            started = dialog._confirm_barnes_ceiling({"stop": {"kind": "end_of_stream"}})

        assert started is True
        ask.assert_not_called()


def _detection_only_dialog():
    """LiveAnalysisDialog stub with just the widgets ``_detect_cameras`` touches."""
    from types import SimpleNamespace
    from typing import Any, cast
    from unittest.mock import MagicMock

    from tests.utils.deferring_tk import bind_deferring_tk

    dialog = cast(Any, LiveAnalysisDialog.__new__(LiveAnalysisDialog))
    dialog.camera_status_label = MagicMock()
    dialog.camera_combo = {}
    dialog.camera_index_map = {}
    selection = SimpleNamespace(value="")
    dialog.camera_selection_var = SimpleNamespace(
        get=lambda: selection.value, set=lambda v: setattr(selection, "value", v)
    )
    return dialog, bind_deferring_tk(dialog)


def test_detect_cameras_runs_enumeration_off_tk_and_fills_the_combo_on_tk():
    import threading

    threads: list = []
    cams = [{"index": 3, "description": "Cam three"}]

    def _detect(*_a, **_k):
        threads.append(threading.current_thread())
        return cams

    dialog, tk_loop = _detection_only_dialog()
    with patch(
        "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras",
        side_effect=_detect,
    ):
        dialog._detect_cameras()
        # Returned immediately: only the "Detecting..." label, no results yet.
        dialog.camera_status_label.config.assert_called_once_with(text="Detecting...", fg="blue")
        assert dialog.camera_combo == {}
        dialog._detect_cameras()  # re-entry while in flight is ignored
        tk_loop.run_until_idle()

    assert len(threads) == 1
    assert threads[0] is not threading.main_thread()
    assert dialog.camera_combo["values"] == ["Cam three"]
    assert dialog.camera_index_map == {"Cam three": 3}
    assert dialog.camera_selection_var.get() == "Cam three"
    dialog.camera_status_label.config.assert_called_with(text="✓ 1 camera detected", fg="green")


def test_detect_cameras_failure_is_reported_on_tk_and_allows_a_retry():
    import threading

    shown: list = []
    dialog, tk_loop = _detection_only_dialog()
    with (
        patch(
            "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras",
            side_effect=RuntimeError("driver gone"),
        ),
        patch(
            "zebtrack.ui.dialogs.live_analysis_dialog.messagebox.showerror",
            side_effect=lambda *a, **k: shown.append((a, threading.current_thread())),
        ),
    ):
        dialog._detect_cameras()
        tk_loop.run_until_idle()

    assert len(shown) == 1
    (title, message), thread = shown[0]
    assert title == "Detection Error"
    assert "driver gone" in message
    assert thread is threading.main_thread()
    dialog.camera_status_label.config.assert_called_with(text="✗ Error detecting cameras", fg="red")
    assert dialog._camera_detection_pending is False


class TestFreezeStopTimeWithoutAWindow:
    """F2 pragma review: a TclError from the bar must not skip the ETA reset.

    ``object.__new__`` because the real window needs a display; the method under
    test is the real ``_freeze_stop_time``.
    """

    def test_bar_torn_down_at_stop_still_resets_the_eta(self):
        import tkinter

        window = object.__new__(LivePreviewWindow)
        window.stop_time_label = Mock()
        window.eta_label = Mock()
        window.progress_bar = Mock()
        window.progress_bar.stop.side_effect = tkinter.TclError("invalid command name")

        window._freeze_stop_time()

        window.progress_bar.stop.assert_called_once_with()
        window.eta_label.config.assert_called_once_with(text="--")
        clock = window.stop_time_label.config.call_args.kwargs["text"]
        assert len(clock.split(":")) == 3


# ==============================================================================
# ADR-014 — experiment profile in the ad-hoc live dialog
# ==============================================================================


def _pick_profile(combo, choices, token) -> None:
    label = next(text for text, value in choices if value == token)
    combo.set(label)
    combo.event_generate("<<ComboboxSelected>>")


@pytest.mark.gui
class TestLiveAnalysisDialogExperimentProfile:
    @pytest.fixture
    def dialog(self, tkinter_root, test_settings):
        from zebtrack.ui.dialogs.live_analysis_dialog import LiveAnalysisDialog as Dialog

        with patch.object(Dialog, "wait_window"):
            with patch(
                "zebtrack.core.services.wizard_service.WizardService.detect_available_cameras",
                return_value=[],
            ):
                built = Dialog(tkinter_root, settings_obj=test_settings)
                tkinter_root.update_idletasks()
                yield built

    def test_the_dialog_asks_the_profile_and_the_trial_type(self, dialog):
        widget = dialog.behavioral_config_widget

        assert widget.animal_model_combo is not None
        assert widget.protocol_combo is not None
        assert widget.trial_type_combo is not None

    def test_it_starts_on_the_legacy_profile(self, dialog):
        values = dialog.behavioral_config_widget.get_values()

        assert values["animal_model"] == "zebrafish"
        assert values["protocol"] == "generic"

    def test_choosing_barnes_pins_the_analysis_interval_to_every_frame(self, dialog):
        widget = dialog.behavioral_config_widget

        _pick_profile(widget.protocol_combo, protocol_choices(), "barnes")

        assert dialog.analysis_interval_var.get() == 1

    def test_choosing_a_rodent_swaps_in_the_rodent_freezing_numbers_and_back(self, dialog):
        widget = dialog.behavioral_config_widget
        baseline = (dialog.freeze_thresh_var.get(), dialog.freeze_dur_var.get())

        _pick_profile(widget.animal_model_combo, animal_model_choices(), "rodent")
        assert (dialog.freeze_thresh_var.get(), dialog.freeze_dur_var.get()) == (2.0, 1.0)

        _pick_profile(widget.animal_model_combo, animal_model_choices(), "zebrafish")
        assert (dialog.freeze_thresh_var.get(), dialog.freeze_dur_var.get()) == baseline

    def test_the_result_carries_the_profile_and_the_sessions_default_trial_type(self, dialog):
        widget = dialog.behavioral_config_widget
        _pick_profile(widget.protocol_combo, protocol_choices(), "barnes")
        _pick_profile(widget.trial_type_combo, trial_type_choices(), "probe")
        dialog.camera_index_map = {"Camera 0": 0}
        dialog.camera_selection_var.set("Camera 0")

        dialog.apply()

        block = dialog.result["behavioral_analysis"]
        assert block["animal_model"] == "rodent"
        assert block["protocol"] == "barnes"
        assert block["aquarium_perspective"] == "top_down"
        assert block["protocol_params"] == {"barnes": {"default_trial_type": "probe"}}
        assert dialog.result["analysis_interval_frames"] == 1

    def test_leaving_barnes_puts_the_previous_interval_back(self, dialog):
        widget = dialog.behavioral_config_widget
        dialog.analysis_interval_var.set(7)

        _pick_profile(widget.protocol_combo, protocol_choices(), "barnes")
        assert dialog.analysis_interval_var.get() == 1
        _pick_profile(widget.protocol_combo, protocol_choices(), "generic")

        assert dialog.analysis_interval_var.get() == 7

    def test_a_second_barnes_pick_does_not_forget_the_original_interval(self, dialog):
        widget = dialog.behavioral_config_widget
        dialog.analysis_interval_var.set(7)

        _pick_profile(widget.protocol_combo, protocol_choices(), "barnes")
        _pick_profile(widget.trial_type_combo, trial_type_choices(), "probe")
        _pick_profile(widget.protocol_combo, protocol_choices(), "generic")

        assert dialog.analysis_interval_var.get() == 7

    def test_a_hand_edited_freezing_value_survives_a_protocol_change(self, dialog):
        widget = dialog.behavioral_config_widget
        _pick_profile(widget.animal_model_combo, animal_model_choices(), "rodent")
        dialog.freeze_thresh_var.set(3.5)

        _pick_profile(widget.protocol_combo, protocol_choices(), "barnes")
        _pick_profile(widget.trial_type_combo, trial_type_choices(), "probe")

        assert dialog.freeze_thresh_var.get() == 3.5
