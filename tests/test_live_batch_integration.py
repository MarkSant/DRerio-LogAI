"""Integration tests for LiveBatchCoordinator with wizard workflow (v2.3.0)."""

from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock

from pandas import DataFrame

from tests.helpers.fake_backends import stop_session_that_completes
from zebtrack.coordinators.live_batch_coordinator import LiveBatchCoordinator
from zebtrack.coordinators.live_camera_session_coordinator import LiveCameraSessionCoordinator
from zebtrack.core.services.live_start_outcome import LiveStartOutcome


def test_wizard_to_batch_coordinator_flow(test_settings, tmp_path):
    """Test complete flow from wizard metadata to batch report.

    Simulates user filling wizard with experimental metadata and verifies
    that batch coordinator correctly groups sessions by group/day/*.
    Each subject creates a separate session but they share the same batch.
    """
    # Setup
    batch_coord = LiveBatchCoordinator(
        project_manager=MagicMock(),
        analysis_service=MagicMock(),
        state_manager=MagicMock(),
        settings_obj=test_settings,
    )

    # Simulate 3 sessions from wizard with same group/day
    # Note: Batch key is group_day_*, so all these sessions should be in different batches
    # since LiveBatchCoordinator uses actual subject_id in key construction
    wizard_sessions = [
        {
            "experimental_group": "Controle",
            "experiment_day": "Dia_1",
            "subject_id": "Peixe_01",
            "is_batch_last_session": False,
        },
        {
            "experimental_group": "Controle",
            "experiment_day": "Dia_1",
            "subject_id": "Peixe_01",  # Same subject = same batch
            "is_batch_last_session": False,
        },
        {
            "experimental_group": "Controle",
            "experiment_day": "Dia_1",
            "subject_id": "Peixe_01",  # Same subject = same batch
            "is_batch_last_session": True,  # ← Last session
        },
    ]

    batch_ids = []
    for i, session in enumerate(wizard_sessions):
        # Transform wizard field names to batch metadata keys (like SessionCoordinator does)
        metadata = {
            "group": session["experimental_group"],
            "day": session["experiment_day"],
            "subject_id": session["subject_id"],
            "timestamp": datetime.now().isoformat(),
        }

        batch_id = batch_coord.register_session(
            experiment_id=f"exp_{session['subject_id']}_{i}",
            video_path=tmp_path / f"{session['subject_id']}_{i}.mp4",
            metadata=metadata,
        )
        batch_ids.append(batch_id)

    # Assert: All sessions in same batch (same group/day/subject)
    assert len(set(batch_ids)) == 1, "All sessions should have same batch_id"

    # Assert: Batch has correct session count
    # Batch key format: {group}_{day}_{subject}
    batch_key = "Controle_Dia_1_Peixe_01"
    batch = batch_coord._active_batches.get(batch_key)
    assert batch is not None, (
        f"Batch not found. Available batches: {list(batch_coord._active_batches.keys())}"
    )
    assert batch.session_count == 3


def test_session_coordinator_batch_registration(test_settings, tmp_path):
    """Test LiveCameraSessionCoordinator correctly registers sessions with batch coordinator."""
    # Setup mocks
    mock_live_camera_service = MagicMock()
    mock_live_camera_service.current_output_dir = tmp_path
    mock_project_manager = MagicMock()
    mock_detector_service = MagicMock()

    # Create batch coordinator
    mock_analysis_service = MagicMock()
    batch_coord = LiveBatchCoordinator(
        project_manager=mock_project_manager,
        analysis_service=mock_analysis_service,
        state_manager=MagicMock(),
        settings_obj=test_settings,
    )

    # Create live camera session coordinator with batch coordinator
    session_coord = LiveCameraSessionCoordinator(
        state_manager=MagicMock(),
        live_camera_service=mock_live_camera_service,
        project_manager=mock_project_manager,
        detector_service=mock_detector_service,
        settings_obj=test_settings,
        live_calibration_coordinator=MagicMock(),
        live_batch_coordinator=batch_coord,
    )

    # Simulate wizard data with batch metadata
    wizard_data = {
        "experimental_group": "Tratado",
        "experiment_day": "Dia_2",
        "subject_id": "Peixe_05",
        "is_batch_last_session": False,
        "recording_duration_s": 300.0,
        "camera_index": 0,
    }

    # Create mock video file
    video_file = tmp_path / "live_recording.mp4"
    video_file.touch()

    # Start session with wizard data
    session_coord._active_live_session_id = "test_session_001"
    session_coord._active_wizard_data = wizard_data

    # Normal completion (timer/service auto-stop) flows through the service
    # callback with cancelled=False and SHOULD register the batch. Manual cancel
    # goes through stop_live_session (cancelled=True) and is covered separately.
    session_coord._on_live_service_session_stopped(cancelled=False)

    # Verify batch was registered - batch key format: {group}_{day}_{subject_id}
    batch_key = "Tratado_Dia_2_Peixe_05"
    assert batch_key in batch_coord._active_batches
    assert batch_coord._active_batches[batch_key].session_count == 1


