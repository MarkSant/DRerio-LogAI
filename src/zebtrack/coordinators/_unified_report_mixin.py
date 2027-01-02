"""Unified report generation mixin for ReportGenerationCoordinator.

Phase 4 size reduction: Extracted from ReportGenerationCoordinator to keep
the main coordinator under 800 lines.

This mixin provides:
- Unified report generation (multi-video aggregation)
- Schema alignment and DataFrame concatenation
- Report cleanup and export (Parquet, Excel, Word)
- Run manifest persistence
"""

from __future__ import annotations

import json
import os
import re
import warnings
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd
import structlog

from zebtrack.analysis.analysis_window_service import InvalidWindowSpecError, resolve_window_spec
from zebtrack.analysis.summary_window import summary_window_outdated
from zebtrack.analysis.summary_zones import SUMMARY_ZONES_KEY
from zebtrack.core.project.zone_manager import ZoneManager
from zebtrack.core.services.trial_policy import (
    SUPERSEDED_COLUMN,
    TRIAL_COLUMN,
    latest_per_cell,
    resolve_entry_trial,
    trials_enabled,
)
from zebtrack.i18n import _
from zebtrack.ui import payloads
from zebtrack.ui.event_bus_v2 import UIEvents

if TYPE_CHECKING:
    from zebtrack.core.project.project_manager import ProjectManager
    from zebtrack.settings import Settings
    from zebtrack.ui.event_bus_v2 import EventBusV2

log = structlog.get_logger()

#: Columns that identify a row, in the order they lead the unified table.
#: ``group`` is replaced by ``group_id`` before alignment; it stays here for a
#: frame that never went through ``_enrich_unified_report_metadata``. ``trial``
#: exists only in a project with trials (CONTRACTS §5.1), right after ``day``.
_IDENTITY_LEAD = (
    "group_id",
    "group",
    "subject",
    "day",
    TRIAL_COLUMN,
    "experiment_id",
    SUPERSEDED_COLUMN,
    "aquarium_id",
    "is_multi_aquarium",
)

#: Numeric columns that label a row rather than measure it: never averaged in
#: ``Descriptive Stats``.
_NON_METRIC_COLUMNS = frozenset(
    {
        "day",
        TRIAL_COLUMN,
        "subject",
        "subject_id",
        "aquarium_id",
        "camera_index",
        "num_aquariums",
        "animals_per_aquarium",
        "is_multi_aquarium",
    }
)


# ``Day01`` / ``Day_1`` / ``day 1``: the English spellings ``normalize_day`` does
# not peel (``ProjectWorkflowService._extract_day`` stores ``Day01``).
_ENGLISH_DAY = re.compile(r"^\s*day[\s_-]*(\d+)\s*$", re.IGNORECASE)

# What the enrichment writes for a video without a day.
_MISSING_DAY = "N/A"

# Entry / aquarium-output key a pixel-unit summary leaves behind
# (``report_generation_coordinator.record_summary_units``, INVENTORY B2).
SUMMARY_UNITS_KEY = "summary_distance_units"


def _summary_on_disk(target: dict) -> bool:
    """``target`` (an aquarium output) registers a summary file that exists."""
    summary = (target.get("parquet_files") or {}).get("summary")
    return bool(summary) and os.path.exists(str(summary))


def unified_day(value: Any) -> Any:
    """One day, one value: ``1``, ``"1"``, ``"Dia_01"``, ``"D1"`` and ``"Day01"`` are day 1.

    Live sessions store ``"Dia_1"`` and pre-recorded videos ``1``; the unified
    table carried both, and ``Descriptive Stats`` split one day into two rows
    (INVENTORY B5). A label that is not a day number is kept as written.
    """
    from zebtrack.core.services.session_duration_resolver import normalize_day

    if value is None or (isinstance(value, float) and value != value):
        return value
    english = _ENGLISH_DAY.match(str(value))
    if english:
        return int(english.group(1))
    normalized = normalize_day(value)
    if normalized.startswith("Dia_") and normalized[4:].isdigit():
        return int(normalized[4:])
    return value


def _homogeneous_day(df: pd.DataFrame) -> pd.DataFrame:
    """Give the ``day`` column ONE type, so every exporter accepts it.

    The enrichment writes a day number, a text label or ``"N/A"``. A column
    holding ``1`` and ``"N/A"`` is refused by parquet, as ArrowInvalid or, in the
    other order, ArrowTypeError, a ``TypeError`` that took the whole unified
    report down. When every present day is a number the column is a nullable
    integer (``<NA>`` for a missing day); otherwise every day is text, a missing
    one ``"N/A"``.
    """
    if "day" not in df.columns or df.empty:
        return df
    days = [unified_day(v) for v in df["day"]]
    missing = [v is None or v == _MISSING_DAY or v == "" or pd.isna(v) for v in days]
    present = [d for d, gone in zip(days, missing, strict=True) if not gone]
    df = df.copy()
    if all(isinstance(d, int) and not isinstance(d, bool) for d in present):
        df["day"] = pd.array(
            [pd.NA if gone else d for d, gone in zip(days, missing, strict=True)],
            dtype="Int64",
        )
    else:
        df["day"] = [
            _MISSING_DAY if gone else str(d) for d, gone in zip(days, missing, strict=True)
        ]
    return df


def _lead_with_identity(columns: list[str]) -> list[str]:
    """``columns`` with the identity columns first, the rest in their order."""
    lead = [c for c in _IDENTITY_LEAD if c in columns]
    return lead + [c for c in columns if c not in lead]


def _aquarium_sort_key(aq_id: object) -> tuple[int, int, str]:
    """Order of a ``multi_aquarium_outputs`` key: numeric ids by value, anything else after."""
    try:
        return (0, int(str(aq_id)), "")
    except ValueError:
        return (1, 0, str(aq_id))


# The key of a multi-aquarium summary's own trial cell, read only by the selection.
_CELL_KEY = "_trial_cell"


