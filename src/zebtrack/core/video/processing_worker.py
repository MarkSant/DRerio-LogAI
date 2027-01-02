"""
ProcessingWorker: Dedicated multiprocessing worker for video processing.

This module implements the background processing logic for video analysis,
bypassing the GIL by using multiprocessing.Process.

Architecture:
    - ProcessingWorker: A wrapper class that manages the process and callbacks.
    - _WorkerProcess: The actual multiprocessing.Process subclass.
    - ProcessingContext: Configuration passed from Coordinator.
    - ProcessingCallbacks: Callbacks to update UI/State in main process.
"""

from __future__ import annotations

import multiprocessing
import os
import queue
import re
import threading
import time
import traceback
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import cv2
import numpy as np
import structlog

from zebtrack.core.detection import Detector, MultiAquariumZoneData, ZoneData
from zebtrack.core.detection.class_aliases import ClassAliases
from zebtrack.core.detection.class_roles import (
    ClassRoleMap,
    overlay_class_roles,
    resolve_class_role_map,
)
from zebtrack.core.detection.detection_post_processor import DetectionPostProcessor
from zebtrack.core.detection.multi_aquarium_detector import MultiAquariumDetector
from zebtrack.core.detection.zone_scaler import ZoneScaler, arena_membership_rule_from_settings
from zebtrack.core.services import trial_policy
from zebtrack.core.services.processing_interval_resolver import (
    is_analysis_frame,
    resolve_processing_offset,
)
from zebtrack.core.video.shared_frame_buffer import SharedFrameBuffer
from zebtrack.i18n import _
from zebtrack.io.object_sidecar import CLOCK_PTS, ObjectSidecarMetadata
from zebtrack.io.recorder import Recorder

# Settings is used at runtime in WorkerConfig
if TYPE_CHECKING:
    from zebtrack.core.services.worker_model_resolution import WorkerModelSpec
    from zebtrack.core.video.preview_window import PreviewWindow, PreviewWindowRequest

log = structlog.get_logger()

#: Task key the main process stamps with the trial a multi-aquarium video's
#: aquarium folders get (TASK-089). The worker has no project data, so it cannot
#: tell whether the project has trials: it applies ONLY this stamp, never a trial
#: the entry merely stores. Written by ``_VideoSelectionMixin._stamp_resolved_trial``.
AQUARIUM_TRIAL_TASK_KEY: Final = "aquarium_trial"

#: Key of the ``info`` mapping handed to ``on_frame_processed`` that carries the
#: worker's ``{class id: role token}`` (see :func:`frame_info_with_roles`).
FRAME_INFO_CLASS_ROLES = "class_roles"


def frame_info_with_roles(msg: Mapping[str, Any]) -> Any:
    """The ``info`` of a worker ``frame`` message, carrying its class roles (#645).

    The worker sends the role map its detector resolved beside the detections;
    ``on_frame_processed`` keeps its three arguments, so the map travels inside
    ``info``. A message without a map passes ``info`` through untouched.
    """
    info = msg.get("info")
    roles = msg.get(FRAME_INFO_CLASS_ROLES)
    if roles is None:
        return info
    merged = dict(info) if isinstance(info, Mapping) else {}
    merged[FRAME_INFO_CLASS_ROLES] = roles
    return merged


def class_roles_from_frame_info(info: Any) -> Mapping[int, str] | None:
    """The worker's ``{class id: role token}`` inside a frame ``info``, if any."""
    if not isinstance(info, Mapping):
        return None
    roles = info.get(FRAME_INFO_CLASS_ROLES)
    return roles if isinstance(roles, Mapping) else None


@dataclass
class ProcessingContext:
    """Context for processing, passed from Coordinator."""

    videos_to_process: list[dict]
    output_base_dir: str
    cancel_event: threading.Event
    settings: Any  # Settings object
    single_video_config: dict | None = None
    zone_data: Any = None  # ZoneData object or dict
    analysis_interval_frames: int = 10
    display_interval_frames: int = 10
    process_single_video_func: Callable | None = None
    apply_project_settings_func: Callable | None = None
    determine_intervals_func: Callable | None = None
    retry_strategy: str = "stop"
    # Effective weight resolved in the main process by
    # ``worker_model_resolution.resolve_worker_model`` (ADR-009). ``None`` keeps
    # the settings-only resolution, now a warned fallback.
    model_spec: WorkerModelSpec | None = None
    # The analysis window of each video, in ``videos_to_process`` order, for the
    # tab to show when it starts (``preview_window``). Empty: no window anywhere.
    preview_windows: list[PreviewWindowRequest | None] = field(default_factory=list)


class VideoProcessingError(Exception):
    """One video of the run failed; the others go on.

    ``video_index`` is its position in ``videos_to_process``: the experiment id
    that travels beside it is not an identity (the same animal is recorded every
    day under the same name). ``None`` when the worker did not say.
    """

    def __init__(self, message: str, video_index: int | None = None) -> None:
        super().__init__(message)
        self.video_index = video_index


@dataclass
class ProcessingCallbacks:
    """Callbacks for processing events."""

    on_started: Callable[[], None]
    on_progress: Callable[
        [int, int, str, float, str, dict | None], None
    ]  # index, total, experiment_id, fraction, message, stats
    on_frame_processed: Callable[[Any, Any, Any], None]
    on_video_completed: Callable[[int, int, str, bool], None]
    on_error: Callable[[Exception, str], None]
    on_completed: Callable[[bool, str, dict | None], None]
    on_fatal_error: Callable[[Exception, str, dict], None]
    # The analysis window of the video being shown changed state (display only).
    on_window_state: Callable[[dict[str, Any]], None] | None = None


@dataclass
class WorkerConfig:
    """Configuration passed to the worker process."""

    settings: Any
    output_base_dir: str
    tasks: list[dict]  # List of video info dicts
    single_video_mode: bool = False
    analysis_interval_frames: int = 10
    display_interval_frames: int = 10
    model_path: str = ""
    model_type: str = "yolo"  # 'yolo' or 'openvino'
    zone_data: dict | None = None  # serialized ZoneData
    shm_name: str = ""  # shared memory block name for preview frames
    # Effective weight resolved in the main process (ADR-009). Empty/None means
    # "not resolved by the caller": the worker falls back to the settings path.
    weight_sha256: str = ""
    class_roles: dict[str, str] | None = None  # normalised class name -> role token
    class_roles_source: str = ""  # "project" | "weight" for an explicit map
    # Analysis window of each task, by index (display only; see ``preview_window``).
    preview_windows: list[PreviewWindowRequest | None] = field(default_factory=list)


class _CompletionRunner:
    """Runs the ``on_video_completed`` callbacks off the monitor thread, in order.

    The callback writes the finished video's report, which takes seconds. On the
    monitor thread it held every ``frame`` message of the NEXT video, which the
    worker process is already reading; the single-slot preview memory was
    overwritten meanwhile, so that video appeared late and already some 100
    frames in. One thread, one callback at a time: two reports never overlap.
    """

    def __init__(self) -> None:
        self._jobs: queue.SimpleQueue[Callable[[], None] | None] = queue.SimpleQueue()
        self._thread: threading.Thread | None = None
        self._error: Exception | None = None
        self._reported = False

    def submit(self, job: Callable[[], None]) -> None:
        """Queue one completion; the thread starts with the first one."""
        if self._thread is None:
            # daemon: closing the app must not wait for a report (as before, when
            # the daemon monitor thread ran it).
            self._thread = threading.Thread(
                target=self._run, name="ProcessingCompletions", daemon=True
            )
            self._thread.start()
        self._jobs.put(job)

    def _run(self) -> None:
        while (job := self._jobs.get()) is not None:
            if self._error is not None:
                continue  # the batch is ending: same as the old loop, which stopped
            try:
                job()
            # except Exception justified: re-raised on the monitor thread
            except Exception as exc:
                log.error("worker.completion.failed", error=str(exc), exc_info=True)
                self._error = exc

    def raise_if_failed(self) -> None:
        """Re-raise a completion's failure on the calling (monitor) thread, once."""
        if self._error is not None and not self._reported:
            self._reported = True
            raise self._error

    def drain(self) -> None:
        """Wait for every queued completion and end the thread."""
        if self._thread is None:
            return
        self._jobs.put(None)
        self._thread.join()
        self._thread = None


