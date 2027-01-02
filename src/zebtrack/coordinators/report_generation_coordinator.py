"""Report generation coordinator for video processing outputs.

Phase 4: Extracted from ProcessingCoordinator.
Handles unified report generation, individual video reports (Word/Excel),
parquet summary generation, and all supporting geometry/calibration helpers.

Estimated size: ~1000 lines (target <800, acceptable at ~1000 due to
report complexity and many private helpers).
"""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from zebtrack.analysis.analysis_service import (
    mask_sidecar_in_local_space,
    resolve_mask_sidecar,
    resolve_sharp_turn_threshold,
)
from zebtrack.analysis.analysis_window_service import (
    WindowResolution,
    resolve_analysis_window,
)
from zebtrack.analysis.protocols import protocol_inputs_of_entry
from zebtrack.analysis.roi import ROI
from zebtrack.analysis.roi_builder import build_roi_from_polygon, build_rois_from_zone_polygons
from zebtrack.analysis.summary_space import (
    record_summary_space,
    summary_in_arena_local_space,
    summary_space_outdated,
)
from zebtrack.analysis.summary_window import record_summary_window
from zebtrack.analysis.time_base import (
    SOURCE_LEDGER,
    TimeBase,
    resolve_recording_time_base,
    retime_from_ledger,
)
from zebtrack.coordinators._unified_report_mixin import (
    SUMMARY_UNITS_KEY,
    UnifiedReportMixin,
    unified_day,
)
from zebtrack.coordinators.base_coordinator import BaseCoordinator
from zebtrack.core.detection import MultiAquariumZoneData, ZoneData
from zebtrack.core.detection.calibration import Calibration
from zebtrack.core.project.output_registration_manager import resolve_entry_results_dir
from zebtrack.core.services.project_settings_snapshot import (
    build_project_settings_snapshot,
    project_analysis_service,
)
from zebtrack.core.services.trial_policy import (
    SUPERSEDED_COLUMN,
    TRIAL_COLUMN,
    parse_trial,
    resolve_entry_trial,
)
from zebtrack.i18n import _
from zebtrack.ui import payloads
from zebtrack.ui.event_bus_v2 import UIEvents

if TYPE_CHECKING:
    import pandas as pd

    from zebtrack.analysis.analysis_service import AnalysisService
    from zebtrack.core.project.project_manager import ProjectManager
    from zebtrack.core.services.trajectory_data_service import TrajectoryDataService
    from zebtrack.core.state_manager import StateManager
    from zebtrack.core.video.video_metadata_service import VideoMetadataService
    from zebtrack.settings import Settings
    from zebtrack.ui.event_bus_v2 import EventBusV2
    from zebtrack.utils.video_frame_extractor import VideoFrameExtractor

log = structlog.get_logger()


def _positive_float(value: object) -> float | None:
    """``value`` as a float when it is a finite number > 0, else ``None``."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def record_summary_units(target: dict, *, calibration: object | None, label: object) -> None:
    """Mark ``target`` (a video entry or an aquarium output) with its summary's units.

    A summary without a tank size is written in PIXELS under the ``*_cm`` column
    names (INVENTORY B2). The mark travels with the entry, not as a new summary
    column, so the unified report can warn without changing any schema; a
    calibrated summary removes it, which keeps a calibrated project unchanged.

    ``calibration`` is what put the summary in cm: the homography's
    ``Calibration``, or the tank size of an arena-local summary
    (``summary_space``). ``None`` means pixel units.
    """
    if calibration is None:
        target[SUMMARY_UNITS_KEY] = "px"
        log.warning("report_generation.summary.pixel_units", video=str(label))
    else:
        target.pop(SUMMARY_UNITS_KEY, None)


def _entry_metadata(entry: object) -> dict | None:
    """The video entry's ``metadata`` dict, when it has one."""
    meta = entry.get("metadata") if isinstance(entry, dict) else None
    return meta if isinstance(meta, dict) else None


@dataclass(frozen=True)
class _LocalSummarySpace:
    """A summary's inputs in the individual report's space (``summary_space``).

    ``tank`` is the tank size that put the distances in cm, ``None`` when the
    summary stays in pixels (``record_summary_units``).
    """

    trajectory: pd.DataFrame
    pixelcm_x: float
    pixelcm_y: float
    arena: list[tuple[float, float]]
    video_height_px: int
    rois: list[ROI]
    colors: dict
    offset: tuple[float, float]
    tank: tuple[float, float] | None