class UnifiedReportMixin:
    """Mixin providing unified report generation.

    Must be composed with a coordinator that satisfies
    ``UnifiedReportHost``.

    Host-provided attributes (declared for mypy, set by coordinator __init__):
    """

    # Declare host-provided attributes for mypy (set by coordinator __init__)
    project_manager: ProjectManager
    settings: Settings
    event_bus: EventBusV2 | None

    # Host-provided methods (declared for mypy, implemented by coordinator)
    _publish_event: Any  # (event: Any, data: Any) -> None
    _is_batch_processing: Any  # () -> bool
    _enrich_unified_report_metadata: Any  # (df, meta, entry) -> pd.DataFrame

    def generate_unified_report(
        self,
        video_paths: list[str] | None = None,
        *,
        replace_existing: bool = False,
        report_scope: str = "all",
    ) -> None:
        """Generate a unified report aggregating data from multiple videos."""
        if not video_paths:
            return

        # O mesmo vídeo listado duas vezes é seleção redundante, não anomalia:
        # remove aqui em silêncio para que o aviso de colisão de sumário fique
        # reservado a vídeos DIFERENTES que resolvem para o mesmo arquivo.
        seen_paths: set[str] = set()
        deduped_paths: list[str] = []
        for candidate in video_paths:
            key = os.path.normcase(os.path.abspath(str(candidate)))
            if key in seen_paths:
                continue
            seen_paths.add(key)
            deduped_paths.append(candidate)
        video_paths = deduped_paths

        scope = "selected" if report_scope == "selected" else "all"
        log.info(
            "workflow.unified_report.start",
            count=len(video_paths),
            scope=scope,
            replace_existing=replace_existing,
        )
        self._publish_event(
            UIEvents.UI_SET_STATUS,
            payloads.StatusPayload(message=_("Generating the unified report...")),
        )

        project_path = self.project_manager.project_path
        if not project_path:
            return
        project_data = getattr(self.project_manager, "project_data", None)
        project_data = project_data if isinstance(project_data, dict) else None

        # Cada escopo grava em sua própria subpasta para não colidir: gerar o
        # relatório total não apaga mais os parciais (selecionados) e vice-versa.
        scope_dir = "selecionados" if scope == "selected" else "total"
        unified_dir = Path(project_path) / "unified_reports" / scope_dir
        unified_dir.mkdir(parents=True, exist_ok=True)

        if replace_existing:
            self._cleanup_unified_reports(unified_dir)

        # Garante um sumário resolvível em disco para cada vídeo selecionado,
        # regenerando a partir da trajetória quando necessário. Corrige o erro de
        # "sumário não encontrado" quando o caminho salvo está defasado (projeto
        # sincronizado via OneDrive entre máquinas) ou os sumários nunca foram
        # exportados, mas a trajetória 3_CoordMovimento existe em disco.
        missing_ids = self._ensure_unified_summaries(video_paths)

        dfs: list[pd.DataFrame] = []
        roi_colors_map: dict = {}
        # Normalized summary path -> label of the video that claimed it first. Two
        # videos resolving to the same summary file means their results directories
        # collided on disk, so one animal's data is standing in for another's; the
        # second read is refused and reported instead of quietly doubling a row.
        seen_summaries: dict[str, str] = {}
        collided_summaries: list[str] = []
        # Multi-aquarium rows with no group of their own (shown as N/A).
        undesigned_aquariums: list[str] = []
        # Videos whose summary is in pixels: no tank size (INVENTORY B2).
        pixel_unit_videos: list[str] = []
        # Videos whose summary exists but could not be read: missing from the report.
        unreadable_summaries: list[str] = []
        # Videos whose rows were measured with another window or settings and could not
        # be recomputed.
        outdated_summaries: list[str] = []

        # Trials projects only: one video per (group, day, subject, trial) cell, the
        # most recent (``trial_policy.latest_per_cell``), chosen AFTER the summaries
        # are read and only among the videos that produced rows: a newer video with
        # no summary (or a summary another video claimed) never removes an analysed
        # one. A replaced video stays in the Data sheet, its ``superseded_by``
        # naming the video kept, and is left out of every statistic; nothing of
        # this exists without trials.
        found = [(path, self.project_manager.find_video_entry(path=path)) for path in video_paths]
        with_trials = trials_enabled(project_data)
        # Each cell candidate (a video, or one aquarium of it) that produced rows ->
        # the indexes of its rows in ``dfs``.
        produced: dict[int, tuple[dict[str, Any], list[int]]] = {}

        for path, entry in found:
            if not entry:
                continue
            self._collect_roi_colors_into(path, roi_colors_map)

            entries_to_process = self._unified_process_entries(
                path,
                entry,
                project_data,
                with_trials=with_trials,
                undesigned_aquariums=undesigned_aquariums,
            )
            rows_before = len(dfs)
            for process_entry in entries_to_process:
                before = len(dfs)
                self._append_entry_summaries(
                    [process_entry],
                    path,
                    dfs,
                    seen_summaries=seen_summaries,
                    collided=collided_summaries,
                    pixel_units=pixel_unit_videos,
                    unreadable=unreadable_summaries,
                )
                if len(dfs) > before:
                    # One candidate per aquarium; a single-aquarium video is its own.
                    cell = process_entry.get(_CELL_KEY, entry)
                    produced.setdefault(id(cell), (cell, []))[1].append(before)
            if len(dfs) > rows_before and self._summary_outdated(entry):
                label = entry.get("experiment_id") or os.path.splitext(os.path.basename(path))[0]
                outdated_summaries.append(f"{label} ({path})")

        superseded = self._mark_superseded_rows(list(produced.values()), dfs, project_data)
        # An unreadable summary leaves its animal out exactly like a missing one: it
        # is said in the same warning, never only in the log.
        missing_ids = [*missing_ids, *unreadable_summaries]

        if not dfs:
            if missing_ids:
                detail = ", ".join(missing_ids[:10])
                extra = "" if len(missing_ids) <= 10 else f" (+{len(missing_ids) - 10})"
                message = _(
                    "No summary/trajectory for: {detail}{extra}.\n\n"
                    "Generate the trajectories of those videos before creating the "
                    "report."
                ).format(detail=detail, extra=extra)
            else:
                message = _("Could not find summaries for the selected videos.")
            self._publish_event(
                UIEvents.UI_SHOW_WARNING,
                payloads.MessagePayload(title=_("Insufficient data"), message=message),
            )
            return

        if missing_ids:
            self._warn_missing_summaries(missing_ids, len(dfs))

        if outdated_summaries:
            self._warn_outdated_summaries(outdated_summaries)

        if collided_summaries:
            # Silenciar isto é o que transforma "faltam animais" num relatório que
            # parece completo: o n do grupo cai pela metade sem nenhum aviso.
            detail = "\n".join(f"- {pair}" for pair in collided_summaries[:10])
            extra = "" if len(collided_summaries) <= 10 else f"\n(+{len(collided_summaries) - 10})"
            self._publish_event(
                UIEvents.UI_SHOW_WARNING,
                payloads.MessagePayload(
                    title=_("Animals sharing the same summary"),
                    message=_(
                        "These videos resolved to the SAME summary file, so only the "
                        "first of each pair is in the report:\n\n{detail}{extra}\n\n"
                        "Re-generate the analysis of those videos so each one writes "
                        "its own summary."
                    ).format(detail=detail, extra=extra),
                ),
            )

        if undesigned_aquariums:
            # Each aquarium's group comes from its zones; one without it would
            # otherwise sit in the report as "N/A" and pool with nothing.
            log.warning(
                "workflow.unified_report.aquarium_without_group",
                aquariums=undesigned_aquariums,
            )
            detail = "\n".join(f"- {label}" for label in undesigned_aquariums[:10])
            extra = (
                "" if len(undesigned_aquariums) <= 10 else f"\n(+{len(undesigned_aquariums) - 10})"
            )
            self._publish_event(
                UIEvents.UI_SHOW_WARNING,
                payloads.MessagePayload(
                    title=_("Aquariums without a group"),
                    message=_(
                        "These aquariums have no group or subject assigned, so the "
                        "report lists them as N/A:\n\n{detail}{extra}\n\n"
                        "Assign each aquarium's group and subject in the Zone Configuration tab "
                        "and generate the report again."
                    ).format(detail=detail, extra=extra),
                ),
            )

        caveats = self._pixel_unit_caveats(pixel_unit_videos, len(dfs))
        self._warn_superseded(superseded)

        try:
            final_df, schema_mismatch, all_columns = self._align_and_concatenate_unified_dfs(dfs)
            self._warn_barnes_metrics_versions(final_df)
            self._export_unified_reports(
                final_df,
                unified_dir,
                roi_colors_map,
                schema_mismatch,
                all_columns,
                report_scope=scope,
                caveats=caveats,
                superseded=superseded,
            )
        # except Exception justified: DataFrame alignment + multi-format export
        except Exception as e:
            log.error("workflow.unified_report.failed", error=str(e), exc_info=True)
            self._publish_event(
                UIEvents.UI_SHOW_ERROR,
                payloads.MessagePayload(title=_("Report Error"), message=f"{e}"),
            )
        finally:
            self._publish_event(UIEvents.UI_SET_STATUS, payloads.StatusPayload(message=_("Ready.")))
            self._publish_event(
                UIEvents.UI_REFRESH_PROJECT_VIEWS,
                payloads.ProjectViewsRefreshRequestedPayload(),
            )

    # ------------------------------------------------------------------
    # Summary resolution / regeneration
    # ------------------------------------------------------------------

    # Host-provided method (implemented by ReportGenerationCoordinator)
    generate_parquet_summaries: Any  # (entries: list[dict]) -> None
    _tank_size_cm: Any  # (calib: dict | None, metadata: dict | None) -> tuple | None
    _summary_space_outdated: Any  # (entry: dict, path: Path | str) -> bool

    def _video_zone_sets(self, path: Path | str) -> list[Any]:
        """Every zone set of a video: one per aquarium, or the single one.

        ``get_zone_data`` is the aquarium-0 compatibility shim (see CLAUDE.md,
        "Multi-Aquarium"): reading ROIs through it alone dropped every ROI that
        exists only in another aquarium from the unified report (audit A4-01).
        """
        from zebtrack.core.detection import MultiAquariumZoneData

        multi = self.project_manager.get_multi_aquarium_zone_data(path)
        if isinstance(multi, MultiAquariumZoneData) and multi.aquariums:
            return list(multi.aquariums)
        zone_data = self.project_manager.get_zone_data(video_path=path)
        return [zone_data] if zone_data else []

    def _collect_roi_colors_into(self, path: Path | str, roi_colors_map: dict) -> None:
        """Acumula cores de ROI (nome → cor) das zonas do vídeo, sem sobrescrever."""
        try:
            for zone_data in self._video_zone_sets(path):
                if not (zone_data.roi_names and zone_data.roi_colors):
                    continue
                for roi_name, color in zip(zone_data.roi_names, zone_data.roi_colors, strict=True):
                    roi_colors_map.setdefault(roi_name, color)
        except (OSError, KeyError, ValueError) as e:
            log.debug("workflow.unified_report.color_collection_failed", path=path, error=str(e))

    def _unified_process_entries(
        self,
        path: Path | str,
        entry: dict[str, Any],
        project_data: dict[str, Any] | None,
        *,
        with_trials: bool,
        undesigned_aquariums: list[str],
    ) -> list[dict[str, Any]]:
        """The summaries one video contributes: itself, or one per aquarium.

        Each carries the metadata its rows are enriched with. In a trials project
        that includes an empty ``superseded_by``, which ``_mark_superseded_rows``
        fills in once the most recent video of each cell is known.
        """
        # Handle multi-aquarium entries
        multi_outputs = entry.get("multi_aquarium_outputs")
        entries_to_process: list[dict[str, Any]] = []
        # The video's trial, shared by all its aquariums; None without trials,
        # and then no ``trial`` key anywhere (CONTRACTS §5.1).
        trial = resolve_entry_trial(entry, project_data)

        if multi_outputs:
            exp_id = entry.get("experiment_id") or os.path.splitext(os.path.basename(path))[0]
            fresh_meta = self.project_manager.get_metadata_for_experiment(exp_id, video_path=path)
            # By aquarium number, never by insertion: aquariums processed in
            # parallel register in the order they FINISH, which made the unified
            # table's rows change order from one run to the next.
            for aq_id, out_info in sorted(
                multi_outputs.items(), key=lambda item: _aquarium_sort_key(item[0])
            ):
                aquarium_label = f"{os.path.splitext(os.path.basename(path))[0]}_aq{int(aq_id) + 1}"
                # The video's metadata is the FIRST aquarium's design (the zone
                # assignment copies it there), so only aquarium 1 may fall back
                # on it. Any other aquarium without a design of its own used to
                # borrow aquarium 1's group and subject in silence.
                video_design = fresh_meta if int(aq_id) == 0 else {}
                group = out_info.get("group") or video_design.get("group")
                subject = out_info.get("subject_id") or video_design.get("subject")
                if not group:
                    undesigned_aquariums.append(aquarium_label)
                day = out_info.get("day") or fresh_meta.get("day")
                entries_to_process.append(
                    {
                        "parquet_files": out_info.get("parquet_files", {}),
                        "metadata": {
                            "group": group,
                            "group_id": group or video_design.get("group_id"),
                            "subject": subject,
                            "day": day,
                            "experiment_id": aquarium_label,
                            "aquarium_id": int(aq_id) + 1,
                            **({} if trial is None else {TRIAL_COLUMN: trial}),
                            **({SUPERSEDED_COLUMN: ""} if with_trials else {}),
                        },
                        "is_multi": True,
                        "distance_units": out_info.get(SUMMARY_UNITS_KEY),
                        # Each aquarium is its own (group, day, subject, trial) cell:
                        # its animal, recorded at the video's time. The video's
                        # top-level design is aquarium 1's and speaks for no other.
                        _CELL_KEY: {
                            "path": entry.get("path") or str(path),
                            "metadata": {
                                "group": group,
                                "subject": subject,
                                "day": day,
                                **({} if trial is None else {TRIAL_COLUMN: trial}),
                            },
                        },
                    }
                )
        else:
            exp_id = entry.get("experiment_id") or os.path.splitext(os.path.basename(path))[0]
            fresh_meta = dict(
                self.project_manager.get_metadata_for_experiment(exp_id, video_path=path) or {}
            )
            # The id SHOWN in the report: a live session keeps the
            # coordinator's ``day{d}_{g}_{s}`` in its metadata, and the
            # report used to show the folder name ``live_<ts>`` (B4).
            # ``exp_id`` stays the stem: it names the files on disk.
            shown_id = (entry.get("metadata") or {}).get("experiment_id")
            if shown_id and not fresh_meta.get("experiment_id"):
                fresh_meta["experiment_id"] = shown_id
            if trial is not None:
                fresh_meta[TRIAL_COLUMN] = trial
            if with_trials:
                fresh_meta[SUPERSEDED_COLUMN] = ""
            entries_to_process.append(
                {
                    "parquet_files": entry.get("parquet_files", {}),
                    "metadata": fresh_meta,
                    "experiment_id": exp_id,
                    "is_multi": False,
                    "distance_units": entry.get(SUMMARY_UNITS_KEY),
                }
            )
        return entries_to_process

    def _warn_missing_summaries(self, missing_ids: list[str], included: int) -> None:
        """Tell the user which registered videos have no rows in a partial report."""
        log.warning(
            "workflow.unified_report.partial_missing",
            missing=missing_ids,
            included=included,
        )
        # The report is partial: an animal missing from it must never look
        # like an animal that was not recorded.
        detail = "\n".join(f"- {label}" for label in missing_ids[:10])
        extra = "" if len(missing_ids) <= 10 else f"\n(+{len(missing_ids) - 10})"
        self._publish_event(
            UIEvents.UI_SHOW_WARNING,
            payloads.MessagePayload(
                title=_("Videos left out of the report"),
                message=_(
                    "The report has {included} summaries. These videos have no summary "
                    "or trajectory, so they are not in it:\n\n{detail}{extra}\n\n"
                    "Generate their trajectories and create the report again to "
                    "include them."
                ).format(included=included, detail=detail, extra=extra),
            ),
        )

    def _warn_outdated_summaries(self, outdated: list[str]) -> None:
        """Tell the user which rows still hold the values of an old window, drawing or setting.

        The recomputation failed and the old file is still on disk, so the report reads
        it: its numbers look like the others and are not comparable with them.
        """
        log.warning("workflow.unified_report.summary_window_still_outdated", videos=outdated)
        detail = "\n".join(f"- {label}" for label in outdated[:10])
        extra = "" if len(outdated) <= 10 else f"\n(+{len(outdated) - 10})"
        self._publish_event(
            UIEvents.UI_SHOW_WARNING,
            payloads.MessagePayload(
                title=_("Summaries with old values"),
                message=_(
                    "The analysis window, the arena, the ROIs or the settings changed, but "
                    "the summaries of these videos could not be recomputed. The report has "
                    "their old values, which cannot be compared with the others:\n\n"
                    "{detail}{extra}\n\n"
                    "Check that their trajectories are still on disk and create the "
                    "report again."
                ).format(detail=detail, extra=extra),
            ),
        )

    @staticmethod
    def _mark_superseded_rows(
        produced: list[tuple[dict[str, Any], list[int]]],
        dfs: list[pd.DataFrame],
        project_data: dict[str, Any] | None,
    ) -> list[Any]:
        """Keep the most recent video of each cell among those that produced rows.

        ``produced`` pairs each video with the indexes of its rows in ``dfs``. The
        rows of a replaced video get ``superseded_by`` = the kept video's file name
        (the column is already there, empty, in a trials project). Returns the
        ``SupersededVideo`` list; ``[]`` without trials.
        """
        candidates = [candidate for candidate, _rows in produced]
        kept, superseded = latest_per_cell(candidates, project_data)
        if not superseded:
            return []
        kept_ids = {id(candidate) for candidate in kept}
        replaced = [rows for candidate, rows in produced if id(candidate) not in kept_ids]
        # Both lists follow ``produced``'s order, one item per replaced candidate.
        for rows, video in zip(replaced, superseded, strict=True):
            for index in rows:
                dfs[index] = dfs[index].assign(**{SUPERSEDED_COLUMN: Path(video.kept_path).name})
        return superseded

    def _warn_superseded(self, superseded: list[Any]) -> None:
        """Tell the user which videos a more recent one replaced (trials projects)."""
        if not superseded:
            return
        from zebtrack.analysis.reporters.trial_aggregates import superseded_lines

        lines = superseded_lines(superseded)
        detail = "\n".join(f"- {line}" for line in lines[:10])
        extra = "" if len(lines) <= 10 else f"\n(+{len(lines) - 10})"
        self._publish_event(
            UIEvents.UI_SHOW_WARNING,
            payloads.MessagePayload(
                title=_("Trials recorded more than once"),
                message=_(
                    "Each of these trials has more than one video. The report uses only "
                    "the most recent one; the others stay in the Data sheet, marked in "
                    "'superseded_by', and enter no statistic:\n\n{detail}{extra}"
                ).format(detail=detail, extra=extra),
            ),
        )

    def _warn_barnes_metrics_versions(self, final_df: pd.DataFrame) -> None:
        """Tell the user when the report pools Barnes trials measured differently.

        Trials of an older metrics version (1, from 8.1, or 2, without the entry at a
        recording cut), or trials of different visit rules (TASK-089 S8). The Barnes
        section of the ``.docx`` and the ``barnes_notes`` sheet carry the same notes; a
        generic project, or a Barnes one measured with one version and one rule, gets
        nothing.
        """
        from zebtrack.analysis.reporters.barnes_aggregates import (
            barnes_unavailable_text,
            metrics_version_note,
            visit_rule_note,
        )

        try:
            version = metrics_version_note(final_df)
            rule = visit_rule_note(final_df)
        # except Exception justified: a Barnes-only reading must never cost the
        # generic report; the failure is logged and said in place of the note.
        except Exception as error:
            log.error("workflow.unified_report.barnes_note_failed", error=str(error), exc_info=True)
            title = _("Barnes Section Unavailable")
            note = barnes_unavailable_text(error)
        else:
            if version is None and rule is None:
                return
            if rule is None:
                title = _("Barnes metrics of an older version")
            elif version is None:
                title = _("Barnes trials of different visit rules")
            else:
                title = _("Barnes trials measured differently")
            note = "\n\n".join(text for text in (version, rule) if text is not None)
        self._publish_event(
            UIEvents.UI_SHOW_WARNING,
            payloads.MessagePayload(title=title, message=note),
        )

    def _pixel_unit_caveats(self, pixel_unit_videos: list[str], total: int) -> list[str]:
        """Warn about pixel-unit summaries now, and return the report's caveat.

        A summary without a tank size keeps its values in PIXELS under the ``*_cm``
        names (INVENTORY B2). The user is told which videos, and the Word report
        carries the same caveat; when cm and px summaries share the report, it
        also says that their values, and the Descriptive Stats averages, mix
        units.
        """
        if not pixel_unit_videos:
            return []
        log.warning(
            "workflow.unified_report.pixel_unit_summaries",
            videos=pixel_unit_videos,
            total=total,
        )
        detail = "\n".join(f"- {label}" for label in pixel_unit_videos[:10])
        extra = "" if len(pixel_unit_videos) <= 10 else f"\n(+{len(pixel_unit_videos) - 10})"
        self._publish_event(
            UIEvents.UI_SHOW_WARNING,
            payloads.MessagePayload(
                title=_("Distances in pixels"),
                message=_(
                    "These videos have no tank size (in the project calibration or in "
                    "the video's metadata), so their distances and speeds are in "
                    "PIXELS, not cm:\n\n{detail}{extra}\n\nSet the tank size and "
                    "generate the report again to have them in cm."
                ).format(detail=detail, extra=extra),
            ),
        )
        caveats = [
            _(
                "WARNING — the distances and speeds of these videos are in PIXELS, "
                "not cm, because no tank size was set for them: {videos}."
            ).format(videos=", ".join(pixel_unit_videos))
        ]
        if len(pixel_unit_videos) < total:
            caveats.append(
                _(
                    "This report mixes them with calibrated videos: their values are "
                    "not comparable, and Descriptive Stats averages both units together."
                )
            )
        return caveats

    def _append_entry_summaries(
        self,
        entries_to_process: list[dict],
        path: Path | str,
        dfs: list,
        *,
        seen_summaries: dict[str, str] | None = None,
        collided: list[str] | None = None,
        pixel_units: list[str] | None = None,
        unreadable: list[str] | None = None,
    ) -> None:
        """Lê o sumário de cada process_entry (com fallback em disco) e acumula em ``dfs``.

        ``pixel_units`` collects the label of every summary that is in pixels;
        ``unreadable`` the video of every summary that exists but could not be read
        (it is left out of the report, so the caller must say so).

        ``seen_summaries`` mapeia caminho normalizado -> rótulo do primeiro vídeo que
        o reivindicou. Um caminho repetido indica que dois vídeos compartilham a mesma
        pasta de resultados: o segundo é recusado (senão a linha do primeiro animal
        entraria duas vezes, no lugar do segundo) e o par vai para ``collided``.
        """
        for process_entry in entries_to_process:
            summary_path = process_entry.get("parquet_files", {}).get("summary")
            entry_meta = process_entry.get("metadata", {})

            # Caminho registrado pode estar defasado (sync OneDrive) ou apontar para
            # um local inexistente (re-resolução de saídas em sessões live). Resolve
            # no disco antes de desistir.
            fallback_id = (
                process_entry.get("experiment_id") or os.path.splitext(os.path.basename(path))[0]
            )
            if not (summary_path and os.path.exists(summary_path)):
                summary_path = self._summary_candidate_on_disk(fallback_id, path)

            if not (summary_path and os.path.exists(summary_path)):
                continue

            if seen_summaries is not None:
                label = str(
                    entry_meta.get("experiment_id")
                    or process_entry.get("experiment_id")
                    or fallback_id
                )
                key = os.path.normcase(os.path.abspath(str(summary_path)))
                owner = seen_summaries.get(key)
                if owner is not None:
                    log.warning(
                        "workflow.unified_report.summary_path_collision",
                        summary=str(summary_path),
                        claimed_by=owner,
                        also_claimed_by=label,
                    )
                    if collided is not None:
                        collided.append(f"{owner} / {label}")
                    continue
                seen_summaries[key] = label

            try:
                df = pd.read_parquet(summary_path)
                if entry_meta:
                    df = self._enrich_unified_report_metadata(df, entry_meta, process_entry)
                dfs.append(df)
                if pixel_units is not None and process_entry.get("distance_units") == "px":
                    pixel_units.append(
                        str(
                            entry_meta.get("experiment_id")
                            or process_entry.get("experiment_id")
                            or fallback_id
                        )
                    )
            except (OSError, ValueError) as e:
                log.warning("workflow.unified_report.read_failed", file=summary_path, error=str(e))
                if unreadable is not None:
                    label = str(
                        entry_meta.get("experiment_id")
                        or process_entry.get("experiment_id")
                        or fallback_id
                    )
                    unreadable.append(
                        _("{video} ({path}: its summary could not be read)").format(
                            video=label, path=path
                        )
                    )

    def _ensure_unified_summaries(self, video_paths: list[str]) -> list[str]:
        """Garante sumários resolvíveis em disco para os vídeos do relatório.

        Para cada vídeo: usa o caminho salvo se existir; senão procura o
        ``{exp_id}_summary.parquet`` na pasta de resultados (reparando caminhos
        absolutos defasados); se ainda faltar mas houver trajetória, regenera o
        sumário via ``generate_parquet_summaries`` — a mesma infra do relatório
        por-vídeo, que já tem fallback em disco para a trajetória.

        A summary written in PIXELS (no tank size then, INVENTORY B2) is also
        regenerated once a tank size resolves for it: the pixel-unit warning tells
        the user to set the tank size and generate the report again, and reusing
        the summary on disk would bring the warning back.

        So is a summary computed in another space than ``summary_space`` picks now
        (``_summary_space_outdated``): one written with the four-corner homography
        for a round arena, before that rule existed, disagrees with the individual
        report on the same trial (VALIDATION.md §7.6).

        And so is a summary computed with another analysis window than the one the
        project holds now (``_summary_window_outdated``): once the researcher saves
        a new window, every summary on disk still measures the old one.

        The same goes for the arena and the ROIs: a video redrawn after its summary
        (``_summary_zones_outdated``) is measured again on the new drawing.

        Returns:
            Lista de ``experiment_id`` que permanecem sem dados (sem sumário e
            sem trajetória) após a tentativa de regeneração.
        """
        to_regen: list[dict] = []
        regen_paths: list[str] = []
        stale_pixel: list[dict] = []
        stale_space: list[dict] = []
        stale_window: list[dict] = []
        stale_zones: list[dict] = []
        for path in video_paths:
            entry = self.project_manager.find_video_entry(path=path)
            if not entry:
                continue
            if self._entry_summary_resolved(entry, path):
                if self._pixel_summary_now_calibrated(entry):
                    stale_pixel.append(entry)
                elif self._summary_space_outdated(entry, path):
                    stale_space.append(entry)
                elif self._summary_window_outdated(entry):
                    stale_window.append(entry)
                elif self._summary_zones_outdated(entry):
                    stale_zones.append(entry)
                continue
            to_regen.append(entry)
            regen_paths.append(path)

        stale = stale_pixel + stale_space + stale_window + stale_zones
        if to_regen or stale:
            log.info(
                "workflow.unified_report.summary_regenerating",
                count=len(to_regen),
                pixel_summaries_now_calibrated=len(stale_pixel),
                summaries_in_another_space=len(stale_space),
                summaries_of_another_window=len(stale_window),
                summaries_of_other_zones=len(stale_zones),
            )
            self.generate_parquet_summaries(to_regen + stale)

        missing: list[str] = []
        for path, entry in zip(regen_paths, to_regen, strict=True):
            if not self._entry_summary_resolved(entry, path):
                missing.append(
                    entry.get("experiment_id") or os.path.splitext(os.path.basename(path))[0]
                )
        return missing

    def _pixel_summary_now_calibrated(self, entry: dict) -> bool:
        """``entry`` has a pixel-unit summary and a tank size resolves for it now."""
        outputs = entry.get("multi_aquarium_outputs")
        marked = entry.get(SUMMARY_UNITS_KEY) == "px" or (
            isinstance(outputs, dict)
            and any(
                isinstance(out, dict) and out.get(SUMMARY_UNITS_KEY) == "px"
                for out in outputs.values()
            )
        )
        if not marked:
            return False
        project_data = getattr(self.project_manager, "project_data", None)
        calib = project_data.get("calibration") if isinstance(project_data, dict) else None
        metadata = entry.get("metadata")
        return (
            self._tank_size_cm(
                calib if isinstance(calib, dict) else None,
                metadata if isinstance(metadata, dict) else None,
            )
            is not None
        )

    def _summary_window_outdated(self, entry: dict) -> bool:
        """``entry``'s summary on disk was computed with another window than the project's now.

        The window is the one the summary would be computed with
        (``resolve_window_spec``: the entry's own ``analysis_window``, else the
        project's). A multi-aquarium entry is outdated when any aquarium summary on
        disk is. A window that does not validate regenerates too: the summary path
        then reports it, instead of the report reusing metrics measured under a
        window no analysis can read any more.
        """
        project_data = getattr(self.project_manager, "project_data", None)
        try:
            spec = resolve_window_spec(
                project_data if isinstance(project_data, dict) else None, entry
            )
        except InvalidWindowSpecError:
            log.warning(
                "workflow.unified_report.summary_window_invalid", video=str(entry.get("path"))
            )
            return True

        outputs = entry.get("multi_aquarium_outputs")
        if outputs:
            return any(
                summary_window_outdated(out, spec)
                for out in outputs.values()
                if isinstance(out, dict) and _summary_on_disk(out)
            )
        return summary_window_outdated(entry, spec)

    def _summary_zones_outdated(self, entry: dict) -> bool:
        """``entry``'s summary on disk was measured on an arena or ROIs redrawn since.

        For a multi-aquarium entry, that any aquarium's was. An entry never redrawn
        after its summary has no record, and its zones are not even read.
        """
        owners = [entry, *(entry.get("multi_aquarium_outputs") or {}).values()]
        if not any(isinstance(owner, dict) and SUMMARY_ZONES_KEY in owner for owner in owners):
            return False
        project_data = self.project_manager.project_data
        return ZoneManager().summaries_of_other_zones(project_data, str(entry.get("path") or ""))

    def _summary_outdated(self, entry: dict) -> bool:
        """``entry``'s summary on disk measures another window or other zones than now."""
        return self._summary_window_outdated(entry) or self._summary_zones_outdated(entry)

    def _entry_summary_resolved(self, entry: dict, video_path: Path | str) -> bool:
        """Verifica/repara o caminho do sumário de um entry (standard ou multi).

        Registra em ``parquet_files['summary']`` qualquer ``_summary.parquet``
        encontrado em disco e retorna ``True`` se houver ao menos um.
        """
        exp_id = entry.get("experiment_id") or os.path.splitext(os.path.basename(video_path))[0]

        multi_outputs = entry.get("multi_aquarium_outputs")
        if multi_outputs:
            resolved_any = False
            for aq_id_str, out_info in multi_outputs.items():
                if not isinstance(out_info, dict):
                    continue
                pf = out_info.setdefault("parquet_files", {})
                summary_path = pf.get("summary")
                if summary_path and os.path.exists(summary_path):
                    resolved_any = True
                    continue
                aq_dir = out_info.get("results_dir")
                try:
                    aq_id = int(aq_id_str)
                except (TypeError, ValueError):
                    continue
                if aq_dir:
                    candidate = os.path.join(str(aq_dir), f"{exp_id}_aq{aq_id + 1}_summary.parquet")
                    if os.path.exists(candidate):
                        pf["summary"] = candidate
                        resolved_any = True
            return resolved_any

        pf = entry.get("parquet_files", {})
        summary_path = pf.get("summary")
        if summary_path and os.path.exists(summary_path):
            return True

        disk_candidate = self._summary_candidate_on_disk(exp_id, video_path)
        if disk_candidate:
            entry.setdefault("parquet_files", {})["summary"] = disk_candidate
            log.info(
                "workflow.unified_report.summary_resolved",
                experiment_id=exp_id,
                path=disk_candidate,
            )
            return True
        return False

    def _summary_candidate_on_disk(self, exp_id: str, video_path: Path | str) -> str | None:
        """Procura ``{exp_id}_summary.parquet`` na pasta de resultados ou ao lado do vídeo."""
        try:
            res_path = self.project_manager.resolve_results_directory(
                exp_id, video_path=str(video_path)
            )
        # except Exception justified: resolução de pasta tolerante a falhas de I/O
        except Exception:
            log.debug("workflow.unified_report.resolve_results_failed", exc_info=True)
            return None

        video_dir = os.path.dirname(str(video_path))
        candidates = [
            os.path.join(str(res_path), f"{exp_id}_summary.parquet"),
            # Ao lado do vídeo (pasta de resultados pré-gravada).
            os.path.join(video_dir, f"{exp_id}_summary.parquet"),
            # Sessão live: o vídeo fica em .../Sujeito_NN/<sessao>/<sessao>.mp4 e o
            # sumário costuma ficar um nível acima (.../Sujeito_NN/<sessao>_summary.parquet).
            os.path.join(os.path.dirname(video_dir), f"{exp_id}_summary.parquet"),
        ]
        return next((c for c in candidates if os.path.exists(c)), None)

    # ------------------------------------------------------------------
    # DataFrame alignment
    # ------------------------------------------------------------------

    def _align_and_concatenate_unified_dfs(self, dfs: list) -> tuple:
        """Align and concatenate summary DataFrames with different schemas."""
        if not dfs:
            return pd.DataFrame(), False, []

        from zebtrack.analysis.data_transformer import DataTransformer

        standardized_dfs = []
        for df in dfs:
            rename_map = {}
            for col in df.columns:
                translated = DataTransformer.translate_column_name(col)
                if translated != col:
                    rename_map[col] = translated
            if rename_map:
                df = df.rename(columns=rename_map)
            if df.columns.duplicated().any():
                df = df.loc[:, ~df.columns.duplicated()]
            standardized_dfs.append(df)

        dfs = standardized_dfs

        # One summary keeps its own column order (a contract for scripts reading
        # by position); it still gets the translation and the dedup above, which
        # it used to skip: an older summary's empty Portuguese duplicates then
        # reached the report, one as ``Latency to latencia_para_X (s)`` (B6).
        if len(dfs) == 1:
            single = _homogeneous_day(dfs[0][_lead_with_identity(list(dfs[0].columns))])
            return single, False, list(single.columns)

        all_columns_set: set[str] = set()
        for df in dfs:
            all_columns_set.update(df.columns)

        # ``group_id`` leads: it replaced ``group`` in the enrichment step, and
        # without it in this list the group column landed alphabetically among
        # the metrics (INVENTORY B12).
        all_columns = _lead_with_identity(sorted(all_columns_set))

        reference_cols = set(dfs[0].columns)
        schema_mismatch = any(set(df.columns) != reference_cols for df in dfs[1:])

        aligned_dfs = [df.reindex(columns=all_columns) for df in dfs]
        non_empty_dfs = [df for df in aligned_dfs if not df.empty]

        if not non_empty_dfs:
            final_df = pd.DataFrame(columns=all_columns)
        else:
            with warnings.catch_warnings():
                warnings.filterwarnings(
                    "ignore",
                    category=FutureWarning,
                    message=".*concatenation with empty or all-NA entries.*",
                )
                final_df = pd.concat(non_empty_dfs, ignore_index=True)

            # NÃO deduplicar por conteúdo aqui. Duas linhas idênticas só podem vir
            # do mesmo arquivo lido duas vezes, e isso agora é barrado na origem
            # (``_append_entry_summaries`` recusa um caminho de sumário repetido e
            # avisa). Um ``drop_duplicates`` por todas as colunas não distingue
            # "mesmo arquivo" de "dois animais com métricas iguais": quando uma
            # colisão de pastas fez dois dias do mesmo sujeito lerem o mesmo
            # sumário, ele apagou metade dos animais do relatório em silêncio.
            final_df = final_df.reset_index(drop=True)

            # Detecta, sem apagar: linhas byte-idênticas que sobrevivem ao dedup de
            # caminho indicam dois sumários DIFERENTES com o mesmo conteúdo — quase
            # sempre um erro de pasta a montante. O pesquisador precisa ver isso.
            duplicated = int(final_df.duplicated().sum())
            if duplicated:
                log.warning(
                    "workflow.unified_report.identical_rows_kept",
                    duplicated=duplicated,
                    total=len(final_df),
                )

        return _homogeneous_day(final_df), schema_mismatch, all_columns

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------

    def _cleanup_unified_reports(self, unified_dir: Path) -> None:
        """Remove previous unified report artifacts before a fresh export."""
        patterns = [
            "*.docx",
            "*.xlsx",
            "*.csv",
            "*.parquet",
            "unified_run_*.json",
            "latest_unified_run.json",
        ]
        removed = 0
        for pattern in patterns:
            for artifact in unified_dir.glob(pattern):
                if not artifact.is_file():
                    continue
                try:
                    artifact.unlink(missing_ok=True)
                    removed += 1
                except OSError:
                    log.warning(
                        "workflow.unified_report.cleanup_failed",
                        file=str(artifact),
                        exc_info=True,
                    )
        log.info(
            "workflow.unified_report.cleanup_completed",
            removed=removed,
            dir=str(unified_dir),
        )

    @staticmethod
    def _close_excel_writer_safely(writer: Any) -> None:
        """Close Excel writer and low-level handles, even after close failures.

        In failure paths (for example, ``to_excel`` raising before workbook setup
        is complete), ``writer.close()`` may raise and leave file handles open.
        This helper guarantees handles are closed to avoid ResourceWarning.
        """
        try:
            writer.close()
        except Exception:
            log.debug("workflow.unified_report.excel_writer_close_failed", exc_info=True)

        handles = getattr(writer, "_handles", None)
        if handles is not None:
            try:
                handles.close()
            except Exception:
                log.debug(
                    "workflow.unified_report.excel_writer_handles_close_failed",
                    exc_info=True,
                )

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------

    def _export_unified_reports(
        self,
        final_df,
        unified_dir: Path,
        roi_colors_map: dict,
        schema_mismatch: bool,
        all_columns: list,
        *,
        report_scope: str = "all",
        caveats: list[str] | None = None,
        superseded: list[Any] | None = None,
    ) -> None:
        """Export unified reports (Parquet, Excel, and Word).

        ``caveats`` (translated) are written into the Word report. ``superseded``
        (``trial_policy.SupersededVideo``) are the videos a more recent one
        replaced: listed in Notes and the Word report, kept in Data, and left out
        of every statistic (their rows carry ``superseded_by``).
        """
        from zebtrack.analysis.reporters import export_project_report

        run_id = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        scope_prefix = "unified_partial" if report_scope == "selected" else "unified"

        exported_artifacts: list[str] = []
        export_failures: list[str] = []
        exported_paths: dict[str, str] = {}
        display_df: pd.DataFrame | None = None
        desc_stats_df: pd.DataFrame | None = None
        notes_df = self._collect_unified_notes(final_df)

        # Every statistic reads ``analysis_df``: the rows a more recent video
        # replaced are gone. ``final_df`` (Data, CSV, parquet) keeps them all.
        analysis_df, word_caveats = self._without_superseded(final_df, caveats, superseded)
        # Trials projects only (nothing below changes otherwise): the aggregation
        # levels, and the existing tables read one row per animal x day so their
        # counts are animals, never trials (CONTRACTS §5.4).
        aggregation, aggregates = self._trial_aggregates(analysis_df, export_failures)
        if aggregates is not None and aggregates.untrialed:
            from zebtrack.analysis.reporters.trial_aggregates import untrialed_warning

            export_failures.append(untrialed_warning(aggregates.untrialed))
        stats_source, stats_caveat = self._per_animal_stats_source(analysis_df, aggregation)
        sheet_notes_df = self._with_aggregation_notes(notes_df, aggregates, superseded)

        # 1. Export Parquet
        parquet_path = unified_dir / f"{scope_prefix}_summary_{run_id}.parquet"
        try:
            final_df.to_parquet(parquet_path, index=False)
            exported_artifacts.append(parquet_path.name)
            exported_paths["parquet"] = str(parquet_path)
            log.info(
                "workflow.unified_report.parquet_exported",
                path=str(parquet_path),
            )
        # TypeError: pyarrow's ArrowTypeError for a column of mixed types. One
        # bad column loses the parquet, never the .xlsx/.csv of the same report.
        except (OSError, ValueError, TypeError) as e:
            export_failures.append(f"Parquet: {e}")
            log.error(
                "workflow.unified_report.parquet_failed",
                error=str(e),
                exc_info=True,
            )

        # 2. Export Excel (with descriptive statistics sheet)
        excel_path = unified_dir / f"{scope_prefix}_summary_{run_id}.xlsx"
        writer = None
        try:
            from zebtrack.analysis.data_transformer import DataTransformer
            from zebtrack.analysis.reporters.barnes_aggregates import barnes_sheets

            display_df = DataTransformer().prepare_for_display(final_df)

            desc_stats_df = self._generate_descriptive_stats(stats_source)

            writer = pd.ExcelWriter(excel_path, engine="openpyxl")
            display_df.to_excel(writer, sheet_name="Data", index=False)
            if desc_stats_df is not None and not desc_stats_df.empty:
                desc_stats_df.to_excel(
                    writer,
                    sheet_name="Descriptive Stats",
                    startrow=0 if stats_caveat is None else 2,
                )
                if stats_caveat is not None:
                    writer.sheets["Descriptive Stats"]["A1"] = stats_caveat
            if not sheet_notes_df.empty:
                sheet_notes_df.to_excel(writer, sheet_name="Notes", index=False)
            # Barnes projects only: the aggregates behind the Word figures, for
            # statistics software. Empty for a generic project (no sheet at all).
            for sheet_name, sheet in barnes_sheets(analysis_df).items():
                sheet.to_excel(writer, sheet_name=sheet_name, index=False)
            # Trials projects only: one sheet per enabled aggregation level.
            for sheet_name, sheet in (aggregates.sheets if aggregates else {}).items():
                sheet.to_excel(writer, sheet_name=sheet_name, index=False)

            exported_artifacts.append(excel_path.name)
            exported_paths["excel"] = str(excel_path)
            log.info("workflow.unified_report.excel_exported", path=str(excel_path))
        except (OSError, ImportError, ValueError) as e:
            export_failures.append(f"Excel: {e}")
            log.error(
                "workflow.unified_report.excel_failed",
                error=str(e),
                exc_info=True,
            )
        finally:
            if writer is not None:
                self._close_excel_writer_safely(writer)

        # 2b. Export CSV (same display-friendly columns as Excel)
        csv_path = unified_dir / f"{scope_prefix}_summary_{run_id}.csv"
        try:
            csv_display_df = display_df if display_df is not None else final_df
            csv_display_df.to_csv(csv_path, index=False)
            exported_artifacts.append(csv_path.name)
            exported_paths["csv"] = str(csv_path)
            log.info("workflow.unified_report.csv_exported", path=str(csv_path))
        except (OSError, ValueError, NameError) as e:
            export_failures.append(f"CSV: {e}")
            log.error(
                "workflow.unified_report.csv_failed",
                error=str(e),
                exc_info=True,
            )

        # 3. Export Word
        word_path = unified_dir / f"{scope_prefix}_report_{run_id}"
        try:
            word_df = analysis_df.copy()
            for col in word_df.columns:
                word_df[col] = (
                    word_df[col].where(word_df[col].notna(), float("nan")).infer_objects(copy=False)
                )
            export_project_report(
                aggregated_df=word_df,
                output_path=word_path,
                roi_colors=roi_colors_map if roi_colors_map else None,
                detector_params=None,
                descriptive_stats_df=desc_stats_df if desc_stats_df is not None else None,
                experiment_notes=notes_df if not notes_df.empty else None,
                caveats=word_caveats,
                trial_aggregates=aggregates,
                aggregation=aggregation,
            )
            exported_artifacts.append(f"{word_path.name}.docx")
            exported_paths["word"] = f"{word_path}.docx"
            log.info(
                "workflow.unified_report.word_exported",
                path=str(word_path) + ".docx",
            )
        # TypeError: a reader of an unexpected value (an NA among the days broke
        # the Barnes figure once). It loses the .docx, never the whole report.
        except (OSError, PermissionError, ImportError, ValueError, TypeError) as e:
            export_failures.append(f"Word: {e}")
            log.error(
                "workflow.unified_report.word_failed",
                error=str(e),
                exc_info=True,
            )

        if not exported_artifacts:
            failure_details = "\n".join(f"• {item}" for item in export_failures[:3])
            raise RuntimeError(
                _("Could not generate any file of the unified report.")
                + (
                    _("\n\nDetails:\n{details}").format(details=failure_details)
                    if failure_details
                    else ""
                )
            )

        if export_failures:
            self._publish_event(
                UIEvents.UI_SHOW_WARNING,
                payloads.MessagePayload(
                    title=_("Partial Unified Report"),
                    message=(
                        _("Some files could not be generated.\nGenerated: ")
                        + ", ".join(exported_artifacts)
                        + _("\n\nFailures:\n")
                        + "\n".join(f"• {item}" for item in export_failures[:3])
                    ),
                ),
            )

        self._write_unified_run_manifest(
            unified_dir=unified_dir,
            run_id=run_id,
            report_scope=report_scope,
            exported_paths=exported_paths,
            export_failures=export_failures,
            row_count=len(final_df),
        )

        if schema_mismatch:
            log.warning(
                "workflow.unified_report.schema_mismatch",
                message=("DataFrames had different column sets; missing values filled with NA"),
                columns=all_columns,
            )
            if not self.settings.ui_features.suppress_roi_mismatch_warning:
                self._publish_event(
                    UIEvents.UI_SHOW_WARNING,
                    payloads.MessagePayload(
                        title=_("Different ROIs"),
                        message=_(
                            "The selected videos have different ROIs.\n"
                            "Missing columns were filled with empty values (NA)."
                        ),
                    ),
                )

        if not self._is_batch_processing():
            self._publish_event(
                UIEvents.UI_SHOW_INFO,
                payloads.MessagePayload(
                    title=(
                        _("Partial Unified Report")
                        if report_scope == "selected"
                        else _("Unified Report")
                    ),
                    message=_(
                        "Unified report generated successfully in:\n{directory}\n\nFiles: {files}"
                    ).format(
                        directory=unified_dir,
                        files=", ".join(exported_artifacts),
                    ),
                ),
            )

    # ------------------------------------------------------------------
    # Trial aggregation (TASK-089)
    # ------------------------------------------------------------------

    def _trial_aggregates(
        self, final_df: pd.DataFrame, export_failures: list[str]
    ) -> tuple[Any, Any]:
        """The project's aggregation choices and the levels of ``final_df``.

        ``(aggregation, None)`` without trials. A failure computing the levels
        loses the levels, never the report: it is listed with the export failures
        the user is warned about, and logged with its traceback.
        """
        from zebtrack.analysis.aggregation_policy import resolve_report_aggregation
        from zebtrack.analysis.reporters.trial_aggregates import compute_trial_aggregates

        project_data = getattr(self.project_manager, "project_data", None)
        aggregation = resolve_report_aggregation(
            project_data if isinstance(project_data, dict) else None
        )
        if not aggregation.enabled:
            return aggregation, None
        try:
            return aggregation, compute_trial_aggregates(final_df, aggregation)
        except (ValueError, TypeError, KeyError) as e:
            export_failures.append(_("Trial aggregation: {error}").format(error=e))
            log.error("workflow.unified_report.trial_aggregation_failed", exc_info=True)
            return aggregation, None

    @staticmethod
    def _without_superseded(
        final_df: pd.DataFrame, caveats: list[str] | None, superseded: list[Any] | None
    ) -> tuple[pd.DataFrame, list[str]]:
        """``final_df`` without the rows a more recent video replaced, and the Word
        caveats: ``caveats`` plus the rule and one line per replaced video.

        ``final_df`` itself and ``caveats`` unchanged without trials.
        """
        word_caveats = list(caveats or [])
        if SUPERSEDED_COLUMN not in final_df.columns:
            return final_df, word_caveats
        from zebtrack.analysis.reporters.trial_aggregates import (
            drop_superseded,
            superseded_lines,
            superseded_rule,
        )

        if superseded:
            word_caveats += [superseded_rule(), *superseded_lines(superseded)]
        return drop_superseded(final_df), word_caveats

    @staticmethod
    def _per_animal_stats_source(
        analysis_df: pd.DataFrame, aggregation: Any
    ) -> tuple[pd.DataFrame, str | None]:
        """What ``Descriptive Stats`` reads, and the caveat its sheet must carry.

        In a trials project, one row per animal x day: the collapse needs no level,
        so losing the levels never makes the table count trials. If the collapse
        fails too, the rows themselves and a caveat saying n counts recordings.
        Without trials, ``analysis_df`` and no caveat.
        """
        if not aggregation.enabled:
            return analysis_df, None
        from zebtrack.analysis.reporters.trial_aggregates import (
            per_animal_rows,
            recordings_caveat,
        )

        collapsed = per_animal_rows(analysis_df)
        if collapsed is None:
            return analysis_df, recordings_caveat()
        return collapsed, None

    @staticmethod
    def _with_aggregation_notes(
        notes_df: pd.DataFrame, aggregates: Any, superseded: list[Any] | None = None
    ) -> pd.DataFrame:
        """The ``Notes`` sheet: the researcher's notes, then what each level is.

        Then the rule of the replaced videos and one row per replaced video, next
        to the video kept. The aggregation rows have ``scope == "aggregation"``; a
        project without trials gets ``notes_df`` itself, unchanged.
        """
        from zebtrack.analysis.reporters.trial_aggregates import (
            aggregation_note_rows,
            superseded_note_rows,
        )

        rows = aggregation_note_rows(aggregates) + superseded_note_rows(superseded or [])
        if not rows:
            return notes_df
        from zebtrack.core.services.experiment_notes import NOTE_COLUMNS

        extra = pd.DataFrame(rows, columns=list(NOTE_COLUMNS))
        if notes_df.empty:
            return extra
        return pd.concat([notes_df, extra], ignore_index=True)

    # ------------------------------------------------------------------
    # Experiment notes
    # ------------------------------------------------------------------

    def _collect_unified_notes(self, final_df: pd.DataFrame) -> pd.DataFrame:
        """Researcher notes of the Day x Group blocks this report covers.

        Only blocks present in ``final_df`` (columns ``day`` and ``group_id``)
        contribute, so a report of selected videos does not carry notes about
        blocks it does not contain. Within a covered block every subject note
        is kept, as in the partial report: the note on a lost session explains
        why that animal is missing.
        """
        from zebtrack.core.services.experiment_notes import NOTE_COLUMNS, iter_notes, note_rows
        from zebtrack.core.services.session_duration_resolver import normalize_day

        empty = pd.DataFrame(columns=list(NOTE_COLUMNS))
        if final_df.empty or not {"day", "group_id"} <= set(final_df.columns):
            return empty

        covered = {
            (normalize_day(day), str(group).strip())
            for day, group in zip(final_df["day"], final_df["group_id"], strict=True)
        }
        project_data = getattr(self.project_manager, "project_data", None)
        records = [
            record
            for record in iter_notes(project_data if isinstance(project_data, dict) else None)
            if (record.day, record.group.strip()) in covered
        ]
        if not records:
            return empty
        return pd.DataFrame(note_rows(records), columns=list(NOTE_COLUMNS))

    # ------------------------------------------------------------------
    # Descriptive Statistics
    # ------------------------------------------------------------------

    @staticmethod
    def _generate_descriptive_stats(final_df: pd.DataFrame) -> pd.DataFrame | None:
        """Generate descriptive statistics grouped by group_id and day.

        Returns a pivot table with mean, std, count, min, max for numeric columns.
        Returns None if the DataFrame lacks the required grouping columns.
        """
        group_cols = [c for c in ("group_id", "day") if c in final_df.columns]
        if not group_cols:
            return None

        numeric_cols = final_df.select_dtypes(include="number").columns.tolist()
        # Exclude internal/validation columns from summary. ``barnes_`` columns
        # carry censored latencies (the trial ceiling, not a measurement): their
        # means live in the censoring-aware Barnes aggregates, never here.
        exclude_prefixes = ("validation_", "roi_color_", "barnes_")
        # Identity columns label a row; averaging them filled the sheet with
        # ``subject_mean`` and ``day_mean`` (INVENTORY B5).
        numeric_cols = [
            c
            for c in numeric_cols
            if not any(c.startswith(p) for p in exclude_prefixes)
            and c not in _NON_METRIC_COLUMNS
            and c not in group_cols
        ]
        if not numeric_cols:
            return None

        try:
            stats_df = final_df.groupby(group_cols, dropna=False)[numeric_cols].agg(
                ["mean", "std", "count", "min", "max"]
            )
            # Flatten MultiIndex columns: ("total_distance_cm", "mean") -> "total_distance_cm_mean"
            stats_df.columns = [f"{col}_{stat}" for col, stat in stats_df.columns]
            return stats_df
        except Exception:
            log.warning("workflow.unified_report.descriptive_stats_failed", exc_info=True)
            return None

    # ------------------------------------------------------------------
    # Manifest
    # ------------------------------------------------------------------

    def _write_unified_run_manifest(
        self,
        *,
        unified_dir: Path,
        run_id: str,
        report_scope: str,
        exported_paths: dict[str, str],
        export_failures: list[str],
        row_count: int,
    ) -> None:
        """Persist a run manifest for unified report consistency."""
        manifest = {
            "run_id": run_id,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "scope": report_scope,
            "row_count": row_count,
            "artifacts": exported_paths,
            "failures": export_failures,
        }

        manifest_path = unified_dir / f"unified_run_{run_id}.json"
        latest_path = unified_dir / "latest_unified_run.json"

        with manifest_path.open("w", encoding="utf-8") as fp:
            json.dump(manifest, fp, ensure_ascii=False, indent=2)

        with latest_path.open("w", encoding="utf-8") as fp:
            json.dump(manifest, fp, ensure_ascii=False, indent=2)

        log.info(
            "workflow.unified_report.manifest_written",
            run_id=run_id,
            path=str(manifest_path),
            artifacts=list(exported_paths.keys()),
        )
