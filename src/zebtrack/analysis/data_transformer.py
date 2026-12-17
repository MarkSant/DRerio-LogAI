"""Data transformation service for analysis results.

This module handles the transformation of analysis results into standardized
tidy dataframes suitable for export and reporting.

Extracted from reporter.py as part of Phase 2 refactoring (Task 2.5).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Any

import pandas as pd
import structlog

from zebtrack.analysis.behavior import BehavioralAnalyzer
from zebtrack.analysis.perspective_utils import (
    normalize_aquarium_perspective as _normalize_aquarium_perspective,
)
from zebtrack.analysis.roi import ROIAnalyzer
from zebtrack.core.services.experiment_profile import (
    AnimalModel,
    ProtocolId,
    resolve_experiment_profile,
)
from zebtrack.core.services.trial_policy import SUPERSEDED_COLUMN, TRIAL_COLUMN

if TYPE_CHECKING:
    from zebtrack.analysis.protocols.base import ProtocolSpec

__all__ = [
    "BARNES_COLUMN_PREFIX",
    "WINDOW_COLUMNS",
    "DataTransformer",
    "active_protocol_spec",
    "animal_model_of_config",
    "barnes_columns",
    "barnes_visits_frame",
    "display_column_name",
    "display_metadata_label",
    "window_columns",
]

log = structlog.get_logger(__name__)


# Color matching threshold for RGB space (50² in RGB space, 0-255 range)
# Increased to catch more variations (e.g. from color pickers)
RGB_COLOR_MATCH_THRESHOLD = 2500

# Column name mappings for Portuguese → English translation
COLUMN_MAPPING = {
    "distancia_total_cm": "total_distance_cm",
    "velocidade_media_cm_s": "mean_speed_cm_s",
    "velocidade_mediana_cm_s": "median_speed_cm_s",
    "velocidade_maxima_cm_s": "max_speed_cm_s",
    "desvio_padrao_velocidade_cm_s": "speed_std_dev_cm_s",
    "contagem_curvas_acentuadas": "sharp_turns_count",
    "curvas_acentuadas_por_minuto": "sharp_turns_per_minute",
    "total_entradas_roi": "total_roi_entries",
    "data_hora_analise": "analysis_timestamp",
    "rajadas_velocidade_contagem": "speed_burst_count",
    "rajadas_velocidade_duracao_total_s": "speed_burst_total_duration_s",
    "rajadas_velocidade_limiar_cm_s": "speed_burst_threshold_cm_s",
    "periodos_inatividade_contagem": "inactivity_count",
    "periodos_inatividade_duracao_total_s": "inactivity_total_duration_s",
    "periodos_inatividade_percentual_registro": "inactivity_percentage_of_recording",
    "periodos_inatividade_limiar_cm_s": "inactivity_threshold_cm_s",
    # Phase 1.4: Thigmotaxis columns (now configurable)
    "thigmotaxis_avg_wall_distance_cm": "thigmotaxis_avg_wall_distance_cm",
    "thigmotaxis_time_near_wall_pct": "thigmotaxis_time_near_wall_pct",
    "thigmotaxis_distance_threshold_cm": "thigmotaxis_distance_threshold_cm",
    # Geotaxis columns (lateral perspective only)
    "aquarium_perspective": "aquarium_perspective",
    "geotaxis_avg_bottom_distance_cm": "geotaxis_avg_bottom_distance_cm",
    "geotaxis_time_near_bottom_pct": "geotaxis_time_near_bottom_pct",
    "geotaxis_distance_threshold_cm": "geotaxis_distance_threshold_cm",
    "geotaxis_bottom_zones_pct": "geotaxis_bottom_zones_pct",
    # Tortuosity
    "tortuosidade": "tortuosity",
    # Angular velocity summary stats
    "velocidade_angular_media_deg_s": "mean_angular_velocity_deg_s",
    "velocidade_angular_max_deg_s": "max_angular_velocity_deg_s",
    "velocidade_angular_std_dev_deg_s": "angular_velocity_std_dev_deg_s",
    # Video duration
    "duracao_video_s": "video_duration_s",
    "total_frames_analisados": "total_frames_analyzed",
    # Validation/Quality metrics (from Word appendix)
    "validation_total_frames": "validation_total_frames",
    "validation_frame_range_min": "validation_frame_range_min",
    "validation_frame_range_max": "validation_frame_range_max",
    "validation_frame_range_span": "validation_frame_range_span",
    "validation_temporal_coverage_pct": "validation_temporal_coverage_pct",
    "validation_unique_tracks": "validation_unique_tracks",
    "validation_temporal_gaps_count": "validation_temporal_gaps_count",
    "validation_temporal_gaps_max_frames": "validation_temporal_gaps_max_frames",
    # Tempo de sessão que a análise de ROI NÃO cobre (lacunas de rastreamento
    # acima do teto de dt). Escalar por experimento, não por ROI.
    "tempo_nao_observado_s": "unobserved_time_s",
}

# Display mappings for User-Friendly names in Excel/Word
DISPLAY_COLUMN_MAPPING = {
    "total_distance_cm": "Total Distance (cm)",
    "mean_speed_cm_s": "Mean Speed (cm/s)",
    "median_speed_cm_s": "Median Speed (cm/s)",
    "max_speed_cm_s": "Max Speed (cm/s)",
    "speed_std_dev_cm_s": "Speed Std Dev (cm/s)",
    "sharp_turns_count": "Sharp Turns (count)",
    "sharp_turns_per_minute": "Sharp Turns (per min)",
    "total_roi_entries": "Total ROI Entries",
    "analysis_timestamp": "Analysis Date",
    "speed_burst_count": "Speed Bursts (count)",
    "speed_burst_total_duration_s": "Speed Bursts Duration (s)",
    "speed_burst_threshold_cm_s": "Speed Burst Threshold (cm/s)",
    "inactivity_count": "Inactivity Periods (count)",
    "inactivity_total_duration_s": "Inactivity Duration (s)",
    "inactivity_percentage_of_recording": "Inactivity (% of time)",
    "inactivity_threshold_cm_s": "Inactivity Threshold (cm/s)",
    "thigmotaxis_avg_wall_distance_cm": "Thigmotaxis Avg Dist (cm)",
    "thigmotaxis_time_near_wall_pct": "Thigmotaxis Near Wall (%)",
    "thigmotaxis_distance_threshold_cm": "Thigmotaxis Threshold (cm)",
    "geotaxis_avg_bottom_distance_cm": "Geotaxis Avg Bottom Dist (cm)",
    "geotaxis_time_near_bottom_pct": "Geotaxis Near Bottom (%)",
    "geotaxis_distance_threshold_cm": "Geotaxis Threshold (cm)",
    "geotaxis_bottom_zones_pct": "Geotaxis Bottom Zones (%)",
    "tortuosity": "Tortuosity",
    "mean_angular_velocity_deg_s": "Mean Angular Velocity (°/s)",
    "max_angular_velocity_deg_s": "Max Angular Velocity (°/s)",
    "angular_velocity_std_dev_deg_s": "Angular Velocity Std Dev (°/s)",
    "video_duration_s": "Video Duration (s)",
    "total_frames_analyzed": "Total Frames Analyzed",
    "validation_total_frames": "Val: Total Frames",
    "validation_unique_tracks": "Val: Unique Tracks",
    "validation_temporal_coverage_pct": "Val: Coverage (%)",
    "unobserved_time_s": "Unobserved Time (s)",
    "window_status": "Analysis Window Status",
    "window_start_s": "Analysis Window Start (s)",
    "window_stop_s": "Analysis Window Stop (s)",
    "window_duration_s": "Analysis Window Duration (s)",
    "window_reason": "Analysis Window End Reason",
    # Barnes maze protocol (ADR-014). English, and NOT _(): exported column
    # headers, like every entry above.
    "barnes_status": "Barnes Status",
    "barnes_metrics_version": "Barnes Metrics Version",
    "barnes_trial_type": "Barnes Trial Type",
    "barnes_encounter_latency_s": "Barnes Encounter Latency (s)",
    "barnes_encounter_censored": "Barnes Encounter Censored",
    "barnes_encounter_source": "Barnes Encounter Source",
    "barnes_entry_latency_s": "Barnes Entry Latency (s)",
    "barnes_entry_censored": "Barnes Entry Censored",
    "barnes_entry_source": "Barnes Entry Source",
    "barnes_trial_span_s": "Barnes Trial Span (s)",
    "barnes_primary_errors": "Barnes Primary Errors",
    "barnes_total_errors": "Barnes Total Errors",
    "barnes_perseverative_errors": "Barnes Perseverative Errors",
    "barnes_primary_path_cm": "Barnes Path to Encounter (cm)",
    "barnes_entry_path_cm": "Barnes Path to Entry (cm)",
    "barnes_trial_path_length_cm": "Barnes Trial Path (cm)",
    "barnes_target_quadrant_time_s": "Barnes Target Quadrant Time (s)",
    "barnes_target_quadrant_pct": "Barnes Target Quadrant Time (%)",
    "barnes_outside_quadrant_time_s": "Barnes Outside Quadrant Time (s)",
    "barnes_trial_span_undetected_s": "Barnes Undetected Time in the Span (s)",
    "barnes_strategy": "Barnes Strategy",
    "barnes_strategy_source": "Barnes Strategy Source",
    "barnes_strategy_auto": "Barnes Strategy (automatic)",
    "barnes_center_crossings": "Barnes Center Crossings",
    "barnes_adjacent_fraction": "Barnes Adjacent Transitions (fraction)",
    "barnes_first_hole_offset": "Barnes First Hole Offset",
    "barnes_first_hole_score": "Barnes First Hole Score",
    "barnes_first_error_latency_s": "Barnes First Error Latency (s)",
    "barnes_attempts_to_target": "Barnes Attempts to Target",
    "barnes_visit_rule": "Barnes Visit Rule",
    "barnes_head_point_fallback_fraction": "Barnes Head-Point Centre Fallback (fraction)",
    # Metrics v1 (DRerio 8.1) names: an 8.1 summary in a unified or partial report
    # still gets its header, and ``barnes_aggregates`` reads it back by this name.
    "barnes_probe_first_hole_offset": "Barnes Probe First Hole Offset",
    "barnes_probe_first_hole_score": "Barnes Probe First Hole Score",
    "barnes_probe_first_error_latency_s": "Barnes Probe First Error Latency (s)",
    "barnes_probe_attempts_to_target": "Barnes Probe Attempts to Target",
    "group_id": "Group",
    "experiment_id": "Experiment ID",
    "aquarium_id": "Aquarium",
    "subject": "Subject",
    "day": "Day",
    # Trials projects only (TASK-089, CONTRACTS §5.1). Exported headers stay English.
    TRIAL_COLUMN: "Trial",
    SUPERSEDED_COLUMN: "Superseded by",
}

#: Word-report display names an animal model words differently from
#: ``DISPLAY_COLUMN_MAPPING`` (zebrafish and legacy keep the mapping above). Word
#: ONLY: the exported xlsx/csv headers are a contract (``aggregate_summaries``
#: concatenates files by header) and never depend on the animal model, so
#: ``prepare_for_display`` does not read this table. The internal key
#: (``aquarium_id``, ADR-012) never changes either.
_ANIMAL_DISPLAY_OVERRIDES: dict[AnimalModel, dict[str, str]] = {
    AnimalModel.RODENT: {"aquarium_id": "Arena"},
    AnimalModel.OTHER: {"aquarium_id": "Arena"},
}

#: Internal-key fragments that read as another noun for a non-zebrafish animal.
#: Applied to the KEY (``num_aquariums`` -> ``num_arenas``), never to displayed text.
_ANIMAL_KEY_WORDS: dict[AnimalModel, tuple[tuple[str, str], ...]] = {
    AnimalModel.RODENT: (("aquarium", "arena"),),
    AnimalModel.OTHER: (("aquarium", "arena"),),
}


def animal_model_of_config(behavioral_config: Mapping[str, Any] | None) -> AnimalModel:
    """The animal model of a run's behavioural configuration (zebrafish when absent)."""
    return resolve_experiment_profile(behavioral_config=behavioral_config).animal_model