class ProcessingWorker:
    """
    Wrapper class that manages the worker process and bridges
    multiprocessing queues to thread-safe callbacks.
    """

    def __init__(self, context: ProcessingContext, callbacks: ProcessingCallbacks):
        self.context = context
        self.callbacks = callbacks
        self.result_queue: multiprocessing.Queue = multiprocessing.Queue()
        self.command_queue: multiprocessing.Queue = multiprocessing.Queue()
        self.process: _WorkerProcess | None = None
        self._monitor_thread: threading.Thread | None = None
        self._shm_buffer: SharedFrameBuffer | None = None

    @property
    def is_running(self) -> bool:
        """Check if the worker is currently running."""
        return self._monitor_thread is not None and self._monitor_thread.is_alive()

    def start_in_thread(self) -> threading.Thread:
        """Start the worker process and the monitoring thread."""
        if self.is_running:
            assert self._monitor_thread is not None
            return self._monitor_thread

        # Prepare zone data dictionary
        z_data = self.context.zone_data
        z_dict = None
        if z_data:
            if isinstance(z_data, dict):
                z_dict = z_data
            else:
                # Check for MultiAquariumZoneData (attribute-based)
                if hasattr(z_data, "aquariums"):
                    from zebtrack.core.project.zone_manager import ZoneManager

                    z_dict = ZoneManager.multi_aquarium_zone_data_to_dict(z_data)
                else:
                    # Serialize standard ZoneData object
                    z_dict = {
                        "polygon": getattr(z_data, "polygon", []),
                        "roi_polygons": getattr(z_data, "roi_polygons", []),
                        "roi_names": getattr(z_data, "roi_names", []),
                        "roi_colors": getattr(z_data, "roi_colors", []),
                        "metadata": getattr(z_data, "metadata", {}),
                    }

            # DEBUG: Log serialized zone data
            has_multi = bool(z_dict and "aquariums" in z_dict)
            log.info(
                "worker.zone_data_serialized",
                polygon_points=len(z_dict.get("polygon", [])) if z_dict else 0,
                has_polygon=bool(z_dict and z_dict.get("polygon")),
                is_multi=has_multi,
                polygon_sample=z_dict.get("polygon", [])[:3]
                if z_dict and z_dict.get("polygon")
                else "empty",
            )

        # Create SharedFrameBuffer for zero-copy preview frame transfer.
        # Falls back to pickle-based queue transfer if shared memory is unavailable.
        shm_name = ""
        try:
            shm_name = f"zebtrack_preview_{os.getpid()}"
            self._shm_buffer = SharedFrameBuffer(name=shm_name, create=True)
            log.info("worker.shared_memory.created", name=shm_name)
        except Exception:
            log.warning("worker.shared_memory.fallback_to_pickle", exc_info=True)
            self._shm_buffer = None
            shm_name = ""

        spec = self.context.model_spec
        if spec is not None:
            # The spec WINS over the settings: it was resolved in the main
            # process from the project overrides and the weight registry.
            resolved_model_type = spec.model_type
            resolved_model_path = spec.model_path
            log.info(
                "worker.model.spec_used",
                weight=spec.weight_name,
                resolved_from=spec.resolved_from,
                class_roles_source=spec.class_roles_source,
            )
        else:
            log.warning(
                "worker.model.spec_missing",
                message=(
                    "No WorkerModelSpec: rebuilding the model from the global settings. "
                    "The project's weight choice is NOT honoured on this path."
                ),
            )
            resolved_model_type, resolved_model_path = self._model_from_settings(
                self.context.settings
            )

        log.info(
            "worker.model.resolved",
            model_type=resolved_model_type,
            model_path=resolved_model_path,
        )

        # Create WorkerConfig
        config = WorkerConfig(
            settings=self.context.settings,
            output_base_dir=self.context.output_base_dir,
            tasks=self.context.videos_to_process,
            single_video_mode=bool(self.context.single_video_config),
            analysis_interval_frames=self.context.analysis_interval_frames,
            display_interval_frames=self.context.display_interval_frames,
            zone_data=z_dict,
            shm_name=shm_name,
            model_type=resolved_model_type,
            model_path=resolved_model_path,
            weight_sha256=spec.weight_sha256 if spec is not None else "",
            class_roles=dict(spec.class_roles) if spec and spec.class_roles else None,
            class_roles_source=(spec.class_roles_source or "") if spec is not None else "",
            preview_windows=list(self.context.preview_windows),
        )

        self.process = _WorkerProcess(config, self.result_queue, self.command_queue)
        if self.process:  # Guard against None
            self.process.start()

        thread = threading.Thread(target=self._monitor_loop, name="ProcessingMonitor")
        thread.daemon = True
        thread.start()
        self._monitor_thread = thread
        return thread

    @staticmethod
    def _model_from_settings(settings: Any) -> tuple[str, str]:
        """Legacy settings-only model resolution (fallback without a spec)."""
        resolved_model_type = "yolo"
        resolved_model_path = ""
        if hasattr(settings, "model_selection"):
            ms = settings.model_selection
            use_ov = getattr(ms, "use_openvino", False)
            animal_method = getattr(ms, "animal_method", "det")
            if use_ov:
                resolved_model_type = "openvino"
            # Resolve the correct weight filename based on method. Weights are
            # nested per perspective (weights.lateral / weights.top_down), so
            # the filename must be resolved via get_filenames_for_perspective.
            if hasattr(settings, "weights") and hasattr(
                settings.weights, "get_filenames_for_perspective"
            ):
                perspective = getattr(
                    getattr(settings, "behavioral_analysis", None),
                    "aquarium_perspective",
                    "lateral",
                )
                pw = settings.weights.get_filenames_for_perspective(perspective)
                weight_filename = pw.det_filename if animal_method == "det" else pw.seg_filename
                if weight_filename:
                    source_dir = getattr(settings.weights, "source_dir", "weights") or "weights"
                    candidate = os.path.join(source_dir, weight_filename)
                    if os.path.exists(candidate):
                        resolved_model_path = candidate
            if not resolved_model_path:
                resolved_model_path = getattr(settings.yolo_model, "path", "")
            # For OpenVINO, resolve to the cached model directory
            if use_ov and resolved_model_path:
                stem = os.path.splitext(os.path.basename(resolved_model_path))[0]
                ov_dir = os.path.join("openvino_model_cache", f"{stem}_openvino_model")
                if os.path.exists(ov_dir):
                    resolved_model_path = os.path.abspath(ov_dir)
                    log.info(
                        "worker.model.resolved_openvino",
                        path=resolved_model_path,
                    )
                else:
                    log.warning(
                        "worker.model.openvino_cache_missing",
                        expected=ov_dir,
                        fallback="yolo",
                    )
                    resolved_model_type = "yolo"
        return resolved_model_type, resolved_model_path

    def cancel(self, timeout: float | None = None) -> bool:
        """Cancel processing."""
        self.context.cancel_event.set()
        if self._monitor_thread and self._monitor_thread.is_alive():
            self._monitor_thread.join(timeout=timeout)
            return not self._monitor_thread.is_alive()
        return True

    def _monitor_loop(self) -> None:  # noqa: C901
        """Monitor results from the worker process."""
        self.callbacks.on_started()

        cancel_sent = False  # Track if we've sent cancel command
        completed_received = False
        worker_exit_detected_at: float | None = None
        msg_counts: dict[str, int] = {}  # Phase 1c: message counter
        completions = _CompletionRunner()

        # Log cancel_event details for debugging
        log.info(
            "monitor_loop.started",
            cancel_event_id=id(self.context.cancel_event),
            is_set=self.context.cancel_event.is_set(),
        )

        while True:
            # Forward cancellation (send only once to avoid flooding queue)
            if self.context.cancel_event.is_set() and not cancel_sent:
                log.info(
                    "monitor_loop.cancel_detected",
                    cancel_event_id=id(self.context.cancel_event),
                )
                self.command_queue.put("cancel")
                cancel_sent = True
                log.info("monitor_loop.cancel_command_sent")

            try:
                completions.raise_if_failed()

                # Poll queue
                try:
                    msg = self.result_queue.get(timeout=0.1)
                except queue.Empty:
                    if self.process and not self.process.is_alive():
                        # Give a short grace window for queue feeder flush after process exit.
                        if worker_exit_detected_at is None:
                            worker_exit_detected_at = time.monotonic()
                            continue

                        if time.monotonic() - worker_exit_detected_at < 1.0:
                            continue

                        completions.drain()
                        if not completed_received:
                            log.error("worker.monitor_loop.missing_completed_signal")
                            if self.callbacks.on_fatal_error is not None:
                                self.callbacks.on_fatal_error(
                                    Exception("Worker exited without completion signal"),
                                    "Worker monitor",
                                    {"affected_videos": []},
                                )
                        break
                    continue

                # Reset exit grace timer when messages still arrive.
                worker_exit_detected_at = None

                msg_type = msg.get("type")
                msg_counts[msg_type] = msg_counts.get(msg_type, 0) + 1

                if msg_type == "progress":
                    if self.callbacks.on_progress is not None:
                        self.callbacks.on_progress(
                            msg.get("index", 0),
                            msg.get("total", 1),
                            msg.get("experiment_id", ""),
                            msg["fraction"],
                            msg["message"],
                            msg.get("stats"),
                        )

                elif msg_type == "frame":
                    # Read preview frame from shared memory when available,
                    # falling back to the pickled payload otherwise.
                    frame = None
                    shm_seq = msg.get("shm_seq")
                    if shm_seq is not None and self._shm_buffer is not None:
                        frame = self._shm_buffer.read(shm_seq)
                    if frame is None:
                        frame = msg.get("frame")

                    if self.callbacks.on_frame_processed is not None and frame is not None:
                        self.callbacks.on_frame_processed(
                            frame,
                            msg.get("detections"),
                            frame_info_with_roles(msg),
                        )

                elif msg_type == "window_state":
                    if self.callbacks.on_window_state is not None:
                        self.callbacks.on_window_state(
                            {key: value for key, value in msg.items() if key != "type"}
                        )

                elif msg_type == "video_completed":
                    if self.callbacks.on_video_completed is not None:
                        completions.submit(
                            partial(
                                self.callbacks.on_video_completed,
                                msg["index"],
                                0,  # Total not always passed back in this msg
                                msg["experiment_id"],
                                msg["success"],
                            )
                        )

                elif msg_type == "completed":
                    completed_received = True
                    # The batch is over only once every report is written.
                    completions.drain()
                    completions.raise_if_failed()
                    if self.callbacks.on_completed is not None:
                        self.callbacks.on_completed(
                            msg.get("cancelled", False),
                            self.context.output_base_dir,
                            msg.get("summary"),
                        )
                    break

                elif msg_type == "error":
                    if self.callbacks.on_error is not None:
                        self.callbacks.on_error(
                            VideoProcessingError(msg["error"], msg.get("index")),
                            msg.get("experiment_id", "unknown"),
                        )

                elif msg_type == "fatal_error":
                    error = Exception(msg["error"])
                    context_str = "Fatal Worker Error"
                    info: dict[str, Any] = {"affected_videos": []}
                    completions.drain()

                    if self.callbacks.on_fatal_error is not None:
                        self.callbacks.on_fatal_error(error, context_str, info)
                    elif self.callbacks.on_error is not None:
                        # Fallback to normal error callback
                        self.callbacks.on_error(error, context_str)
                    break

            # except Exception justified: worker thread fault-isolation
            except Exception as e:
                log.error("worker.monitor_loop_error", error=str(e))
                completions.drain()
                if self.callbacks.on_fatal_error is not None:
                    self.callbacks.on_fatal_error(
                        e,
                        "Monitor loop failure",
                        {"affected_videos": []},
                    )
                elif self.callbacks.on_error is not None:
                    self.callbacks.on_error(e, "Monitor loop failure")
                break

        log.info(
            "monitor_loop.finished",
            msg_counts=msg_counts,
            completed_received=completed_received,
        )

        if self.process:
            self.process.join(timeout=2.0)
            if self.process.is_alive():
                log.warning("worker.process.force_terminate")
                self.process.terminate()

        # Release shared memory owned by the main process.
        if self._shm_buffer is not None:
            self._shm_buffer.close_and_unlink()
            self._shm_buffer = None