def test_cancelled_session_not_registered(test_settings, tmp_path):
    """Manual cancel must NOT register a batch and must ask the service to
    discard the session (``stop_session(cancelled=True)``)."""
    mock_live_camera_service = MagicMock()
    mock_live_camera_service.current_output_dir = tmp_path
    mock_live_camera_service.stop_session.side_effect = stop_session_that_completes()
    mock_project_manager = MagicMock()

    batch_coord = LiveBatchCoordinator(
        project_manager=mock_project_manager,
        analysis_service=MagicMock(),
        state_manager=MagicMock(),
        settings_obj=test_settings,
    )
    session_coord = LiveCameraSessionCoordinator(
        state_manager=MagicMock(),
        live_camera_service=mock_live_camera_service,
        project_manager=mock_project_manager,
        detector_service=MagicMock(),
        settings_obj=test_settings,
        live_calibration_coordinator=MagicMock(),
        live_batch_coordinator=batch_coord,
    )

    session_coord._active_live_session_id = "test_session_cancel"
    session_coord._active_wizard_data = {
        "experimental_group": "Tratado",
        "experiment_day": "Dia_2",
        "subject_id": "Peixe_05",
        "recording_duration_s": 300.0,
        "camera_index": 0,
    }

    success = session_coord.stop_live_session()

    assert success
    # Cancel must NOT register any batch in the project.
    assert batch_coord._active_batches == {}
    # And the service must be told to discard the partial session.
    mock_live_camera_service.stop_session.assert_called_once()
    assert mock_live_camera_service.stop_session.call_args.kwargs["cancelled"] is True


def test_persist_live_multi_aquarium_outputs_from_session_subdirectories(test_settings, tmp_path):
    """Live session artifacts under aquarium_N directories populate multi-output flags."""
    session_dir = tmp_path / "live_20260723_100000"
    video_path = session_dir / "live_recording.mp4"
    video_path.parent.mkdir()
    video_path.touch()
    for aquarium_id in (1, 2):
        aquarium_dir = session_dir / f"aquarium_{aquarium_id}"
        aquarium_dir.mkdir()
        (aquarium_dir / f"1_ProcessingArea_exp_aquarium_{aquarium_id}.parquet").touch()
        (aquarium_dir / f"2_AreasOfInterest_exp_aquarium_{aquarium_id}.parquet").touch()
        (aquarium_dir / f"3_CoordMovimento_exp_aquarium_{aquarium_id}.parquet").touch()

    project_manager = MagicMock()
    project_manager.project_data = {"batches": []}
    project_manager.find_video_entry.side_effect = lambda path: next(
        (
            video
            for batch in project_manager.project_data["batches"]
            for video in batch["videos"]
            if video["path"] == path
        ),
        None,
    )
    coordinator = LiveBatchCoordinator(
        project_manager=project_manager,
        analysis_service=MagicMock(),
        state_manager=MagicMock(),
        settings_obj=test_settings,
    )

    coordinator._persist_session_to_project_data(
        experiment_id="exp",
        video_path=Path(video_path),
        metadata={"group": "Controle", "day": 1, "subject_id": "S01"},
    )

    entry = project_manager.project_data["batches"][0]["videos"][0]
    assert entry["status"] == "processed"
    assert entry["has_trajectory"] is True
    project_manager.register_multi_aquarium_outputs.assert_called_once()
    registered_outputs = project_manager.register_multi_aquarium_outputs.call_args.kwargs[
        "outputs_by_aquarium"
    ]
    assert set(registered_outputs) == {0, 1}