def display_column_name(column: str, animal_model: AnimalModel = AnimalModel.ZEBRAFISH) -> str:
    """Display name of an internal column; ``DISPLAY_COLUMN_MAPPING`` unless the animal words it.

    Falls back to the title-cased key, as the Word summary table always did (for
    another animal the aquarium fragment of the KEY is re-worded first).
    """
    override = _ANIMAL_DISPLAY_OVERRIDES.get(animal_model, {}).get(column)
    if override is not None:
        return override
    mapped = DISPLAY_COLUMN_MAPPING.get(column)
    return mapped if mapped is not None else display_metadata_label(column, animal_model)


def display_metadata_label(key: str, animal_model: AnimalModel = AnimalModel.ZEBRAFISH) -> str:
    """Label of a metadata key in the Word report: ``num_aquariums`` -> ``Num Aquariums``.

    Zebrafish (and legacy) projects get the raw key title-cased, byte for byte as
    before; another animal model first re-words the aquarium fragment of the KEY
    (``Num Arenas``). The key itself is a persistence contract and is untouched.
    """
    for old, new in _ANIMAL_KEY_WORDS.get(animal_model, ()):
        key = key.replace(old, new)
    return key.replace("_", " ").title()


# Dynamic prefix mappings for Portuguese → English translation of ROI-specific columns
DYNAMIC_PREFIX_MAPPINGS = (
    ("tempo_no_", "time_in_"),
    ("percentual_tempo_no_", "time_percentage_in_"),
    ("entradas_no_", "entries_in_"),
    ("saidas_do_", "exits_from_"),
    ("latencia_para_", "latency_to_"),
    ("distancia_no_", "distance_in_"),
    ("velocidade_media_no_", "mean_speed_in_"),
    ("episodios_congelamento_no_", "freezing_events_in_"),
    ("duracao_total_congelamento_no_", "freezing_duration_in_"),
    ("cor_roi_", "roi_color_"),
)

