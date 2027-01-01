"""Typed event payload dataclasses for EventBusV2."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


class EventPayload(Protocol):
    """Marker protocol for typed event payloads."""


type EventPayloadType = EventPayload


@dataclass(frozen=True)
class EmptyPayload:
    """Payload for events with no data."""


# ---------------------------------------------------------------------------
# Common payloads
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MessagePayload:
    title: str | None = None
    message: str = ""


@dataclass(frozen=True)
class StatusPayload:
    message: str
    status_type: str | None = None
    level: str | None = None


@dataclass(frozen=True)
class VideoPathPayload:
    video_path: str


@dataclass(frozen=True)
class VideoPathsPayload:
    video_paths: Sequence[str]


@dataclass(frozen=True)
class SelectionPayload:
    selection: Sequence[str]


@dataclass(frozen=True)
class ItemIdPayload:
    item_id: str


@dataclass(frozen=True)
class ProjectContextMenuClickPayload:
    item_id: str
    x: int | None = None
    y: int | None = None
    column_id: str | None = None


@dataclass(frozen=True)
class TrackIdPayload:
    track_id: int


@dataclass(frozen=True)
class FramePayload:
    frame: Any
    frame_number: int | None = None


@dataclass(frozen=True)
class FrameDisplayPayload:
    """A processed frame for the analysis view.

    ``class_roles`` follows the :class:`DetectionOverlayPayload` contract.
    """

    frame: Any
    detections: Sequence[Any] | None = None
    frame_number: int | None = None
    info: Mapping[str, Any] | None = None
    class_roles: Mapping[int, str] | None = None


@dataclass(frozen=True)
class ProcessingStatsPayload:
    total_frames: int
    processed_frames: int
    detected_frames: int
    start_time: float | None = None
    current_frame: int | None = None


@dataclass(frozen=True)
class ProcessingStatsWrapperPayload:
    stats: Mapping[str, Any]


@dataclass(frozen=True)
class ProcessingCountPayload:
    """Quantidade de aquários/sujeitos sob análise AGORA (card "Processando").

    Indicador efêmero em tempo real: ``N`` enquanto N aquários são processados
    simultaneamente (paralelo), ``1`` por vez no sequencial, ``0`` ocioso.
    """

    count: int


@dataclass(frozen=True)
class DetectionOverlayPayload:
    """Detections to draw over the zone canvas.

    ``class_roles`` is the map the DETECTOR that produced ``detections`` resolved
    (``class_roles.overlay_class_roles``, #645): ``{class id: role token}``
    (``subject``/``arena``/``context``/``ignored``) for an explicit map, ``{}``
    for a legacy alias/positional map (the 7.2 colours, class 0 = aquarium). The
    UI draws with it even when it would resolve a different map itself. Only
    ``None`` — a publisher that knows no map — lets the UI fall back to the map it
    resolved for the project's weight (``gui.overlay_class_roles``).
    """

    detections: Sequence[Any]
    report: Mapping[str, Any] | None = None
    class_roles: Mapping[int, str] | None = None


@dataclass(frozen=True)
class AnalysisMetadataPayload:
    metadata: Mapping[str, Any]


@dataclass(frozen=True)
class SocialSummaryPayload:
    profile: str | None = None
    stats: Mapping[str, Any] | None = None
    tracks: Sequence[Any] | None = None


@dataclass(frozen=True)
class AnalysisTaskStatusPayload:
    index: int | None = None
    total: int | None = None
    experiment_id: str | None = None
    step: str | None = None
    progress: float | None = None
    progress_fraction: float | None = None


@dataclass(frozen=True)
class UpdateButtonStatePayload:
    button_name: str | None = None
    state: str | None = None
    text: str | None = None


@dataclass(frozen=True)
class UpdateProcessingModePayload:
    report: Any | None = None
    mode: str | None = None
    single_subject_overlay_locked: bool | None = None


@dataclass(frozen=True)
class UISelectTabPayload:
    tab_name: str


@dataclass(frozen=True)
class UpdateAquariumSelectorPayload:
    aquariums: Sequence[int]
    active_aquarium_id: int | None = None


@dataclass(frozen=True)
class SetAquariumSelectorVisiblePayload:
    visible: bool


@dataclass(frozen=True)
class VideoLoadedPayload:
    video_path: str
    frame_count: int | None = None
    fps: float | None = None


@dataclass(frozen=True)
class ErrorOccurredPayload:
    title: str | None = None
    message: str = ""
    category: str | None = None


@dataclass(frozen=True)
class ExternalTriggerNoticePayload:
    folder_name: str | None = None
    session_label: str | None = None
    day: str | int | None = None
    group: str | None = None
    cobaia: str | None = None
    port: str | None = None
    level: str | None = None


@dataclass(frozen=True)
class AnalysisWindowSpecChangedPayload:
    """The project's analysis window was saved (ADR-011).

    ``spec`` is ``WindowSpec.model_dump(mode="json")`` exactly as stored in
    ``project_data["analysis_window"]``; ``None`` means "analyse the whole
    recording". ``spec_hash`` is ``core.conditions.spec_hash`` of it (the key the
    analysis cache and the ``7_AnalysisWindow_`` artifact use), ``None`` with it.
    """

    spec: Mapping[str, Any] | None = None
    spec_hash: str | None = None


# -- v8 F5: live analysis window (ADR-011) ------------------------------------
@dataclass(frozen=True)
class AnalysisWindowStatePayload:
    """Phase of the analysis window changed (published on the Tk thread).

    Two sources. ``source="live"`` (the default) is the running session's window.
    ``source="video"`` is a pre-recorded video being processed: the window is
    evaluated for DISPLAY while the video plays (``core/video/preview_window``)
    and the metrics still come from the ``7_AnalysisWindow_`` artifact.

    ``state`` is a ``core.recording.condition_runtime.WindowPhase`` token:
    ``"waiting_start"``, ``"in_analysis"``, ``"finished"`` or
    ``"start_not_met"``. ``t_s`` is the START instant while in analysis and the
    STOP instant once finished, on the session's capture clock (seconds since
    the first captured frame); ``None`` while waiting or when never met.
    ``on_start_not_met`` / ``on_stop`` echo the spec so the UI can say what
    happens next without reading the project. ``aquarium_id`` is set in a
    2+-aquarium session, where each aquarium has its own window (#656);
    ``None`` for a single-aquarium session.

    Only ``source="video"`` fills the rest, and uses two more states:
    ``"unavailable"`` (``reason`` says why: the recording is not affected) and
    ``"none"`` (this video has no window, another one of the batch does).
    ``t_s`` is then on the video's clock (PTS), ``frame`` is the video frame of
    ``t_s``, ``start_t_s``/``start_frame`` keep the START once the window
    finished, and ``video_index`` is the video's position in the batch.
    """

    state: str = "waiting_start"
    t_s: float | None = None
    reason: str | None = None
    on_start_not_met: str | None = None
    on_stop: str | None = None
    experiment_id: str | None = None
    aquarium_id: int | None = None
    source: str = "live"
    frame: int | None = None
    start_t_s: float | None = None
    start_frame: int | None = None
    video_index: int | None = None


# -- end v8 F5 ------------------------------------------------------------------


@dataclass(frozen=True)
class ClassRolesChangedPayload:
    """The class roles of a weight, or of the project's weight, were saved (ADR-009).

    ``scope`` is ``"weight"`` (stored on the ``weights_config.json`` entry, so
    every project using that weight sees it) or ``"project"`` (stored in
    ``project_data["model_overrides"]["class_roles"]``, trusted only while
    ``weight_sha256`` matches the weight actually loaded). ``class_roles`` is the
    ``{normalised class name: role token}`` just written, ``None`` when the
    explicit map was removed ("restore automatic"). ``source`` is the
    ``ClassRoleSource`` token the weight resolves to AFTER the save.
    """

    scope: str
    weight_name: str | None = None
    weight_sha256: str | None = None
    class_roles: Mapping[str, str] | None = None
    source: str | None = None


@dataclass(frozen=True)
class CameraDisconnectPayload:
    camera_index: int = 0
    action: str | None = None
    gap_duration_s: float | None = None
    gap_start_time: float | None = None
    experiment_id: str | None = None
    total_gaps: int | None = None


@dataclass(frozen=True)
class AquariumDetectionProgressPayload:
    current_aquarium: int = 0
    total_aquariums: int = 0
    message: str = ""
    frame_number: int | None = None
    max_frames: int | None = None
    frame_image: Any | None = None
    detected_bbox: tuple[int, ...] | None = None
    is_valid: bool | None = None
    experiment_id: str | None = None
    valid_count: int | None = None


@dataclass(frozen=True)
class ZoneDisplayClearedPayload:
    deleted_video_path: str | None = None
    asset: str | None = None


@dataclass(frozen=True)
class LiveBatchCompletedPayload:
    batch_id: str | None = None
    session_count: int = 0
    group: str | None = None
    day: str | int | None = None
    subject_id: str | None = None


# ---------------------------------------------------------------------------
# Project payloads
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProjectCreatePayload:
    project_path: str | Path | None = None
    project_name: str | None = None
    project_type: str | None = None
    wizard_data: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class ProjectCreatedPayload:
    project: Any
    path: str | None = None


@dataclass(frozen=True)
class ProjectOpenPayload:
    project_path: str


@dataclass(frozen=True)
class ProjectOpenedPayload:
    project_path: str
    project: Any | None = None


@dataclass(frozen=True)
class ProjectManagerReplacedPayload:
    new_manager: Any


@dataclass(frozen=True)
class ProjectImportVideosPayload:
    candidate_paths: Sequence[str] | None = None
    process_after_import: bool = False


@dataclass(frozen=True)
class ProjectProcessVideosPayload:
    video_paths: Sequence[str]
    analysis_config: Mapping[str, Any] | None = None
    aquarium_filter: Mapping[str, Sequence[int]] | None = None


@dataclass(frozen=True)
class ProjectGenerateSummariesPayload:
    video_paths: Sequence[str] | None = None


@dataclass(frozen=True)
class ProjectApplySettingsPayload:
    settings: Mapping[str, Any]


@dataclass(frozen=True)
class ProjectDeleteAssetPayload:
    video_path: str
    asset: str


@dataclass(frozen=True)
class ProjectDeleteGroupPayload:
    group_id: str
    delete_files: bool = True


@dataclass(frozen=True)
class ProjectDeleteDayPayload:
    group_id: str
    day_id: str
    delete_files: bool = True


@dataclass(frozen=True)
class ProjectDeleteSubjectPayload:
    group_id: str
    day_id: str
    subject_id: str
    delete_files: bool = True


@dataclass(frozen=True)
class ProjectDeleteAquariumPayload:
    video_path: str
    aquarium_id: int
    delete_files: bool = True
    delete_zone: bool = True


@dataclass(frozen=True)
class ProjectClearAquariumSubjectPayload:
    video_path: str
    aquarium_id: int
    delete_analysis_data: bool = True
    delete_files: bool = True


@dataclass(frozen=True)
class ProjectResetAnalysisDataPayload:
    video_path: str
    aquarium_id: int | None = None
    delete_files: bool = True


@dataclass(frozen=True)
class ProjectVideoSelectedPayload:
    video_path: str
    video_entry: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class ProjectSelectionChangedPayload:
    selection: Sequence[str]


@dataclass(frozen=True)
class ProjectViewsRefreshRequestedPayload:
    reason: str | None = None
    imm: bool | None = None
    append_summary: bool | None = None
    immediate: bool | None = None


@dataclass(frozen=True)
class ProjectRefreshRequestedPayload:
    reason: str | None = None
    imm: bool | None = None


@dataclass(frozen=True)
class WizardCreateProjectPayload:
    wizard_data: Mapping[str, Any]


# ---------------------------------------------------------------------------
# Zone payloads
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DetectorSetupPayload:
    animal_method: str | None = None
    use_openvino: bool | None = None
    active_weight_name: str | None = None
    detector_plugins: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class DetectorSetupZonesPayload:
    zone_data: Any


@dataclass(frozen=True)
class DetectorUpdateParametersPayload:
    rule: str | None = None
    buffer_radius: float | None = None
    overlap_ratio: float | None = None
    confidence: float | None = None
    iou: float | None = None
    track_threshold: float | None = None


@dataclass(frozen=True)
class RoiSettingsApplyPayload:
    """Regra de inclusão em ROI escolhida na aba de Zonas ("Aplicar").

    Persistida em ``project_data["roi_settings"]`` — as mesmas chaves que o
    editor de configurações grava e que ``resolve_roi_rule`` lê.

    Os parâmetros aceitam ``str`` porque a UI envia o conteúdo cru dos campos:
    um ``float()`` no callback do Tk estoura com texto inválido e mata o clique
    do botão. Quem valida é ``resolve_roi_rule`` — um único ponto, que também
    loga o descarte.
    """

    # Todos opcionais: o handler aplica só o que veio (um payload sem nenhum
    # campo utilizável é no-op), então o tipo reflete o contrato do evento.
    rule: str | None = None
    buffer_radius: float | str | None = None
    overlap_ratio: float | str | None = None


@dataclass(frozen=True)
class DetectorUpdateZonesPayload:
    zone_data: Any


@dataclass(frozen=True)
class ZoneTemplateApplyPayload:
    template_name: str | None = None


@dataclass(frozen=True)
class ZoneAutoDetectClickedPayload:
    stabilization_frames: int = 10


@dataclass(frozen=True)
class ZoneAutoDetectPayload:
    video_path: str
    stabilization_frames: int = 10
    expected_count: int | None = None


@dataclass(frozen=True)
class ZoneVideoSearchChangedPayload:
    search_text: str


@dataclass(frozen=True)
class ZoneVideoDoubleClickPayload:
    item_id: str


@dataclass(frozen=True)
class ZoneVideoFrameLoadPayload:
    item_id: str


@dataclass(frozen=True)
class ZoneListItemPayload:
    item_id: str


@dataclass(frozen=True)
class ZoneListItemRightClickPayload:
    item_id: str
    x: int | None = None
    y: int | None = None


@dataclass(frozen=True)
class ZonesUpdatedPayload:
    zone_data: Any | None = None


@dataclass(frozen=True)
class PolygonEditRequestedPayload:
    polygon: Any
    preselect_all: bool = False


@dataclass(frozen=True)
class ZoneMultiAutoDetectPayload:
    video_path: str
    stabilization_frames: int = 10
    expected_count: int | None = None


@dataclass(frozen=True)
class ZoneMultiAutoDetectSuccessPayload:
    video_path: str
    polygons: Sequence[Any]
    count: int
    method: str | None = None
    source_video_width: int | None = None
    source_video_height: int | None = None


@dataclass(frozen=True)
class ZoneMultiAutoDetectFailedPayload:
    video_path: str
    reason: str


@dataclass(frozen=True)
class ZoneMultiDetectCompletedPayload:
    count: int
    aquariums: Sequence[int] | None = None


@dataclass(frozen=True)
class ZoneAquariumSelectedPayload:
    aquarium_id: int


@dataclass(frozen=True)
class ZoneAquariumConfigConfirmedPayload:
    configs: Sequence[Mapping[str, Any]]


@dataclass(frozen=True)
class ZoneAquariumConfigUpdatedPayload:
    aquarium_id: int
    config: Mapping[str, Any]
    video_path: str


@dataclass(frozen=True)
class ZoneAquariumCountConfirmedPayload:
    count: int


@dataclass(frozen=True)
class ZoneAquariumAssignmentCompletedPayload:
    configs: Sequence[Mapping[str, Any]]
    apply_to_all: bool
    video_path: str = ""


@dataclass(frozen=True)
class ZoneShowAquariumAssignmentDialogPayload:
    video_path: str
    polygons: Sequence[Any]
    count: int
    entry_metadata: Mapping[str, Any] | None = None
    multi_aquarium_config: Any | None = None
    # The project's groups. Without them the dialog offered its hardcoded
    # placeholders ("Controle", "Tratamento") and matched the regex against those.
    available_groups: Sequence[str] = ()


@dataclass(frozen=True)
class ZoneProcessingModeChangedPayload:
    sequential: bool
    apply_to_all: bool | None = None
    video_path: str | None = None


@dataclass(frozen=True)
class SetupInteractivePolygonPayload:
    polygon: Any


# ---------------------------------------------------------------------------
# Processing and report payloads
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class VideoAnalyzeSinglePayload:
    video_path: str
    config: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class VideoStartSingleProcessingPayload:
    video_path: str
    config: Mapping[str, Any] | None = None
    zone_data: Any | None = None


@dataclass(frozen=True)
class SetupZoneDefinitionPayload:
    video_path: str
    config: Mapping[str, Any]


@dataclass(frozen=True)
class VideoCancelAnalysisPayload:
    video_path: str | None = None


@dataclass(frozen=True)
class VideoMetadataUpdatedPayload:
    video_path: str
    metadata: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class VideoReconfigureSubjectsPayload:
    video_path: str
    current_entries: Sequence[Mapping[str, Any]]


@dataclass(frozen=True)
class VideoTreeRefreshRequestedPayload:
    filter_text: str | None = None


@dataclass(frozen=True)
class VideoHierarchySnapshotUpdatedPayload:
    snapshot: Mapping[str, Any]


@dataclass(frozen=True)
class ReadinessSnapshotUpdatedPayload:
    ready_with_trajectory: Sequence[Mapping[str, Any]]
    ready_with_zones: Sequence[Mapping[str, Any]]
    arena_only: Sequence[Mapping[str, Any]]
    without_arena: Sequence[Mapping[str, Any]]


@dataclass(frozen=True)
class ProcessingGenerateTrajectoriesPayload:
    selection: Sequence[str]


@dataclass(frozen=True)
class ProcessingExportSummariesPayload:
    selection: Sequence[str]
    format: str | None = None


@dataclass(frozen=True)
class ReportsGeneratePartialPayload:
    selection: Sequence[str] | None = None
    video_path: str | None = None
    roi_ids: Sequence[Any] | None = None


@dataclass(frozen=True)
class ReportsGenerateUnifiedPayload:
    selection: Sequence[str] | None = None
    video_paths: Sequence[str] | None = None
    multi_aquarium: bool | None = None


@dataclass(frozen=True)
class ReportsDeleteUnifiedPayload:
    video_path: str | None = None


@dataclass(frozen=True)
class ReportGeneratePayload:
    video_path: str | None = None
    format: str | None = None
    videos: Sequence[Mapping[str, Any]] | None = None
    report_type: str | None = None
    report_scope: str | None = None
    replace_existing: bool | None = None


@dataclass(frozen=True)
class ProcessingProgressPayload:
    total_frames: int
    processed_frames: int
    current_frame: int | None = None
    detected_frames: int | None = None
    start_time: float | None = None


@dataclass(frozen=True)
class TrackingCompletePayload:
    video_path: str
    total_tracks: int | None = None
    avg_track_length: int | None = None


@dataclass(frozen=True)
class AnalysisStartedPayload:
    video_path: str
    roi_count: int | None = None


@dataclass(frozen=True)
class AnalysisCompletedPayload:
    video_path: str
    roi_results: Sequence[Mapping[str, Any]] | None = None
    metadata: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class BatchAnalysisCompletedPayload:
    total_videos: int
    successful_count: int
    failed_count: int
    results_summary: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class FrameErrorPayload:
    error: str
    frame_number: int | None = None
    video_path: str | None = None


# ---------------------------------------------------------------------------
# Model and weights payloads
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ModelSetWeightPayload:
    name: str | None = None
    weight_name: str | None = None
    dialog: Any | None = None


@dataclass(frozen=True)
class ModelSetOpenVinoPayload:
    use_openvino: bool
    device: str | None = None
    dialog: Any | None = None


@dataclass(frozen=True)
class ModelConvertOpenVinoPayload:
    weight_name: str
    format: str | None = None


@dataclass(frozen=True)
class ModelUpdateOpenVinoStatusPayload:
    message: str
    progress_pct: float | None = None


@dataclass(frozen=True)
class ModelAddWeightPayload:
    weight_path: str | Path
    name: str | None = None


@dataclass(frozen=True)
class ModelDeleteWeightPayload:
    name: str


@dataclass(frozen=True)
class ModelRunDiagnosticPayload:
    config: dict[str, Any] | None = None
    weight_name: str | None = None
    test_video: str | None = None


@dataclass(frozen=True)
class ModelLoadNewWeightPayload:
    weight_path: str | Path
    weight_type: str | None = None


@dataclass(frozen=True)
class ModelSetDefaultForPayload:
    """Mark ``name`` as the default weight for a (method, target) slot."""

    name: str
    method: str  # "seg" | "det"
    target: str  # "aquarium" | "zebrafish"


@dataclass(frozen=True)
class ModelReclassifyTargetPayload:
    """Reclassify a weight's target without touching default flags."""

    name: str
    target: str  # "aquarium" | "zebrafish"


@dataclass(frozen=True)
class ModelClearOpenVinoCachePayload:
    """Clear OpenVINO conversion cache. ``name=None`` clears everything."""

    name: str | None = None


@dataclass(frozen=True)
class UIUpdateWeightsListPayload:
    weights: Sequence[str]


@dataclass(frozen=True)
class UIRequestWeightFilePayload:
    filepath: str | None = None


@dataclass(frozen=True)
class UIRequestWeightTypePayload:
    filepath: str | None = None


@dataclass(frozen=True)
class UIRequestWeightActionPayload:
    weight_type: str
    filepath: str


@dataclass(frozen=True)
class UISetActiveWeightPayload:
    weight_name: str


@dataclass(frozen=True)
class UIUpdateOpenVinoCheckboxPayload:
    is_checked: bool


@dataclass(frozen=True)
class UIUpdateOpenVinoStatusPayload:
    status: str | None = None
    message: str | None = None
    progress: float | None = None


# ---------------------------------------------------------------------------
# Calibration and Arduino payloads
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CalibrationRunLivePayload:
    camera_index: int
    duration_sec: float | None = None


@dataclass(frozen=True)
class CalibrationCopyToProjectPayload:
    calibration_data: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class CalibrationSaveToProjectPayload:
    calibration_data: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class ArduinoSetupPayload:
    port: str
    baudrate: int | None = None


@dataclass(frozen=True)
class ArduinoLogEventPayload:
    event: str
    timestamp: float | None = None


@dataclass(frozen=True)
class ArduinoPortUpdateRequestedPayload:
    """The user picked a new Arduino port; the dispatcher reconnects on it.

    Declared as ``ports: Sequence[str]`` until #733's audit, while the dashboard
    sent ``{"port": ...}``: coercion failed, the handler read ``None`` and never
    reconnected, although the dashboard said it was reconnecting.
    """

    port: str
    old_port: str | None = None


@dataclass(frozen=True)
class UIUpdateArduinoStatusPayload:
    connected: bool
    port: str | None = None


@dataclass(frozen=True)
class UIAppendArduinoLogPayload:
    message: str
    level: str | None = None


@dataclass(frozen=True)
class UIUpdateArduinoCommandPayload:
    command: int
    success: bool = True
    source: str | None = None


# ---------------------------------------------------------------------------
# Recording and live payloads
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RecordingStartPayload:
    camera_index: int | None = None
    output_config: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class RecordingStartedPayload:
    folder_name: str | None = None
    output_folder: str | None = None
    trigger_source: str | None = None
    duration: float | None = None


@dataclass(frozen=True)
class RecordingStoppedPayload:
    session_id: str | None = None
    duration_sec: float | None = None
    frames_recorded: int | None = None


@dataclass(frozen=True)
class RecordingTriggerPayload:
    trigger_signal: str
    source: str | None = None


@dataclass(frozen=True)
class LiveSessionStartedPayload:
    session_id: str
    video_path: str
    config: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class LiveSessionStoppedPayload:
    session_id: str
    output_path: str
    frame_count: int


@dataclass(frozen=True)
class LiveRecordingPendingPayload:
    """Published when a live session has been requested but is waiting on zone confirmation.

    The UI uses this to display the "Iniciar Gravação" banner/button in the zone tab.
    ``polygon_source`` is "auto" or "manual" (default "manual" when the user opted
    to draw it themselves).
    """

    experiment_id: str
    group: str | None = None
    day: str | None = None
    subject_id: str | None = None
    polygon_source: str = "manual"


@dataclass(frozen=True)
class LiveRecordingResumeRequestedPayload:
    """Published by the zone-tab "Iniciar Gravação" button.

    The active ``LiveCameraSessionCoordinator`` listens and resumes the
    pending session with ``zones_validated=True``.
    """

    experiment_id: str | None = None


@dataclass(frozen=True)
class LiveRecordingCancelledPayload:
    """Published by the zone-tab "Cancelar Sessão" button.

    Clears any pending live session context held by the coordinator.
    """

    experiment_id: str | None = None


@dataclass(frozen=True)
class LivePolygonSourceChangedPayload:
    """Published whenever ``LiveCalibrationCoordinator._last_polygon_source`` mutates.

    ``source`` is ``"auto"`` after PreviewPolygonDialog approves an auto-detected
    polygon, ``"manual"`` when the user falls back to manual drawing (or drags a
    vertex before approval), and ``None`` after the session is consumed/cleared.
    The Zone tab ``ZoneContextPanel`` subscribes to keep its provenance badge
    in sync without polling.
    """

    source: str | None = None


@dataclass(frozen=True)
class UIUpdateLiveFramePayload:
    """A live frame for the integrated canvas.

    ``class_roles`` follows the :class:`DetectionOverlayPayload` contract.
    """

    frame: Any
    detections: Sequence[Any] | None = None
    frame_number: int | None = None
    fps: float | None = None
    class_roles: Mapping[int, str] | None = None


# ---------------------------------------------------------------------------
# Config and control payloads
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ConfigSaveRequestedPayload:
    values: Mapping[str, Any] | None = None
    config_dict: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class ConfigValidationErrorPayload:
    error: str


@dataclass(frozen=True)
class ConfigRoiRuleChangedPayload:
    rule: str
    roi_settings: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class BehavioralConfigPerspectiveChangedPayload:
    perspective: str
    config: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class BehavioralConfigValuesChangedPayload:
    config: Mapping[str, Any]


@dataclass(frozen=True)
class BehavioralConfigGeotaxisToggledPayload:
    enabled: bool
    zone_count: int | None = None


@dataclass(frozen=True)
class ControlPreviewToggledPayload:
    preview_enabled: bool


@dataclass(frozen=True)
class ControlIntervalChangedPayload:
    interval: int | None = None
    analysis_interval: int | None = None
    display_interval: int | None = None


# ---------------------------------------------------------------------------
# Fallback payload for unexpected events
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UnknownPayload:
    data: Mapping[str, Any]