def _make_session_coordinator(test_settings, **overrides):
    """Build a LiveCameraSessionCoordinator with fully mocked dependencies."""
    kwargs = {
        "state_manager": MagicMock(),
        "live_camera_service": MagicMock(),
        "project_manager": MagicMock(),
        "detector_service": MagicMock(),
        "settings_obj": test_settings,
        "live_calibration_coordinator": MagicMock(),
        "live_batch_coordinator": MagicMock(),
    }
    kwargs.update(overrides)
    return LiveCameraSessionCoordinator(**kwargs)


def test_prepare_analysis_tab_calls_all_three_helpers(test_settings):
    """O helper unificado executa as três preparações da aba Análise."""
    coord = _make_session_coordinator(test_settings)
    coord._reset_live_progress_display = MagicMock()
    coord._resubscribe_canvas_live_frames = MagicMock()
    coord._activate_live_analysis_view = MagicMock()

    coord._prepare_analysis_tab_for_live_session()

    coord._reset_live_progress_display.assert_called_once()
    coord._resubscribe_canvas_live_frames.assert_called_once()
    coord._activate_live_analysis_view.assert_called_once()


def test_start_live_project_session_prepares_analysis_tab(test_settings):
    """Regressão: o fluxo do grid de projeto ao vivo NÃO passava pela preparação
    da aba Análise (só start_live_session passava), então a 2ª gravação ficava
    com o preview congelado (canvas sem re-inscrição, analysis_active=False)."""
    coord = _make_session_coordinator(test_settings)
    coord.project_manager.get_project_type.return_value = "live"
    coord.project_manager.project_data = {
        "recording_duration_s": 30.0,
        "analysis_interval_frames": 1,
        "display_interval_frames": 1,
    }
    coord.live_camera_service.start_session.return_value = True

    coord._prepare_analysis_tab_for_live_session = MagicMock()
    coord._resolve_session_paths = MagicMock(return_value=(None, None))
    coord._publish_live_analysis_metadata = MagicMock()
    coord._publish_live_task_status = MagicMock()
    coord._set_live_analysis_ui_state = MagicMock()

    success = coord.start_live_project_session(
        day=1,
        group="Controle",
        subject="1",
        camera_index_override=0,
        zones_validated=True,
    )

    assert success
    coord._prepare_analysis_tab_for_live_session.assert_called_once()


def test_start_session_from_config_prepares_analysis_tab(test_settings):
    """O fluxo ad-hoc (SingleVideoConfigDialog) também deve preparar a aba Análise."""
    coord = _make_session_coordinator(test_settings)
    coord.live_camera_service.start_session.return_value = True

    coord._prepare_analysis_tab_for_live_session = MagicMock()
    coord._resolve_session_paths = MagicMock(return_value=(None, None))
    coord._publish_live_analysis_metadata = MagicMock()
    coord._publish_live_task_status = MagicMock()
    coord._set_live_analysis_ui_state = MagicMock()

    config = {
        "camera_index": 0,
        "duration_s": 30.0,
        "experiment_id": "adhoc_test",
        "analysis_interval_frames": 1,
        "display_interval_frames": 1,
        "record_video": True,
        "animals_per_aquarium": 1,
    }
    success = coord.start_session_from_config(config, zones_validated=True)

    assert success
    coord._prepare_analysis_tab_for_live_session.assert_called_once()


