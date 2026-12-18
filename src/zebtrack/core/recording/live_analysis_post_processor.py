"""Live Analysis Post-Processor — session completion, arena definition, reporting.

Extracted from LiveCameraService (Phase 2.2 decomposition).
Provides the ``LiveAnalysisPostProcessorMixin`` mixed into ``LiveCameraService``.
"""

from __future__ import annotations

import datetime
import glob
import math
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
import structlog

from zebtrack.analysis.analysis_service import resolve_sharp_turn_threshold
from zebtrack.analysis.protocols import protocol_inputs_of_entry
from zebtrack.core.services.experiment_profile import resolve_experiment_profile
from zebtrack.core.services.live_calibration_scale import resolve_live_pixel_per_cm
from zebtrack.core.services.live_trial import session_trial
from zebtrack.core.services.roi_rule_resolver import resolve_roi_rule
from zebtrack.core.services.trial_policy import TRIAL_COLUMN
from zebtrack.i18n import _

if TYPE_CHECKING:
    from zebtrack.analysis.time_base import TimeBase
    from zebtrack.core.detection import MultiAquariumZoneData
    from zebtrack.core.detection.multi_aquarium_detector import MultiAquariumDetector
    from zebtrack.core.main_view_model import MainViewModel
    from zebtrack.core.project.project_manager import ProjectManager
    from zebtrack.core.recording.recording_service import RecordingService
    from zebtrack.core.services.detector_service import DetectorService
    from zebtrack.core.state_manager import StateManager
    from zebtrack.io.camera import Camera
    from zebtrack.ui.dialogs import LivePreviewWindow
    from zebtrack.ui.event_bus_v2 import EventBusV2

log = structlog.get_logger()