# Colunas da tabela LONGA por animal (uma linha por experimento x track x ROI).
#
# É deliberadamente uma SEGUNDA tabela, e não colunas largas do tipo
# ``tempo_no_{roi}_track{N}_s`` no resumo: ``standardize_roi_columns`` padroniza o
# esquema entre vídeos para permitir a concatenação do relatório unificado, e o
# número de tracks VARIA por vídeo. Um esquema largo por track explodiria em
# colunas cheias de buracos, quebrando exatamente o que aquela função garante.
PER_ANIMAL_COLUMNS = (
    "experiment_id",
    "group_id",
    "track_id",
    "roi",
    "tempo_s",
    "percentual_tempo",
    "entradas",
    "saidas",
    "latencia_primeira_entrada_s",
    "distancia_cm",
    "tempo_nao_observado_s",
    # v8 (English: the Portuguese names above are a persistence contract).
    "latency_censored",
    "latency_present_at_start",
)

#: Analysis-window columns of the summary (ADR-011). ALWAYS present -- NaN
#: without a window -- so summaries of windowed and plain videos have the same
#: schema and the unified report never flags a mismatch.
WINDOW_COLUMNS = (
    "window_status",
    "window_start_s",
    "window_stop_s",
    "window_duration_s",
    "window_reason",
)

# Fallback keys to search for group ID in metadata when not explicitly provided
GROUP_ID_FALLBACK_KEYS = ("group", "grupo", "grupo_id", "group_name")

# Required columns that must be present in standardized tidy dataframes
REQUIRED_COLUMNS = (
    "experiment_id",
    "group_id",
    "analysis_timestamp",
    "total_distance_cm",
    "mean_speed_cm_s",
)


def window_columns(report: dict[str, Any]) -> dict[str, Any]:
    """The ``window_*`` summary values of a report (``None`` = no window).

    ``report["analysis_window"]`` is ``{"status": "none"}`` without a window;
    every column is then ``None`` (NaN in the frame), never omitted.
    """
    window = report.get("analysis_window") or {}
    if window.get("status") in (None, "none"):
        return dict.fromkeys(WINDOW_COLUMNS)
    start = window.get("start") or {}
    stop = window.get("stop") or {}
    return {
        "window_status": window.get("status"),
        "window_start_s": start.get("t_s"),
        "window_stop_s": stop.get("t_s"),
        "window_duration_s": window.get("window_duration_s"),
        "window_reason": window.get("reason"),
    }


#: Prefix of every Barnes tidy column (``barnes_status``, ``barnes_visits_d03``...).
BARNES_COLUMN_PREFIX = "barnes_"

#: Display name of ``barnes_visits_dNN`` (distance ``NN`` from the escape hole).
_BARNES_VISITS_DISPLAY = "Barnes Visits at Distance {distance}"


def active_protocol_spec(behavioral_config: Mapping[str, Any] | None) -> ProtocolSpec | None:
    """The registered :class:`ProtocolSpec` a run's configuration asks for.

    ``None`` for a generic project (the registry is not even imported), for a
    protocol this version does not know and for one without a registered spec:
    in all three the reports behave exactly as they always did.
    """
    profile = resolve_experiment_profile(behavioral_config=behavioral_config)
    if profile.is_generic:
        return None
    from zebtrack.analysis.protocols.registry import get_protocol

    return get_protocol(profile.protocol)


def _dig(metrics: Mapping[str, Any], dotted: str) -> Any:
    """``dotted`` ("a.b") inside ``metrics``; a missing key is ``None``.

    ``visits_by_distance`` is int-keyed in memory and str-keyed after a JSON
    round trip (CONTRACTS section 7): the last segment is looked up as an
    ``int`` first, then as the string.
    """
    node: Any = metrics
    for segment in dotted.split("."):
        if not isinstance(node, Mapping):
            return None
        if segment.isdigit() and int(segment) in node:
            node = node[int(segment)]
        else:
            node = node.get(segment)
    return node


def barnes_columns(
    report: Mapping[str, Any], behavioral_config: Mapping[str, Any] | None
) -> dict[str, Any]:
    """The ``barnes_*`` tidy values of a report (CONTRACTS section 8).

    Empty for a project that is not Barnes: a generic project gets no ``barnes_*``
    column at all. For a Barnes project every column of the spec is present and
    the schema never depends on the video. With ``status != "ok"`` only
    ``barnes_status`` (and ``barnes_trial_type`` / ``barnes_metrics_version`` when
    the metrics carry them) is filled: censoring and "unavailable" are ``None``,
    never ``0``.
    """
    profile = resolve_experiment_profile(behavioral_config=behavioral_config)
    if profile.protocol is not ProtocolId.BARNES:
        return {}
    spec = active_protocol_spec(behavioral_config)
    if spec is None:
        return {}
    from zebtrack.analysis.protocols.barnes.contract import tidy_column_source
    from zebtrack.analysis.protocols.base import PROTOCOL_METRICS_KEY

    metrics = report.get(PROTOCOL_METRICS_KEY) or {}
    status = metrics.get("status")
    columns = spec.tidy_columns(profile.protocol_params)
    values: dict[str, Any] = dict.fromkeys(columns)
    if "barnes_status" in values:
        values["barnes_status"] = status
    if status != "ok":
        for column, key in (
            ("barnes_trial_type", "trial_type"),
            ("barnes_metrics_version", "version"),
        ):
            if column in values:
                values[column] = metrics.get(key)
        return values
    for column in columns:
        if column == "barnes_status":
            continue
        value = _dig(metrics, tidy_column_source(column))
        if value is None and column.startswith("barnes_visits_d"):
            # A distance nobody visited is 0 visits, but only for a computed trial.
            value = 0
        values[column] = value
    return values


def barnes_visits_frame(
    report: Mapping[str, Any],
    behavioral_config: Mapping[str, Any] | None,
    experiment_id: str,
) -> pd.DataFrame | None:
    """The ``barnes_visits`` sheet: one row per hole visit (CONTRACTS section 8).

    ``None`` for a project that is not Barnes: the sheet is written only for
    Barnes, and then even when empty (a header-only sheet says "no visits", a
    missing one would say "nothing was computed"). A report whose metrics are not
    ``ok`` has no visit sequence, so the frame is empty.
    """
    if barnes_columns(report, behavioral_config) == {}:
        return None
    from zebtrack.analysis.protocols.barnes.contract import EXCEL_VISIT_COLUMNS, VISIT_FIELDS
    from zebtrack.analysis.protocols.base import PROTOCOL_METRICS_KEY

    metrics = report.get(PROTOCOL_METRICS_KEY) or {}
    sequence = metrics.get("visit_sequence") if metrics.get("status") == "ok" else None
    rows = [
        {"experiment_id": experiment_id, **{field: visit.get(field) for field in VISIT_FIELDS}}
        for visit in (sequence or [])
        if isinstance(visit, Mapping)
    ]
    return pd.DataFrame(rows, columns=list(EXCEL_VISIT_COLUMNS))