def test_start_session_from_config_threads_perspective_and_output_folder(test_settings):
    """Fluxo ad-hoc (LiveAnalysisDialog): a perspectiva comportamental e a pasta
    de saída escolhida pelo usuário devem chegar ao serviço.

    - ``behavioral_analysis`` (com ``aquarium_perspective``) entra no
      ``analysis_config`` (senão o relatório cai no default lateral/geotaxia).
    - ``output_folder`` é repassado como ``override`` para ``_resolve_session_paths``
      (senão salva sempre em ``live_analysis_sessions/``).
    """
    coord = _make_session_coordinator(test_settings)
    coord.live_camera_service.start_session.return_value = True

    coord._prepare_analysis_tab_for_live_session = MagicMock()
    coord._resolve_session_paths = MagicMock(return_value=("D:/saidas/ao_vivo", None))
    coord._publish_live_analysis_metadata = MagicMock()
    coord._publish_live_task_status = MagicMock()
    coord._set_live_analysis_ui_state = MagicMock()

    config = {
        "camera_index": 0,
        "duration_s": 30.0,
        "experiment_id": "adhoc_persp",
        "analysis_interval_frames": 1,
        "display_interval_frames": 1,
        "record_video": True,
        "animals_per_aquarium": 1,
        "behavioral_analysis": {"aquarium_perspective": "top_down"},
        "output_folder": "D:/saidas/ao_vivo",
    }
    success = coord.start_session_from_config(config, zones_validated=True)

    assert success

    # output_folder vira override no resolvedor de caminhos
    _, resolve_kwargs = coord._resolve_session_paths.call_args
    assert resolve_kwargs.get("override") == "D:/saidas/ao_vivo"

    # behavioral_analysis (perspectiva) entra no analysis_config do serviço
    _, start_kwargs = coord.live_camera_service.start_session.call_args
    analysis_config = start_kwargs["analysis_config"]
    assert analysis_config["behavioral_analysis"] == {"aquarium_perspective": "top_down"}
    assert start_kwargs["output_base_dir"] == "D:/saidas/ao_vivo"


def test_activate_live_analysis_view_re_enables_rendering(test_settings):
    """``_activate_live_analysis_view`` religa ``analysis_active`` e reabre a aba.

    Regressão: a pós-análise do 1º vídeo concluído chama
    ``stop_analysis_view_mode`` (analysis_active=False + aba de zonas); a 2ª
    gravação recebia os frames mas ``update_video_frame`` não desenhava porque a
    flag continuava False.
    """
    session_coord = LiveCameraSessionCoordinator(
        state_manager=MagicMock(),
        live_camera_service=MagicMock(),
        project_manager=MagicMock(),
        detector_service=MagicMock(),
        settings_obj=test_settings,
        live_calibration_coordinator=MagicMock(),
        live_batch_coordinator=MagicMock(),
    )

    # Simula o estado deixado pela pós-análise do vídeo anterior.
    fake_view = MagicMock()
    fake_view.analysis_active = False
    session_coord.view = fake_view
    session_coord.root = None  # _apply roda de forma síncrona

    session_coord._activate_live_analysis_view()

    assert fake_view.analysis_active is True
    fake_view.analysis_view_controller.switch_to_analysis_view.assert_called_once()


def test_batch_metadata_incomplete_skips_registration(test_settings, tmp_path):
    """Test that incomplete batch metadata skips registration gracefully."""
    # Setup mocks
    mock_live_camera_service = MagicMock()
    mock_live_camera_service.current_output_dir = tmp_path
    mock_project_manager = MagicMock()
    mock_detector_service = MagicMock()
    mock_analysis_service = MagicMock()

    batch_coord = LiveBatchCoordinator(
        project_manager=mock_project_manager,
        analysis_service=mock_analysis_service,
        state_manager=MagicMock(),
        settings_obj=test_settings,
    )

    session_coord = LiveCameraSessionCoordinator(
        state_manager=MagicMock(),
        live_camera_service=mock_live_camera_service,
        project_manager=mock_project_manager,
        detector_service=mock_detector_service,
        settings_obj=test_settings,
        live_calibration_coordinator=MagicMock(),
        live_batch_coordinator=batch_coord,
    )

    # Incomplete wizard data (missing subject_id)
    wizard_data = {
        "experimental_group": "Controle",
        "experiment_day": "Dia_1",
        "subject_id": None,  # Missing!
        "is_batch_last_session": False,
    }

    session_coord._active_live_session_id = "test_session_002"
    session_coord._active_wizard_data = wizard_data
    mock_live_camera_service.stop_session.side_effect = stop_session_that_completes()

    # Should not raise error, just skip registration
    success = session_coord.stop_live_session()

    assert success
    # No batch should be created
    assert len(batch_coord._active_batches) == 0