class LiveAnalysisPostProcessorMixin:
    """Mixin providing session-completion, arena-definition, and reporting logic.

    Methods:
        _on_session_complete, _show_completion_message,
        _start_recording_after_arena, _define_arena_from_detections,
        _run_multi_aquarium_detection
    """

    # -- Typing stubs for attributes defined by LiveCameraService.__init__ --
    controller: MainViewModel | None
    state_manager: StateManager
    project_manager: ProjectManager
    recording_service: RecordingService
    detector_service: DetectorService
    settings: Any
    #: Cópia pristina das settings, injetada no ``LiveCameraService``.
    #: Só entra na resposta quando há PROJETO aberto — ver
    #: ``_build_post_analysis_service``.
    settings_baseline: Any
    recorder: Any
    event_bus: EventBusV2
    root: Any
    _lock: threading.Lock
    _analysis_completed: bool
    _session_duration_s: float
    _actual_fps: float
    _actual_height: int
    _actual_width: int
    _analysis_params: dict
    _experiment_id: str
    _current_base_name: str
    _animals_per_aquarium: int
    _aquarium_detection_phase: bool
    _detected_aquarium_bboxes: list
    _arena_defined_event: threading.Event
    _multi_aq_detector: MultiAquariumDetector | None
    analysis_interval_frames: int
    #: This session's aquariums when it films 2+ of them (``None`` otherwise),
    #: resolved once at session start by ``_resolve_session_multi_zone_data``.
    _live_multi_zone_data: MultiAquariumZoneData | None

    # Properties from facade
    camera: Camera | None
    preview_window: LivePreviewWindow | None
    is_capturing_for_video: bool
    current_output_dir: Path | None

    # Methods from other mixins
    def stop_session(  # type: ignore[empty-body]
        self,
        *,
        cancelled: bool = False,
        keep_data: bool = False,
        on_stopped: Callable[[bool], None] | None = None,
    ) -> bool: ...
    def _setup_session_timer(self, duration_s: float, output_dir: Path) -> None: ...

    if TYPE_CHECKING:
        # Defined by FrameProcessingMixin (earlier in the MRO); type-checker only.
        def _live_object_metadata(self) -> Any: ...
        def _live_recording_fps(self) -> float | None: ...

    def _build_post_analysis_service(self) -> Any:
        """AnalysisService da pós-análise ao vivo, já com a regra de ROI resolvida.

        A pós-análise lia só o ``Settings`` global e ignorava
        ``project_data["roi_settings"]`` — o relatório podia contar uma entrada
        que o Arduino (que resolve a regra pela mesma fonte) não disparou.

        De onde vêm os limiares
        -----------------------
        Os dois casos precisam de FONTES DIFERENTES, e tratá-los igual quebra um
        ou outro:

        * **Com projeto**, o snapshot (``projeto > baseline > default``). O
          objeto compartilhado carrega o que o último diálogo ad-hoc escreveu
          nele e nunca restaurou, então analisar uma sessão de projeto por ele
          aplicaria os limiares daquela outra execução — é o defeito que o #524
          mediu no pré-gravado (7 de 9 parâmetros mudavam), pela porta que
          continuava aberta no ao vivo.
        * **Sem projeto**, o objeto vivo. Aqui os valores do diálogo SÃO a
          intenção da sessão: o snapshot devolveria o baseline pristino e
          descartaria calado o que o operador acabou de digitar.

        Ou seja, a mesma precedência das outras correções deste fluxo — o
        projeto manda quando existe, e a escolha ad-hoc vale quando não há
        projeto para mandar.
        """
        from zebtrack.analysis.analysis_service import AnalysisService
        from zebtrack.core.services.project_settings_snapshot import (
            build_project_settings_snapshot,
        )

        project_data = getattr(self.project_manager, "project_data", None) or {}
        has_project = bool(getattr(self.project_manager, "project_path", None))

        if has_project:
            settings_for_analysis = build_project_settings_snapshot(
                self.settings,
                project_data,
                baseline=getattr(self, "settings_baseline", None),
            )
        else:
            settings_for_analysis = self.settings

        roi_rule = resolve_roi_rule(project_data, self.settings)
        return AnalysisService(settings_obj=settings_for_analysis, roi_rule=roi_rule)

    def _resolve_live_session_video_path(self, output_dir: Path) -> Path:
        """Resolve the canonical video path for the current live session."""
        for extension in (".mp4", ".avi", ".mkv"):
            candidates = sorted(output_dir.glob(f"*{extension}"))
            if candidates:
                return candidates[0]
        return output_dir / "live_recording.mp4"

    def _live_protocol_inputs(
        self, video_path: Path | str, behavioral_config: Mapping[str, Any] | None
    ) -> Mapping[str, Any]:
        """Per-protocol inputs of the session video's project entry (ADR-014).

        Looked up by PATH only (no stem fallback: a longitudinal project repeats a
        basename across days). A session that is not registered (ad-hoc live, or
        a project that registers the video after this analysis) has no inputs, so
        every protocol falls back to its project-level defaults; that is worth a
        warning only when the profile asks for a protocol.
        """
        finder = getattr(self.project_manager, "find_video_entry", None)
        entry = finder(path=str(video_path)) if callable(finder) else None
        if isinstance(entry, dict):
            return protocol_inputs_of_entry(entry)
        profile = resolve_experiment_profile(behavioral_config=behavioral_config)
        if not profile.is_generic:
            log.warning(
                "live_post_analysis.protocol_inputs.no_entry",
                video=str(video_path),
                protocol=profile.declared_protocol or profile.protocol.value,
            )
        return protocol_inputs_of_entry(None)

    def _resolve_post_analysis_scale(self) -> tuple[float, float, bool]:
        """Resolve ``(pixelcm_x, pixelcm_y, is_calibrated)`` for the post-analysis.

        Three levels, in this order — the first that answers wins:

        1. ``project_data["calibration"]`` — a live PROJECT is calibrated by the
           wizard, and that value is authoritative. Recomputing over it here
           would silently replace a homography-based scale with a bounding-box
           approximation.
        2. The aquarium dimensions the operator typed in ``LiveAnalysisDialog``,
           against the confirmed arena polygon. This is the AD-HOC path: it has
           no project, so level 1 is empty and only the dialog knows the real
           size.
        3. ``1.0`` — unknown scale. The caller MUST surface this to the user:
           every distance/velocity then comes out in pixels under a cm label,
           which is indistinguishable from a real measurement in the report.
        """
        project_data = getattr(self.project_manager, "project_data", None) or {}
        calib_data = project_data.get("calibration") or {}

        pixelcm_x = calib_data.get("pixelcm_x")
        pixelcm_y = calib_data.get("pixelcm_y")
        if pixelcm_x and pixelcm_y:
            return float(pixelcm_x), float(pixelcm_y), True

        params = self._analysis_params or {}
        zone_data = self.project_manager.get_zone_data() if self.project_manager else None
        polygon = getattr(zone_data, "polygon", None)
        scale = resolve_live_pixel_per_cm(
            polygon,
            params.get("aquarium_width_cm"),
            params.get("aquarium_height_cm"),
        )
        if scale is not None:
            log.info(
                "live_camera_service.post_analysis.scale_from_dialog",
                pixelcm_x=f"{scale[0]:.2f}",
                pixelcm_y=f"{scale[1]:.2f}",
            )
            return scale[0], scale[1], True

        log.warning(
            "live_camera_service.post_analysis.uncalibrated",
            has_polygon=bool(polygon),
            width_cm=params.get("aquarium_width_cm"),
            height_cm=params.get("aquarium_height_cm"),
        )
        return 1.0, 1.0, False

    #: Acima desta razão entre os px/cm dos dois eixos, a escala é suspeita.
    #:
    #: 1,25 dá folga para inclinação leve da câmera e distorção de lente, que
    #: produzem poucos por cento. O caso real que motivou o aviso estava em
    #: 1,59 — longe demais para ser óptica.
    MAX_PLAUSIBLE_SCALE_ANISOTROPY = 1.25

    def _warn_if_scale_is_anisotropic(
        self, warnings: list[str], pixelcm_x: float, pixelcm_y: float
    ) -> bool:
        """Avisa quando os px/cm dos dois eixos discordam demais.

        O aviso vai para ``validation_warnings``, que é o MESMO objeto que
        ``report["validacao"]["avisos"]`` — ou seja, sai carimbado no ``.docx``
        que o pesquisador lê, e não só num log que ninguém abre.

        Returns:
            ``True`` quando o aviso foi emitido.
        """
        if pixelcm_x <= 0 or pixelcm_y <= 0:
            return False

        larger, smaller = max(pixelcm_x, pixelcm_y), min(pixelcm_x, pixelcm_y)
        ratio = larger / smaller
        if ratio <= self.MAX_PLAUSIBLE_SCALE_ANISOTROPY:
            return False

        log.warning(
            "live_camera_service.post_analysis.anisotropic_scale",
            pixelcm_x=f"{pixelcm_x:.2f}",
            pixelcm_y=f"{pixelcm_y:.2f}",
            ratio=f"{ratio:.2f}",
        )
        warnings.append(
            _(
                "Scale differs by {percent:.0f}% between the axes "
                "({px_x:.1f} px/cm horizontally against {px_y:.1f} vertically). "
                "A camera facing the apparatus should give nearly the same value "
                "on both, so the arena dimensions entered probably do not "
                "match the real proportions. Distances and velocities are "
                "affected UNEVENLY by direction, which no single correction "
                "factor can undo — re-measure the arena and regenerate the "
                "report."
            ).format(percent=(ratio - 1) * 100, px_x=pixelcm_x, px_y=pixelcm_y)
        )
        return True

    def _publish_post_analysis_status(self, message: str) -> None:
        """Show a status line while the post-analysis thread runs.

        Best-effort: a missing bus never blocks the analysis itself.
        """
        if not self.event_bus:
            return
        try:
            from zebtrack.ui import payloads
            from zebtrack.ui.event_bus_v2 import Event, UIEvents

            self.event_bus.publish(
                Event(
                    type=UIEvents.UI_SET_STATUS,
                    data=payloads.StatusPayload(message=message),
                    source="LiveAnalysisPostProcessor",
                )
            )
        # except Exception justified: status feedback must never abort the
        # post-analysis that is about to produce the researcher's data.
        except Exception:
            log.debug("live_camera_service.post_analysis_status.failed", exc_info=True)

    def _resolve_live_reference_frame_path(self) -> Path | None:
        """Resolve the temporary live reference frame used by the zone editor."""
        if not self.project_manager:
            return None

        project_path = getattr(self.project_manager, "project_path", None)
        if not project_path:
            return None

        return Path(project_path) / "live_camera_reference_frame.png"

    def _resolve_live_multi_aquarium_zone_data(self, video_path: Path) -> Any | None:
        """Resolve multi-aquarium zone data for a live session.

        Live sessions often keep the active zones under the temporary
        ``live_camera_reference_frame.png`` key instead of the recorded video path.
        """
        if not self.project_manager:
            return None

        multi_zone_data = self.project_manager.get_multi_aquarium_zone_data(video_path)
        if multi_zone_data:
            return multi_zone_data

        reference_frame_path = self._resolve_live_reference_frame_path()
        if reference_frame_path is None:
            return None

        return self.project_manager.get_multi_aquarium_zone_data(reference_frame_path)

    def _collect_multi_aquarium_trajectory_outputs(
        self, output_dir: Path
    ) -> dict[int, dict[str, Path]]:
        """Collect per-aquarium trajectory outputs written by the live recorder."""
        outputs: dict[int, dict[str, Path]] = {}
        if not output_dir.exists():
            return outputs

        for item in sorted(output_dir.iterdir()):
            if not item.is_dir() or not item.name.startswith("aquarium_"):
                continue

            aq_suffix = item.name.removeprefix("aquarium_")
            if not aq_suffix.isdigit():
                continue

            trajectory_candidates = sorted(item.glob("3_CoordMovimento_*.parquet"))
            if not trajectory_candidates:
                continue

            aq_id = int(aq_suffix) - 1
            outputs[aq_id] = {
                "results_dir": item,
                "trajectory_path": trajectory_candidates[0],
            }

        return outputs

    def _session_trial_kwargs(self) -> dict[str, Any]:
        """``{"trial": n}`` for a session of a trials project, else ``{}`` (TASK-089).

        The start path stamped the trial on the session metadata
        (``live_trial.stamp_session_trial``); the registration stores it on the
        video entry, where the reports read it. Without trials the registration
        call is exactly the one it always was.
        """
        trial = session_trial(self._analysis_params or {})
        return {} if trial is None else {"trial": trial}

    def _publish_project_views_refresh(self, reason: str) -> None:
        """Publish a project-views refresh after live output changes."""
        if not self.event_bus:
            return

        from zebtrack.ui import payloads
        from zebtrack.ui.event_bus_v2 import Event, UIEvents

        self.event_bus.publish(
            Event(
                type=UIEvents.UI_REFRESH_PROJECT_VIEWS,
                data=payloads.ProjectViewsRefreshRequestedPayload(reason=reason),
            )
        )

    def _run_multi_aquarium_post_analysis(
        self,
        *,
        output_dir: Path,
        video_path: Path,
        analysis_service: Any,
        params: dict[str, Any],
        pixelcm_x: float,
        pixelcm_y: float,
        video_height: int,
        fps: float,
        trajectory_outputs: dict[int, dict[str, Path]],
    ) -> dict[str, int] | None:
        """Run post-analysis for live sessions recorded in multi-aquarium mode."""
        from zebtrack.analysis.reporters import export_multi_aquarium_reports

        multi_zone_data = self._resolve_live_multi_aquarium_zone_data(video_path)

        outputs_by_aquarium: dict[int, dict[str, Any]] = {}
        for aq_id, output in trajectory_outputs.items():
            entry: dict[str, Any] = {
                "results_dir": str(output["results_dir"]),
                "parquet_files": {"trajectory": str(output["trajectory_path"])},
            }
            if multi_zone_data is not None:
                aquarium = multi_zone_data.get_aquarium(aq_id)
                if aquarium is not None:
                    entry.update(
                        {
                            "group": aquarium.group,
                            "subject_id": aquarium.subject_id,
                            "day": aquarium.day,
                        }
                    )
            outputs_by_aquarium[aq_id] = entry

        analysis_params = self._analysis_params or {}
        # Sem guarda de projeto, pela mesma razão do caminho de aquário único:
        # o registro é o que faz a sessão aparecer na aba de Relatórios, e
        # ``register_processing_outputs`` já lida com a ausência de projeto.
        self.project_manager.register_processing_outputs(
            video_path=str(video_path),
            results_dir=str(output_dir),
            experiment_id=self._experiment_id,
            group=analysis_params.get("group"),
            day=analysis_params.get("day"),
            subject_id=analysis_params.get("subject_id"),
            polygon_source=analysis_params.get("polygon_source"),
            **self._session_trial_kwargs(),
        )

        if multi_zone_data is None:
            log.warning(
                "live_camera_service.multi_aquarium_zone_data_missing",
                output_dir=str(output_dir),
                video_path=str(video_path),
            )
            if self.project_manager.project_path and outputs_by_aquarium:
                self.project_manager.register_multi_aquarium_outputs(
                    video_path=str(video_path),
                    outputs_by_aquarium=outputs_by_aquarium,
                )
                self._publish_project_views_refresh("Live multi-aquarium outputs registered")
            return None

        aquarium_data_map: dict[int, tuple[pd.DataFrame, Any]] = {}
        windows: dict[int, Any] = {}
        time_bases: dict[int, TimeBase | None] = {}
        warnings_by_aquarium: dict[int, list[str]] = {}
        total_frames = 0
        total_detections = 0
        total_tracks = 0
        # Every aquarium was filmed by the same camera: ONE frame ledger, in the
        # session folder, named after the session MP4 (the parent recorder's
        # base) — not next to each aquarium's trajectory.
        ledger_dir, ledger_base = output_dir, Path(video_path).stem

        for aq_id, output in trajectory_outputs.items():
            aquarium = multi_zone_data.get_aquarium(aq_id)
            if aquarium is None:
                log.warning(
                    "live_camera_service.multi_aquarium_missing_config",
                    aquarium_id=aq_id,
                    video_path=str(video_path),
                )
                continue

            df = pd.read_parquet(output["trajectory_path"])
            if df.empty:
                continue

            # ``fps`` is rebound on purpose: the recording's own rate, measured on
            # the shared ledger, replaces the camera's nominal value (same rule as
            # the single-aquarium path) and is the same for every aquarium.
            df, fps, time_warnings, time_bases[aq_id] = self._retime_live_trajectory(
                df, output["trajectory_path"], ledger_dir=ledger_dir, ledger_base=ledger_base
            )
            rois, _roi_colors = self._build_live_rois(
                aquarium.roi_polygons, aquarium.roi_names, aquarium.roi_colors
            )
            # ADR-011: one offline window per aquarium, from that aquarium's own
            # 3c sidecar (the live runtime does not run with 2+ aquariums).
            window, window_unreadable = self._resolve_live_window(
                Path(output["trajectory_path"]), df, rois, analysis_service, aquarium_id=aq_id
            )
            windows[aq_id] = window
            if window_unreadable:
                time_warnings.append(
                    _(
                        "The session's analysis window could not be read; the metrics "
                        "cover the whole recording."
                    )
                )
            warnings_by_aquarium[aq_id] = time_warnings

            aquarium_data_map[aq_id] = (df, aquarium)
            total_frames += int(df["frame"].nunique())
            total_detections += len(df)
            total_tracks += self._count_live_subjects(df)

        if not aquarium_data_map:
            if self.project_manager.project_path and outputs_by_aquarium:
                self.project_manager.register_multi_aquarium_outputs(
                    video_path=str(video_path),
                    outputs_by_aquarium=outputs_by_aquarium,
                )
                self._publish_project_views_refresh("Live multi-aquarium outputs registered")
            return None

        metadata = {
            "experiment_id": self._experiment_id,
            "date": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "camera_index": analysis_params.get("camera_index", "N/A"),
            "num_aquariums": len(multi_zone_data.aquariums),
            "animals_per_aquarium": self._animals_per_aquarium,
        }

        results_by_aquarium = analysis_service.run_multi_aquarium_analysis(
            aquarium_data_map=aquarium_data_map,
            fps=fps,
            pixelcm_x=pixelcm_x,
            pixelcm_y=pixelcm_y,
            video_height_px=video_height,
            metadata=metadata,
            freezing_vel_threshold=params["freezing_vel_threshold"],
            freezing_min_duration=params["freezing_min_duration"],
            smoothing_window_length=params["smoothing_window_length"],
            smoothing_polyorder=params["smoothing_polyorder"],
            behavioral_config=params["behavioral_config"],
            windows=windows,
            time_bases=time_bases,
        )
        for aq_id, result in results_by_aquarium.items():
            if result is not None:
                result.validation_warnings.extend(warnings_by_aquarium.get(aq_id, []))

        report_paths = export_multi_aquarium_reports(
            results_by_aquarium=results_by_aquarium,
            output_dirs_by_aquarium={
                aq_id: output["results_dir"] for aq_id, output in trajectory_outputs.items()
            },
            base_name=self._experiment_id,
            aquarium_configs=multi_zone_data.aquariums,
        )

        if not report_paths:
            if self.project_manager.project_path and outputs_by_aquarium:
                self.project_manager.register_multi_aquarium_outputs(
                    video_path=str(video_path),
                    outputs_by_aquarium=outputs_by_aquarium,
                )
                self._publish_project_views_refresh("Live multi-aquarium outputs registered")
            return None

        for aq_id, report_info in report_paths.items():
            parquet_files = outputs_by_aquarium.setdefault(aq_id, {}).setdefault(
                "parquet_files", {}
            )
            summary_path = report_info.get("summary_path")
            report_path = report_info.get("report_path")
            if summary_path:
                parquet_files["summary_excel"] = summary_path
            if report_path:
                parquet_files["report_docx"] = report_path

        if self.project_manager.project_path and outputs_by_aquarium:
            self.project_manager.register_multi_aquarium_outputs(
                video_path=str(video_path),
                outputs_by_aquarium=outputs_by_aquarium,
            )
            self._publish_project_views_refresh("Live multi-aquarium analysis complete")

        log.info(
            "live_camera_service.multi_aquarium_reports_generated",
            aquarium_count=len(report_paths),
            output_dir=str(output_dir),
        )

        return {
            "frames": total_frames,
            "detections": total_detections,
            "tracks": total_tracks,
        }

    def _on_session_complete(self, output_dir: Path, *, keep_data: bool = False) -> None:  # noqa: C901
        """Handle session completion and trigger post-processing analysis.

        Task 1.4: Thread-safe check-and-set pattern to prevent race conditions.

        Args:
            keep_data: ``True`` quando o encerramento foi pedido de propósito
                antes do fim ("Encerrar e Salvar"). Sem isso, a heurística dos
                50% dentro de ``stop_session`` gravaria um marcador
                ``.cancelled`` e apagaria o polígono DEPOIS de já termos passado
                pela checagem do marcador logo abaixo: os relatórios sairiam,
                mas a sessão ficaria marcada como cancelada em disco e sumiria
                da grade de Progresso.
        """
        with self._lock:
            if self._analysis_completed:
                log.info(
                    "live_camera_service.analysis_already_completed",
                    output_dir=str(output_dir),
                )
                return
            self._analysis_completed = True

        log.info("live_camera_service.session_complete", output_dir=str(output_dir))

        # Audit Erro 1 round 4 (2026-05-25): if the session was cancelled
        # (user stopped before the planned duration completed), skip the
        # whole post-processing pipeline. Without this, partial recordings
        # generate trajectory + reports + get registered as completed,
        # making the Progresso grid lie about cancelled sessions.
        cancelled_marker = output_dir / ".cancelled"
        if cancelled_marker.exists():
            log.info(
                "live_camera_service.session_cancelled_skip_post_analysis",
                output_dir=str(output_dir),
            )
            self.stop_session()
            return

        def _run_post_analysis() -> None:  # noqa: C901
            """Background thread worker for post-processing analysis."""
            try:
                from zebtrack.analysis.reporters import (
                    ExcelReporter,
                    ReporterContext,
                    WordReporter,
                )

                # Find generated trajectory parquet. A multi-aquarium session keeps
                # one per ``aquarium_N/`` subfolder and none at the top level, so
                # it is looked for FIRST: the top-level search alone answered
                # "no trajectory" and the per-aquarium analysis below was never
                # reached (#635).
                multi_trajectory_outputs = self._collect_multi_aquarium_trajectory_outputs(
                    output_dir
                )
                trajectory_files = glob.glob(str(output_dir / "3_CoordMovimento_*.parquet"))

                if not trajectory_files and not multi_trajectory_outputs:
                    log.warning(
                        "live_camera_service.no_trajectory_found", output_dir=str(output_dir)
                    )
                    if self.root:
                        self.root.after(0, self._show_completion_message, output_dir, False)
                    return

                # --- FULL BEHAVIORAL ANALYSIS ---
                log.info("live_camera_service.full_analysis.start")

                analysis_service = self._build_post_analysis_service()
                params = analysis_service.collect_analysis_parameters(
                    self.project_manager.project_data
                )

                # Update with session-specific overrides
                if self._analysis_params:
                    if "freezing_velocity_threshold" in self._analysis_params:
                        params["freezing_vel_threshold"] = self._analysis_params[
                            "freezing_velocity_threshold"
                        ]
                    if "freezing_min_duration_s" in self._analysis_params:
                        params["freezing_min_duration"] = self._analysis_params[
                            "freezing_min_duration_s"
                        ]
                    if "smoothing_window_length" in self._analysis_params:
                        params["smoothing_window_length"] = self._analysis_params[
                            "smoothing_window_length"
                        ]
                    if "smoothing_polyorder" in self._analysis_params:
                        params["smoothing_polyorder"] = self._analysis_params["smoothing_polyorder"]
                    # Guard de verdade (não só presença da chave): o coordinator
                    # pode inserir ``behavioral_analysis=None`` quando o config
                    # não traz a seção; ``dict.update(None)`` quebraria a
                    # pós-análise. Só mescla quando há um dict não-vazio.
                    if self._analysis_params.get("behavioral_analysis"):
                        params["behavioral_config"].update(
                            self._analysis_params["behavioral_analysis"]
                        )

                # Get calibration and zone data
                pixelcm_x, pixelcm_y, is_calibrated = self._resolve_post_analysis_scale()
                video_height = self._actual_height
                fps = self._actual_fps
                video_path = self._resolve_live_session_video_path(output_dir)

                if multi_trajectory_outputs:
                    stats = self._run_multi_aquarium_post_analysis(
                        output_dir=output_dir,
                        video_path=video_path,
                        analysis_service=analysis_service,
                        params=params,
                        pixelcm_x=pixelcm_x,
                        pixelcm_y=pixelcm_y,
                        video_height=video_height,
                        fps=fps,
                        trajectory_outputs=multi_trajectory_outputs,
                    )
                    if self.root:
                        if stats is not None:
                            self.root.after(
                                0,
                                self._show_completion_message,
                                output_dir,
                                True,
                                stats,
                                None,
                            )
                        else:
                            self.root.after(
                                0,
                                self._show_completion_message,
                                output_dir,
                                False,
                                None,
                                "error",
                            )
                    return

                trajectory_file = Path(trajectory_files[0])
                df = pd.read_parquet(trajectory_file)

                if df.empty:
                    log.warning("live_camera_service.empty_trajectory")
                    if self.root:
                        self.root.after(
                            0,
                            self._show_completion_message,
                            output_dir,
                            False,
                            None,
                            "no_detections",
                        )
                    return

                # Live ``timestamp`` is a PROCESSING clock: re-date the trajectory
                # with the capture instant of its 6_FrameLedger before analysing
                # (in memory only; the Parquet is untouched), and take the fps
                # from the recording rather than the camera's nominal value.
                df, fps, time_warnings, time_base = self._retime_live_trajectory(
                    df, trajectory_file
                )

                zone_data = self.project_manager.get_zone_data()
                arena_polygon = zone_data.polygon or []
                arena_polygon_tuples = [(float(p[0]), float(p[1])) for p in arena_polygon]

                # Build ROI objects
                rois, roi_colors = self._build_live_rois(
                    zone_data.roi_polygons, zone_data.roi_names, zone_data.roi_colors
                )

                # Run full analysis
                metadata = {
                    "experiment_id": self._experiment_id,
                    "date": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "camera_index": (self._analysis_params or {}).get("camera_index", "N/A"),
                    "num_aquariums": 1,
                    "animals_per_aquarium": self._animals_per_aquarium,
                }

                if self._analysis_params:
                    for key in ["group", "day", "subject_id"]:
                        if key in self._analysis_params:
                            metadata[key] = self._analysis_params[key]
                    # The session's trial, as the pre-recorded report stamps it
                    # (TASK-089 S5); without trials the metadata is unchanged.
                    trial = session_trial(self._analysis_params)
                    if trial is not None:
                        metadata[TRIAL_COLUMN] = trial

                # Analysis window (ADR-011): the OFFLINE window, recomputed from
                # what was recorded, governs the metrics; the online one written
                # by the processing thread is kept in the artifact and compared.
                window, window_unreadable = self._resolve_live_window(
                    trajectory_file, df, rois, analysis_service
                )

                analysis_result = analysis_service.run_full_analysis_as_dto(
                    trajectory_df=df,
                    pixelcm_x=pixelcm_x,
                    pixelcm_y=pixelcm_y,
                    video_height_px=video_height,
                    arena_polygon_px=arena_polygon_tuples,
                    rois=rois,
                    fps=fps,
                    metadata=metadata,
                    roi_colors=roi_colors,
                    freezing_vel_threshold=params["freezing_vel_threshold"],
                    freezing_min_duration=params["freezing_min_duration"],
                    smoothing_window_length=params["smoothing_window_length"],
                    smoothing_polyorder=params["smoothing_polyorder"],
                    sharp_turn_threshold=resolve_sharp_turn_threshold(params, self.settings),
                    behavioral_config=params["behavioral_config"],
                    video_path=str(video_path),
                    window=window,
                    time_base=time_base,
                    # From the session video's registered entry, by path
                    # (ADR-014); none for an unregistered session.
                    protocol_inputs=self._live_protocol_inputs(
                        video_path, params["behavioral_config"]
                    ),
                )

                # Clock warnings (no ledger, partial ledger) go into the report.
                analysis_result.validation_warnings.extend(time_warnings)
                if window_unreadable:
                    analysis_result.validation_warnings.append(
                        _(
                            "The session's analysis window could not be read; the metrics "
                            "cover the whole recording."
                        )
                    )

                # Escala desconhecida: o aviso precisa entrar ANTES de
                # ``ReporterContext.from_analysis`` — ``validation_warnings`` e
                # ``report["validacao"]["avisos"]`` são o MESMO objeto, e é o
                # relatório que o pesquisador lê. Sem isto, "distância total:
                # 4213 cm" seria indistinguível de uma medida real.
                if not is_calibrated:
                    analysis_result.validation_warnings.append(
                        _(
                            "Session WITHOUT calibration: the aquarium dimensions were not "
                            "available, so 1 pixel was treated as 1 cm. Every metric in "
                            "centimetres (total distance, velocity, freezing threshold) is "
                            "therefore expressed in PIXELS and is NOT comparable with "
                            "calibrated recordings."
                        )
                    )
                else:
                    # Escala calibrada, mas com os dois eixos discordando.
                    #
                    # Uma câmera de frente para o aparato tem escala
                    # praticamente uniforme; px/cm muito diferentes entre X e Y
                    # significam que as dimensões digitadas não têm a proporção
                    # do aquário real. Numa sessão medida, o padrão quadrado
                    # 10x10 num labirinto de proporção ~1,63 deu 95,8 contra
                    # 60,1 px/cm.
                    #
                    # É o pior tipo de erro para passar calado: o relatório sai
                    # com números plausíveis, e o erro é ANISOTRÓPICO — um
                    # deslocamento horizontal e um vertical do mesmo tamanho
                    # real viram valores diferentes, então não existe constante
                    # que conserte depois.
                    self._warn_if_scale_is_anisotropic(
                        analysis_result.validation_warnings, pixelcm_x, pixelcm_y
                    )

                # Generate Reports
                ctx = ReporterContext.from_analysis(analysis_result)

                # Align live filenames with the pre-recorded convention
                # (``report_generation_coordinator.py:859`` writes
                # ``4_Relatorio_{exp}.xlsx`` / ``.docx``) so the Reports tree
                # and downstream tooling can treat both flows uniformly.
                excel_path = output_dir / f"4_Relatorio_{self._experiment_id}.xlsx"
                ExcelReporter(ctx).export_summary(str(excel_path))

                word_path = output_dir / f"4_Relatorio_{self._experiment_id}.docx"
                WordReporter(ctx).export_individual_report(str(word_path))

                log.info(
                    "live_camera_service.reports_generated",
                    excel=str(excel_path),
                    word=str(word_path),
                )

                # Registra SEMPRE, com ou sem projeto.
                #
                # A guarda ``if project_path`` que existia aqui não protegia
                # nada: ``register_processing_outputs`` já trata a ausência de
                # projeto sozinho — popula ``project_data["videos"]`` em memória
                # e condiciona apenas o ``save_project()`` final, que é o único
                # passo que precisa de um arquivo em disco.
                #
                # O que a guarda fazia era tornar a sessão ao vivo AVULSA
                # invisível: a aba de Relatórios monta a lista a partir de
                # ``get_all_videos()``, então os relatórios ficavam em disco sem
                # nenhuma forma de chegar até eles pela interface. O fluxo de
                # vídeo único PRÉ-GRAVADO já registra sem guarda
                # (``analysis_control_view_model``), e é por isso que ele
                # aparece — a assimetria era só aqui.
                self.project_manager.register_processing_outputs(
                    video_path=str(video_path),
                    results_dir=str(output_dir),
                    trajectory_path=str(trajectory_file),
                    summary_excel=str(excel_path),
                    report_path=str(word_path),
                    experiment_id=self._experiment_id,
                    group=self._analysis_params.get("group"),
                    day=self._analysis_params.get("day"),
                    subject_id=self._analysis_params.get("subject_id"),
                    polygon_source=self._analysis_params.get("polygon_source"),
                    **self._session_trial_kwargs(),
                )

                # Fora da guarda também: sem o refresh a aba continuaria com a
                # lista antiga mesmo depois de o registro entrar.
                self._publish_project_views_refresh("Live analysis complete")

                # Finalize
                total_frames = df["frame"].nunique()
                total_detections = len(df)
                unique_tracks = self._count_live_subjects(df)

                if self.root:
                    stats = {
                        "frames": total_frames,
                        "detections": total_detections,
                        "tracks": unique_tracks,
                    }
                    self.root.after(0, self._show_completion_message, output_dir, True, stats, None)

            # except Exception justified: recording subsystem boundary — heterogeneous I/O
            except Exception as e:
                log.error("live_camera_service.post_analysis_error", error=str(e), exc_info=True)
                if self.root:
                    self.root.after(
                        0, self._show_completion_message, output_dir, False, None, "error"
                    )

        def _start_post_analysis(_stopped: bool) -> None:
            log.info(
                "live_camera_service.starting_post_analysis",
                output_dir=str(output_dir),
                keep_data=keep_data,
            )

            # ``stop_session`` já levou a aba Análise a "Análise finalizada", mas os
            # relatórios só existem depois da thread abaixo — uma janela silenciosa
            # de vários segundos em que a UI afirma ter terminado e a pasta ainda
            # não tem ``.xlsx``/``.docx``. Diz o que está acontecendo.
            self._publish_post_analysis_status(_("Generating the reports for the live session..."))

            # Start background thread for post-analysis
            analysis_thread = threading.Thread(
                target=_run_post_analysis,
                name="PostAnalysisThread",
                daemon=True,
            )
            analysis_thread.start()
            log.info("live_camera_service.post_analysis_thread_started")

        # Stop threads and cleanup. The post-analysis reads the files this stop
        # flushes, so it starts from ``on_stopped``: with a Tk root the teardown
        # runs on a worker and returns before the recorder is closed (A6-07).
        self.stop_session(keep_data=keep_data, on_stopped=_start_post_analysis)

    def _count_live_subjects(self, df: pd.DataFrame) -> int:
        """How many animals the completion dialog reports (A4-02).

        The report's own reading, never ``df["track_id"].nunique()``: rows
        without a ``track_id`` and tracks shorter than ``min_track_duration_s``
        are screened by ``screen_window_subjects`` (the screening the report and
        the analysis window run), then ``count_subjects`` counts what is left. A
        raw ``nunique()`` showed a one-row ByteTrack glitch as a second animal
        and an all-unidentified trajectory as zero.
        """
        from zebtrack.analysis.track_significance import count_subjects, min_track_duration_from
        from zebtrack.analysis.window_observations import screen_window_subjects

        screening = screen_window_subjects(
            df, min_track_duration_s=min_track_duration_from(self.settings)
        )
        return count_subjects(df if screening is None else screening.trajectory)

    @staticmethod
    def _format_generated_files(output_dir: Path) -> str:
        """Render the files this session ACTUALLY wrote, read from disk.

        The old message hardcoded three bullets, two of which named files that
        are never written (``*_trajectory.parquet`` — the real name is
        ``3_CoordMovimento_<base>.parquet`` — and ``*_zones.parquet``, which is
        really two files) plus an extension the recorder never produces
        (``.avi``). It also omitted everything the researcher actually needs:
        the ``4_Relatorio_*.xlsx/.docx`` written 80 lines earlier, the
        ``5_ClosedLoop_*`` latency audit trail, and the ``6_FrameLedger_*``
        timeline that makes ``3_CoordMovimento.timestamp`` interpretable.

        Listing the directory also settles the conditional outputs
        (``2_AreasOfInterest`` only with ROIs, ``3b_Mascaras`` only with
        ``persist_masks`` + a seg model, ``5_ClosedLoop`` only with Arduino):
        no static list can be right for every session.
        """
        from zebtrack.utils.report_files import describe_session_output, list_session_outputs

        try:
            files = list_session_outputs(output_dir)
        # except OSError justified: the completion dialog must still show the
        # stats and the output path even if the directory cannot be listed
        # (permissions, network share dropped, folder already moved).
        except OSError as exc:
            log.warning(
                "live_camera_service.completion_files.listing_failed",
                output_dir=str(output_dir),
                error=str(exc),
            )
            return ""

        if not files:
            return ""

        lines = "\n".join(f"  • {describe_session_output(path)}" for path in files)
        return _("\n💡 Files generated:\n{lines}\n").format(lines=lines)

    @staticmethod
    def _build_live_rois(
        roi_polygons: Any, roi_names: Any, roi_colors: Any
    ) -> tuple[list[Any], dict[str, Any]]:
        """``ROI`` objects (raw pixels) and their colours from stored zone lists."""
        from shapely.geometry import Polygon

        from zebtrack.analysis.roi import ROI

        names = list(roi_names or [])
        colors_in = list(roi_colors or [])
        rois: list[Any] = []
        colors: dict[str, Any] = {}
        for i, poly in enumerate(roi_polygons or []):
            name = names[i] if i < len(names) else f"ROI_{i}"
            rois.append(ROI(name=name, geometry=Polygon(poly), coordinate_space="px"))
            colors[name] = colors_in[i] if i < len(colors_in) else (255, 0, 0)
        return rois, colors

    def _resolve_live_window(
        self,
        trajectory_file: Path,
        df: pd.DataFrame,
        rois: list[Any],
        analysis_service: Any,
        *,
        aquarium_id: int | None = None,
    ) -> tuple[Any, bool]:
        """Offline window of the session (ADR-011) and whether its rule was unreadable.

        ``df`` is already re-timed on the capture clock, the clock of the
        artifact's ``online`` instants and ``external_events``. The service
        reads ``7_AnalysisWindow_<base>.json`` next to ``trajectory_file`` (the
        processing thread wrote ``online`` there), fills ``offline``, keeps
        ``online`` and warns when they diverge by more than one frame.

        Returns:
            ``(None, False)`` without a window; ``(None, True)`` when the stored
            rule does not validate (the live runtime ran without it too, so the
            whole recording is analysed and the report says why).
        """
        from zebtrack.analysis.analysis_window_service import AnalysisWindowService
        from zebtrack.analysis.track_significance import min_track_duration_from
        from zebtrack.core.recording.condition_runtime import parse_window_spec
        from zebtrack.core.services.roi_rule_resolver import RoiRuleConfig

        raw = getattr(self, "_analysis_window_raw", None)
        spec = parse_window_spec(raw)
        if spec is None:
            return None, bool(raw)
        rule = analysis_service.resolve_roi_rule()
        window = AnalysisWindowService(
            roi_rule=rule if isinstance(rule, RoiRuleConfig) else None,
            min_track_duration_s=min_track_duration_from(
                getattr(analysis_service, "settings", None)
            ),
        ).resolve(
            trajectory_file,
            spec,
            aquarium_id=aquarium_id,
            trajectory_df=df,
            rois=rois,
            clock="capture_perf",
        )
        log.info(
            "live_camera_service.analysis_window.resolved",
            aquarium_id=aquarium_id,
            status=window.status,
            applied=window.applied,
            reused=window.reused,
        )
        return window, False

    def _retime_live_trajectory(
        self,
        df: pd.DataFrame,
        trajectory_file: Path,
        *,
        ledger_dir: Path | None = None,
        ledger_base: str | None = None,
    ) -> tuple[pd.DataFrame, float, list[str], TimeBase]:
        """Re-date a live trajectory on the capture clock of its frame ledger.

        Same rule as ``ReportGenerationCoordinator`` (F1): ``timestamp`` becomes
        ``t_capture_perf - anchor.t0_perf`` through ``pipeline_frame == frame``,
        in memory. The live post-analysis did not go through that coordinator,
        so its reports were computed on the processing clock.

        Args:
            ledger_dir, ledger_base: Where the ledger is when it is not next to
                the trajectory under the same base — a multi-aquarium session has
                one ledger in the session folder for every ``aquarium_N/``.

        Returns:
            The (possibly) re-timed frame, the fps to analyse it with (the
            recording's own rate when it can be measured, else the camera's
            nominal fps), the clock warnings to put in the report, and the time
            base itself — ``3c`` heartbeat of this trajectory > ledger >
            re-timed trajectory — which ``run_full_analysis`` dates the report by.
        """
        from zebtrack.analysis.time_base import (
            TIME_WARNINGS_ATTR,
            resolve_recording_time_base,
            retime_from_ledger,
        )
        from zebtrack.core.recording.frame_ledger import load_anchor, load_ledger

        prefix = "3_CoordMovimento_"
        fallback_fps = float(self._actual_fps or 0.0) or 30.0
        stem = Path(trajectory_file).stem
        rows: list = []
        anchor: dict = {}
        if ledger_dir is not None and ledger_base:
            rows = load_ledger(ledger_dir, ledger_base)
            anchor = load_anchor(ledger_dir, ledger_base) if rows else {}
        elif stem.startswith(prefix):
            base = stem[len(prefix) :]
            rows = load_ledger(Path(trajectory_file).parent, base)
            anchor = load_anchor(Path(trajectory_file).parent, base) if rows else {}
        retimed = retime_from_ledger(df, rows, anchor)
        warnings = [str(w) for w in retimed.attrs.get(TIME_WARNINGS_ATTR, [])]
        time_base = resolve_recording_time_base(
            retimed, trajectory_file, ledger=rows or None, fallback_fps=fallback_fps
        )
        fps = (
            float(time_base.fps_video)
            if time_base.fps_video and time_base.fps_video > 0
            else fallback_fps
        )
        log.info(
            "live_camera_service.post_analysis.time_base",
            source=time_base.source,
            fps_video=time_base.fps_video,
            ledger_rows=len(rows),
            warnings=len(warnings),
        )
        return retimed, fps, warnings, time_base

    def _show_completion_message(
        self,
        output_dir: Path,
        analysis_success: bool = True,
        stats: dict | None = None,
        reason: str | None = None,
    ) -> None:
        """Show completion message with analysis results."""
        if not self.event_bus:
            return

        from zebtrack.ui.event_bus_v2 import Event, UIEvents
        from zebtrack.ui.payloads import MessagePayload

        files_block = self._format_generated_files(output_dir)

        if analysis_success and stats:
            message = _(
                "✅ Camera analysis completed successfully!\n\n"
                "📊 Statistics:\n"
                "  • Frames processed: {frames}\n"
                "  • Total detections: {detections}\n"
                "  • Unique tracks: {tracks}\n\n"
                "📁 Data saved to:\n{output_dir}\n"
                "{files}"
            ).format(
                frames=stats["frames"],
                detections=stats["detections"],
                tracks=stats["tracks"],
                output_dir=output_dir,
                files=files_block,
            )
            title = _("Analysis Completed")
        elif reason == "no_detections":
            message = _(
                "⚠️ Recording completed, but no detection was found.\n\n"
                "Possible causes:\n"
                "  • No detectable object in the field of view\n"
                "  • Arena too restrictive\n"
                "  • Confidence threshold too high\n\n"
                "📁 Data saved to:\n{output_dir}\n"
                "{files}"
            ).format(output_dir=output_dir, files=files_block)
            title = _("Analysis Completed - No Detections")
        else:
            message = _(
                "⚠️ Recording completed, but the automatic analysis failed.\n\n"
                "📁 Raw data saved to:\n{output_dir}\n"
                "{files}\n"
                "You can analyse it manually through the interface."
            ).format(output_dir=output_dir, files=files_block)
            title = _("Recording Completed")

        self.event_bus.publish(
            Event(
                type=UIEvents.UI_SHOW_INFO,
                data=MessagePayload(title=title, message=message),
            ),
        )

    def _resolve_session_multi_zone_data(self) -> MultiAquariumZoneData | None:
        """Resolve and cache this session's aquariums (``None`` for one aquarium).

        ``project_manager.get_zone_data()`` is the aquarium-0 compatibility shim
        and NEVER carries ``aquariums``: every multi-aquarium decision of the
        live session that was taken from it was always "single" (#635). This is
        the one place that asks ``get_multi_aquarium_zone_data`` instead; the
        recorder start, the processing thread and the analysis-window probe
        all read the cached result.

        A stored ``MultiAquariumZoneData`` with a single aquarium stays on the
        single-aquarium path: same output layout as before for those sessions.
        """
        from zebtrack.core.detection import MultiAquariumZoneData

        multi: Any = None
        if self.current_output_dir is not None:
            video_path = self._resolve_live_session_video_path(self.current_output_dir)
            multi = self._resolve_live_multi_aquarium_zone_data(video_path)
        if not isinstance(multi, MultiAquariumZoneData) or len(multi.aquariums) < 2:
            multi = None
        self._live_multi_zone_data = multi
        log.info(
            "live_camera_service.session_aquariums_resolved",
            aquarium_count=len(multi.aquariums) if multi is not None else 1,
        )
        return multi

    def _start_live_recorder(self, zone_data: Any, base_name: str) -> bool:
        """Start the session's recorder; multi-aquarium when the session has 2+ aquariums.

        Both live start paths go through here (zones already defined at
        ``start_session``, or defined by the arena-detection phase), so a
        multi-aquarium project no longer records aquarium 0 over the whole
        frame when its zones were validated up front.
        """
        width = self.camera.actual_width if self.camera else 640
        height = self.camera.actual_height if self.camera else 480
        # The MP4 is written at the rate the camera really delivers (#637).
        fps = self._live_recording_fps()
        multi = getattr(self, "_live_multi_zone_data", None)
        if multi is not None:
            if len(multi.aquariums) > 2:
                log.error(
                    "live_camera_service.multi_aquarium_limit_exceeded",
                    count=len(multi.aquariums),
                    max=2,
                )
                return False
            zones_by_aquarium = {aq.id: aq.to_zone_data() for aq in multi.aquariums}
            started = self.recorder.start_recording_multi_aquarium(
                output_folder=str(self.current_output_dir),
                width=width,
                height=height,
                zones_by_aquarium=zones_by_aquarium,
                base_name=base_name,
                object_metadata=self._live_object_metadata(),
                session_video=True,
                fps=fps,
            )
            log.info(
                "live_camera_service.recorder_started_multi_aquarium",
                aquarium_count=len(zones_by_aquarium),
                started=bool(started),
            )
            return bool(started)
        return bool(
            self.recorder.start_recording(
                output_folder=str(self.current_output_dir),
                frame_width=width,
                frame_height=height,
                zones=zone_data,
                is_video_file=False,
                base_name=base_name,
                object_metadata=self._live_object_metadata(),
                fps=fps,
            )
        )

    def _publish_recording_error(self, title: str, message: str) -> None:
        """Show the operator an error about the recording of the running session.

        Safe from the processing thread: the ``SHOW_ERROR`` handler marshals the
        dialog to the Tk thread itself.
        """
        event_bus = getattr(self, "event_bus", None)
        if not event_bus:
            return
        from zebtrack.ui import payloads
        from zebtrack.ui.event_bus_v2 import Event, UIEvents

        event_bus.publish(
            Event(
                type=UIEvents.SHOW_ERROR,
                data=payloads.MessagePayload(title=title, message=message),
            )
        )

    def _report_recorder_start_failure(self, error: str) -> None:
        """The recorder did not start after the arena was defined (audit A5-S-007).

        Until 8.0 this was only logged: no timer was armed, the preview kept
        running and the operator could believe the session was being recorded.
        """
        self._publish_recording_error(
            _("Recording did not start"),
            _(
                "The recorder could not be started after the arena was defined: {error}\n\n"
                "This session is NOT being recorded. Stop it and check the output "
                "folder {folder}."
            ).format(error=error, folder=self.current_output_dir),
        )

    def _report_multi_aquarium_detection_failure(self, error: str) -> None:
        """Multi-aquarium detection is failing while the preview goes on (A5-S-006).

        The fallback keeps the preview alive with the single detector, but the
        recorder write sits inside the failing block, so nothing is saved for
        those frames. The log gets one line per frame; the operator is told
        once per session folder.
        """
        session = self.current_output_dir
        if getattr(self, "_multi_aq_failure_reported_for", None) == session:
            return
        self._multi_aq_failure_reported_for = session
        self._publish_recording_error(
            _("Detections are not being recorded"),
            _(
                "Multi-aquarium detection failed: {error}\n\n"
                "The preview keeps running, but the detections of this session are not "
                "being saved while the error lasts. Stop the session and check the "
                "aquarium zones."
            ).format(error=error),
        )

    def _start_recording_after_arena(self) -> None:
        """Start recorder and timer AFTER arena has been defined.

        Ensures we only record animal detections, not the aquarium detection phase.
        """
        from zebtrack.core.detection import ZoneData

        multi_zone_data = self._resolve_session_multi_zone_data()
        zone_data = (
            multi_zone_data
            if multi_zone_data is not None
            else (self.project_manager.get_zone_data() if self.project_manager else ZoneData())
        )

        if self.is_capturing_for_video and self.recorder:
            try:
                recorder_started = self._start_live_recorder(zone_data, f"{self._experiment_id}")
                if not recorder_started:
                    log.error("live_camera_service.recorder_start_failed_after_arena")
                    self._report_recorder_start_failure(_("the recorder refused to start"))
                    return

                log.info(
                    "live_camera_service.recorder_started_after_arena",
                    output_dir=str(self.current_output_dir),
                    multi_aquarium=multi_zone_data is not None,
                )

            # except Exception justified: recording subsystem boundary — heterogeneous I/O
            except Exception as e:
                log.error(
                    "live_camera_service.recorder_init_error_after_arena",
                    error=str(e),
                    exc_info=True,
                )
                self._report_recorder_start_failure(str(e))
                return

        # Start session timer NOW (after arena defined)
        if self.current_output_dir and self._session_duration_s > 0:
            self._setup_session_timer(self._session_duration_s, self.current_output_dir)
            log.info(
                "live_camera_service.timer_started_after_arena",
                duration_s=self._session_duration_s,
            )

            if self.preview_window:
                self.preview_window.start_timer()

    def _define_arena_from_detections(self) -> None:
        """Define arena based on collected aquarium detections or fallback to default.

        Called after aquarium detection phase completes (30 frames or manual stop).
        """
        from zebtrack.core.detection import ZoneData

        w = self._actual_width
        h = self._actual_height

        if self._detected_aquarium_bboxes:
            bboxes_array = np.array(self._detected_aquarium_bboxes)
            x1 = int(np.median(bboxes_array[:, 0]))
            y1 = int(np.median(bboxes_array[:, 1]))
            x2 = int(np.median(bboxes_array[:, 2]))
            y2 = int(np.median(bboxes_array[:, 3]))

            arena_polygon = [
                [x1, y1],
                [x2, y1],
                [x2, y2],
                [x1, y2],
            ]

            log.info(
                "live_camera_service.arena_from_aquarium_detection",
                num_detections=len(self._detected_aquarium_bboxes),
                bbox=(x1, y1, x2, y2),
            )
        else:
            area_ratio = 3.0
            side = math.sqrt((w * h) / area_ratio)
            cx, cy = w / 2, h / 2
            half = side / 2

            arena_polygon = [
                [int(cx - half), int(cy - half)],
                [int(cx + half), int(cy - half)],
                [int(cx + half), int(cy + half)],
                [int(cx - half), int(cy + half)],
            ]

            log.info(
                "live_camera_service.arena_fallback_2x",
                width=w,
                height=h,
                side=side,
                reason="no_aquarium_detected",
            )

        zone_data = ZoneData(polygon=arena_polygon)

        # Calculate pixel-to-cm ratio if dimensions provided.
        # Escala via ``resolve_live_pixel_per_cm`` (fonte única, compartilhada
        # com a pós-análise) — a conta manual daqui era a única cópia e não
        # tolerava ``None`` nas dimensões.
        if self._analysis_params:
            width_cm = self._analysis_params.get("aquarium_width_cm")
            height_cm = self._analysis_params.get("aquarium_height_cm")
            scale = resolve_live_pixel_per_cm(arena_polygon, width_cm, height_cm)

            if scale is not None and width_cm is not None and height_cm is not None:
                pixelcm_x, pixelcm_y = scale
                calib = self.project_manager.project_data.setdefault("calibration", {})
                calib["pixelcm_x"] = pixelcm_x
                calib["pixelcm_y"] = pixelcm_y
                calib["aquarium_width_cm"] = float(width_cm)
                calib["aquarium_height_cm"] = float(height_cm)

                log.info(
                    "live_camera_service.calibration_calculated",
                    pixelcm_x=f"{pixelcm_x:.2f}",
                    pixelcm_y=f"{pixelcm_y:.2f}",
                    width_cm=width_cm,
                    height_cm=height_cm,
                )

        should_persist = bool(self.project_manager.project_path)
        self.project_manager.save_zone_data(zone_data, video_path=None, persist=should_persist)

        if self.camera:
            self.detector_service.configure_zones(
                zone_data=zone_data,
                width=self.camera.actual_width,
                height=self.camera.actual_height,
            )

        if self.detector_service and self.detector_service.detector:
            self.detector_service.detector.set_aquarium_region_defined(True)

            use_single_subject = self._animals_per_aquarium == 1
            self.detector_service.detector.set_single_subject_mode(use_single_subject)

            log.info(
                "live_camera_service.detector_switched_to_animals",
                aquarium_defined=True,
                single_subject_mode=use_single_subject,
                animals_per_aquarium=self._animals_per_aquarium,
            )

        self._arena_defined_event.set()
        self._aquarium_detection_phase = False

    def _run_multi_aquarium_detection(
        self, frame: np.ndarray, frame_number: int, zone_data: Any
    ) -> list:
        """Run detection for multi-aquarium setup using partitioned processing.

        Creates (or reuses) a ``MultiAquariumDetector`` that shares the same
        plugin, zone_scaler, and post_processor from the existing
        ``SingleDetector`` held by ``detector_service``.

        Args:
            frame: Full camera frame
            frame_number: Current frame number
            zone_data: MultiAquariumZoneData with per-aquarium zones

        Returns:
            List of detections with adjusted track IDs (aquarium_id * 1000 + local_id)
        """
        import time

        detector = self.detector_service.detector
        if not detector:
            return []

        try:
            # Lazily create MultiAquariumDetector sharing the same plugin
            if self._multi_aq_detector is None:
                from zebtrack.core.detection.multi_aquarium_detector import (
                    MultiAquariumDetector,
                )

                self._multi_aq_detector = MultiAquariumDetector(
                    plugin=detector.plugin,
                    zone_scaler=detector.zone_scaler,
                    post_processor=detector.post_processor,
                    base_width=detector.base_width,
                    base_height=detector.base_height,
                    settings_obj=detector.settings,
                    # The roles the live detector resolved (project > weight >
                    # aliases, ADR-009). Without them the multi detector fell
                    # back to the aliases and could track another class.
                    class_role_map=getattr(detector, "class_role_map", None),
                    # Camera's real rate scales ByteTrack's buffer (issue #630).
                    source_fps=float(getattr(self, "_actual_fps", 0.0) or 0.0),
                    # The session's detection cadence is the Kalman dt (#667).
                    processing_interval=getattr(self, "analysis_interval_frames", None),
                )
                if hasattr(zone_data, "aquariums") and zone_data.aquariums:
                    h, w = frame.shape[:2]
                    self._multi_aq_detector.set_multi_aquarium_zones(
                        zone_data.aquariums,
                        w,
                        h,
                    )

            # The capture instant the processing thread declared (#654): every
            # aquarium's lost tracks age on the camera's clock.
            set_frame_time = getattr(self._multi_aq_detector, "set_frame_time", None)
            if callable(set_frame_time):
                set_frame_time(getattr(self, "_tracker_frame_time_s", None))
            all_detections = self._multi_aq_detector.detect_partitioned_optimized(
                frame=frame,
            )

            # Record detections per aquarium
            if self.recorder and self.recorder.start_time:
                timestamp = time.time() - self.recorder.start_time

                if hasattr(self.recorder, "write_partitioned_detection_data"):
                    self.recorder.write_partitioned_detection_data(
                        timestamp=timestamp,
                        frame_number=frame_number,
                        partitioned_detections=all_detections,
                    )
                else:
                    flat_detections = []
                    for _aq_id, dets in all_detections.items():
                        flat_detections.extend(dets)

                    if flat_detections:
                        self.recorder.write_detection_data(timestamp, frame_number, flat_detections)

                log.info(
                    "live_camera_service.multi_aquarium_detection_written",
                    frame_number=frame_number,
                    aquariums=len(all_detections),
                    total_detections=sum(len(dets) for dets in all_detections.values()),
                )

            # Flatten detections for preview overlay
            flat_detections = []
            for _aq_id, dets in all_detections.items():
                flat_detections.extend(dets)

            return flat_detections

        # except Exception justified: cv2 frame processing — poorly-typed errors
        except Exception as e:
            log.error(
                "live_camera_service.multi_aquarium_detection_failed",
                error=str(e),
                exc_info=True,
            )
            self._report_multi_aquarium_detection_failure(str(e))
            detections, _annotated = detector.detect(frame, "live")
            return detections