def _rgb_to_color_name(rgb_tuple):
    """Convert RGB tuple to closest color name.

    Uses Euclidean distance in RGB space to find the closest named color.

    Note: This method uses RGB color space which is not perceptually uniform.
    Small changes in blue are more noticeable than similar changes in green.
    For more accurate color matching, consider LAB or HSV color spaces.

    Args:
        rgb_tuple: RGB color as tuple/list of 3 values (0-255 range)

    Returns:
        str: Closest color name or RGB string if no close match found
    """
    if not isinstance(rgb_tuple, tuple | list) or len(rgb_tuple) != 3:
        return str(rgb_tuple)

    # Common color names mapping
    color_map = {
        (255, 0, 0): "Red",
        (0, 255, 0): "Green",
        (0, 0, 255): "Blue",
        (255, 255, 0): "Yellow",
        (255, 0, 255): "Magenta",
        (0, 255, 255): "Cyan",
        (255, 165, 0): "Orange",
        (128, 0, 128): "Purple",
        (255, 192, 203): "Pink",
        (165, 42, 42): "Brown",
        (128, 128, 128): "Gray",
        (0, 0, 0): "Black",
        (255, 255, 255): "White",
        # Extended colors to catch variations
        (139, 0, 0): "Dark Red",
        (0, 100, 0): "Dark Green",
        (0, 0, 139): "Dark Blue",
        (255, 215, 0): "Gold",
        (144, 238, 144): "Light Green",
        (173, 216, 230): "Light Blue",
    }

    # Find closest color
    r, g, b = rgb_tuple
    min_distance = float("inf")
    closest_name = f"RGB({r},{g},{b})"

    for rgb, name in color_map.items():
        distance = sum((a - b) ** 2 for a, b in zip(rgb_tuple, rgb, strict=False))
        if distance < min_distance:
            min_distance = distance
            closest_name = name

    # If close match (within threshold), use the name; otherwise return RGB string
    return closest_name if min_distance < RGB_COLOR_MATCH_THRESHOLD else f"RGB({r},{g},{b})"