def test_multi_aquarium_batch_registration(test_settings, tmp_path):
    """Test batch registration with multi-aquarium sessions.

    Per user requirement 3: Each aquarium treated as separate subject_id.
    """
    MagicMock()
    mock_live_camera_service = MagicMock()
    mock_live_camera_service.current_output_dir = tmp_path
    mock_project_manager = MagicMock()
    MagicMock()
    MagicMock()
    mock_analysis_service = MagicMock()

    batch_coord = LiveBatchCoordinator(
        project_manager=mock_project_manager,
        analysis_service=mock_analysis_service,
        state_manager=MagicMock(),
        settings_obj=test_settings,
    )

    # Register two aquariums from same session as separate subjects
    aquarium_0_data = {
        "group": "Controle",
        "day": "Dia_1",
        "subject_id": "Peixe_01_Aquario_0",
    }

    aquarium_1_data = {
        "group": "Controle",
        "day": "Dia_1",
        "subject_id": "Peixe_01_Aquario_1",
    }

    # Create mock video files
    video_0 = tmp_path / "live_recording_aquarium_0" / "recording.mp4"
    video_0.parent.mkdir(parents=True)
    video_0.touch()

    video_1 = tmp_path / "live_recording_aquarium_1" / "recording.mp4"
    video_1.parent.mkdir(parents=True)
    video_1.touch()

    # Register both aquariums
    batch_id_0 = batch_coord.register_session(
        experiment_id="exp_multi_aquarium",
        video_path=video_0,
        metadata=aquarium_0_data,
    )

    batch_id_1 = batch_coord.register_session(
        experiment_id="exp_multi_aquarium",
        video_path=video_1,
        metadata=aquarium_1_data,
    )

    # Both should be in DIFFERENT batches (each aquarium is separate subject_id)
    assert batch_id_0 != batch_id_1

    # Each batch should have 1 session
    batch_key_0 = "Controle_Dia_1_Peixe_01_Aquario_0"
    batch_key_1 = "Controle_Dia_1_Peixe_01_Aquario_1"

    assert batch_key_0 in batch_coord._active_batches
    assert batch_key_1 in batch_coord._active_batches

    assert batch_coord._active_batches[batch_key_0].session_count == 1
    assert batch_coord._active_batches[batch_key_1].session_count == 1


def test_register_session_detects_relatorio_excel_as_summary(test_settings, tmp_path):
    project_manager = MagicMock()
    project_manager.project_data = {"batches": []}

    batch_coord = LiveBatchCoordinator(
        project_manager=project_manager,
        analysis_service=MagicMock(),
        state_manager=MagicMock(),
        settings_obj=test_settings,
    )

    (tmp_path / "4_Relatorio_live_exp.xlsx").touch()

    batch_coord.register_session(
        experiment_id="live_exp",
        video_path=tmp_path / "live_exp.mp4",
        metadata={"group": "Controle", "day": "Dia_1", "subject_id": "Peixe_01"},
    )

    entry = project_manager.project_data["batches"][0]["videos"][0]
    assert entry["has_summary"] is True