class _WorkerProcess(multiprocessing.Process):
    """
    Worker process that runs video processing in a separate memory space.
    """

    def __init__(
        self,
        config: WorkerConfig,
        result_queue: multiprocessing.Queue,
        command_queue: multiprocessing.Queue,
    ):
        # daemon=True (audit A6-S2): the only ``terminate()`` lives at the end of
        # ``_monitor_loop``, a daemon THREAD that dies with the interpreter. If
        # the app closes while the worker ignores the cancel (long inference,
        # a hung read), ``multiprocessing``'s exit hook would ``join()`` a
        # non-daemon child and keep the closed app alive until the batch ends;
        # a daemon child is terminated instead. Nothing relies on the worker
        # outliving the app (results go back through ``result_queue``), and the
        # worker spawns no processes of its own (a daemon process cannot).
        super().__init__(name="ZebTrack-ProcessingWorker", daemon=True)
        self.config = config
        self.result_queue = result_queue
        self.command_queue = command_queue
        self._cancel_requested = False
        self._default_zone_data: ZoneData | MultiAquariumZoneData | None = None
        self._shm_buffer: SharedFrameBuffer | None = None

    @staticmethod
    def _sanitize_component(value: str) -> str:
        """Sanitize a path component for use in folder names."""
        if not value:
            return "Indefinido"
        # Remove special characters
        sanitized = re.sub(r"[<>:\"/\\|?*]", "_", str(value))
        sanitized = re.sub(r"\s+", "_", sanitized)
        sanitized = re.sub(r"_+", "_", sanitized)
        return sanitized.strip("._") or "Indefinido"

    @classmethod
    def _aquarium_output_folders(
        cls, results_dir: Path | str, aquariums: Iterable[Any], *, trial: int | None = None
    ) -> dict[int, str]:
        """The folder each aquarium of a parallel multi-aquarium run writes to.

        Each aquarium writes in its OWN design folder, ANCHORED at this video's
        ``results_dir`` (``<video>_results`` for a single video, ``<project>/<stem>``
        in a project): ``<results_dir>/Grupo_X/Dia_YY/Sujeito_Z/``. The anchor is what
        keeps two videos apart: the aquarium design (group, subject, day from the
        zones) does not follow the video, so reused zones give two videos the same
        ``Grupo/Dia/Sujeito`` (INVENTORY B7). The sequential path writes to the
        project's own ``Grupo/Dia/Sujeito`` folders instead; the two layouts stay
        apart because only the anchor makes a collision impossible (TASK-089 S1).

        A trial is the VIDEO's, so every aquarium's ``Sujeito_*`` folder gets the
        same ``Tentativa_N/`` (``trial_policy.trial_dirname``, the rule the
        sequential path gets from the resolver). ``trial=None`` = no trial level.

        ``_sanitize_component`` keeps group and subject as written ("Controle",
        "S01", like ``OutputRegistrationManager``); ``_format_day`` pads the day.
        """
        trial_component = trial_policy.trial_dirname(trial) if trial is not None else None
        folders: dict[int, str] = {}
        for aq in aquariums:
            grupo = cls._sanitize_component(getattr(aq, "group", "") or "")
            dia = cls._format_day(getattr(aq, "day", None))
            sujeito = cls._sanitize_component(getattr(aq, "subject_id", "") or "")
            folder = Path(results_dir) / f"Grupo_{grupo}" / f"Dia_{dia}" / f"Sujeito_{sujeito}"
            if trial_component is not None:
                folder = folder / trial_component
            folders[aq.id] = str(folder)
        return folders

    @staticmethod
    def _task_trial(task: dict[str, Any], results_dir: Path | str) -> int | None:
        """The trial a multi-aquarium task's aquarium folders get, or ``None``.

        The worker has no ``project_data``: the task builder
        (``_VideoSelectionMixin._stamp_resolved_trial``) resolved the trial in the
        main process (stored > pattern > ``1``, ``None`` without trials) and stamped
        it under ``AQUARIUM_TRIAL_TASK_KEY``. Only that stamp is applied: a trial the
        entry merely stores is not, since in a project without trials it must be
        ignored (CONTRACTS 2.2). When the video's own folder already ends in
        ``Tentativa_N`` (a video whose entry has a design), the trial is in the
        anchor and is not repeated under each aquarium.
        """
        if trial_policy.parse_trial_dirname(Path(results_dir).name) is not None:
            return None
        return trial_policy.parse_trial(task.get(AQUARIUM_TRIAL_TASK_KEY))

    @staticmethod
    def _format_day(value) -> str:
        """Format day component for folder name."""
        if value is None:
            return "Indefinido"
        try:
            day_num = int(float(str(value)))
            return f"{day_num:02d}"
        except (ValueError, TypeError):
            # Try to extract digits from string (e.g. "D1" -> 1)
            match = re.search(r"\d+", str(value))
            if match:
                return f"{int(match.group()):02d}"
            return str(value)

    @staticmethod
    def _aquarium_dimensions_cm(video_metadata: dict) -> tuple[float, float]:
        """Read the tank's real dimensions from a task descriptor.

        Reads the TOP level of the task descriptor only, and no production
        caller populates it: the single-video flow puts the dimensions under the
        video entry's nested ``metadata`` (``_extract_metadata_from_config``),
        project entries do the same, and the sequential coordinator spreads only
        group/day/subject. The removed fallback probed ``settings.calibration``,
        an attribute ``Settings`` does not declare and cannot grow at runtime
        because it is ``extra="forbid"``. Both lookups therefore missed, and no
        ``Calibration`` has ever been built by this worker in any flow.

        THE NESTED LOOKUP IS OMITTED ON PURPOSE — it is a coordinate-space
        change disguised as a bug fix. ``Calibration`` warps coordinates into a
        rectified 600 px-wide space, whereas the report pipeline subtracts an
        arena offset measured in RAW video pixels
        (``_normalize_df_to_local_space``) and the ROIs are stored in raw pixels
        too. Reading the nested dict would quietly switch project batch runs —
        whose entries DO carry the dimensions — into rectified coordinates, and
        every distance, speed and ROI membership would be wrong while the run
        still looked successful. The live pipeline passes no calibration either,
        so raw pixels are the one coordinate contract both pipelines share.

        Writing the ``x_cm``/``y_cm`` columns is a separate decision: it needs
        ``pixel_per_cm_ratio`` WITHOUT ``calibration``, plus the matching change
        on the live side and in ``tests/test_recorder.py``.

        Returns:
            ``(width_cm, height_cm)``; zeros when unavailable, which is normal.
        """

        def _read(key: str) -> float:
            try:
                return float(video_metadata.get(key) or 0)
            except (TypeError, ValueError):
                return 0.0

        return _read("aquarium_width_cm"), _read("aquarium_height_cm")

    def run(self) -> None:
        """Main entry point for the worker process."""
        # Configure logging for worker process (multiprocessing doesn't inherit parent config)
        # Use a separate log file for the worker to avoid file lock issues on Windows
        from zebtrack.logging_config import configure_logging

        configure_logging(log_file="analysis_worker.log")

        import os

        log.info("worker.process.started", pid=os.getpid())

        # Attach to shared memory created by the main process (if available).
        if self.config.shm_name:
            try:
                self._shm_buffer = SharedFrameBuffer(name=self.config.shm_name, create=False)
                log.info("worker.shared_memory.attached", name=self.config.shm_name)
            except Exception:
                log.warning("worker.shared_memory.attach_failed", exc_info=True)
                self._shm_buffer = None

        try:
            # 1. Initialize dependencies
            detector = self._initialize_detector()

            # 2. Process tasks
            total_videos = len(self.config.tasks)

            for index, video_info in enumerate(self.config.tasks):
                if self._check_cancellation():
                    break

                video_path = str(video_info.get("path") or "")
                # Support experiment_id override (useful for sequential multi-aquarium)
                experiment_id = video_info.get("experiment_id")
                if not experiment_id:
                    experiment_id = (
                        os.path.splitext(os.path.basename(video_path))[0]
                        if isinstance(video_path, str) and video_path
                        else f"video_{index + 1}"
                    )

                # Append aquarium ID if present (for exploded tasks)
                if "aquarium_id" in video_info:
                    experiment_id = f"{experiment_id}_aq{video_info['aquarium_id'] + 1}"

                log.info(
                    "worker.process.video_start",
                    index=index,
                    experiment_id=experiment_id,
                )

                self._send_progress(
                    index,
                    total_videos,
                    0.0,
                    _("Starting: {name}").format(name=experiment_id),
                    experiment_id,
                )

                try:
                    success = self._process_single_video(
                        index=index,
                        total_videos=total_videos,
                        video_path=video_path,
                        experiment_id=experiment_id,
                        detector=detector,
                        video_metadata=video_info,
                    )

                    self.result_queue.put(
                        {
                            "type": "video_completed",
                            "index": index,
                            "experiment_id": experiment_id,
                            "success": success,
                        }
                    )

                # except Exception justified: worker thread fault-isolation
                except Exception as e:
                    log.error(
                        "worker.process.video_error",
                        experiment_id=experiment_id,
                        error=str(e),
                        exc_info=True,
                    )
                    self.result_queue.put(
                        {
                            "type": "error",
                            "index": index,
                            "experiment_id": experiment_id,
                            "error": str(e),
                            "traceback": traceback.format_exc(),
                        }
                    )

                # Clean up after video
                import gc

                gc.collect()

        # except Exception justified: graceful shutdown — cleanup must not propagate
        except Exception as e:
            log.critical("worker.process.fatal_error", error=str(e), exc_info=True)
            self.result_queue.put(
                {"type": "fatal_error", "error": str(e), "traceback": traceback.format_exc()}
            )
        finally:
            self.result_queue.put({"type": "completed", "cancelled": self._cancel_requested})
            # Close shared memory handle (but do NOT unlink — main process owns it).
            if self._shm_buffer is not None:
                self._shm_buffer.close()
                self._shm_buffer = None
            log.info("worker.process.finished", pid=os.getpid())

    def _initialize_detector(self) -> Detector:
        """Initialize the detector with the appropriate plugin."""
        log.info("worker.detector.initializing", type=self.config.model_type)

        settings = self.config.settings

        # CRITICAL: Sync processing_interval from analysis_interval_frames
        # This ensures the Kalman filter dt is correctly set for sparse frame processing
        if hasattr(settings, "video_processing"):
            runtime_interval = self.config.analysis_interval_frames
            config_interval = getattr(settings.video_processing, "processing_interval", 1)
            if runtime_interval != config_interval:
                log.info(
                    "worker.detector.sync_processing_interval",
                    config_interval=config_interval,
                    runtime_interval=runtime_interval,
                    message="Updating settings.video_processing.processing_interval from UI value",
                )
                # Update the settings to match the runtime value
                # This affects Kalman filter dt in ByteTracker
                settings.video_processing.processing_interval = runtime_interval

        # Resolve model path (use settings if not provided in config)
        model_path = self.config.model_path
        if not model_path:
            # Fallback to settings
            model_path = settings.yolo_model.path

        plugin: Any
        if self.config.model_type == "openvino":
            from zebtrack.plugins.openvino_detector import OpenVINOPlugin

            plugin = OpenVINOPlugin(model_path=model_path, settings_obj=settings, mode="batch")
        else:
            from zebtrack.plugins.ultralytics_detector import UltralyticsDetectorPlugin

            plugin = UltralyticsDetectorPlugin(model_path=model_path, settings_obj=settings)

        # Initialize Detector with decomposed helpers (Phase 4.3)
        width = settings.camera.desired_width
        height = settings.camera.desired_height
        zone_scaler = ZoneScaler(
            width,
            height,
            arena_membership_rule=arena_membership_rule_from_settings(settings),
        )
        post_processor = DetectionPostProcessor()
        detector = Detector(
            plugin=plugin,
            zone_scaler=zone_scaler,
            post_processor=post_processor,
            base_width=width,
            base_height=height,
            settings_obj=settings,
            class_role_map=self._resolve_class_role_map(plugin),
        )

        # CRITICAL: Propagate single_subject_mode from settings
        # This ensures SingleSubjectTracker is used when configured, preventing ID switches
        single_mode = False

        # Check single_animal_per_aquarium flag
        if hasattr(settings, "video_processing") and hasattr(
            settings.video_processing, "single_animal_per_aquarium"
        ):
            if settings.video_processing.single_animal_per_aquarium:
                single_mode = True

        # Check explicit single-subject tracker override
        if hasattr(settings, "tracking") and hasattr(
            settings.tracking, "use_single_subject_tracker"
        ):
            if settings.tracking.use_single_subject_tracker:
                single_mode = True

        detector.set_single_subject_mode(single_mode)
        log.info("worker.detector.single_subject_mode_set", enabled=single_mode)

        # Restore ZoneData
        if self.config.zone_data:
            zd: ZoneData | MultiAquariumZoneData
            # Check for MultiAquariumZoneData (dictionary key)
            if "aquariums" in self.config.zone_data:
                from zebtrack.core.project.zone_manager import ZoneManager

                zd = ZoneManager.multi_aquarium_zone_data_from_dict(self.config.zone_data)
                # DEBUG: Log deserialized multi-aquarium data
                log.info(
                    "worker.zone_data_deserialized",
                    type="multi_aquarium",
                    aquarium_count=len(zd.aquariums),
                    has_polygon=bool(zd.aquariums),  # Consider valid if aquariums exist
                )
            else:
                zd = ZoneData()
                zd.polygon = self.config.zone_data.get("polygon", [])
                zd.roi_polygons = self.config.zone_data.get("roi_polygons", [])
                zd.roi_names = self.config.zone_data.get("roi_names", [])
                zd.roi_colors = self.config.zone_data.get("roi_colors", [])
                zd.metadata = dict(self.config.zone_data.get("metadata", {}) or {})

                # DEBUG: Log deserialized zone data
                log.info(
                    "worker.zone_data_deserialized",
                    type="single_zone",
                    polygon_points=len(zd.polygon),
                    has_polygon=bool(zd.polygon),
                    polygon_sample=zd.polygon[:3] if zd.polygon else "empty",
                )

            # Store as 'default' zones for the detector
            self._default_zone_data = zd
        else:
            has_per_video_zone_data = any(
                isinstance(task, dict) and bool(task.get("zone_data"))
                for task in getattr(self.config, "tasks", [])
            )
            if has_per_video_zone_data:
                log.info(
                    "worker.zone_data_missing",
                    reason="config.zone_data is None; using per-video zone_data from tasks",
                )
            else:
                log.warning(
                    "worker.zone_data_missing",
                    reason="config.zone_data is None and no per-video zone_data found",
                )
            self._default_zone_data = ZoneData()

        return detector

    def _resolve_class_role_map(self, plugin: Any) -> ClassRoleMap:
        """Rebuild the main process's role decision against the LOADED model.

        The config carries roles by class NAME (pickle-safe); ids only exist once
        the plugin has read ``model.names``. With a spec (``weight_sha256`` set)
        the resolution is strict: a multi-class weight with no subject raises
        :class:`ClassRolesUnresolvedError` instead of tracking class 1 by
        position. Without a spec this is the legacy, non-strict alias path.
        """
        names = getattr(plugin, "class_names", None)
        aliases = ClassAliases.from_settings(self.config.settings)
        sha = self.config.weight_sha256 or None
        strict = bool(self.config.weight_sha256)
        roles = self.config.class_roles
        if roles and self.config.class_roles_source == "project":
            return resolve_class_role_map(
                names,
                project_override=roles,
                project_override_sha=sha,
                weight_sha256=sha,
                aliases=aliases,
                strict=strict,
            )
        if roles:
            return resolve_class_role_map(
                names,
                weight_entry={"class_roles": roles},
                weight_sha256=sha,
                aliases=aliases,
                strict=strict,
            )
        return resolve_class_role_map(names, weight_sha256=sha, aliases=aliases, strict=strict)

    def _get_zone_data_for_video(
        self, video_metadata: dict[str, Any]
    ) -> ZoneData | MultiAquariumZoneData:
        """Get zone data for a specific video.

        Uses per-video zone_data from video_metadata if available (batch processing),
        otherwise falls back to the default zone data (single video processing).

        Args:
            video_metadata: Dict containing video info, may include 'zone_data' key

        Returns:
            ZoneData object for the video
        """
        video_zone_dict = video_metadata.get("zone_data")

        if video_zone_dict and isinstance(video_zone_dict, dict):
            # Check for multi-aquarium data (Phase 5)
            if "aquariums" in video_zone_dict:
                from zebtrack.core.project.zone_manager import ZoneManager

                multi_data = ZoneManager.multi_aquarium_zone_data_from_dict(video_zone_dict)
                log.info(
                    "worker.using_multi_aquarium_zone_data",
                    video=os.path.basename(video_metadata.get("path", "")),
                    aquarium_count=len(multi_data.aquariums),
                )
                return multi_data

            # Use per-video zone data (batch processing)
            zd = ZoneData()
            zd.polygon = video_zone_dict.get("polygon", [])
            zd.roi_polygons = video_zone_dict.get("roi_polygons", [])
            zd.roi_names = video_zone_dict.get("roi_names", [])
            zd.roi_colors = video_zone_dict.get("roi_colors", [])
            zd.metadata = dict(video_zone_dict.get("metadata", {}) or {})

            log.info(
                "worker.using_per_video_zone_data",
                video=os.path.basename(video_metadata.get("path", "")),
                polygon_points=len(zd.polygon),
                roi_count=len(zd.roi_polygons),
            )
            return zd
        else:
            # Fall back to default zone data (single video mode)
            if self._default_zone_data is None:
                return ZoneData()  # Return empty instead of None

            poly_points = 0
            if hasattr(self._default_zone_data, "polygon"):
                poly_points = len(self._default_zone_data.polygon)
            elif (
                hasattr(self._default_zone_data, "aquariums") and self._default_zone_data.aquariums
            ):
                poly_points = len(self._default_zone_data.aquariums[0].polygon)

            log.info(
                "worker.using_default_zone_data",
                video=os.path.basename(video_metadata.get("path", "")),
                is_multi=hasattr(self._default_zone_data, "aquariums"),
                polygon_points=poly_points,
            )
            return self._default_zone_data

    @staticmethod
    def _resolve_zone_source_dimensions(
        zone_data: ZoneData | MultiAquariumZoneData,
    ) -> tuple[int | None, int | None]:
        """Resolve the source dimensions associated with a zone payload."""
        source_width = 0
        source_height = 0

        if isinstance(zone_data, MultiAquariumZoneData):
            source_width = int(getattr(zone_data, "video_width", 0) or 0)
            source_height = int(getattr(zone_data, "video_height", 0) or 0)
        elif isinstance(zone_data, ZoneData):
            metadata = getattr(zone_data, "metadata", {}) or {}
            if isinstance(metadata, dict):
                source_width = int(metadata.get("source_video_width", 0) or 0)
                source_height = int(metadata.get("source_video_height", 0) or 0)

        if source_width > 0 and source_height > 0:
            return source_width, source_height
        return None, None

    @staticmethod
    def _default_single_zone_source_to_video(
        zone_data: ZoneData | MultiAquariumZoneData,
        *,
        source_width: int | None,
        source_height: int | None,
        actual_width: int,
        actual_height: int,
    ) -> tuple[int | None, int | None]:
        """A single-aquarium zone that states no source size is in THIS video's pixels.

        Contract (A8-001): arena and ROI points are raw pixels of the video they
        are attached to: the Zones tab converts clicks with
        ``VideoDisplay.canvas_to_video``, and the report and the trajectory read
        them as raw pixels. ``camera.desired_width/height`` is the LIVE camera's
        resolution, not a coordinate base for a file drawn at another size, so it
        must never be the fallback here. A stated source size still wins (zones
        drawn on a proxy, the multi-aquarium paths). ``MultiAquariumZoneData``
        keeps its own resolution rules and is returned untouched.
        """
        if source_width is not None and source_height is not None:
            return source_width, source_height
        if not isinstance(zone_data, ZoneData):
            return source_width, source_height
        if actual_width <= 0 or actual_height <= 0:
            return source_width, source_height
        log.info(
            "worker.zone_source_dimensions.video_default",
            actual_dimensions=(actual_width, actual_height),
        )
        return actual_width, actual_height

    @staticmethod
    def _set_detector_base_dimensions(
        detector: Detector,
        base_width: int,
        base_height: int,
    ) -> None:
        """Keep detector and zone scaler aligned to the same coordinate base."""
        detector.base_width = base_width
        detector.base_height = base_height
        if hasattr(detector, "zone_scaler") and detector.zone_scaler is not None:
            detector.zone_scaler.base_width = base_width
            detector.zone_scaler.base_height = base_height

    @staticmethod
    def _polygon_area_ratio_for_base(
        zone_data: ZoneData,
        *,
        base_width: int,
        base_height: int,
        actual_width: int,
        actual_height: int,
    ) -> float:
        """Estimate arena area ratio after scaling from a candidate base to the frame."""
        if base_width <= 0 or base_height <= 0:
            return 0.0
        if not zone_data.polygon or len(zone_data.polygon) < 3:
            return 0.0

        polygon = np.array(zone_data.polygon, dtype=np.float32)
        scale_x = actual_width / float(base_width)
        scale_y = actual_height / float(base_height)
        scaled_polygon = (polygon * [scale_x, scale_y]).astype(np.float32)
        area = float(cv2.contourArea(scaled_polygon))
        frame_area = float(actual_width * actual_height)
        if frame_area <= 0:
            return 0.0
        return max(0.0, area / frame_area)

    def _repair_source_dimensions_if_needed(
        self,
        zone_data: ZoneData | MultiAquariumZoneData,
        *,
        source_width: int | None,
        source_height: int | None,
        actual_width: int,
        actual_height: int,
    ) -> tuple[int | None, int | None]:
        """Fix likely wrong source dimensions when arena ratio becomes implausibly small."""
        if source_width is None or source_height is None:
            return source_width, source_height
        if not isinstance(zone_data, ZoneData):
            return source_width, source_height

        desired_width = int(getattr(self.config.settings.camera, "desired_width", 0) or 0)
        desired_height = int(getattr(self.config.settings.camera, "desired_height", 0) or 0)
        if desired_width <= 0 or desired_height <= 0:
            return source_width, source_height

        current_ratio = self._polygon_area_ratio_for_base(
            zone_data,
            base_width=source_width,
            base_height=source_height,
            actual_width=actual_width,
            actual_height=actual_height,
        )
        desired_ratio = self._polygon_area_ratio_for_base(
            zone_data,
            base_width=desired_width,
            base_height=desired_height,
            actual_width=actual_width,
            actual_height=actual_height,
        )

        # If current scaling makes the aquarium implausibly tiny but the desired
        # reference yields a realistic area, prefer desired_* as coordinate base.
        if (
            current_ratio < 0.12
            and desired_ratio > 0.12
            and desired_ratio > (current_ratio * 1.35)
            and (source_width, source_height) != (desired_width, desired_height)
        ):
            log.warning(
                "worker.zone_source_dimensions.repaired",
                current_source=(source_width, source_height),
                desired_source=(desired_width, desired_height),
                current_ratio=current_ratio,
                desired_ratio=desired_ratio,
                actual_dimensions=(actual_width, actual_height),
            )
            return desired_width, desired_height

        return source_width, source_height

    def _process_single_video(  # noqa: C901
        self,
        index: int,
        total_videos: int,
        video_path: Path | str,
        experiment_id: str,
        detector: Detector,
        video_metadata: dict,
    ) -> bool:
        """Process a single video file."""

        video_path = Path(video_path) if isinstance(video_path, str) else video_path

        # 1. Open Video
        # 1. Open Video
        if isinstance(video_path, Path) and str(video_path).isdigit():
            cap = cv2.VideoCapture(int(str(video_path)))
        elif isinstance(video_path, str) and video_path.isdigit():
            cap = cv2.VideoCapture(int(video_path))
        else:
            cap = cv2.VideoCapture(str(video_path))

        if not cap.isOpened():
            raise FileNotFoundError(f"Could not open video: {video_path}")

        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        # Real rate of THIS video: ByteTrack's lost-track buffer is counted in
        # frames and must be scaled with it, not with settings.video_processing.fps
        # (issue #630). 0/NaN from a broken container falls back with a warning.
        source_fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        set_source_fps = getattr(detector, "set_source_fps", None)
        if callable(set_source_fps):
            set_source_fps(source_fps)
        # The cadence this run detects at is the Kalman dt (#667). Declared here,
        # not only through the settings in ``_initialize_detector``: a caller that
        # hands this method its own detector (the golden helper) skipped that copy.
        set_processing_interval = getattr(detector, "set_processing_interval", None)
        if callable(set_processing_interval):
            set_processing_interval(self.config.analysis_interval_frames)

        # 2. Setup Zones & Calibration
        # Use per-video zone data if available (batch processing), otherwise use default
        video_zone_data = self._get_zone_data_for_video(video_metadata)
        source_width, source_height = self._resolve_zone_source_dimensions(video_zone_data)
        source_width, source_height = self._repair_source_dimensions_if_needed(
            video_zone_data,
            source_width=source_width,
            source_height=source_height,
            actual_width=width,
            actual_height=height,
        )
        # After the repair, never before: the repair heuristic only re-reads a
        # STATED size; the video default below is the contract, not a guess.
        source_width, source_height = self._default_single_zone_source_to_video(
            video_zone_data,
            source_width=source_width,
            source_height=source_height,
            actual_width=width,
            actual_height=height,
        )
        if source_width is not None and source_height is not None:
            self._set_detector_base_dimensions(detector, source_width, source_height)
            log.info(
                "worker.zone_source_dimensions.applied",
                source_dimensions=(source_width, source_height),
                actual_dimensions=(width, height),
            )

        # 2. Setup Zones
        is_multi_aquarium = isinstance(video_zone_data, MultiAquariumZoneData) and bool(
            video_zone_data.aquariums
        )
        # The role map this worker's detector REALLY uses, published with every
        # preview frame so the UI never colours the boxes with a map it resolved
        # on its own (#645). Both detectors below share it.
        overlay_roles = overlay_class_roles(getattr(detector, "class_role_map", None))
        multi_aq_detector: MultiAquariumDetector | None = None

        if is_multi_aquarium:
            assert isinstance(video_zone_data, MultiAquariumZoneData)
            multi_base_width = source_width or detector.zone_scaler.base_width
            multi_base_height = source_height or detector.zone_scaler.base_height
            self._set_detector_base_dimensions(detector, multi_base_width, multi_base_height)
            # Create a MultiAquariumDetector sharing the same plugin/helpers
            multi_aq_detector = MultiAquariumDetector(
                plugin=detector.plugin,
                zone_scaler=detector.zone_scaler,
                post_processor=detector.post_processor,
                base_width=multi_base_width,
                base_height=multi_base_height,
                settings_obj=detector.settings,
                class_role_map=getattr(detector, "class_role_map", None),
                source_fps=source_fps,
                processing_interval=self.config.analysis_interval_frames,
            )
            multi_aq_detector.set_multi_aquarium_zones(
                video_zone_data.aquariums,
                width,
                height,
            )
            has_aquarium = True
            detector.set_aquarium_region_defined(True)
        elif isinstance(video_zone_data, ZoneData):
            # Single aquarium legacy logic
            detector.set_zones(video_zone_data, width, height)
            # Fix: Ensure detector knows aquarium is defined if we have a polygon
            has_aquarium = bool(video_zone_data.polygon and len(video_zone_data.polygon) >= 3)
            detector.set_aquarium_region_defined(has_aquarium)
        else:
            has_aquarium = False

        # DEBUG: Log zone setup results
        log.info(
            "worker.zones_configured_for_video",
            video=experiment_id,
            video_dimensions=(width, height),
            zone_source_dimensions=(source_width, source_height),
            polygon_points=len(video_zone_data.aquariums[0].polygon)
            if isinstance(video_zone_data, MultiAquariumZoneData) and video_zone_data.aquariums
            else len(video_zone_data.polygon)
            if isinstance(video_zone_data, ZoneData)
            else 0,
            has_aquarium=has_aquarium,
            scaled_polygon_size=detector.scaled_polygon.size
            if hasattr(detector, "scaled_polygon")
            else "N/A",
            aquarium_region_defined=detector._aquarium_region_defined,
            is_multi_aquarium=is_multi_aquarium,
        )

        # 3. Setup Recorder
        # For single video mode, use the provided output directory
        # For batch processing, use the pre-calculated results_dir from video_metadata
        # or create a per-video results directory next to the video file
        if self.config.single_video_mode:
            results_dir = self.config.output_base_dir
        else:
            # Use pre-calculated results_dir if provided (batch processing with project metadata)
            raw_results_dir = video_metadata.get("results_dir", "")
            if isinstance(raw_results_dir, str):
                results_dir = raw_results_dir
            else:
                log.warning(
                    "worker.results_dir.invalid_type",
                    video=experiment_id,
                    value_type=type(raw_results_dir).__name__,
                )
                results_dir = ""
            if not results_dir:
                # Fallback: Create results directory next to the video file
                video_dir = os.path.dirname(str(video_path))
                results_dir = os.path.join(video_dir, f"{experiment_id}_results")
            os.makedirs(results_dir, exist_ok=True)
            log.info(
                "worker.results_dir_configured",
                video=experiment_id,
                results_dir=results_dir,
            )

        recorder = Recorder(settings_obj=self.config.settings)
        # ``3c_Objetos_`` metadata, from the role map the detector RUNS with
        # and the sha of the weight file this process loaded (ADR-010).
        object_metadata = ObjectSidecarMetadata.from_role_map(
            getattr(detector, "class_role_map", None),
            clock=CLOCK_PTS,
            analysis_interval_frames=self.config.analysis_interval_frames,
            weight_sha256=self.config.weight_sha256 or None,
        )

        # Initialize calibration
        calibration = None
        pixel_ratio = None

        width_cm, height_cm = self._aquarium_dimensions_cm(video_metadata)
        if width_cm <= 0 or height_cm <= 0:
            # Not an error: no production caller supplies these, so this is the
            # normal path. Reports derive cm from the arena bbox and the video
            # entry's metadata instead — see ReportGenerationCoordinator.
            log.info("worker.calibration.absent", video=experiment_id)

        calibration_by_aquarium = {}

        if width_cm > 0 and height_cm > 0:
            from zebtrack.core.detection.calibration import Calibration

            if isinstance(video_zone_data, MultiAquariumZoneData):
                # Create per-aquarium calibration
                for aq in video_zone_data.aquariums:
                    if aq.polygon and len(aq.polygon) >= 4:
                        try:
                            cal = Calibration(np.array(aq.polygon), width_cm, height_cm)
                            calibration_by_aquarium[aq.id] = cal
                            # Use first valid calibration as fallback/log
                            if calibration is None:
                                calibration = cal
                                pixel_ratio = cal.pixel_per_cm_ratio
                        except ValueError as e:
                            log.error("worker.calibration.multi.failed", aq_id=aq.id, error=str(e))

                if calibration_by_aquarium:
                    log.info("worker.calibration.multi.created", count=len(calibration_by_aquarium))
            else:
                # Determine which polygon to use for calibration
                poly_points = None
                if isinstance(video_zone_data, ZoneData) and video_zone_data.polygon:
                    poly_points = video_zone_data.polygon
                elif (
                    isinstance(video_zone_data, MultiAquariumZoneData) and video_zone_data.aquariums
                ):
                    # Use first aquarium's polygon for calibration if main polygon is missing
                    first_aq = video_zone_data.aquariums[0]
                    if first_aq.polygon:
                        poly_points = first_aq.polygon

                if poly_points and len(poly_points) >= 4:
                    try:
                        calibration = Calibration(np.array(poly_points), width_cm, height_cm)
                        pixel_ratio = calibration.pixel_per_cm_ratio
                        log.info("worker.calibration.created", ratio=pixel_ratio)
                    except ValueError as e:
                        log.error("worker.calibration.failed", error=str(e))

        if isinstance(video_zone_data, MultiAquariumZoneData):
            zones_by_aq = {aq.id: aq.to_zone_data() for aq in video_zone_data.aquariums}

            output_folders_by_aquarium = self._aquarium_output_folders(
                results_dir,
                video_zone_data.aquariums,
                trial=self._task_trial(video_metadata, results_dir),
            )
            for aq_id, aq_folder in output_folders_by_aquarium.items():
                log.info(
                    "worker.multi_aquarium.folder_resolved",
                    aquarium_id=aq_id,
                    folder=aq_folder,
                )

            recorder.start_recording_multi_aquarium(
                output_folder=results_dir,
                width=width,
                height=height,
                zones_by_aquarium=zones_by_aq,
                base_name=experiment_id,
                write_video=False,
                pixel_per_cm_ratio=pixel_ratio,
                calibration=None,
                calibration_by_aquarium=calibration_by_aquarium,
                output_folders_by_aquarium=output_folders_by_aquarium,
                object_metadata=object_metadata,
            )

        else:
            recorder.start_recording(
                output_folder=results_dir,
                frame_width=width,
                frame_height=height,
                zones=video_zone_data,
                is_video_file=True,
                base_name=experiment_id,
                pixel_per_cm_ratio=pixel_ratio,
                calibration=calibration,
                object_metadata=object_metadata,
            )

        # Object sidecar: written on EVERY processed frame, detection or not.
        # Multi-aquarium routes rows by position, so it needs the aquarium
        # polygons in the same frame pixels as the observations.
        capture_objects = recorder.persist_object_sidecar
        aquarium_polygons: dict[int, Any] | None = None
        if is_multi_aquarium and multi_aq_detector is not None:
            assert isinstance(video_zone_data, MultiAquariumZoneData)
            aquarium_polygons = {}
            for aq in video_zone_data.aquariums:
                polygon = multi_aq_detector.get_aquarium_polygon(aq.id)
                if polygon is not None:
                    aquarium_polygons[aq.id] = polygon
        observation_source: Any = multi_aq_detector if multi_aq_detector is not None else detector

        if is_multi_aquarium and multi_aq_detector is not None:
            multi_aq_detector.reset_multi_aquarium_tracking()
        else:
            detector.reset_tracking_state()

        # Captura de máscaras (regra de ROI ``seg_overlap``). Só o caminho
        # single-aquário: em multi-aquário as detecções passam por um
        # particionador que reemite as tuplas, e o índice por bbox do
        # ``SingleDetector`` não sobrevive a isso — gravar ali daria máscara
        # atribuída ao aquário errado, que é pior que máscara nenhuma.
        from zebtrack.core.services.mask_capture import should_capture_masks

        # Sem ``project_data`` DE PROPÓSITO: o worker roda noutro processo e só
        # recebe o SNAPSHOT de settings, que já chega com a regra do projeto
        # aplicada por ``apply_roi_rule_to_settings`` (ver
        # ``_video_selection_mixin._create_project_settings_snapshot``). Passar
        # ``project_data`` aqui seria redundante — e serializá-lo através da
        # fronteira de processo, só para reresolver o que o snapshot já carrega,
        # seria custo sem ganho. Um caminho que entregue settings CRUAS (o
        # coordenador sequencial de multi-aquário faz isso) simplesmente não
        # captura e o relatório degrada com aviso: é a falha segura, não um
        # número errado.
        capture_masks = (
            not is_multi_aquarium
            and hasattr(detector, "set_mask_capture")
            and should_capture_masks(self.config.settings)
        )
        if capture_masks:
            detector.set_mask_capture(True)

        # 4. Processing Loop
        frame_num = 0
        processed_frames = 0  # Count frames actually processed by detector
        detected_frames = 0  # Count frames with at least one detection
        first_preview_sent = False
        start_time = time.time()
        # The project's override already sits in these settings (snapshot);
        # ``frame_num`` counts from 0 at the first frame, as the rule expects (#638).
        analysis_offset = resolve_processing_offset(
            self.config.analysis_interval_frames, None, self.config.settings
        )

        preview_window: PreviewWindow | None = None

        try:
            preview_window = self._start_preview_window(
                index,
                experiment_id,
                detector,
                multi_aq_detector,
                aquarium_polygons,
                has_objects=capture_objects,
            )
            log.info(
                "worker.processing_loop.started",
                video=experiment_id,
                analysis_interval=self.config.analysis_interval_frames,
                analysis_offset=analysis_offset,
            )
            while True:
                # wait_s=0.0: runs once per VIDEO frame — see _check_cancellation.
                if self._check_cancellation(wait_s=0.0):
                    return False

                should_process = is_analysis_frame(
                    frame_num, self.config.analysis_interval_frames, analysis_offset
                )
                detections: list[tuple[Any, ...]] = []
                partitioned_detections: dict[int, list[tuple[Any, ...]]] = {}

                if should_process:
                    # OPTIMIZATION: Only decode frames that will be processed
                    # cap.read() is expensive for high-res videos; only call when needed
                    log.debug("worker.frame.reading", frame=frame_num)
                    ret, frame = cap.read()
                    if not ret:
                        log.info("worker.video.ended", frame=frame_num)
                        break

                    log.debug("worker.frame.read_success", frame=frame_num, shape=frame.shape)

                    # The frame's PTS: the trajectory's ``timestamp`` and the
                    # clock ByteTrack ages lost tracks on (#654), so a lost
                    # track lives ``track_buffer / 30`` s whatever the interval.
                    timestamp = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0
                    tracking_detector = (
                        multi_aq_detector
                        if is_multi_aquarium and multi_aq_detector is not None
                        else detector
                    )
                    set_frame_time = getattr(tracking_detector, "set_frame_time", None)
                    if callable(set_frame_time):
                        set_frame_time(timestamp)

                    # Detect
                    if is_multi_aquarium and multi_aq_detector is not None:
                        log.debug("worker.detect_multi.start", frame=frame_num)
                        partitioned_detections = multi_aq_detector.detect_partitioned_optimized(
                            frame
                        )
                        log.debug("worker.detect_multi.end", frame=frame_num)
                        for aq_dets in partitioned_detections.values():
                            detections.extend(aq_dets)
                    else:
                        # NOT `detections, _ =`: binding `_` locally shadows the
                        # gettext alias for the WHOLE function, including the
                        # _("Processing...") progress message further down.
                        detections, _annotated = detector.detect(frame, project_type="pre-recorded")

                    processed_frames += 1  # Count actually processed frames

                    # Count frames with detections
                    if detections:
                        detected_frames += 1

                    # Check cancellation after detection (slowest part).
                    # wait_s=0.0: runs once per ANALYSED frame — see _check_cancellation.
                    if self._check_cancellation(wait_s=0.0):
                        return False

                    # Record (``timestamp``: the PTS read before detection)
                    if is_multi_aquarium:
                        recorder.write_partitioned_detection_data(
                            timestamp, frame_num, partitioned_detections
                        )
                    else:
                        recorder.write_detection_data(timestamp, frame_num, detections)
                        if capture_masks:
                            # Depois da escrita da trajetória, e com as MESMAS
                            # detecções: o ``track_id`` que indexa a máscara é
                            # o que acabou de ser gravado na linha.
                            recorder.write_mask_data(
                                frame_num, detector.pop_track_masks(detections)
                            )
                    if capture_objects or preview_window is not None:
                        # Consumed once per frame: the sidecar and the window read
                        # the same list.
                        observations = self._pop_observations(observation_source)
                        if capture_objects:
                            self._write_object_observations(
                                recorder, observations, timestamp, frame_num, aquarium_polygons
                            )
                        if preview_window is not None:
                            by_aquarium: dict[Any, Any] = {None: detections}
                            if is_multi_aquarium:
                                by_aquarium = dict(partitioned_detections)
                            preview_window.step(frame_num, timestamp, by_aquarium, observations)

                    # Display Update?
                    if frame_num % self.config.display_interval_frames == 0:
                        # Draw static arena/ROI overlays in worker.
                        # Bounding boxes stay UI-side to support Track ID filtering.
                        if is_multi_aquarium and multi_aq_detector is not None:
                            # Apenas overlays ESTÁTICOS (polígonos dos aquários +
                            # ROIs). As bounding boxes ficam por conta da UI — mesma
                            # política do caminho single (``draw_overlay(frame, [])``)
                            # — para suportar o filtro por Track ID. Passar
                            # ``partitioned_detections`` aqui desenhava as bboxes no
                            # worker E de novo na UI, resultando em caixas DUPLICADAS
                            # sobrepostas (uma por aquário + uma da UI) por item.
                            multi_aq_detector.draw_multi_aquarium_overlay(
                                frame,
                                {},
                            )
                        else:
                            detector.draw_overlay(frame, [])

                        # Prepare preview frame for UI-side bbox rendering.
                        # Resize for preview if needed
                        # OPTIMIZATION: Use INTER_NEAREST for faster resizing
                        preview_frame = frame
                        preview_detections = detections
                        if width > 1280:
                            scale = 1280 / width
                            preview_frame = cv2.resize(
                                preview_frame,
                                (0, 0),
                                fx=scale,
                                fy=scale,
                                interpolation=cv2.INTER_NEAREST,
                            )

                            scaled_detections: list[tuple] = []
                            for det in detections:
                                if len(det) == 7:
                                    x1, y1, x2, y2, confidence, track_id, class_id = det
                                    scaled_detections.append(
                                        (
                                            round(float(x1) * scale),
                                            round(float(y1) * scale),
                                            round(float(x2) * scale),
                                            round(float(y2) * scale),
                                            float(confidence),
                                            track_id,
                                            int(class_id),
                                        )
                                    )
                                elif len(det) == 6:
                                    x1, y1, x2, y2, confidence, track_id = det
                                    scaled_detections.append(
                                        (
                                            round(float(x1) * scale),
                                            round(float(y1) * scale),
                                            round(float(x2) * scale),
                                            round(float(y2) * scale),
                                            float(confidence),
                                            track_id,
                                        )
                                    )
                            preview_detections = scaled_detections

                        # Calculate stats
                        elapsed = time.time() - start_time
                        fps = processed_frames / elapsed if elapsed > 0 else 0
                        stats = {
                            "fps": fps,  # Actual detection FPS
                            "frame": frame_num,  # Current position in video
                            "total_frames": total_frames,
                            "current_frame": frame_num,
                            "processed_frames": processed_frames,  # Frames run through detector
                            "detected_frames": detected_frames,  # Frames with detections
                        }
                        if preview_window is not None:
                            stats.update(preview_window.counters())

                        # Build frame message.  When shared memory is available,
                        # write the large numpy array there and send only metadata
                        # through the pickle-based queue (zero-copy IPC).
                        frame_msg: dict[str, Any] = {
                            "type": "frame",
                            "detections": preview_detections,
                            "info": stats,
                            "experiment_id": experiment_id,
                        }
                        if overlay_roles is not None:
                            frame_msg["class_roles"] = overlay_roles

                        if self._shm_buffer is not None and first_preview_sent:
                            try:
                                shm_meta = self._shm_buffer.write(preview_frame)
                                frame_msg.update(shm_meta)
                            except Exception:
                                # Fallback: include frame in pickle payload
                                frame_msg["frame"] = preview_frame
                        else:
                            # The video's FIRST preview always travels in the
                            # message: the shared slot may be overwritten before the
                            # monitor reads it, and the video must be seen from its
                            # first frame.
                            frame_msg["frame"] = preview_frame
                            first_preview_sent = True

                        self.result_queue.put(frame_msg)

                        self._send_progress(
                            index,
                            total_videos,
                            frame_num / total_frames if total_frames > 0 else 0,
                            _("Processing..."),
                            experiment_id,
                            stats=stats,
                        )
                else:
                    # OPTIMIZATION: Fast seek without decoding for skipped frames
                    # cap.grab() is 10-20x faster than cap.read() for high-res videos
                    if frame_num % 30 == 0:
                        log.debug("worker.frame.skipping", frame=frame_num)

                    ret = cap.grab()
                    if not ret:
                        log.debug("worker.video.end_on_skip", frame=frame_num)
                        break

                frame_num += 1

        finally:
            cap.release()
            if is_multi_aquarium:
                recorder.stop_recording_multi_aquarium()
            else:
                recorder.stop_recording()

        if preview_window is not None:
            preview_window.finish()
        return True

    def _start_preview_window(
        self,
        index: int,
        experiment_id: str,
        detector: Detector,
        multi_aq_detector: MultiAquariumDetector | None,
        aquarium_polygons: dict[int, Any] | None,
        *,
        has_objects: bool,
    ) -> PreviewWindow | None:
        """The display evaluator of this video's analysis window; ``None`` = no window.

        Never raises: the window is a display aid and the recording goes on
        without it (reported as unavailable).
        """
        windows = self.config.preview_windows
        if not any(windows):
            return None

        from zebtrack.core.recording.condition_runtime import role_names_from_role_map
        from zebtrack.core.video import preview_window

        def emit(state: dict[str, Any]) -> None:
            self.result_queue.put(
                {"type": "window_state", "index": index, "experiment_id": experiment_id, **state}
            )

        request = windows[index] if index < len(windows) else None
        if request is None:
            # Another video of the batch has a window: clear what the tab shows.
            emit({"state": preview_window.STATE_NO_WINDOW, "aquarium_id": None})
            return None

        try:
            rois: dict[int | None, list[tuple[str, Any]]] = {}
            if multi_aq_detector is None:
                rois[None] = list(
                    zip(detector.roi_names, detector.scaled_roi_polygons, strict=False)
                )
            else:
                for aquarium in multi_aq_detector.get_multi_aquarium_data() or []:
                    polygons = multi_aq_detector.get_aquarium_roi_polygons(aquarium.id) or []
                    rois[int(aquarium.id)] = list(zip(aquarium.roi_names, polygons, strict=False))
            return preview_window.PreviewWindow(
                request,
                rois_by_aquarium=rois,
                role_names=role_names_from_role_map(getattr(detector, "class_role_map", None)),
                settings=self.config.settings,
                has_objects=has_objects,
                emit=emit,
                aquarium_polygons=aquarium_polygons,
            )
        # except Exception justified: a display aid must never stop the recording
        except Exception:
            log.error("worker.preview_window.start_failed", exc_info=True)
            emit(preview_window.unavailable_state(preview_window.REASON_EVALUATOR_FAILED))
            return None

    @staticmethod
    def _pop_observations(source: Any) -> list[dict[str, Any]]:
        """The frame's class observations; ``[]`` from a source that has none."""
        pop = getattr(source, "pop_class_observations", None)
        return pop() if callable(pop) else []

    @staticmethod
    def _write_object_observations(
        recorder: Recorder,
        observations: list[dict[str, Any]],
        timestamp: float,
        frame_num: int,
        aquarium_polygons: dict[int, Any] | None,
    ) -> None:
        """Hand one processed frame's class observations to the ``3c_`` sidecar.

        Pre-recorded, the event clock is the PTS, i.e. the same ``timestamp``
        the trajectory gets. A frame without observations still yields the
        heartbeat.
        """
        if aquarium_polygons is not None:
            recorder.write_partitioned_object_data(
                timestamp, frame_num, timestamp, observations, aquarium_polygons
            )
        else:
            recorder.write_object_data(timestamp, frame_num, timestamp, observations)

    def _check_cancellation(self, *, wait_s: float = 0.005) -> bool:
        """Check for cancellation messages.

        ``wait_s`` is how long to block when ``get_nowait`` comes back empty. It
        exists because ``mp.Queue`` hands the payload to a feeder thread, so a
        ``put`` that has already returned in the parent may not be readable here
        for another instant; a short blocking read closes that window.

        THE FRAME LOOP MUST PASS ``wait_s=0.0``. On Windows the wait resolves
        against the system timer, whose default granularity is ~15.6 ms, so a
        5 ms timeout costs ~15.7 ms — measured, not estimated — while
        ``get_nowait`` alone costs 0.008 ms. The queue is empty for the entire
        run (it carries exactly one ``"cancel"``, once), so the expensive branch
        fired on EVERY call: ~19 800 calls for a 10-minute 30 fps video at
        interval 10, i.e. ~5 minutes of pure sleeping, dwarfing inference and
        cancelling out the ``cap.grab()`` fast-skip below. Worse, the cost is
        per VIDEO frame rather than per ANALYSED frame, so raising the analysis
        interval to speed a run up barely helped.

        Dropping the wait in the hot loop is safe because a spuriously empty
        read there costs one loop iteration: the ``"cancel"`` stays queued and
        the next frame picks it up. Callers that check once and must not miss a
        just-enqueued command (tests, one-shot probes) keep the default.
        """
        if self._cancel_requested:
            return True

        msg = None
        try:
            msg = self.command_queue.get_nowait()
        except queue.Empty:
            if wait_s <= 0:
                return self._cancel_requested
            try:
                msg = self.command_queue.get(timeout=wait_s)
            except queue.Empty:
                return self._cancel_requested
        except (OSError, EOFError, ValueError) as exc:
            self._cancel_requested = True
            log.warning("worker.process.cancelled_by_queue_error", error=str(exc))
            return True

        if msg == "cancel":
            self._cancel_requested = True
            log.info("worker.process.cancelled_by_command")
        elif msg is not None:
            log.warning("worker.process.unknown_command", command=msg)

        return self._cancel_requested

    def _send_progress(self, index, total, fraction, message, experiment_id, stats=None):
        self.result_queue.put(
            {
                "type": "progress",
                "index": index,
                "total": total,
                "fraction": fraction,
                "message": message,
                "experiment_id": experiment_id,
                "stats": stats,
            }
        )