class DataTransformer:
    """Transforms analysis results into standardized tidy dataframes.

    This class handles all data transformation logic for converting structured
    analysis reports into flat, tidy dataframes suitable for export and
    statistical analysis.

    Responsibilities:
        - Create tidy dataframes from structured reports
        - Collect and organize ROI-specific metrics
        - Standardize column names (Portuguese → English)
        - Validate dataframe schemas
        - Resolve group IDs from various sources

    Example:
        >>> transformer = DataTransformer()
        >>> tidy_df = transformer.create_tidy_dataframe(
        ...     report=analysis_report,
        ...     metadata={"experiment_id": "exp_001"},
        ...     b_analyzer=behavior_analyzer,
        ...     r_analyzer=roi_analyzer,
        ...     roi_colors={"roi1": (255, 0, 0)}
        ... )
        >>> standardized_df = transformer.standardize_tidy_dataframe(tidy_df, metadata)

    Note:
        This class is stateless and does not require initialization.
        All methods can be called on a fresh instance.
    """

    def create_tidy_dataframe(
        self,
        report: dict[str, Any],
        metadata: dict[str, Any],
        b_analyzer: BehavioralAnalyzer,
        r_analyzer: ROIAnalyzer | None = None,
        roi_colors: dict[str, tuple[int, int, int]] | None = None,
        validation_stats: dict[str, Any] | None = None,
        behavioral_config: dict[str, Any] | None = None,
    ) -> pd.DataFrame:
        """Create a flat, tidy DataFrame from the structured report dictionary.

        Args:
            report: Structured analysis report dictionary
            metadata: Experiment metadata
            b_analyzer: BehavioralAnalyzer instance with trajectory data
            r_analyzer: ROIAnalyzer instance (optional)
            roi_colors: Dictionary mapping ROI names to RGB tuples (optional)
            validation_stats: Trajectory validation statistics (optional)
            behavioral_config: Behavioral analysis configuration with keys:
                - aquarium_perspective: "top_down" or "lateral"
                - thigmotaxis_distance_cm: Distance threshold for thigmotaxis
                - geotaxis_enabled: Whether to calculate geotaxis
                - geotaxis_distance_cm: Distance threshold for geotaxis
                - geotaxis_num_zones: Number of vertical zones
                - geotaxis_bottom_zones: Number of bottom zones (1 or 2)

        Returns:
            pd.DataFrame: Tidy dataframe with one row per experiment
        """
        # Start with metadata
        combined_data = {**metadata}

        # Default behavioral config
        if behavioral_config is None:
            behavioral_config = {}
        thigmotaxis_threshold = behavioral_config.get("thigmotaxis_distance_cm", 1.5)
        aquarium_perspective = behavioral_config.get("aquarium_perspective", "lateral")
        geotaxis_enabled = behavioral_config.get("geotaxis_enabled", False)
        geotaxis_distance = behavioral_config.get("geotaxis_distance_cm", 1.5)
        geotaxis_num_zones = behavioral_config.get("geotaxis_num_zones", 3)
        geotaxis_bottom_zones = behavioral_config.get("geotaxis_bottom_zones", 1)

        # --- General Behavioral Metrics ---
        general_behavior = report.get("comportamento_geral", {})
        combined_data["distancia_total_cm"] = general_behavior.get("distancia_total_cm")
        velocity_stats = general_behavior.get("estatisticas_velocidade", {})
        combined_data["velocidade_media_cm_s"] = velocity_stats.get("mean")
        combined_data["velocidade_mediana_cm_s"] = velocity_stats.get("median")
        combined_data["velocidade_maxima_cm_s"] = velocity_stats.get("max")
        combined_data["desvio_padrao_velocidade_cm_s"] = velocity_stats.get("std_dev")

        sharp_turns = general_behavior.get("curvas_acentuadas", {})
        combined_data["contagem_curvas_acentuadas"] = sharp_turns.get("sharp_turns_count")
        combined_data["curvas_acentuadas_por_minuto"] = sharp_turns.get("sharp_turns_per_minute")
        speed_bursts = general_behavior.get("rajadas_velocidade", {})
        combined_data["rajadas_velocidade_contagem"] = speed_bursts.get("count")
        combined_data["rajadas_velocidade_duracao_total_s"] = speed_bursts.get("total_duration_s")
        combined_data["rajadas_velocidade_limiar_cm_s"] = speed_bursts.get("threshold_cm_s")

        inactivity = general_behavior.get("periodos_inatividade", {})
        combined_data["periodos_inatividade_contagem"] = inactivity.get("count")
        combined_data["periodos_inatividade_duracao_total_s"] = inactivity.get("total_duration_s")
        combined_data["periodos_inatividade_percentual_registro"] = inactivity.get(
            "percentage_of_recording"
        )
        combined_data["periodos_inatividade_limiar_cm_s"] = inactivity.get("threshold_cm_s")

        # --- Tortuosity ---
        combined_data["tortuosidade"] = general_behavior.get("tortuosidade")

        # --- Angular Velocity Summary Stats ---
        angular_velocity_stats = general_behavior.get("estatisticas_velocidade_angular", {})
        combined_data["velocidade_angular_media_deg_s"] = angular_velocity_stats.get("mean")
        combined_data["velocidade_angular_max_deg_s"] = angular_velocity_stats.get("max")
        combined_data["velocidade_angular_std_dev_deg_s"] = angular_velocity_stats.get("std_dev")

        # --- Video Duration and Frame Count ---
        combined_data["total_frames_analisados"] = general_behavior.get("total_frames_analisados")
        combined_data["duracao_video_s"] = general_behavior.get("duracao_video_s")

        # --- Thigmotaxis Metrics (now with configurable threshold) ---
        try:
            thigmotaxis_avg = b_analyzer.calculate_thigmotaxis_index(method="average_distance")
            combined_data["thigmotaxis_avg_wall_distance_cm"] = thigmotaxis_avg
            # Use configurable threshold (default 1.5cm)
            thigmotaxis_pct = b_analyzer.calculate_thigmotaxis_index(
                method="time_near_wall", distance_threshold=thigmotaxis_threshold
            )
            combined_data["thigmotaxis_time_near_wall_pct"] = thigmotaxis_pct
            combined_data["thigmotaxis_distance_threshold_cm"] = thigmotaxis_threshold
        except (ValueError, AttributeError):
            # Thigmotaxis may not be available if arena is not defined
            combined_data["thigmotaxis_avg_wall_distance_cm"] = None
            combined_data["thigmotaxis_time_near_wall_pct"] = None
            combined_data["thigmotaxis_distance_threshold_cm"] = thigmotaxis_threshold

        # --- Aquarium Perspective ---
        combined_data["aquarium_perspective"] = _normalize_aquarium_perspective(
            aquarium_perspective
        )

        # --- Geotaxis Metrics (lateral perspective only) ---
        if geotaxis_enabled and combined_data["aquarium_perspective"] == "lateral":
            try:
                geotaxis_avg = b_analyzer.calculate_geotaxis_index(method="average_distance")
                combined_data["geotaxis_avg_bottom_distance_cm"] = geotaxis_avg
                geotaxis_pct = b_analyzer.calculate_geotaxis_index(
                    method="time_near_bottom", distance_threshold=geotaxis_distance
                )
                combined_data["geotaxis_time_near_bottom_pct"] = geotaxis_pct
                combined_data["geotaxis_distance_threshold_cm"] = geotaxis_distance

                # Zone-based metrics
                zone_metrics = b_analyzer.calculate_geotaxis_index(
                    method="zone_time",
                    num_zones=geotaxis_num_zones,
                    bottom_zones=geotaxis_bottom_zones,
                )
                if isinstance(zone_metrics, dict):
                    for key, value in zone_metrics.items():
                        combined_data[f"geotaxis_{key}"] = value
            except (ValueError, AttributeError) as e:
                log.warning("data_transformer.geotaxis.error", error=str(e))
                combined_data["geotaxis_avg_bottom_distance_cm"] = None
                combined_data["geotaxis_time_near_bottom_pct"] = None
                combined_data["geotaxis_distance_threshold_cm"] = geotaxis_distance
        else:
            # Geotaxis not applicable (top-down perspective or disabled)
            combined_data["geotaxis_avg_bottom_distance_cm"] = None
            combined_data["geotaxis_time_near_bottom_pct"] = None
            combined_data["geotaxis_distance_threshold_cm"] = None

        # --- Validation/Quality Metrics ---
        if validation_stats:
            combined_data["validation_total_frames"] = validation_stats.get("total_frames")
            combined_data["validation_unique_tracks"] = validation_stats.get("unique_tracks")

            frame_range = validation_stats.get("frame_range", {})
            combined_data["validation_frame_range_min"] = frame_range.get("min")
            combined_data["validation_frame_range_max"] = frame_range.get("max")
            combined_data["validation_frame_range_span"] = frame_range.get("span")

            temporal_cov = validation_stats.get("temporal_coverage")
            combined_data["validation_temporal_coverage_pct"] = (
                temporal_cov * 100 if temporal_cov else None
            )

            gaps = validation_stats.get("temporal_gaps", {})
            combined_data["validation_temporal_gaps_count"] = gaps.get("count")
            combined_data["validation_temporal_gaps_max_frames"] = gaps.get("max_gap_frames")

        # --- ROI-Specific Metrics (only if ROI analysis was performed) ---
        if r_analyzer:
            roi_colors_dict = roi_colors if roi_colors else {}
            combined_data = self._collect_roi_metrics(
                combined_data, report, r_analyzer, roi_colors_dict
            )

        combined_data["data_hora_analise"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        combined_data["group_id"] = self._resolve_group_id(combined_data, metadata)
        # Analysis window (ADR-011): always present, NaN without one, and LAST --
        # third-party scripts read the summary by column position.
        combined_data.update(window_columns(report))
        # Protocol columns (ADR-014) go AFTER window_*: positions are a contract
        # for third-party scripts. Nothing is added for a generic project.
        combined_data.update(barnes_columns(report, behavioral_config))
        return pd.DataFrame([combined_data])

    def _collect_roi_metrics(
        self,
        combined_data: dict[str, Any],
        report: dict[str, Any],
        r_analyzer: ROIAnalyzer,
        roi_colors: dict[str, tuple[int, int, int]],
    ) -> dict[str, Any]:
        """Collect ROI-specific metrics and append them to combined_data.

        This helper centralizes extraction from the report's ROI analysis
        structure and reduces the complexity of the main tidy-dataframe builder.

        Args:
            combined_data: Dictionary to append metrics to
            report: Structured analysis report
            r_analyzer: ROIAnalyzer instance
            roi_colors: Dictionary mapping ROI names to RGB tuples

        Returns:
            dict: Updated combined_data with ROI metrics
        """
        roi_analysis = report.get("analise_roi", {})
        time_spent = roi_analysis.get("tempo_gasto_por_roi", {})
        entry_counts = roi_analysis.get("contagem_entradas", {})
        exit_counts = roi_analysis.get("contagem_saidas", {})
        latencies = roi_analysis.get("latencia_primeira_entrada", {})
        distances = roi_analysis.get("distancia_por_roi", {})
        velocities = roi_analysis.get("estatisticas_velocidade_por_roi", {})
        freezing = roi_analysis.get("congelamento_por_roi", {})
        censored = report.get("latency_censored", {}) or {}
        present_at_start = report.get("latency_present_at_start", {}) or {}

        total_roi_entries = 0
        for roi_name in r_analyzer.rois:
            # Time spent
            combined_data[f"tempo_no_{roi_name}_s"] = time_spent.get(roi_name, {}).get("seconds")
            combined_data[f"percentual_tempo_no_{roi_name}"] = time_spent.get(roi_name, {}).get(
                "percentage"
            )

            # Entry and Exit counts
            entries = entry_counts.get(roi_name, 0)
            combined_data[f"entradas_no_{roi_name}"] = entries
            total_roi_entries += entries
            combined_data[f"saidas_do_{roi_name}"] = exit_counts.get(roi_name, 0)

            # Latency
            combined_data[f"latencia_para_{roi_name}_s"] = latencies.get(roi_name)

            # Intra-ROI Distance
            combined_data[f"distancia_no_{roi_name}_cm"] = distances.get(roi_name)

            # Intra-ROI Velocity
            roi_vel = velocities.get(roi_name)
            if roi_vel:
                combined_data[f"velocidade_media_no_{roi_name}_cm_s"] = roi_vel.get("mean")

            # Intra-ROI Freezing
            roi_freeze = freezing.get(roi_name)
            if roi_freeze:
                combined_data[f"episodios_congelamento_no_{roi_name}"] = roi_freeze.get("count")
                combined_data[f"duracao_total_congelamento_no_{roi_name}_s"] = roi_freeze.get(
                    "total_duration"
                )

            # ROI Color - convert to color name
            if roi_name in roi_colors:
                combined_data[f"cor_roi_{roi_name}"] = _rgb_to_color_name(roi_colors[roi_name])

        combined_data["total_entradas_roi"] = total_roi_entries
        # Escalar por experimento (não por ROI): quanto da sessão as métricas
        # acima simplesmente NÃO cobrem. Fica fora de ``roi_column_templates``
        # de propósito — aquele mapa é só para colunas sufixadas por nome de ROI.
        combined_data["tempo_nao_observado_s"] = roi_analysis.get("tempo_nao_observado_s")
        # Qualifiers of each ROI latency (v8, English names), appended AFTER every
        # pre-v8 column so the column positions of the summary do not move.
        for roi_name in r_analyzer.rois:
            combined_data[f"latency_censored_{roi_name}"] = censored.get(roi_name)
            combined_data[f"latency_present_at_start_{roi_name}"] = present_at_start.get(roi_name)
        return combined_data

    def build_per_animal_dataframe(
        self,
        report: dict[str, Any],
        experiment_id: str,
        group_id: str,
    ) -> pd.DataFrame:
        """Monta a tabela LONGA de métricas de ROI por animal.

        Uma linha por ``(experimento, track_id, roi)``. Com um único sujeito a
        tabela existe do mesmo jeito, com um track: não há caso especial
        ausente, e os valores coincidem com os das métricas de grupo (é o
        invariante que ``ROIAnalyzer.get_metrics_by_track`` promete).

        Args:
            report: Relatório estruturado da análise (lê ``analise_roi.por_animal``).
            experiment_id: Identificador do experimento, já resolvido.
            group_id: Identificador do grupo, já resolvido.

        Returns:
            pd.DataFrame: Tabela longa com as colunas de :data:`PER_ANIMAL_COLUMNS`.
                Vazia (mas COM as colunas) quando não há métricas por animal.
        """
        per_animal = (report.get("analise_roi") or {}).get("por_animal") or {}

        # União dos nomes de ROI preservando a ordem de primeira aparição: os
        # tracks têm o mesmo conjunto de ROIs, mas um track sem posições sequer
        # aparece no dicionário, então não dá para confiar no primeiro item.
        roi_names: list[str] = []
        for metrics in per_animal.values():
            for roi_name in metrics.get("tempo_gasto_por_roi", {}) or {}:
                if roi_name not in roi_names:
                    roi_names.append(roi_name)

        rows: list[dict[str, Any]] = []
        for track_id, metrics in per_animal.items():
            time_spent = metrics.get("tempo_gasto_por_roi", {}) or {}
            entries = metrics.get("contagem_entradas", {}) or {}
            exits = metrics.get("contagem_saidas", {}) or {}
            latencies = metrics.get("latencia_primeira_entrada", {}) or {}
            animal_censored = metrics.get("latency_censored", {}) or {}
            animal_present = metrics.get("latency_present_at_start", {}) or {}
            distances = metrics.get("distancia_por_roi", {}) or {}
            unobserved = metrics.get("tempo_nao_observado_s")

            for roi_name in roi_names:
                roi_time = time_spent.get(roi_name, {}) or {}
                rows.append(
                    {
                        "experiment_id": experiment_id,
                        "group_id": group_id,
                        "track_id": track_id,
                        "roi": roi_name,
                        "tempo_s": roi_time.get("seconds"),
                        "percentual_tempo": roi_time.get("percentage"),
                        "entradas": entries.get(roi_name, 0),
                        "saidas": exits.get(roi_name, 0),
                        "latencia_primeira_entrada_s": latencies.get(roi_name),
                        "distancia_cm": distances.get(roi_name),
                        "tempo_nao_observado_s": unobserved,
                        "latency_censored": animal_censored.get(roi_name),
                        "latency_present_at_start": animal_present.get(roi_name),
                    }
                )

        return pd.DataFrame(rows, columns=list(PER_ANIMAL_COLUMNS))

    def standardize_roi_columns(
        self, df: pd.DataFrame, expected_roi_names: list[str] | None = None
    ) -> pd.DataFrame:
        """Ensure DataFrame has columns for all expected ROIs, padding with NaN/0 if missing.

        This method standardizes ROI column schemas across different videos to enable
        proper concatenation in unified reports.

        Args:
            df: Tidy dataframe to standardize
            expected_roi_names: List of all ROI names that should have columns

        Returns:
            pd.DataFrame: Dataframe with standardized ROI columns
        """
        if not expected_roi_names:
            return df

        standardized_df = df.copy()

        # ROI metric templates - maps column pattern to default value
        # Use NaN for continuous metrics, 0 for count metrics
        roi_column_templates = [
            ("tempo_no_{}_s", pd.NA),
            ("percentual_tempo_no_{}", pd.NA),
            ("entradas_no_{}", 0),  # Count: use 0 instead of NaN
            ("saidas_do_{}", 0),  # Count: use 0 instead of NaN
            ("latencia_para_{}_s", pd.NA),
            ("latency_censored_{}", pd.NA),
            ("latency_present_at_start_{}", pd.NA),
            ("distancia_no_{}_cm", pd.NA),
            ("velocidade_media_no_{}_cm_s", pd.NA),
            ("episodios_congelamento_no_{}", 0),  # Count: use 0
            ("duracao_total_congelamento_no_{}_s", pd.NA),
            ("cor_roi_{}", pd.NA),
        ]

        # The templates are the legacy Portuguese keys, but the tidy summary is
        # translated to English before it is exported. Padding an English frame
        # with them appended an empty Portuguese duplicate of every ROI column it
        # already had (INVENTORY B6), so a column counts as present in either
        # language, and a missing one is added in the frame's own language.
        english = any(
            column.startswith(prefix)
            for column in standardized_df.columns
            for _pt, prefix in DYNAMIC_PREFIX_MAPPINGS
        )

        # Add missing columns for each expected ROI
        for roi_name in expected_roi_names:
            for template, default_value in roi_column_templates:
                col_name = template.format(roi_name)
                translated = self.translate_column_name(col_name)
                if col_name in standardized_df.columns or translated in standardized_df.columns:
                    continue
                standardized_df[translated if english else col_name] = default_value

        return standardized_df

    def _resolve_group_id(self, combined_data: dict[str, Any], metadata: dict[str, Any]) -> str:
        """Ensure the summary dataframe includes a populated group_id column.

        Args:
            combined_data: Combined data dictionary
            metadata: Experiment metadata

        Returns:
            str: Resolved group ID
        """
        group_id = combined_data.get("group_id") or metadata.get("group_id")
        if group_id:
            return str(group_id)

        for key in GROUP_ID_FALLBACK_KEYS:
            candidate = combined_data.get(key) or metadata.get(key)
            if candidate:
                return str(candidate)

        log.warning(
            "data_transformer.resolve_group_id.fallback",
            reason="No group_id found in combined_data or metadata; defaulting to 'unassigned'",
            metadata_keys=list(metadata.keys()) if metadata else [],
        )
        return "unassigned"

    @staticmethod
    def translate_column_name(column_name: str) -> str:
        """Translate Portuguese column name to English.

        Args:
            column_name: Column name in Portuguese

        Returns:
            str: Column name in English
        """
        if column_name in COLUMN_MAPPING:
            return COLUMN_MAPPING[column_name]

        for prefix, replacement in DYNAMIC_PREFIX_MAPPINGS:
            if column_name.startswith(prefix):
                suffix = column_name[len(prefix) :]
                return f"{replacement}{suffix}"

        return column_name

    def rename_geotaxis_columns(
        self, df: pd.DataFrame, height_cm: float | None, num_zones: int | None
    ) -> pd.DataFrame:
        """Rename geotaxis zone columns to descriptive names with ranges.

        Args:
            df: DataFrame containing 'geotaxis_zone_X_pct' columns
            height_cm: Total aquarium height in cm
            num_zones: Number of vertical zones

        Returns:
            DataFrame with renamed columns (e.g., 'Fundo (0-5cm)')
        """
        if height_cm is None or num_zones is None or num_zones <= 0 or height_cm <= 0:
            return df

        zone_height = height_cm / num_zones
        rename_map = {}

        # Zone 0 is Bottom, Zone (num_zones-1) is Top
        for i in range(num_zones):
            col_name = f"geotaxis_zone_{i}_pct"
            if col_name not in df.columns:
                continue

            bottom_cm = i * zone_height
            top_cm = (i + 1) * zone_height

            # English like every other exported column header (see
            # DISPLAY_COLUMN_MAPPING): a spreadsheet header that changed with
            # ui.language would give the same analysis a different schema on
            # each machine, breaking the researcher's downstream scripts.
            if i == 0:
                name = "Bottom"
            elif i == num_zones - 1:
                name = "Surface"
            else:
                name = "Middle"
                if num_zones > 3:
                    name = f"Middle {i}"

            new_name = f"{name} ({bottom_cm:.1f}-{top_cm:.1f}cm) [%]"
            rename_map[col_name] = new_name

        if rename_map:
            return df.rename(columns=rename_map)
        return df

    def prepare_for_display(
        self,
        df: pd.DataFrame,
        height_cm: float | None = None,
        num_zones: int | None = None,
    ) -> pd.DataFrame:
        """Prepare DataFrame for human-readable display (Excel/Word).

        Applies column renaming to user-friendly format and processes Geotaxis zone names.

        Args:
            df: Standardized tidy dataframe (internal keys)
            height_cm: Optional aquarium height for Geotaxis ranges
            num_zones: Optional number of Geotaxis zones

        Returns:
            pd.DataFrame: DataFrame with formatted column names
        """
        display_df = df.copy()

        # 1. Apply Geotaxis Renaming if dimensions available
        if height_cm is not None and num_zones is not None and height_cm > 0 and num_zones > 0:
            display_df = self.rename_geotaxis_columns(display_df, height_cm, num_zones)
        else:
            # Fallback for generic Geotaxis renaming (e.g. in Unified Report if dims vary)
            # Find any geotaxis_zone_X_pct columns and rename generically
            # Use 1-indexed zone numbers for user display (Zone 0 internal -> Zone 1 display)
            rename_geo = {}
            for col in display_df.columns:
                if col.startswith("geotaxis_zone_") and col.endswith("_pct"):
                    try:
                        # Extract index
                        parts = col.split("_")
                        idx = int(parts[2])
                        # Zone 0 = bottom, displayed as "Zone 1 - Bottom".
                        # English, and NOT _(): this is an exported column
                        # header, held to the same rule as the sized branch in
                        # rename_geotaxis_columns() above. Leaving this fallback
                        # in Portuguese gave the same analysis two different
                        # schemas depending only on whether aquarium dimensions
                        # happened to be known.
                        if idx == 0:
                            rename_geo[col] = "Geotaxis Zone 1 - Bottom (%)"
                        else:
                            rename_geo[col] = f"Geotaxis Zone {idx + 1} (%)"
                    except (IndexError, ValueError):
                        log.debug(
                            "data_transformer.geotaxis_rename.error",
                            column=col,
                            exc_info=True,
                        )
            if rename_geo:
                display_df = display_df.rename(columns=rename_geo)

        # 2. General Column Mapping
        rename_map = {}
        for col in display_df.columns:
            # Check explicit mapping first
            if col in DISPLAY_COLUMN_MAPPING:
                rename_map[col] = DISPLAY_COLUMN_MAPPING[col]
            else:
                # Handle Dynamic ROI columns (e.g., time_in_ROI1 -> Time In ROI1 (s))
                # Identify prefix matches from DYNAMIC_PREFIX_MAPPINGS logic
                # But DYNAMIC_PREFIX_MAPPINGS maps PT->EN. Here we need EN->Display.
                # We can implement a simple heuristic or a new mapping for EN->Display.
                translated = self._translate_english_to_display(col)
                if translated != col:
                    rename_map[col] = translated

        if rename_map:
            display_df = display_df.rename(columns=rename_map)

        return display_df

    def _translate_english_to_display(self, col_name: str) -> str:
        """Heuristic to translate internal English column to Display English."""
        # ROI specific heuristics matches
        if col_name.startswith("time_in_") and "_s" in col_name:
            # time_in_ROI1_s -> Time in ROI1 (s)
            roi = col_name.replace("time_in_", "").replace("_s", "")
            return f"Time in {roi} (s)"
        if col_name.startswith("time_percentage_in_"):
            roi = col_name.replace("time_percentage_in_", "")
            return f"Time in {roi} (%)"
        if col_name.startswith("entries_in_"):
            roi = col_name.replace("entries_in_", "")
            return f"Entries in {roi}"
        if col_name.startswith("distance_in_") and "_cm" in col_name:
            roi = col_name.replace("distance_in_", "").replace("_cm", "")
            return f"Distance in {roi} (cm)"
        if col_name.startswith("mean_speed_in_") and "_cm_s" in col_name:
            roi = col_name.replace("mean_speed_in_", "").replace("_cm_s", "")
            return f"Mean Speed in {roi} (cm/s)"
        if col_name.startswith("latency_censored_"):
            roi = col_name.replace("latency_censored_", "", 1)
            return f"Latency to {roi} Censored"
        if col_name.startswith("latency_present_at_start_"):
            roi = col_name.replace("latency_present_at_start_", "", 1)
            return f"In {roi} at Window Start"
        if col_name.startswith("latencia_para_") or col_name.startswith("latency_to_"):
            # Handle potential mixed cases or just EN
            roi = col_name.replace("latency_to_", "").replace("_s", "")
            return f"Latency to {roi} (s)"

        visits_match = re.fullmatch(r"barnes_visits_d(\d{2})", col_name)
        if visits_match is not None:
            return _BARNES_VISITS_DISPLAY.format(distance=int(visits_match.group(1)))

        if col_name.startswith("geotaxis_zone_") and "_pct" in col_name:
            # Extract index
            try:
                parts = col_name.split("_")
                idx = int(parts[2])
                return f"Geotaxis Zone {idx + 1} (%)"
            except (IndexError, ValueError):
                log.debug(
                    "data_transformer.format_column.geo_error",
                    col_name=col_name,
                    exc_info=True,
                )

        return col_name

    def standardize_tidy_dataframe(self, df: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        """Standardize tidy dataframe with English column names and validated schema.

        Args:
            df: Tidy dataframe to standardize
            metadata: Experiment metadata for fallback values

        Returns:
            pd.DataFrame: Standardized dataframe with validated schema

        Raises:
            ValueError: If required columns are missing after standardization
        """
        standardized_df = df.copy()

        # Translate column names
        rename_map = {}
        for column in standardized_df.columns:
            translated = self.translate_column_name(column)
            if translated != column:
                rename_map[column] = translated

        if rename_map:
            standardized_df = standardized_df.rename(columns=rename_map)

        # Ensure experiment_id exists
        if "experiment_id" not in standardized_df.columns:
            experiment_id = (
                metadata.get("experiment_id")
                or metadata.get("video_name")
                or metadata.get("experiment_name")
                or metadata.get("name")
            )
            standardized_df["experiment_id"] = experiment_id or "unknown"

        fallback_experiment_id = (
            metadata.get("experiment_id")
            or metadata.get("video_name")
            or metadata.get("experiment_name")
            or metadata.get("name")
            or "unknown"
        )

        standardized_df["experiment_id"] = standardized_df["experiment_id"].fillna(
            fallback_experiment_id
        )
        standardized_df["experiment_id"] = standardized_df["experiment_id"].astype(str)
        unknown_mask = (
            standardized_df["experiment_id"]
            .str.strip()
            .str.lower()
            .isin({"", "unknown", "desconhecido", "none", "nan"})
        )
        if unknown_mask.any():
            standardized_df.loc[unknown_mask, "experiment_id"] = str(fallback_experiment_id)

        # Ensure group_id exists
        if "group_id" not in standardized_df.columns:
            standardized_df["group_id"] = self._resolve_group_id(
                standardized_df.iloc[0].to_dict(), metadata
            )

        standardized_df["group_id"] = standardized_df["group_id"].fillna("unassigned").astype(str)

        # Validate schema
        self.validate_schema(standardized_df)
        return standardized_df

    @staticmethod
    def validate_schema(df: pd.DataFrame):
        """Validate that dataframe has all required columns.

        Args:
            df: DataFrame to validate

        Raises:
            ValueError: If required columns are missing
        """
        missing_columns = [col for col in REQUIRED_COLUMNS if col not in df.columns]
        if missing_columns:
            raise ValueError(
                "Reporter summary is missing required columns: "
                + ", ".join(sorted(missing_columns))
            )

    @staticmethod
    def warp_trajectory_if_needed(
        trajectory_df: pd.DataFrame, calibration, force: bool = False
    ) -> pd.DataFrame:
        """Warp bounding boxes into the calibrated space when raw points slip through.

        Some runs saved detections using the original video reference instead of the
        warped view. Metrics then break because coordinates no longer align with the
        arena and ROI polygons.

        We detect the mismatch when any bbox coordinate exceeds the expected warped
        dimensions. In that case we transform every bbox with the calibration
        homography so downstream analysis always operates in the calibrated frame.

        Args:
            trajectory_df: Trajectory DataFrame with bbox coordinates
            calibration: Calibration object with homography_matrix
            force: If True, bypass the dimension heuristic and force warping.

        Returns:
            pd.DataFrame: Warped trajectory DataFrame if needed, otherwise original
        """
        homography = getattr(calibration, "homography_matrix", None)
        if calibration is None or homography is None:
            return trajectory_df

        expected_width, expected_height = calibration.target_dims_px
        if not expected_width or not expected_height:
            return trajectory_df

        required_columns = {"x1", "y1", "x2", "y2"}
        if not required_columns.issubset(trajectory_df.columns):
            return trajectory_df

        tolerance = 2.0

        def _max_safe(series_name: str) -> float:
            if series_name not in trajectory_df.columns:
                return float("-inf")
            series = trajectory_df[series_name]
            if series.empty:
                return float("-inf")
            return float(series.max(skipna=True))

        max_x = max(_max_safe(col) for col in ("x1", "x2", "x_center_px"))
        max_y = max(_max_safe(col) for col in ("y1", "y2", "y_center_px"))

        # If not forced, check dimensions
        if not force:
            if max_x <= expected_width + tolerance and max_y <= expected_height + tolerance:
                return trajectory_df

        warped_df = trajectory_df.copy()

        # Extract bbox coordinates to NumPy arrays for efficient iteration
        x1_values = warped_df["x1"].to_numpy(copy=True)
        y1_values = warped_df["y1"].to_numpy(copy=True)
        x2_values = warped_df["x2"].to_numpy(copy=True)
        y2_values = warped_df["y2"].to_numpy(copy=True)

        # Performance Note: Row-by-row iteration with calibration.transform_bbox()
        # This is necessary because calibration.transform_bbox() applies homography
        # transformations that cannot be easily vectorized without modifying the
        # calibration interface. Typical trajectory sizes (100-10000 detections)
        # complete in <1 second even with row-by-row processing.
        #
        # Future optimization: If calibration.transform_bbox() is refactored to
        # accept NumPy arrays, this could be vectorized for significant speedup.
        for i, (x1, y1, x2, y2) in enumerate(
            zip(x1_values, y1_values, x2_values, y2_values, strict=False)
        ):
            if any(pd.isna(v) for v in (x1, y1, x2, y2)):
                continue

            x1_w, y1_w, x2_w, y2_w = calibration.transform_bbox(x1, y1, x2, y2)
            x1_values[i] = x1_w
            y1_values[i] = y1_w
            x2_values[i] = x2_w
            y2_values[i] = y2_w

        warped_df["x1"] = x1_values
        warped_df["y1"] = y1_values
        warped_df["x2"] = x2_values
        warped_df["y2"] = y2_values

        # Recompute derived centers after the warp
        warped_df["x_center_px"] = warped_df[["x1", "x2"]].mean(axis=1)
        warped_df["y_center_px"] = warped_df[["y1", "y2"]].mean(axis=1)

        # Drop any stale cm columns - they will be recomputed by the analyzer
        for col in ("x_cm", "y_cm"):
            if col in warped_df.columns:
                warped_df.drop(columns=col, inplace=True)

        return warped_df