def test_generate_unified_report_uses_parquet_files_summary_excel(test_settings, tmp_path):
    project_manager = MagicMock()
    project_manager.project_root = tmp_path
    project_manager.find_video_entry.return_value = {
        "parquet_files": {"summary_excel": (tmp_path / "4_Relatorio_live_exp.xlsx").as_posix()}
    }

    analysis_service = MagicMock()
    batch_coord = LiveBatchCoordinator(
        project_manager=project_manager,
        analysis_service=analysis_service,
        state_manager=MagicMock(),
        settings_obj=test_settings,
    )

    summary_path = tmp_path / "4_Relatorio_live_exp.xlsx"
    DataFrame({"metric": [1.0]}).to_excel(summary_path, index=False)

    batch = batch_coord._active_batches.setdefault(
        "Controle_Dia_1_Peixe_01",
        batch_coord._active_batches.get("Controle_Dia_1_Peixe_01")
        or __import__(
            "zebtrack.coordinators.live_batch_coordinator",
            fromlist=["BatchMetadata"],
        ).BatchMetadata(
            batch_id="batch_1",
            group="Controle",
            day="Dia_1",
            subject_id="Peixe_01",
            session_count=1,
            session_paths=[tmp_path / "live_exp.mp4"],
        ),
    )

    assert batch_coord._generate_unified_report(batch) is True
    analysis_service.aggregate_session_summaries.assert_called_once()
    assert analysis_service.aggregate_session_summaries.call_args[0][0] == [summary_path]


# ---------------------------------------------------------------------------
# mark_block_complete (lote por grupo+dia, sem depender de _active_batches)
# ---------------------------------------------------------------------------


def _make_coordinator(test_settings, event_bus=None):
    project_manager = MagicMock()
    project_manager.register_batch_outputs.return_value = True
    coordinator = LiveBatchCoordinator(
        project_manager=project_manager,
        analysis_service=MagicMock(),
        state_manager=MagicMock(),
        settings_obj=test_settings,
        event_bus=event_bus,
    )
    return coordinator, project_manager


def test_mark_block_complete_matches_active_batch_by_group_day(test_settings, tmp_path):
    """Lote em memória com day "Dia_1" casa com chamada day=1 (normalização)."""
    coordinator, project_manager = _make_coordinator(test_settings)
    coordinator.register_session(
        experiment_id="exp_1",
        video_path=tmp_path / "v.mp4",
        metadata={"group": "Controle", "day": "Dia_1", "subject_id": "S1"},
    )
    existing_id = next(iter(coordinator._active_batches.values())).batch_id

    ok = coordinator.mark_block_complete(
        "Controle", 1, unified_excel=tmp_path / "rel.xlsx", session_count=1
    )

    assert ok is True
    batch = next(iter(coordinator._active_batches.values()))
    assert batch.is_complete is True
    kwargs = project_manager.register_batch_outputs.call_args.kwargs
    assert kwargs["batch_id"] == existing_id
    assert kwargs["group"] == "Controle"
    assert kwargs["day"] == "1"
    assert kwargs["session_count"] == 1


def test_mark_block_complete_without_active_batch_persists_manual_id(test_settings, tmp_path):
    """Pós-reinício (_active_batches vazio): persiste com batch_id manual."""
    coordinator, project_manager = _make_coordinator(test_settings)

    ok = coordinator.mark_block_complete(
        "G01", "Dia 2", unified_excel=tmp_path / "rel.xlsx", session_count=3
    )

    assert ok is True
    kwargs = project_manager.register_batch_outputs.call_args.kwargs
    assert kwargs["batch_id"].startswith("manual_G01_Dia2_")
    assert kwargs["day"] == "Dia 2"
    assert kwargs["session_count"] == 3


def test_mark_block_complete_returns_false_when_persist_fails(test_settings, tmp_path):
    coordinator, project_manager = _make_coordinator(test_settings)
    project_manager.register_batch_outputs.return_value = False

    ok = coordinator.mark_block_complete(
        "G01", 1, unified_excel=tmp_path / "rel.xlsx", session_count=1
    )

    assert ok is False


def test_mark_block_complete_publishes_batch_completed_event(test_settings, tmp_path):
    event_bus = MagicMock()
    coordinator, _project_manager = _make_coordinator(test_settings, event_bus=event_bus)

    coordinator.mark_block_complete("G01", 1, unified_excel=tmp_path / "rel.xlsx", session_count=2)

    assert event_bus.publish.call_count == 1
    event = event_bus.publish.call_args.args[0]
    assert event.data.group == "G01"
    assert event.data.session_count == 2