class ReportGenerationCoordinator(BaseCoordinator, UnifiedReportMixin):
    """Coordinator for all report generation workflows.

    Responsibilities:
        - Unified report generation (aggregated across multiple videos)
        - Individual video report generation (Word/Excel per video)
        - Parquet summary generation
        - Report geometry computation (local space, calibration)
        - Background frame extraction and preparation
        - Multi-aquarium report orchestration

    Phase 4: All methods moved from ProcessingCoordinator without logic changes.
    """

    def __init__(
        self,
        state_manager: StateManager,
        project_manager: ProjectManager,
        settings_obj: Settings,
        analysis_service: AnalysisService | None = None,
        event_bus: EventBusV2 | None = None,
        video_metadata_service: VideoMetadataService | None = None,
        trajectory_data_service: TrajectoryDataService | None = None,
        video_frame_extractor: VideoFrameExtractor | None = None,
        settings_baseline: Settings | None = None,
    ) -> None:
        super().__init__(state_manager, event_bus)
        self.project_manager = project_manager
        self.settings = settings_obj
        #: Pristine settings for project analysis. See
        #: ``core.services.project_settings_snapshot`` for why the live object
        #: must not be the fallback.
        self.settings_baseline = (
            settings_baseline if settings_baseline is not None else settings_obj
        )
        self.analysis_service = analysis_service
        self._video_metadata_service = video_metadata_service
        self._trajectory_data_service = trajectory_data_service
        self._frame_extractor = video_frame_extractor

        # Cross-coordinator references (set post-construction)
        self._progress_coordinator: Any = None

        log.info("report_generation_coordinator.initialized")

    # ========================================================================
    # Internal helpers — delegated I/O
    # ========================================================================

    def _read_trajectory(self, path: Path | str) -> pd.DataFrame:
        """Read a trajectory Parquet file via injected service or fallback."""
        if self._trajectory_data_service is not None:
            return self._trajectory_data_service.load_trajectory(str(path))
        import pandas as _pd  # pragma: no cover — fallback only

        return _pd.read_parquet(path)  # pragma: no cover

    # ========================================================================
    # Time base
    # ========================================================================

    #: Trajectory file prefix; the frame ledger of the same session shares the base.
    _TRAJECTORY_PREFIX = "3_CoordMovimento_"

    @classmethod
    def _load_frame_ledger(
        cls, trajectory_path: Path | str | None
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Rows and anchor of ``6_FrameLedger_<base>`` next to the trajectory.

        Only live sessions write a ledger; for anything else this is ``([], {})``.
        """
        if not trajectory_path:
            return [], {}
        path = Path(trajectory_path)
        if not path.stem.startswith(cls._TRAJECTORY_PREFIX):
            return [], {}
        from zebtrack.core.recording.frame_ledger import load_anchor, load_ledger

        base = path.stem[len(cls._TRAJECTORY_PREFIX) :]
        rows = load_ledger(path.parent, base)
        return rows, (load_anchor(path.parent, base) if rows else {})

    def _resolve_report_time_base(
        self,
        df: pd.DataFrame,
        trajectory_path: Path | str | None,
        *,
        fallback_fps: float,
    ) -> tuple[pd.DataFrame, TimeBase]:
        """Time base of one trajectory, re-timed from its ledger when it has one.

        Sources in the declared order: the ``3c_Objetos_`` heartbeat next to the
        trajectory, the ``6_FrameLedger_``, the trajectory's own PTS.
        ``fallback_fps`` (``settings.video_processing.fps``) is used only when
        the recording itself cannot be dated — reports used to take it as the
        truth, so a 9.9 fps video was analysed as 30 fps. The result is handed
        to ``run_full_analysis`` so the report is dated by the same clock.
        """
        rows, anchor = self._load_frame_ledger(trajectory_path)
        if rows:
            # Live trajectories carry a PROCESSING clock; the analysis must
            # run on the capture clock. In memory only — the Parquet stays.
            df = retime_from_ledger(df, rows, anchor)
        time_base = resolve_recording_time_base(
            df, trajectory_path, ledger=rows or None, fallback_fps=fallback_fps
        )
        log.info(
            "workflow.reports.time_base",
            trajectory=str(trajectory_path) if trajectory_path else None,
            source=time_base.source,
            fps_video=time_base.fps_video,
            fps_sampling=time_base.fps_sampling,
            duration_s=time_base.duration_s,
        )
        return df, time_base

    def _resolve_window(
        self,
        trajectory_path: Path | str,
        df: pd.DataFrame,
        rois: list[ROI],
        *,
        time_base: TimeBase,
        entry: Any = None,
        aquarium_id: int | None = None,
        pixelcm: tuple[float, float] = (1.0, 1.0),
        local_offset: tuple[float, float] = (0.0, 0.0),
    ) -> WindowResolution | None:
        """The analysis window of one trajectory (ADR-011); ``None`` = whole recording.

        ``df`` and ``rois`` must be in the SAME pixel space (each call site
        passes the pair it hands to the analysis, or the raw pair). The ROI
        rule is the one the project's reports use, so a ``RoiInside`` condition
        agrees with their ROI numbers. ``local_offset`` is the arena offset the
        pair was shifted by; the ``3b`` masks are moved by it too (#640).
        """
        project_data = getattr(self.project_manager, "project_data", {}) or {}
        service = self._project_service()
        roi_rule = service.resolve_roi_rule() if service is not None else None
        return resolve_analysis_window(
            project_data,
            trajectory_path,
            video_entry=entry if isinstance(entry, dict) else None,
            trajectory_df=df,
            rois=rois,
            aquarium_id=aquarium_id,
            roi_rule=roi_rule,
            settings_obj=self.settings_baseline,
            pixelcm=pixelcm,
            # A re-timed live trajectory is on the capture clock. With a
            # heartbeat source the ``3c`` exists, and its own clock metadata
            # is what the window service reads instead of this argument.
            clock="capture_perf" if time_base.source == SOURCE_LEDGER else None,
            mask_source=self._masks_in_report_space(trajectory_path, local_offset),
        )

    @staticmethod
    def _masks_in_report_space(
        trajectory_path: Path | str, local_offset: tuple[float, float]
    ) -> Path | pd.DataFrame | None:
        """The ``3b`` sidecar in the space of the df/ROIs shifted by ``local_offset`` (#640).

        The masks are recorded in RAW pixels; every call site that hands the
        analysis a shifted pair must hand it shifted masks as well.
        """
        return mask_sidecar_in_local_space(
            resolve_mask_sidecar(trajectory_path), local_offset[0], local_offset[1]
        )

    @staticmethod
    def _report_fps(time_base: TimeBase, fallback_fps: float) -> float:
        """The frame rate handed to the analysis: the video's, else the setting."""
        if time_base.fps_video and time_base.fps_video > 0:
            return float(time_base.fps_video)
        return float(fallback_fps)

    # ========================================================================
    # Batch context delegation
    # ========================================================================

    def _is_batch_processing(self) -> bool:
        """Check if batch processing is active (delegates to progress coordinator)."""
        ptc = self._progress_coordinator
        if ptc and hasattr(ptc, "_is_batch_processing"):
            return ptc._is_batch_processing()
        return False

    def _record_batch_failure(self, video_path: Path | str, reason: str) -> bool:
        """Hand a video's failure to the running batch, whose summary reports it.

        ``False`` when there is no batch or the video is not in it: the failure
        still has to be shown here.
        """
        record = getattr(self._progress_coordinator, "record_batch_failure", None)
        return callable(record) and record(video_path, reason) is True

    # ========================================================================
    # Individual Video Reports
    # ========================================================================

    def generate_project_reports(self, video_paths: list[str] | None = None) -> None:
        """Generate reports (Word, Excel, Parquet) for specified videos."""
        if not video_paths:
            return

        log.info("workflow.reports.start", count=len(video_paths))
        self._publish_event(
            UIEvents.UI_SET_STATUS,
            payloads.StatusPayload(message=_("Generating detailed reports...")),
        )

        entries = [self.project_manager.find_video_entry(path=p) for p in video_paths]
        self.generate_parquet_summaries([e for e in entries if e])

        count, errors = 0, []
        self._ensure_analysis_service_ready()

        for path in video_paths:
            try:
                self._generate_single_video_reports(path)
                count += 1
            except Exception as e:  # except Exception justified: per-video error isolation in batch
                log.exception("workflow.reports.video_failed", video=path, error=str(e))
                reason = f"{os.path.basename(path)}: {e}"
                if not self._record_batch_failure(path, reason):
                    errors.append(reason)

        self._finalize_report_generation(count, errors)

    def _generate_single_video_reports(self, path: Path | str) -> None:
        """Orchestrate report generation for a single video path."""
        experiment_id = os.path.splitext(os.path.basename(path))[0]
        entry = self.project_manager.find_video_entry(path=path)
        if not entry:
            return

        metadata = entry.get("metadata", {})
        multi_outputs = entry.get("multi_aquarium_outputs")

        if multi_outputs:
            self._generate_multi_aquarium_reports(path, experiment_id, entry, multi_outputs)
        else:
            self._generate_standard_report(path, experiment_id, entry, metadata)

    def _generate_multi_aquarium_reports(
        self, path: Path | str, exp_id: str, entry: dict, multi_outputs: dict
    ) -> None:
        """Generate reports for multi-aquarium videos."""
        project_data = getattr(self.project_manager, "project_data", {}) or {}

        self._ensure_analysis_service_ready()
        if not self.analysis_service:
            log.error("workflow.reports.service_not_ready")
            return

        analysis_params = self._project_service().collect_analysis_parameters(project_data)
        calib = project_data.get("calibration", {})
        fps = float(self.settings.video_processing.fps)
        probed_w, probed_h = self._probe_video_dimensions(str(path))

        zone_data: ZoneData | MultiAquariumZoneData | None = (
            self.project_manager.get_multi_aquarium_zone_data(video_path=path)
        )
        if not zone_data:
            zone_data = self.project_manager.get_zone_data(video_path=path)

        for aq_id_str, output_info in multi_outputs.items():
            aq_id = int(aq_id_str)
            self._process_single_aquarium_in_multi(
                path,
                exp_id,
                entry,
                aq_id,
                output_info,
                zone_data,
                calib,
                fps,
                probed_w,
                probed_h,
                analysis_params,
            )

    def _process_single_aquarium_in_multi(
        self,
        path: Path | str,
        exp_id,
        entry,
        aq_id,
        output_info,
        zone_data,
        calib,
        fps,
        p_w,
        p_h,
        params,
    ) -> None:
        """Process a single aquarium within a multi-aquarium video for report generation."""
        aq_results_dir = output_info.get("results_dir")
        aq_parquet_files = output_info.get("parquet_files", {})
        trajectory_path = aq_parquet_files.get("trajectory")

        if not trajectory_path or not os.path.exists(trajectory_path):
            log.warning("workflow.reports.multi_aquarium.missing_trajectory", video=path, aq=aq_id)
            return

        df = self._read_trajectory(trajectory_path)
        # ``fps`` is the settings value: only the fallback of the time base.
        df, time_base = self._resolve_report_time_base(df, trajectory_path, fallback_fps=float(fps))
        fps = self._report_fps(time_base, float(fps))

        # Metadados do aquário: a fonte da verdade é o MultiAquariumZoneData (definido
        # na atribuição pós-autodetecção); fallback p/ output_info e metadata do vídeo.
        aq_obj = None
        if hasattr(zone_data, "aquariums") and zone_data.aquariums:
            aq_obj = next((aq for aq in zone_data.aquariums if aq.id == aq_id), None)
        entry_meta = entry.get("metadata", {})
        aq_metadata = {
            **entry_meta,
            "aquarium_id": aq_id,
            "experiment_id": exp_id,
            "group": (
                getattr(aq_obj, "group", None)
                or output_info.get("group")
                or entry_meta.get("group")
            ),
            "subject": (
                getattr(aq_obj, "subject_id", None)
                or output_info.get("subject_id")
                or entry_meta.get("subject")
            ),
            "day": (
                getattr(aq_obj, "day", None)
                or output_info.get("day")
                or entry_meta.get("day")
                or "1"
            ),
        }
        # The video's trial (all its aquariums share it); only with trials.
        trial = resolve_entry_trial(entry, getattr(self.project_manager, "project_data", None))
        if trial is not None:
            aq_metadata[TRIAL_COLUMN] = trial

        # Geometry
        arena_polygon: list[tuple[float, float]] = []
        if aq_obj is not None:
            arena_polygon = aq_obj.polygon if aq_obj.polygon else []
        elif zone_data and not hasattr(zone_data, "aquariums"):
            arena_polygon = zone_data.polygon if zone_data.polygon else []

        fb_w = getattr(zone_data, "video_width", p_w) or p_w
        fb_h = getattr(zone_data, "video_height", p_h) or p_h

        off_x, off_y, loc_w, loc_h = self._compute_local_space_geometry(arena_polygon, fb_w, fb_h)
        arena_poly_local = [(float(x) - off_x, float(y) - off_y) for x, y in arena_polygon]
        if not arena_poly_local:
            arena_poly_local = [
                (0.0, 0.0),
                (float(loc_w), 0.0),
                (float(loc_w), float(loc_h)),
                (0.0, float(loc_h)),
            ]

        rois, roi_colors_map = self._collect_rois_for_aquarium(zone_data, aq_id, off_x, off_y)
        df = self._normalize_df_to_local_space(df, off_x, off_y, loc_w, loc_h)

        px_x, px_y = self._resolve_pixel_cm(aq_metadata, calib, loc_w, loc_h)

        # One window per aquarium (ADR-011), from this aquarium's own files.
        window = self._resolve_window(
            trajectory_path,
            df,
            rois,
            time_base=time_base,
            entry=entry,
            aquarium_id=aq_id,
            pixelcm=(px_x, px_y),
            local_offset=(off_x, off_y),
        )

        frame_crop = (off_x, off_y, loc_w, loc_h) if arena_polygon else None
        video_path_report = self._prepare_background_image(path, exp_id, aq_results_dir, frame_crop)

        if video_path_report and video_path_report.endswith(".png"):
            frame_crop_for_viz = None
        else:
            frame_crop_for_viz = frame_crop

        service = self._project_service()
        if not service:
            return

        analysis_result = service.run_full_analysis_as_dto(
            trajectory_df=df,
            pixelcm_x=px_x,
            pixelcm_y=px_y,
            video_height_px=int(loc_h or p_h or 720),
            arena_polygon_px=arena_poly_local,
            rois=rois,
            fps=fps,
            metadata=aq_metadata,
            roi_colors=roi_colors_map,
            # From the resolved params (project > settings), NOT straight off
            # ``self.settings``: the shared object carries whatever the last
            # ad-hoc single-video run wrote into it.
            freezing_vel_threshold=params.get(
                "freezing_vel_threshold",
                self.settings.video_processing.freezing_velocity_threshold,
            ),
            freezing_min_duration=params.get(
                "freezing_min_duration",
                self.settings.video_processing.freezing_min_duration_s,
            ),
            sharp_turn_threshold=resolve_sharp_turn_threshold(params, self.settings),
            video_path=video_path_report,
            frame_crop_box=frame_crop_for_viz,
            behavioral_config=params.get("behavioral_config"),
            window=window,
            time_base=time_base,
            # Multi-aquarium: no per-video protocol inputs; the hook reports a
            # non-generic protocol as unavailable (ADR-014).
            aquarium_id=aq_id,
        )

        report_base = self._build_aquarium_report_base(
            aq_metadata, aq_id, trial=aq_metadata.get(TRIAL_COLUMN)
        )
        self._export_individual_outputs(analysis_result, aq_results_dir, report_base)

    @staticmethod
    def _build_aquarium_report_base(aq_metadata: dict, aq_id: int, *, trial: object = None) -> str:
        """Base name of an aquarium's report: ``<stem>_aq<N>_<group>_<subject>_Dia<d>``.

        Ex.: ``tank video_aq1_Controle_S01_Dia1`` (the stem kept as written), plus
        ``_Tentativa<t>`` when the
        project declares trials (``trial``). The stem (``experiment_id``) and the
        aquarium number keep apart what the design alone did not: two videos, or
        two aquariums of one video, sharing a group/subject/day wrote the same
        ``4_Relatorio_<group>_<subject>_Dia<N>`` into a shared sequential folder,
        and the second silently replaced the first (CONTRACTS §7.1). Without a
        stem the name starts at ``aq<N>``. A missing group/subject falls back to
        ``aquario_{N+1}``/``S{N+1}``; "Controle"/"S01" are kept as written, like
        the Grupo_/Sujeito_ folders.
        """

        def _clean(value: object, fallback: str) -> str:
            text = str(value).strip() if value not in (None, "") else ""
            text = re.sub(r'[<>:"/\\|?*]', "_", text)
            text = re.sub(r"\s+", "_", text)
            text = re.sub(r"_+", "_", text).strip("._")
            return text or fallback

        group = _clean(aq_metadata.get("group"), f"aquario_{aq_id + 1}")
        subject = _clean(aq_metadata.get("subject"), f"S{aq_id + 1:02d}")
        day_match = re.search(r"\d+", str(aq_metadata.get("day", "1")))
        day = day_match.group() if day_match else "1"
        # The stem exactly as on disk (it already names a file): the removal and
        # relocation rules attribute a report to its video by the shape
        # ``4_Relatorio_<stem>_aq<N>`` (S1b), so it must not be re-spelled.
        raw_stem = aq_metadata.get("experiment_id")
        stem = str(raw_stem) if raw_stem not in (None, "") else ""
        parts = [stem] if stem else []
        # File-name tokens, never translated (like the Grupo_/Dia_/Sujeito_ folders).
        parts += [f"aq{aq_id + 1}", group, subject, f"Dia{day}"]  # i18n: not-ui
        parsed = parse_trial(trial)
        if parsed is not None:
            parts.append(f"Tentativa{parsed}")
        return "_".join(parts)

    def _generate_standard_report(
        self, path: Path | str, exp_id: str, entry: dict, metadata: dict
    ) -> None:
        """Generate report for a standard (single aquarium) video."""
        metadata = dict(metadata) if isinstance(metadata, dict) else {}
        metadata.setdefault("experiment_id", exp_id)
        metadata.setdefault("video_name", exp_id)

        # The folder the worker wrote to, never one re-derived here. Filling in
        # placeholder group/day/subject ("single_video"/1/1) before resolving sent
        # this lookup to an empty ``Grupo_single_video/Dia_01/Sujeito_01`` in any
        # project without a design, and the individual report was skipped.
        results_path = resolve_entry_results_dir(
            str(path),
            entry or None,
            experiment_id=exp_id,
            resolve_results_directory_fn=self.project_manager.resolve_results_directory,
        )

        registered = (entry.get("parquet_files") or {}).get("trajectory") if entry else None
        traj_path = os.path.join(results_path, f"3_CoordMovimento_{exp_id}.parquet")
        if not os.path.exists(traj_path) and registered and os.path.exists(registered):
            traj_path = str(registered)
        if not os.path.exists(traj_path):
            log.warning(
                "workflow.reports.missing_trajectory",
                video=path,
                results_dir=str(results_path),
            )
            return
        os.makedirs(results_path, exist_ok=True)

        df = self._read_trajectory(traj_path)
        settings_fps = float(self.settings.video_processing.fps)
        df, time_base = self._resolve_report_time_base(df, traj_path, fallback_fps=settings_fps)
        zone_data = self.project_manager.get_zone_data(video_path=path)
        project_data = getattr(self.project_manager, "project_data", {}) or {}

        service = self._project_service()
        if service:
            analysis_params = service.collect_analysis_parameters(project_data)
        else:
            analysis_params = {}
        calib = project_data.get("calibration", {})
        px_x_orig, px_y_orig = (
            float(calib.get("pixel_per_cm_x", 1.0)),
            float(calib.get("pixel_per_cm_y", 1.0)),
        )

        p_w, p_h = self._probe_video_dimensions(str(path))
        fb_w = getattr(zone_data, "video_width", p_w) or p_w
        fb_h = getattr(zone_data, "video_height", p_h) or p_h

        arena_poly_px = list(zone_data.polygon or [])
        if not arena_poly_px:
            arena_poly_px = [[0, 0], [fb_w, 0], [fb_w, fb_h], [0, fb_h]]

        off_x, off_y, loc_w, loc_h = self._compute_local_space_geometry(arena_poly_px, fb_w, fb_h)
        arena_poly_local = [(float(x) - off_x, float(y) - off_y) for x, y in arena_poly_px]

        rois, roi_colors_map = self._collect_rois_for_standard(zone_data, off_x, off_y)
        df = self._normalize_df_to_local_space(df, off_x, off_y, loc_w, loc_h)

        px_x, px_y = self._resolve_pixel_cm(metadata, calib, loc_w, loc_h, px_x_orig, px_y_orig)

        window = self._resolve_window(
            traj_path,
            df,
            rois,
            time_base=time_base,
            entry=entry,
            pixelcm=(px_x, px_y),
            local_offset=(off_x, off_y),
        )

        frame_crop = (off_x, off_y, loc_w, loc_h)
        video_path_report = self._prepare_background_image(
            path, exp_id, str(results_path), frame_crop
        )

        service = self._project_service()
        if not service:
            return

        analysis_result = service.run_full_analysis_as_dto(
            trajectory_df=df,
            pixelcm_x=px_x,
            pixelcm_y=px_y,
            video_height_px=int(loc_h),
            arena_polygon_px=arena_poly_local,
            rois=rois,
            fps=self._report_fps(time_base, settings_fps),
            metadata=metadata,
            roi_colors=roi_colors_map,
            # From the resolved params (project > settings), NOT straight off
            # ``self.settings``: the shared object carries whatever the last
            # ad-hoc single-video run wrote into it.
            freezing_vel_threshold=analysis_params.get(
                "freezing_vel_threshold",
                self.settings.video_processing.freezing_velocity_threshold,
            ),
            freezing_min_duration=analysis_params.get(
                "freezing_min_duration",
                self.settings.video_processing.freezing_min_duration_s,
            ),
            sharp_turn_threshold=resolve_sharp_turn_threshold(analysis_params, self.settings),
            video_path=video_path_report,
            frame_crop_box=None,
            behavioral_config=analysis_params.get("behavioral_config"),
            # df and ROIs are in the arena's local space; the masks must be too.
            mask_sidecar_path=self._masks_in_report_space(traj_path, (off_x, off_y)),
            window=window,
            time_base=time_base,
            protocol_inputs=protocol_inputs_of_entry(entry),
        )

        report_paths = self._export_individual_outputs(analysis_result, str(results_path), exp_id)
        self.project_manager.register_processing_outputs(
            video_path=path,
            results_dir=str(results_path),
            report_path=report_paths["docx"],
            summary_excel=report_paths["xlsx"],
        )

    def _finalize_report_generation(self, count: int, errors: list[str]) -> None:
        """Finalize report generation UI feedback."""
        self._publish_event(
            UIEvents.UI_SET_STATUS,
            payloads.StatusPayload(message=_("Reports generated.")),
        )

        # ``errors`` holds only what the batch summary will NOT tell: a report
        # asked by hand, during the batch, for a video outside it.
        if self._is_batch_processing() and not errors:
            return

        if errors:
            self._publish_event(
                UIEvents.UI_SHOW_WARNING,
                {
                    "title": _("Generation Errors"),
                    "message": _("Failures in:\n") + "\n".join(errors[:5]),
                },
            )
        elif count > 0:
            self._publish_event(
                UIEvents.UI_SHOW_INFO,
                {
                    "title": _("Reports Generated"),
                    "message": _("Reports generated for {count} videos.").format(count=count),
                },
            )

    # ========================================================================
    # Parquet Summary Generation
    # ========================================================================

    def generate_parquet_summaries(self, video_entries: list[dict]) -> None:
        """Generate parquet summaries for video entries.

        Each summary is computed with the PROJECT's settings snapshot, built from
        the injected ``self.settings`` (``_create_project_settings_snapshot``).
        There is no settings argument: one used to be accepted and silently
        replaced by that snapshot (#726).

        Args:
            video_entries: List of video entry dicts from ProjectManager.
        """
        if not video_entries:
            return

        # Find expected ROI names for schema consistency
        video_paths = [v.get("path", "") for v in video_entries if v.get("path")]
        expected_roi_names = self._find_project_roi_names(video_paths)

        completed, failed, skipped = 0, 0, 0
        for video in video_entries:
            status, msg, _summary_path, _changed = self._process_summary_video(
                video, expected_roi_names
            )
            if status == "completed":
                completed += 1
            elif status == "failed":
                failed += 1
                log.warning("processing.summary.failed", message=msg)
                if video.get("path"):
                    self._record_batch_failure(video["path"], str(msg))
            else:
                skipped += 1

        if completed > 0 and self.project_manager.project_path:
            self.project_manager.save_project()

        log.info(
            "processing.summaries.done",
            completed=completed,
            failed=failed,
            skipped=skipped,
        )

    def _find_project_roi_names(self, video_paths: list[str]) -> list[str] | None:
        """ROI names of the first video that has any, across all its aquariums."""
        for path in video_paths:
            try:
                names: list[str] = []
                for zone_data in self._video_zone_sets(path):
                    for name in zone_data.roi_names or []:
                        if name not in names:
                            names.append(name)
                if names:
                    log.info(
                        "processing_coordinator.found_project_rois",
                        video=path,
                        roi_count=len(names),
                        roi_names=names,
                    )
                    return names
            except (OSError, KeyError, ValueError) as e:
                log.debug("processing_coordinator.zone_lookup_failed", video=path, error=str(e))
                continue

        log.warning("processing_coordinator.no_project_rois_found")
        return None

    def _process_summary_video(
        self,
        video: dict,
        expected_roi_names: list[str] | None = None,
    ) -> tuple[str, str | None, str | None, bool]:
        """Process a single video for summary generation."""
        self._ensure_analysis_service_ready()

        path = video.get("path")
        if not isinstance(path, str) or not path:
            return "skipped", _("Video path not defined."), None, False

        experiment_id = os.path.splitext(os.path.basename(path))[0]
        multi_outputs = video.get("multi_aquarium_outputs")

        # Create project-specific settings snapshot
        settings_snapshot = self._create_project_settings_snapshot()

        if multi_outputs:
            return self._process_multi_summary_video(
                video, experiment_id, path, multi_outputs, settings_snapshot, expected_roi_names
            )

        return self._process_standard_summary_video(
            video, experiment_id, path, settings_snapshot, expected_roi_names
        )

    def _process_multi_summary_video(
        self, video, exp_id, path: Path | str, multi_outputs, settings, expected_rois
    ):
        """Process multi-aquarium video for summary generation."""

        try:
            multi_zone = self.project_manager.get_multi_aquarium_zone_data(path)
            if not multi_zone:
                return (
                    "skipped",
                    _("{name}: multi-aquarium data missing.").format(name=exp_id),
                    None,
                    False,
                )

            processed_count, summary_paths = 0, []
            for aq_id_str, output_info in multi_outputs.items():
                aq_id = int(aq_id_str)
                s_path = self._process_one_aquarium_summary(
                    video,
                    exp_id,
                    path,
                    aq_id,
                    output_info,
                    multi_zone,
                    settings,
                    expected_rois,
                )
                if s_path:
                    summary_paths.append(s_path)
                    processed_count += 1

            if processed_count > 0:
                video["has_complete_data"] = True
                return (
                    "completed",
                    _("{name} ({count} aquariums)").format(name=exp_id, count=processed_count),
                    summary_paths[-1],
                    True,
                )
            return (
                "skipped",
                _("{name}: no aquarium processed.").format(name=exp_id),
                None,
                False,
            )
        except Exception as e:  # except Exception justified: multi-aquarium summary pipeline
            log.error("processing.multi_summary_failed", error=str(e))
            return (
                "failed",
                _("{name}: multi-aquarium error {error}").format(name=exp_id, error=e),
                None,
                False,
            )

    def _process_one_aquarium_summary(
        self, video, exp_id, path: Path | str, aq_id, out, multi_zone, settings, expected
    ):
        """Process summary for a single aquarium in multi-aquarium mode."""
        from zebtrack.analysis.reporters import ParquetSummaryReporter, ReporterContext

        aq_results_dir = out.get("results_dir")
        traj_path = out.get("parquet_files", {}).get("trajectory")
        if not traj_path or not os.path.exists(traj_path):
            return None

        aq_zone = next((a for a in multi_zone.aquariums if getattr(a, "id", None) == aq_id), None)
        if not aq_zone:
            return None

        df = self._read_trajectory(traj_path)
        if df.empty:
            return None
        settings_fps = float(settings.video_processing.fps)
        df, time_base = self._resolve_report_time_base(df, traj_path, fallback_fps=settings_fps)

        calib = self.project_manager.project_data.get("calibration", {})
        aq_output = video["multi_aquarium_outputs"][str(aq_id)]
        arena_local = summary_in_arena_local_space(aq_zone.polygon)
        local_offset: tuple[float, float] = (0.0, 0.0)
        if arena_local:
            # Not a quadrilateral: the individual report's space, as its
            # ``_process_single_aquarium_in_multi`` builds it (no px/cm override).
            local = self._prepare_summary_local_space(
                df,
                list(aq_zone.polygon),
                list(aq_zone.roi_polygons),
                list(aq_zone.roi_names),
                list(aq_zone.roi_colors),
                calib,
                metadata=_entry_metadata(video),
            )
            df, px_x, px_y = local.trajectory, local.pixelcm_x, local.pixelcm_y
            poly_warped, video_h, rois, colors = (
                local.arena,
                local.video_height_px,
                local.rois,
                local.colors,
            )
            cal, local_offset, units_source = None, local.offset, local.tank
            window_rois = rois
        else:
            px_x, px_y, poly_warped, video_h, rois, colors, cal = self._prepare_summary_geometry(
                aq_zone.polygon,
                aq_zone.roi_polygons,
                aq_zone.roi_names,
                aq_zone.roi_colors,
                calib,
                metadata=_entry_metadata(video),
            )
            units_source = cal
            # Raw pixels on both sides: the context warps the trajectory itself.
            window_rois = build_rois_from_zone_polygons(
                [[(float(x), float(y)) for x, y in p] for p in aq_zone.roi_polygons],
                list(aq_zone.roi_names),
            )
        record_summary_units(aq_output, calibration=units_source, label=f"{exp_id}_aq{aq_id + 1}")
        record_summary_space(aq_output, arena_local=arena_local)

        aq_meta = {
            "experiment_id": f"{exp_id}_aq{aq_id + 1}",
            "video_name": exp_id,
            "group": out.get("group"),
            "subject": out.get("subject_id"),
            "day": out.get("day"),
            "aquarium_id": aq_id + 1,
        }
        # The summary carries the trial column only in a project with trials (§5.1).
        trial = resolve_entry_trial(video, self.project_manager.project_data)
        if trial is not None:
            aq_meta[TRIAL_COLUMN] = trial

        behavioral_config = {}
        if self.analysis_service:
            behavioral_config = (
                self._project_service()
                .collect_analysis_parameters(self.project_manager.project_data)
                .get("behavioral_config", {})
            )

        # ``df`` and ``window_rois`` share one space: raw pixels (the context warps
        # the trajectory itself) or the arena-local pair the analysis receives.
        window = self._resolve_window(
            traj_path,
            df,
            window_rois,
            time_base=time_base,
            entry=video,
            aquarium_id=aq_id,
            pixelcm=(px_x, px_y),
            local_offset=local_offset,
        )

        ctx = ReporterContext(
            trajectory_df=df,
            metadata=aq_meta,
            pixelcm_x=px_x,
            pixelcm_y=px_y,
            video_height_px=video_h,
            arena_polygon_px=poly_warped,
            rois=rois,
            fps=self._report_fps(time_base, settings_fps),
            roi_colors=colors,
            video_path=str(path),
            calibration=cal,
            frame_crop_box=out.get("frame_crop_box"),
            behavioral_config=behavioral_config,
            settings_obj=settings,
            window=window,
            time_base=time_base,
            aquarium_id=aq_id,
        )

        os.makedirs(aq_results_dir, exist_ok=True)
        s_path = os.path.join(aq_results_dir, f"{exp_id}_aq{aq_id + 1}_summary.parquet")
        ParquetSummaryReporter(ctx).export_summary(s_path, expected_roi_names=expected)
        video["multi_aquarium_outputs"][str(aq_id)]["parquet_files"]["summary"] = s_path
        record_summary_window(aq_output, window)
        return s_path

    def _process_standard_summary_video(self, video, exp_id, path: Path | str, settings, expected):
        """Process standard single-aquarium video for summary generation."""
        from zebtrack.analysis.reporters import ParquetSummaryReporter, ReporterContext

        res_path = resolve_entry_results_dir(
            str(path),
            video or None,
            experiment_id=exp_id,
            resolve_results_directory_fn=self.project_manager.resolve_results_directory,
        )
        res_dir = str(res_path)
        traj_path = video.get("parquet_files", {}).get("trajectory")
        if not traj_path or not os.path.exists(traj_path):
            candidates = [
                os.path.join(res_dir, f"3_CoordMovimento_{exp_id}.parquet"),
                os.path.join(os.path.dirname(path), f"3_CoordMovimento_{exp_id}.parquet"),
            ]
            traj_path = next((c for c in candidates if os.path.exists(c)), None)
        if not traj_path:
            return (
                "skipped",
                _("{name}: trajectory missing.").format(name=exp_id),
                None,
                False,
            )

        df = self._read_trajectory(traj_path)
        if df.empty:
            return (
                "skipped",
                _("{name}: trajectory empty.").format(name=exp_id),
                None,
                False,
            )

        settings_fps = float(settings.video_processing.fps)
        df, time_base = self._resolve_report_time_base(df, traj_path, fallback_fps=settings_fps)

        self.project_manager.set_active_zone_video(path)
        try:
            zone_data = self._resolve_summary_zone_data(path, res_dir)
            calib = self.project_manager.project_data.get("calibration", {}) or {}
            arena = list(zone_data.polygon or [])
            arena_local = summary_in_arena_local_space(arena)
            local_offset: tuple[float, float] = (0.0, 0.0)
            if arena_local:
                # Not a quadrilateral: the individual report's space, as its
                # ``_generate_standard_report`` builds it (px/cm override included).
                local = self._prepare_summary_local_space(
                    df,
                    arena,
                    list(zone_data.roi_polygons),
                    list(zone_data.roi_names),
                    list(zone_data.roi_colors),
                    calib,
                    metadata=_entry_metadata(video),
                    pixelcm_override=(
                        float(calib.get("pixel_per_cm_x", 1.0)),
                        float(calib.get("pixel_per_cm_y", 1.0)),
                    ),
                )
                df, px_x, px_y = local.trajectory, local.pixelcm_x, local.pixelcm_y
                poly_warped, video_h, rois, colors = (
                    local.arena,
                    local.video_height_px,
                    local.rois,
                    local.colors,
                )
                cal, local_offset, units_source = None, local.offset, local.tank
                window_rois = rois
            else:
                px_x, px_y, poly_warped, video_h, rois, colors, cal = (
                    self._prepare_summary_geometry(
                        arena,
                        list(zone_data.roi_polygons),
                        list(zone_data.roi_names),
                        list(zone_data.roi_colors),
                        calib,
                        metadata=_entry_metadata(video),
                    )
                )
                units_source = cal
                # Raw pixels on both sides: the context warps the trajectory itself.
                window_rois = build_rois_from_zone_polygons(
                    [[(float(x), float(y)) for x, y in p] for p in zone_data.roi_polygons],
                    list(zone_data.roi_names),
                )
            if isinstance(video, dict):
                record_summary_units(video, calibration=units_source, label=exp_id)
                record_summary_space(video, arena_local=arena_local)

            meta = dict(
                self.project_manager.get_metadata_for_experiment(exp_id, video_path=str(path)) or {}
            )
            # The lookup returns the design (group/day/subject) but never the id,
            # so every summary recorded ``experiment_id = "unknown"`` (B4). A live
            # session keeps the coordinator's ``day{d}_{g}_{s}`` in its metadata.
            if not meta.get("experiment_id"):
                meta["experiment_id"] = (
                    (_entry_metadata(video) or {}).get("experiment_id")
                    or (video.get("experiment_id") if isinstance(video, dict) else None)
                    or exp_id
                )
            # The summary carries the trial column only in a project with trials (§5.1).
            trial = resolve_entry_trial(
                video if isinstance(video, dict) else None, self.project_manager.project_data
            )
            if trial is not None:
                meta[TRIAL_COLUMN] = trial
            behavioral_config = {}
            service = self._project_service()
            if service:
                behavioral_config = service.collect_analysis_parameters(
                    self.project_manager.project_data
                ).get("behavioral_config", {})

            window = self._resolve_window(
                traj_path,
                df,
                window_rois,
                time_base=time_base,
                entry=video,
                pixelcm=(px_x, px_y),
                local_offset=local_offset,
            )

            ctx = ReporterContext(
                trajectory_df=df,
                metadata=meta,
                pixelcm_x=px_x,
                pixelcm_y=px_y,
                video_height_px=video_h,
                arena_polygon_px=poly_warped,
                rois=rois,
                fps=self._report_fps(time_base, settings_fps),
                roi_colors=colors,
                video_path=str(path),
                # With the homography, arena and ROIs above went through it and the
                # context warps the trajectory with the SAME one (#640), as the
                # multi-aquarium summary always did. Arena-local: ``None``, the
                # trajectory is already in the arena's space.
                calibration=cal,
                behavioral_config=behavioral_config,
                settings_obj=settings,
                window=window,
                time_base=time_base,
                protocol_inputs=protocol_inputs_of_entry(video),
            )

            os.makedirs(res_dir, exist_ok=True)
            s_path = os.path.join(res_dir, f"{exp_id}_summary.parquet")
            ParquetSummaryReporter(ctx).export_summary(s_path, expected_roi_names=expected)
            video.setdefault("parquet_files", {})["summary"] = s_path
            record_summary_window(video, window)
            video["has_complete_data"] = True
            return "completed", exp_id, s_path, True
        except Exception as e:  # except Exception justified: single-video summary I/O + transforms
            return (
                "failed",
                _("{name}: error {error}").format(name=exp_id, error=e),
                None,
                False,
            )
        finally:
            self.project_manager.set_active_zone_video(None)

    # ========================================================================
    # Supporting Methods (Metadata, Geometry, Background)
    # ========================================================================

    def _extract_metadata_from_config(self, config: dict) -> dict:
        """Extract metadata from single video config."""
        metadata: dict[str, Any] = {}
        if config:
            for key in ["group", "group_display_name", "day", "subject"]:
                if key in config:
                    metadata[key] = config[key]

            for dim_key in ("aquarium_width_cm", "aquarium_height_cm"):
                if dim_key in config:
                    val = config.get(dim_key)
                    if val not in (None, ""):
                        try:
                            metadata[dim_key] = float(str(val))
                        except (TypeError, ValueError):
                            log.debug(
                                "processing_coordinator.metadata_dim_parse.suppressed",
                                dim_key=dim_key,
                                exc_info=True,
                            )

        if "group" not in metadata:
            metadata["group"] = "single_video"
        if "group_display_name" not in metadata:
            metadata["group_display_name"] = _("Single Video")
        if "day" not in metadata:
            metadata["day"] = "1"
        if "subject" not in metadata:
            metadata["subject"] = "1"

        return metadata

    def _enrich_unified_report_metadata(
        self, df: pd.DataFrame, entry_meta: dict, process_entry: dict
    ) -> pd.DataFrame:
        """Enrich DataFrame with metadata columns for unified report."""
        df = df.copy()

        g_val = entry_meta.get("group") or entry_meta.get("group_id")
        df["group_id"] = g_val or "N/A"

        if "group" in df.columns:
            df.drop(columns=["group"], inplace=True)

        df["subject"] = entry_meta.get("subject") or "N/A"
        # One value per day in every flow: live stores "Dia_1", pre-recorded 1 (B5).
        # The column gets ONE type after alignment (``_homogeneous_day``).
        df["day"] = unified_day(entry_meta.get("day")) or "N/A"

        auth_exp_id = entry_meta.get("experiment_id") or process_entry.get("experiment_id")
        if auth_exp_id:
            df["experiment_id"] = auth_exp_id
        elif "experiment_id" not in df.columns:
            df["experiment_id"] = "N/A"

        if "aquarium_id" in entry_meta:
            df["aquarium_id"] = entry_meta["aquarium_id"]

        # Only a project with trials puts the trial in ``entry_meta`` (§5.1): a
        # project without trials gets no column at all, not even an empty one.
        if TRIAL_COLUMN in entry_meta:
            df[TRIAL_COLUMN] = entry_meta[TRIAL_COLUMN]
        # Trials projects only: the video that replaced this one, "" when kept
        # (``trial_policy.latest_per_cell``).
        if SUPERSEDED_COLUMN in entry_meta:
            df[SUPERSEDED_COLUMN] = entry_meta[SUPERSEDED_COLUMN]

        if process_entry.get("is_multi"):
            df["is_multi_aquarium"] = True

        return df

    def _ensure_analysis_service_ready(self) -> None:
        """Ensure AnalysisService is initialized with current settings."""
        if not self.analysis_service:
            from zebtrack.analysis.analysis_service import AnalysisService

            self.analysis_service = AnalysisService(settings_obj=self.settings)
        elif self.analysis_service.settings is None:
            self.analysis_service.settings = self.settings

    def _project_service(self) -> Any:
        """The analysis service measuring with the open project's own settings."""
        return project_analysis_service(
            self.analysis_service,
            self.settings,
            self.project_manager,
            baseline=getattr(self, "settings_baseline", None),
        )

    def _create_project_settings_snapshot(self) -> Any:
        """Settings for THIS project: a copy, never the shared object.

        Delegates to the canonical builder in
        ``core.services.project_settings_snapshot``. This method and its twin
        on ``VideoSelectionMixin`` used to be two hand-maintained
        implementations that applied DIFFERENT project keys, so regenerating a
        report produced different numbers than processing the same video.
        """
        return build_project_settings_snapshot(
            self.settings,
            getattr(self.project_manager, "project_data", None) or {},
            baseline=getattr(self, "settings_baseline", None),
        )

    def _collect_rois_for_aquarium(
        self, zone_data: Any, aq_id: int, off_x: float, off_y: float
    ) -> tuple[list[ROI], dict]:
        """Extract ROIs for a specific aquarium in multi-aquarium data."""
        rois: list[ROI] = []
        roi_colors_map: dict = {}
        if hasattr(zone_data, "aquariums") and zone_data.aquariums:
            for aq in zone_data.aquariums:
                if aq.id != aq_id:
                    continue
                for i, poly in enumerate(aq.roi_polygons):
                    translated_poly = [(float(px) - off_x, float(py) - off_y) for px, py in poly]
                    name = aq.roi_names[i] if i < len(aq.roi_names) else f"ROI_{i}"
                    roi = build_roi_from_polygon(name, translated_poly)
                    if roi is not None:
                        rois.append(roi)
                    if i < len(aq.roi_colors):
                        roi_colors_map[name] = aq.roi_colors[i]
                break
        return rois, roi_colors_map

    def _collect_rois_for_standard(
        self, zone_data: Any, off_x: float, off_y: float
    ) -> tuple[list[ROI], dict]:
        """Extract ROIs for standard single-aquarium data."""
        rois: list[ROI] = []
        roi_colors_map: dict = {}
        if zone_data:
            for i, poly in enumerate(zone_data.roi_polygons):
                translated_poly = [(float(px) - off_x, float(py) - off_y) for px, py in poly]
                name = zone_data.roi_names[i] if i < len(zone_data.roi_names) else f"ROI_{i}"
                roi = build_roi_from_polygon(name, translated_poly)
                if roi is not None:
                    rois.append(roi)
                if i < len(zone_data.roi_colors):
                    roi_colors_map[name] = zone_data.roi_colors[i]
        return rois, roi_colors_map

    def _resolve_pixel_cm(
        self,
        metadata: dict,
        calib: dict,
        loc_w: float,
        loc_h: float,
        px_x_orig: float = 1.0,
        px_y_orig: float = 1.0,
    ) -> tuple[float, float]:
        """Resolve pixel/cm ratio using project calibration or metadata fallbacks."""
        w_cm = metadata.get("aquarium_width_cm") or calib.get("aquarium_width_cm")
        h_cm = metadata.get("aquarium_height_cm") or calib.get("aquarium_height_cm")

        px_x = (
            px_x_orig if px_x_orig > 1.0 else (loc_w / float(w_cm) if (w_cm and loc_w > 0) else 1.0)
        )
        px_y = (
            px_y_orig if px_y_orig > 1.0 else (loc_h / float(h_cm) if (h_cm and loc_h > 0) else 1.0)
        )
        return px_x, px_y

    def _prepare_background_image(
        self,
        video_file: Path | str,
        exp_id: str,
        results_dir: Path | str,
        crop_box: tuple | None,
    ) -> str:
        """Extract and save a cropped frame for report backgrounds."""
        if crop_box:
            frame = self._extract_cropped_background_frame(str(video_file), crop_box)
            if frame is not None:
                try:
                    bg_path = os.path.join(results_dir, f"{exp_id}_bg.png")
                    if self._frame_extractor is not None:
                        self._frame_extractor.save_frame(frame, bg_path)
                    else:
                        import cv2 as _cv2  # pragma: no cover

                        _cv2.imwrite(bg_path, frame)  # pragma: no cover
                    return bg_path
                except OSError:
                    log.warning(
                        "processing_coordinator.save_background_frame.failed",
                        exc_info=True,
                    )
        return str(video_file)

    def _export_individual_outputs(
        self, analysis_result: Any, results_dir: Path | str, exp_id: str
    ) -> dict[str, str]:
        """Export individual Word and Excel reports."""
        from zebtrack.analysis.reporters import (
            ExcelReporter,
            ReporterContext,
            WordReporter,
        )

        ctx = ReporterContext.from_analysis(analysis_result)
        os.makedirs(results_dir, exist_ok=True)
        report_base = os.path.join(results_dir, f"4_Relatorio_{exp_id}")
        docx_path = f"{report_base}.docx"
        xlsx_path = f"{report_base}.xlsx"
        WordReporter(ctx).export_individual_report(docx_path)
        ExcelReporter(ctx).export_summary(xlsx_path)
        return {"docx": docx_path, "xlsx": xlsx_path}

    def _probe_video_dimensions(self, video_file: str) -> tuple[int, int]:
        """Probe video width and height."""
        if self._video_metadata_service is not None:
            dims = self._video_metadata_service.get_video_dimensions(video_file)
            if dims is not None:
                return dims
            return (0, 0)
        # Fallback when service not injected
        import cv2 as _cv2  # pragma: no cover

        cap = _cv2.VideoCapture(video_file)  # pragma: no cover
        if not cap.isOpened():  # pragma: no cover
            return (0, 0)  # pragma: no cover
        w = int(cap.get(_cv2.CAP_PROP_FRAME_WIDTH))  # pragma: no cover
        h = int(cap.get(_cv2.CAP_PROP_FRAME_HEIGHT))  # pragma: no cover
        cap.release()  # pragma: no cover
        return w, h  # pragma: no cover

    def _compute_local_space_geometry(
        self, polygon: list, fb_w: int, fb_h: int
    ) -> tuple[int, int, int, int]:
        """Compute local space geometry for an aquarium."""
        if not polygon:
            return 0, 0, max(fb_w, 1), max(fb_h, 1)
        xs, ys = [p[0] for p in polygon], [p[1] for p in polygon]
        min_x, min_y = math.floor(min(xs)), math.floor(min(ys))
        max_x, max_y = math.ceil(max(xs)), math.ceil(max(ys))
        return min_x, min_y, max(max_x - min_x, 1), max(max_y - min_y, 1)

    def _normalize_df_to_local_space(
        self, df: pd.DataFrame, offset_x: float, offset_y: float, w: float, h: float
    ) -> pd.DataFrame:
        """Normalize dataframe coordinates to local aquarium space."""
        if offset_x == 0 and offset_y == 0:
            return df.copy()
        local_df = df.copy()
        cols_to_drop = ["x_cm", "y_cm", "x_center_cm", "y_center_cm"]
        local_df = local_df.drop(columns=[c for c in cols_to_drop if c in local_df.columns])
        for col in ("x_center_px", "x1", "x2"):
            if col in local_df.columns:
                local_df[col] = (local_df[col] - offset_x).clip(lower=0, upper=w)
        for col in ("y_center_px", "y1", "y2"):
            if col in local_df.columns:
                local_df[col] = (local_df[col] - offset_y).clip(lower=0, upper=h)
        return local_df

    def _extract_cropped_background_frame(self, video_file: str, crop_box: tuple) -> Any | None:
        """Extract a single cropped frame from video."""
        if not crop_box:
            return None
        if self._frame_extractor is not None:
            return self._frame_extractor.extract_and_crop_frame(video_file, crop_box)
        # Fallback when service not injected
        import cv2 as _cv2  # pragma: no cover

        cap = _cv2.VideoCapture(video_file)  # pragma: no cover
        ret, frame = cap.read()  # pragma: no cover
        cap.release()  # pragma: no cover
        if not ret or frame is None:  # pragma: no cover
            log.warning(  # pragma: no cover
                "workflow.report.frame_read_failed",
                video_file=str(video_file),
            )
            return None  # pragma: no cover
        frame_h, frame_w = frame.shape[:2]  # pragma: no cover
        x, y, w, h = map(int, crop_box)  # pragma: no cover
        x = max(0, min(x, frame_w - 1))  # pragma: no cover
        y = max(0, min(y, frame_h - 1))  # pragma: no cover
        w = min(w, frame_w - x)  # pragma: no cover
        h = min(h, frame_h - y)  # pragma: no cover
        if w <= 0 or h <= 0:  # pragma: no cover
            return None  # pragma: no cover
        return frame[y : y + h, x : x + w].copy()  # pragma: no cover

    def _resolve_summary_zone_data(self, path: Path | str, res_dir: Path | str) -> ZoneData:
        """Zonas para o sumário deste vídeo: projeto primeiro, disco depois.

        Por que existe o segundo nível
        ------------------------------
        Uma sessão AO VIVO é gravada sob a chave de zonas do *reference frame*
        (``live_camera_reference_frame.png``), não sob o caminho do ``.mp4`` que
        ela produz. Este método é chamado com o ``.mp4``, que não tem chave
        própria, então a busca cai no ``detection_zones`` global — e num projeto
        ao vivo esse global costuma estar VAZIO.

        O resultado, medido num projeto real: o ``.xlsx`` individual saía com 85
        colunas e as métricas por ROI completas (tempo, entradas, latência,
        distância), enquanto o ``_summary.parquet`` da mesma sessão saía com 43
        colunas e NENHUMA. Como o relatório unificado agrega os sumários, as
        zonas sumiam do parcial e do total — sem erro, sem aviso, só ausentes.

        Os dados nunca faltaram: o ``2_AreasOfInterest_<exp>.parquet`` gravado na
        própria pasta da sessão tinha as ROIs o tempo todo. É ele que este
        fallback lê, pelo mesmo leitor que o resto do app usa
        (``ZoneManager.load_zones_from_parquet``).

        Ler da pasta da sessão é também o comportamento mais correto, não só o
        mais conveniente: aquele parquet registra as zonas com que a gravação
        REALMENTE rodou. Redesenhar as ROIs amanhã não deve reescrever o
        relatório de hoje.
        """
        zone_data = self.project_manager.get_zone_data(video_path=path)
        if zone_data and (zone_data.roi_polygons or zone_data.polygon):
            return zone_data

        results_path = Path(res_dir)
        arena = sorted(results_path.glob("1_ProcessingArea_*.parquet"))
        rois = sorted(results_path.glob("2_AreasOfInterest_*.parquet"))
        if not arena and not rois:
            return zone_data

        from zebtrack.core.project.zone_manager import ZoneManager

        from_disk = ZoneManager.load_zones_from_parquet(
            {
                "path": str(path),
                "parquet_files": {
                    "arena": str(arena[0]) if arena else None,
                    "rois": str(rois[0]) if rois else None,
                },
            }
        )
        if from_disk is None:
            return zone_data

        log.info(
            "report_generation.summary_zones.from_session_folder",
            video=str(path),
            polygon_points=len(from_disk.polygon or []),
            roi_count=len(from_disk.roi_polygons or []),
            roi_names=list(from_disk.roi_names or []),
        )
        return from_disk

    @staticmethod
    def _tank_size_cm(calib: dict | None, metadata: dict | None) -> tuple[float, float] | None:
        """The tank's (width, height) in cm, or ``None`` when none is set.

        The individual report's precedence (``_resolve_pixel_cm``): the video's own
        metadata first, then the project calibration, one dimension at a time.
        The summary geometry and the unified report's "is this pixel summary
        stale?" check (``_ensure_unified_summaries``) both read it here.
        """
        meta, cal = metadata or {}, calib or {}
        w_cm = _positive_float(meta.get("aquarium_width_cm")) or _positive_float(
            cal.get("aquarium_width_cm")
        )
        h_cm = _positive_float(meta.get("aquarium_height_cm")) or _positive_float(
            cal.get("aquarium_height_cm")
        )
        return None if w_cm is None or h_cm is None else (w_cm, h_cm)

    def _prepare_summary_geometry(
        self,
        poly: list,
        r_polys: list,
        r_names: list,
        r_colors: list,
        calib: dict,
        metadata: dict | None = None,
    ) -> tuple:
        """Common geometry preparation for summary generation.

        The tank size comes from the video's own metadata, else from the project
        calibration, one dimension at a time: the individual report's precedence
        (``_resolve_pixel_cm``). With neither, the project declared "no
        calibration" (0 x 0 is a valid wizard value): the summary stays in pixel
        units, px/cm = 1.0, as the individual report does, instead of dividing by
        zero and losing every summary and the unified report. The caller marks
        that summary with ``record_summary_units`` so the reports can warn.
        """
        import numpy as _np  # lazy: only needed for Calibration constructor

        tank = self._tank_size_cm(calib, metadata)

        cal: Calibration | None = None
        reason = None
        if tank is None:
            reason = "tank size missing"
        elif len(poly) < 3:
            reason = "arena polygon has fewer than 3 points"
        else:
            cal = Calibration(_np.array(poly), *tank)
            if cal.homography_matrix is None:
                reason = "arena corners not found"
        if cal is None or cal.homography_matrix is None:
            log.warning("report_generation.summary.no_calibration", reason=reason, units="px")
            cal = None
            px_x, px_y = 1.0, 1.0
            all_points = [p for shape in (poly, *r_polys) for p in shape]
            video_h = int(max((float(y) for _x, y in all_points), default=0.0))
        else:
            _video_w, video_h = cal.target_dims_px
            px_x, px_y = cal.pixel_per_cm_ratio

        def _transform(points: list) -> list:
            if cal is None:
                return [[float(x), float(y)] for x, y in points]
            return cal.transform_points(points)

        poly_warped = _transform(poly)

        rois: list[ROI] = []
        for i, r_poly in enumerate(r_polys):
            wp = _transform(r_poly)
            name = r_names[i] if i < len(r_names) else f"ROI {i + 1}"
            roi = build_roi_from_polygon(
                name, [(float(x), float(y)) for x, y in wp], coordinate_space="px"
            )
            if roi is not None:
                rois.append(roi)

        colors = {
            (r_names[i] if i < len(r_names) else f"ROI {i + 1}"): r_colors[i]
            for i in range(len(r_colors))
        }
        return px_x, px_y, poly_warped, video_h, rois, colors, cal

    def _prepare_summary_local_space(
        self,
        trajectory: pd.DataFrame,
        poly: list,
        r_polys: list,
        r_names: list,
        r_colors: list,
        calib: dict,
        *,
        metadata: dict | None = None,
        pixelcm_override: tuple[float, float] = (1.0, 1.0),
    ) -> _LocalSummarySpace:
        """A non-quadrilateral arena's summary inputs, in the individual report's space.

        The same steps as ``_generate_standard_report`` and
        ``_process_single_aquarium_in_multi``: the arena's bounding box sets the
        offset, ROIs and trajectory are shifted by it (the trajectory clipped to
        the box), and px/cm is that box over the tank size (``_resolve_pixel_cm``,
        with the standard report's ``pixel_per_cm_*`` override as
        ``pixelcm_override``). No homography: ``summary_space`` says why. The ROI
        name fallback stays the summary's own (``ROI <n>``), the one the unified
        report's columns are built from.
        """
        off_x, off_y, loc_w, loc_h = self._compute_local_space_geometry(poly, 1, 1)
        offset = (float(off_x), float(off_y))
        arena = [(float(x) - offset[0], float(y) - offset[1]) for x, y in poly]

        rois: list[ROI] = []
        for i, r_poly in enumerate(r_polys):
            name = r_names[i] if i < len(r_names) else f"ROI {i + 1}"
            roi = build_roi_from_polygon(
                name, [(float(x) - offset[0], float(y) - offset[1]) for x, y in r_poly]
            )
            if roi is not None:
                rois.append(roi)
        colors = {
            (r_names[i] if i < len(r_names) else f"ROI {i + 1}"): r_colors[i]
            for i in range(len(r_colors))
        }

        local_df = self._normalize_df_to_local_space(trajectory, off_x, off_y, loc_w, loc_h)
        px_x, px_y = self._resolve_pixel_cm(metadata or {}, calib, loc_w, loc_h, *pixelcm_override)
        log.info(
            "report_generation.summary.arena_local_space",
            arena_vertices=len(poly),
            offset=offset,
            pixelcm=(px_x, px_y),
        )
        return _LocalSummarySpace(
            trajectory=local_df,
            pixelcm_x=px_x,
            pixelcm_y=px_y,
            arena=arena,
            video_height_px=int(loc_h),
            rois=rois,
            colors=colors,
            offset=offset,
            tank=self._tank_size_cm(calib, metadata),
        )

    def _summary_space_outdated(self, entry: dict, path: Path | str) -> bool:
        """``entry``'s summary on disk was computed in another space than the rule's.

        Asked by the unified report before it reuses a summary: one written before
        ``summary_space`` existed carries no mark, and a non-quadrilateral arena
        then needs it regenerated, or the report would keep the homography numbers
        the individual report disagrees with. The arena is looked up as the summary
        itself looks it up, without its side effects. A lookup that fails keeps the
        summary on disk, as before this check existed.
        """
        try:
            outputs = entry.get("multi_aquarium_outputs")
            if outputs:
                multi = self.project_manager.get_multi_aquarium_zone_data(path)
                aquariums = {
                    getattr(aq, "id", None): aq for aq in (getattr(multi, "aquariums", None) or [])
                }
                for aq_id_str, out in outputs.items():
                    aquarium = aquariums.get(int(aq_id_str))
                    if aquarium is not None and summary_space_outdated(out, aquarium.polygon):
                        return True
                return False

            res_dir = resolve_entry_results_dir(
                str(path),
                entry,
                experiment_id=os.path.splitext(os.path.basename(path))[0],
                resolve_results_directory_fn=self.project_manager.resolve_results_directory,
            )
            zone_data = self._resolve_summary_zone_data(path, str(res_dir))
            polygon = list(zone_data.polygon or []) if zone_data is not None else []
            return summary_space_outdated(entry, polygon)
        # except Exception justified: a staleness probe over project and disk zone
        # readers must never cost the unified report; the summary on disk is kept.
        except Exception:
            log.warning(
                "report_generation.summary_space.probe_failed", video=str(path), exc_info=True
            )
            return False