def test_normalize_day_key_variants():
    norm = LiveBatchCoordinator._normalize_day_key
    assert norm(1) == "1"
    assert norm("1") == "1"
    assert norm("Dia 1") == "1"
    assert norm("Dia_01") == "1"
    assert norm("Dia_10") == "10"
    assert norm(None) == ""


# ---------------------------------------------------------------------------
# Modo de gatilho externo no caminho da grade de Progresso
# ---------------------------------------------------------------------------


def _make_trigger_coordinator(test_settings, project_data):
    """Coordinator de projeto live pronto para exercitar o gate de gatilho."""
    coord = _make_session_coordinator(test_settings)
    coord.project_manager.get_project_type.return_value = "live"
    coord.project_manager.project_data = project_data
    coord.live_camera_service.start_session.return_value = True
    coord.event_bus = MagicMock()

    coord._prepare_analysis_tab_for_live_session = MagicMock()
    coord._resolve_session_paths = MagicMock(return_value=(None, None))
    coord._publish_live_analysis_metadata = MagicMock()
    coord._publish_live_task_status = MagicMock()
    coord._set_live_analysis_ui_state = MagicMock()
    return coord


def test_external_trigger_arms_instead_of_recording(test_settings):
    """O bug que este gate fecha: com gatilho externo ligado, a grade gravava na
    hora e ignorava o sinal do Arduino."""
    coord = _make_trigger_coordinator(
        test_settings,
        {
            "recording_duration_s": 30.0,
            "external_trigger_mode": True,
            "use_arduino": True,
            "arduino_port": "COM3",
        },
    )

    success = coord.start_live_project_session(
        day=1, group="Controle", subject="1", zones_validated=True
    )

    assert success is False
    coord.live_camera_service.start_session.assert_not_called()
    assert coord._pending_trigger_context is not None
    assert coord.last_start_outcome is LiveStartOutcome.ARMED_TRIGGER


def test_external_trigger_without_arduino_is_refused(test_settings):
    """Gravar às cegas seria pior que recusar — o protocolo espera sincronia."""
    coord = _make_trigger_coordinator(
        test_settings,
        {"recording_duration_s": 30.0, "external_trigger_mode": True, "use_arduino": False},
    )

    success = coord.start_live_project_session(
        day=1, group="Controle", subject="1", zones_validated=True
    )

    assert success is False
    coord.live_camera_service.start_session.assert_not_called()
    assert coord._pending_trigger_context is None
    assert coord.last_start_outcome is LiveStartOutcome.FAILED_SHOWN


def test_arduino_start_code_records_the_armed_session(test_settings):
    coord = _make_trigger_coordinator(
        test_settings,
        {
            "recording_duration_s": 30.0,
            "external_trigger_mode": True,
            "use_arduino": True,
            "arduino_port": "COM3",
        },
    )
    coord.start_live_project_session(
        day=2, group="Tratado", subject="3", duration_s=600.0, zones_validated=True
    )
    assert coord.live_camera_service.start_session.call_count == 0

    coord.on_arduino_event(1)

    assert coord.live_camera_service.start_session.call_count == 1
    _args, kwargs = coord.live_camera_service.start_session.call_args
    assert kwargs["duration_s"] == 600.0
    assert kwargs["experiment_id"] == "day2_Tratado_3"
    # Desarmado: um segundo código 1 não pode disparar outra gravação.
    assert coord._pending_trigger_context is None
    coord.on_arduino_event(1)
    assert coord.live_camera_service.start_session.call_count == 1


def test_arduino_stop_code_disarms_pending_session(test_settings):
    coord = _make_trigger_coordinator(
        test_settings,
        {
            "recording_duration_s": 30.0,
            "external_trigger_mode": True,
            "use_arduino": True,
        },
    )
    coord.start_live_project_session(day=1, group="Controle", subject="1", zones_validated=True)

    coord.on_arduino_event(0)

    assert coord._pending_trigger_context is None
    coord.live_camera_service.start_session.assert_not_called()


def test_unknown_arduino_codes_are_ignored(test_settings):
    """A serial carrega ACKs e outros tokens que não são comandos de gravação."""
    coord = _make_trigger_coordinator(
        test_settings,
        {
            "recording_duration_s": 30.0,
            "external_trigger_mode": True,
            "use_arduino": True,
        },
    )
    coord.start_live_project_session(day=1, group="Controle", subject="1", zones_validated=True)

    for code in (2, 7, -1, 99):
        coord.on_arduino_event(code)

    assert coord._pending_trigger_context is not None
    coord.live_camera_service.start_session.assert_not_called()


def test_trigger_off_records_immediately(test_settings):
    """Sem gatilho externo, nada muda: grava na hora."""
    coord = _make_trigger_coordinator(
        test_settings,
        {"recording_duration_s": 30.0, "external_trigger_mode": False, "use_arduino": True},
    )

    success = coord.start_live_project_session(
        day=1, group="Controle", subject="1", zones_validated=True
    )

    assert success is True
    coord.live_camera_service.start_session.assert_called_once()
    assert coord._pending_trigger_context is None


def test_session_started_by_code_one_owns_code_zero(test_settings):
    """AUDIT §2: once code 1 cleared the pending arm, code 0 went to the legacy
    coordinator and the grid session never stopped."""
    coord = _make_trigger_coordinator(
        test_settings,
        {"recording_duration_s": 30.0, "external_trigger_mode": True, "use_arduino": True},
    )
    coord.start_live_project_session(day=1, group="Controle", subject="1", zones_validated=True)
    assert coord.owns_arduino_events() is True  # armed

    coord.on_arduino_event(1)

    assert coord._pending_trigger_context is None
    assert coord.owns_arduino_events() is True  # the triggered session runs


def test_main_view_model_routes_code_zero_to_the_triggered_grid_session(test_settings):
    from types import SimpleNamespace
    from typing import Any, cast

    from zebtrack.core.main_view_model import MainViewModel

    coord = _make_trigger_coordinator(
        test_settings,
        {"recording_duration_s": 30.0, "external_trigger_mode": True, "use_arduino": True},
    )
    coord.live_camera_service.finish_session_early.return_value = True
    legacy = MagicMock()
    controller = MainViewModel.__new__(MainViewModel)
    controller.root = None
    controller.live_camera_session_coordinator = coord
    controller.hardware_vm = cast(Any, SimpleNamespace(recording_session_coordinator=legacy))
    coord.start_live_project_session(day=1, group="Controle", subject="1", zones_validated=True)

    controller.on_arduino_event(1)
    controller.on_arduino_event(0)

    legacy.on_arduino_event.assert_not_called()
    # code 0 = end of protocol: finish KEEPING the data, never discard
    coord.live_camera_service.finish_session_early.assert_called_once()
    coord.live_camera_service.stop_session.assert_not_called()


def test_untriggered_grid_session_does_not_claim_arduino_codes(test_settings):
    """A numeric line from a sensor must not stop a recording nobody armed."""
    coord = _make_trigger_coordinator(
        test_settings,
        {"recording_duration_s": 30.0, "external_trigger_mode": False, "use_arduino": True},
    )
    assert coord.start_live_project_session(
        day=1, group="Controle", subject="1", zones_validated=True
    )

    assert coord.is_live_session_active() is True
    assert coord.owns_arduino_events() is False


def test_stopping_the_triggered_session_releases_the_codes(test_settings):
    coord = _make_trigger_coordinator(
        test_settings,
        {"recording_duration_s": 30.0, "external_trigger_mode": True, "use_arduino": True},
    )
    coord.start_live_project_session(day=1, group="Controle", subject="1", zones_validated=True)
    coord.on_arduino_event(1)
    coord.live_camera_service.stop_session.side_effect = stop_session_that_completes()

    coord.stop_live_session(discard=True)

    assert coord.owns_arduino_events() is False
