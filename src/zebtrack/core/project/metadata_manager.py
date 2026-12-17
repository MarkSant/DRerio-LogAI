"""Metadata manager for DRerio LogAI.

Handles metadata loading from CSV, experiment metadata lookup,
detector state persistence, session tracking, and group caching.

Phase 4.2: Extracted from ProjectManager to reduce god-class complexity.
All methods are stateless — they receive project_data, project_path, and
callbacks as parameters from the ProjectManager facade.
"""

from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from zebtrack.core.project.output_registration_manager import LEGACY_NO_SUBJECT_DIRNAME
from zebtrack.core.services import trial_policy
from zebtrack.core.services.live_trial import TrialScan

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    # pandas DataFrame used for metadata.csv; only at type-check time
    import pandas as pd

log = structlog.get_logger()


class MetadataManager:
    """Manages metadata, detector state, and session tracking.

    Phase 4.2: Extracted from ProjectManager. This class is stateless;
    all project state (project_path, project_data) is passed as parameters.
    """

    def __init__(self) -> None:
        """Initialize MetadataManager."""

    # ------------------------------------------------------------------
    # Metadata CSV
    # ------------------------------------------------------------------

    @staticmethod
    def load_metadata(project_path: Path | str | None) -> pd.DataFrame | None:
        """Load the metadata.csv file from the project root into a pandas DataFrame.

        Args:
            project_path: Path to the project root directory.

        Returns:
            pandas DataFrame with metadata, or None if not found / failed.
        """
        import pandas as pd_mod  # Lazy import to avoid loading pandas during startup

        if not project_path:
            return None

        metadata_path = os.path.join(project_path, "metadata.csv")
        if os.path.exists(metadata_path):
            try:
                df = pd_mod.read_csv(metadata_path)
                log.info("project.metadata.loaded", path=metadata_path)
                return df
            except OSError as e:
                log.error(
                    "project.metadata.io_error",
                    path=metadata_path,
                    error=str(e),
                )
                return None
            except (UnicodeDecodeError, ValueError) as e:
                log.error(
                    "project.metadata.parse_error",
                    path=metadata_path,
                    error=str(e),
                )
                return None
            # except Exception justified: pandas parquet I/O — heterogeneous data errors
            except Exception as e:
                log.error(
                    "project.metadata.unexpected_error",
                    path=metadata_path,
                    error=str(e),
                    error_type=type(e).__name__,
                )
                return None
        else:
            log.info("project.metadata.not_found", path=metadata_path)
            return None

    @staticmethod
    def get_metadata_for_experiment(
        experiment_id: str | None,
        video_path: Path | str | None = None,
        *,
        metadata_df: Any | None,
        project_data: dict[str, Any],
        find_video_entry_fn: Callable[..., dict | None],
    ) -> dict:
        """Retrieve a dictionary of metadata for a given experiment ID or video path.

        Priority:
        1. metadata.csv (if loaded)
        2. Internal Project Data (project_config.json 'videos' hierarchy)
        3. Regex parsing of experiment_id

        Args:
            experiment_id: The ID of the experiment (e.g., the video file stem).
            video_path: Absolute path to the video file (optional but recommended).
            metadata_df: Loaded pandas DataFrame from metadata.csv, or None.
            project_data: The project data dictionary.
            find_video_entry_fn: Callback to find a video entry.

        Returns:
            A dictionary of metadata for that experiment.
        """
        # Guard against None or empty experiment_id
        if not experiment_id:
            log.debug(
                "metadata.lookup.skipped",
                reason="experiment_id is None or empty",
            )
            return {}

        meta: dict = {}

        # 1. Try to find the data in the metadata.csv file
        if metadata_df is not None and "experiment_id" in metadata_df.columns:
            row = metadata_df[metadata_df["experiment_id"] == experiment_id]
            if not row.empty:
                meta = row.iloc[0].to_dict()
                if meta.get("group") or meta.get("group_id"):
                    return meta

        # 2. Internal Project Data Lookup
        if project_data:
            video_info = find_video_entry_fn(path=video_path, experiment_id=experiment_id)

            if video_info:
                nested_meta = video_info.get("metadata") or {}
                for key in (
                    "day",
                    "group",
                    "group_id",
                    "group_display_name",
                    "subject",
                    "subject_id",
                ):
                    val = nested_meta.get(key) or video_info.get(key)
                    if val is not None and key not in meta:
                        meta[key] = val

                if meta.get("group") or meta.get("group_id"):
                    return meta

        # 3. Fallback: Try to extract from experiment_id using regex
        log.info(
            "metadata.fallback.attempt",
            experiment_id=experiment_id,
            reason="Not found in metadata.csv or project structure",
        )
        pattern = re.compile(r"D(\d+)_G(.+)_S(\d+)")
        match = pattern.match(experiment_id)
        if match:
            try:
                day = int(match.group(1))
                group = match.group(2)
                subject = int(match.group(3))

                if "day" not in meta:
                    meta["day"] = day
                if "group" not in meta:
                    meta["group"] = group
                if "subject" not in meta:
                    meta["subject"] = subject

                return meta
            except (ValueError, IndexError):
                log.warning("metadata.fallback.parse_error", experiment_id=experiment_id)

        return meta

    # ------------------------------------------------------------------
    # Detector state
    # ------------------------------------------------------------------

    @staticmethod
    def save_detector_state(
        detector_config: dict,
        *,
        project_data: dict[str, Any],
        project_path: Path | str | None,
        save_project_fn: Callable[[], None],
    ) -> bool:
        """Save detector configuration to project data.

        Args:
            detector_config: Dictionary with detector configuration keys.
            project_data: The project data dictionary.
            project_path: Path to the project root directory.
            save_project_fn: Callback to save the project.

        Returns:
            True if saved successfully, False if no project/data available.
        """
        if not project_data:
            log.debug("project.detector_state.save.no_project_data")
            return False

        log.info("project.detector_state.save.start", config=detector_config)

        # Read before last_updated is stamped in: an empty config means "clear the
        # threshold overrides", and the stamp would make it look non-empty (F2-P-002).
        clears_overrides = not detector_config

        if "last_updated" not in detector_config:
            detector_config["last_updated"] = datetime.now().isoformat()

        project_data["detector_config"] = detector_config

        overrides = project_data.setdefault("model_overrides", {})
        normalized_thresholds = MetadataManager._normalize_detector_thresholds(detector_config)
        if normalized_thresholds:
            merged = dict(overrides.get("detector_parameters") or {})
            merged.update(normalized_thresholds)
            overrides["detector_parameters"] = merged
        elif clears_overrides:
            overrides.pop("detector_parameters", None)

        if project_path:
            save_project_fn()
            log.info(
                "project.detector_state.save.success",
                plugin=detector_config.get("plugin_name"),
            )
        else:
            log.info(
                "project.detector_state.save.in_memory",
                plugin=detector_config.get("plugin_name"),
                reason="single_video_workflow",
            )

        return True

    @staticmethod
    def get_detector_state(project_data: dict[str, Any]) -> dict:
        """Retrieve detector configuration from project data.

        Args:
            project_data: The project data dictionary.

        Returns:
            Detector configuration or empty dict if not found.
        """
        return project_data.get("detector_config", {})

    @staticmethod
    def _normalize_detector_thresholds(detector_config: dict | None) -> dict[str, float]:
        """Normalize detector threshold keys to canonical names.

        Args:
            detector_config: Raw detector configuration dictionary.

        Returns:
            Dictionary with normalized threshold keys and float values.
        """
        mapping = {
            "conf_threshold": "confidence_threshold",
            "confidence_threshold": "confidence_threshold",
            "nms_threshold": "nms_threshold",
            "track_threshold": "track_threshold",
            "match_threshold": "match_threshold",
        }

        normalized: dict[str, float] = {}
        if not detector_config:
            return normalized

        for source_key, target_key in mapping.items():
            if source_key not in detector_config:
                continue
            try:
                normalized[target_key] = float(detector_config[source_key])
            except (TypeError, ValueError):
                log.warning(
                    "project.detector_state.normalize_failed",
                    key=source_key,
                    value=detector_config[source_key],
                )

        return normalized

    # ------------------------------------------------------------------
    # Sessions
    # ------------------------------------------------------------------

    @staticmethod
    def get_completed_sessions(
        project_path: Path | str | None,
        *,
        project_data: Mapping[str, Any] | None = None,
    ) -> set[tuple[int, str, str]]:
        """Scan the project directory for completed session folders.

        A session is a tuple of (day, group_name, subject_id).
        subject_id is returned as string for UI compatibility.

        In a project that declares ``trials_per_day`` (TASK-089, CONTRACTS §3.6) a
        hierarchical cell is completed only when EVERY trial ``1..trials_per_day``
        has a session in its ``Tentativa_N/`` folder; a session sitting directly
        under ``Sujeito_*`` belongs to no trial and does not count. Without trials
        the rule is the one it always was.

        Args:
            project_path: Path to the project root directory.
            project_data: The project, to read ``trials_per_day``. ``None`` = no trials.

        Returns:
            Set of (day, group_name, subject_id) tuples.
        """
        if not project_path:
            return set()

        completed: set[tuple[int, str, str]] = set()

        # Pattern 1: New format - day{day}_{group}_{subject}_{timestamp}
        pattern_new = re.compile(r"^day(\d+)_(.+)_(\d+)_\d{8}_\d{6}$")

        # Pattern 1b: Without trailing timestamp (older live recorder output)
        pattern_new_no_ts = re.compile(r"^day(\d+)_(.+)_(\d+)$")

        # Pattern 2: Legacy format - D{day}_G{group}_S{subject}
        pattern_legacy = re.compile(r"^D(\d+)_G(.+)_S(\d+)$")

        def _match_and_add(entry_name: str) -> None:
            """Try every pattern against ``entry_name`` (directory basename);
            add to ``completed`` if matched. Parameter is just a name string,
            not a path — the project-wide path-consistency hook would flag
            ``folder_name`` here even though no filesystem access happens."""
            for pattern in (pattern_new, pattern_new_no_ts):
                m = pattern.match(entry_name)
                if m:
                    try:
                        completed.add((int(m.group(1)), m.group(2), m.group(3)))
                    except (ValueError, IndexError):
                        log.debug(
                            "project.scan.new_format_parse_error",
                            name=entry_name,
                            exc_info=True,
                        )
                    return
            legacy_m = pattern_legacy.match(entry_name)
            if legacy_m:
                try:
                    completed.add(
                        (int(legacy_m.group(1)), legacy_m.group(2), str(legacy_m.group(3)))
                    )
                except (ValueError, IndexError):
                    log.warning("project.scan.invalid_folder_name", name=entry_name)

        # Scan project root for session folders.
        with os.scandir(project_path) as entries:
            for item in entries:
                if item.is_dir() and not (Path(item.path) / ".cancelled").exists():
                    _match_and_add(item.name)

        # Audit Erro 2 follow-up (2026-05-25): also scan the legacy live
        # recorder output directory. ``LiveSessionManager`` writes new live
        # sessions under ``<project>/live_analysis_sessions/<folder>/`` when
        # the caller does not specify a hierarchical ``output_base_dir``, so
        # the session folders never appear at the project root and the
        # Progresso grid stays stuck on "pending" forever.
        live_dir = Path(project_path) / "live_analysis_sessions"
        if live_dir.exists() and live_dir.is_dir():
            with os.scandir(live_dir) as entries:
                for item in entries:
                    if item.is_dir() and not (Path(item.path) / ".cancelled").exists():
                        _match_and_add(item.name)

        # Audit Erro 2 follow-up round 3 (2026-05-25): the modern live flow
        # uses a hierarchical layout — ``<project>/Grupo_X/Dia_Y/Sujeito_Z/
        # live_<ts>/`` — where the leaf folder name carries no metadata. We
        # must extract day/group/subject from the path SEGMENTS instead.
        # Without this, the Progresso grid never recognises hierarchical
        # sessions as completed even after clicking "Atualizar Grade".
        MetadataManager._scan_hierarchical_live_sessions(
            Path(project_path), completed, trials_per_day=trial_policy.trials_per_day(project_data)
        )

        return completed

    @staticmethod
    def get_completed_trials(project_path: Path | str | None) -> set[tuple[int, str, str, int]]:
        """Every trial with a session: ``(day, group, subject, trial)`` (CONTRACTS §3.6).

        Scans ``Grupo_X/Dia_YY/Sujeito_Z/Tentativa_N/``. A trial is done when its
        folder holds a non-cancelled ``<session>/`` with a trajectory (live,
        ``Tentativa_N/live_<ts>/``, or ``live_<ts>/aquarium_N/`` for a
        multi-aquarium session) or a trajectory of its own (pre-recorded,
        ``Tentativa_N/3_CoordMovimento_*.parquet``). Day, group and subject are
        read exactly as ``get_completed_sessions`` reads them. A project without
        trial folders answers an empty set.

        A folder that could not be read hides what it holds: for a decision that
        must not mistake "unreadable" for "nothing recorded" (the next trial to
        record) use :meth:`scan_completed_trials`, which says so.
        """
        return set(MetadataManager.scan_completed_trials(project_path).done)

    @staticmethod
    def scan_completed_trials(project_path: Path | str | None) -> TrialScan:
        """:meth:`get_completed_trials`, plus whether every folder could be read.

        ``readable=False`` when any group/day/subject/trial/session folder raised
        ``OSError`` (OneDrive placeholders and locks are routine): what that folder
        holds is unknown, and the live start refuses to GUESS the next trial
        (TASK-089 S5). Each unreadable folder is a warning in the log.
        """
        if not project_path:
            return TrialScan(frozenset())
        problems: list[str] = []
        unknown: list[tuple[Any, ...]] = []
        done: set[tuple[int, str, str, int]] = set()
        for day, group, subject, subject_dir in MetadataManager._iter_subject_dirs(
            Path(project_path), problems=problems, unknown=unknown
        ):
            before = len(problems)
            for trial in MetadataManager._completed_trials_of_subject(
                subject_dir, problems=problems
            ):
                done.add((day, group, subject, trial))
            if len(problems) > before:
                # The cell's own folder, or a trial/session folder inside it.
                unknown.append((group, day, subject))
        if problems:
            log.warning(
                "project.scan.completed_trials_incomplete",
                unreadable=len(problems),
                first=problems[0],
            )
        return TrialScan(
            frozenset(done),
            readable=not problems,
            unknown_cells=frozenset(unknown),
            unreadable_paths=frozenset(problems),
        )

    @staticmethod
    def _scan_hierarchical_live_sessions(
        project_root: Path,
        completed: set[tuple[int, str, str]],
        *,
        trials_per_day: int | None = None,
    ) -> None:
        """Add completed sessions from ``Grupo_X/Dia_Y/Sujeito_Z/<session>/``.

        With ``trials_per_day`` the cell needs ``Sujeito_Z/Tentativa_N/<session>/``
        for every ``N`` in ``1..trials_per_day``. Mutates ``completed`` in place.
        """
        required = set(range(1, trials_per_day + 1)) if trials_per_day else None
        for day, group, subject, subject_dir in MetadataManager._iter_subject_dirs(project_root):
            if required is None:
                done = MetadataManager._subject_dir_has_session(subject_dir)
            else:
                done = required <= MetadataManager._completed_trials_of_subject(subject_dir)
            if done:
                completed.add((day, group, subject))

    @staticmethod
    def _iter_subject_dirs(
        project_root: Path,
        *,
        problems: list[str] | None = None,
        unknown: list[tuple[Any, ...]] | None = None,
    ) -> Iterator[tuple[int, str, str, Path]]:
        """``(day, group, subject, folder)`` of every ``Grupo_X/Dia_Y/Sujeito_Z/`` folder.

        "007" and "7" are one subject, as the padded folders always were. Any
        subject the folder rule writes is accepted: a number (``Sujeito_01``) or
        text kept as written (``Sujeito_S05``; digits only missed every text
        subject, which then never showed as done, INVENTORY B8).

        ``Sujeito_Indefinido`` is NOT a subject: it is where the resolver puts a
        result whose subject is unknown. Before B8's relaxed pattern it never
        matched; counting it let the Progress grid show more recorded animals than
        the block has (TASK-089 S5, the B8 side effect).

        ``unknown`` receives the ``(group, day)`` prefix of every folder that could
        not be listed (``()`` for the root): the cells under it are unknown.
        """
        group_re = re.compile(r"^Grupo_(.+)$")
        day_re = re.compile(r"^Dia_0*(\d+)$")
        subject_re = re.compile(r"^Sujeito_(.+)$")

        def listed(folder: Path, prefix: tuple[Any, ...], **kwargs: Any) -> list[Any]:
            before = len(problems) if problems is not None else 0
            entries = MetadataManager._child_dirs(folder, problems=problems, **kwargs)
            if problems is not None and unknown is not None and len(problems) > before:
                unknown.append(prefix)
            return entries

        for group_entry in listed(project_root, (), root=True):
            group_match = group_re.match(group_entry.name)
            if not group_match:
                continue
            group_name = group_match.group(1)
            for day_entry in listed(Path(group_entry.path), (group_name,)):
                day_match = day_re.match(day_entry.name)
                if not day_match:
                    continue
                day_num = int(day_match.group(1))
                for subject_entry in listed(Path(day_entry.path), (group_name, day_num)):
                    if subject_entry.name == LEGACY_NO_SUBJECT_DIRNAME:
                        continue
                    subject_match = subject_re.match(subject_entry.name)
                    if not subject_match:
                        continue
                    subject = subject_match.group(1)
                    yield (
                        day_num,
                        group_name,
                        str(int(subject)) if subject.isdigit() else subject,
                        Path(subject_entry.path),
                    )

    @staticmethod
    def _child_dirs(
        folder: Path, *, root: bool = False, problems: list[str] | None = None
    ) -> list[os.DirEntry[str]]:
        """The sub-folders of ``folder``; an unreadable folder has none.

        An unreadable folder hides whatever sessions it holds, so it is a warning
        at every level (``project.scan.folder_unreadable``) and is appended to
        ``problems`` when given. Only a project root that does not exist yet is
        expected, and stays a debug line.
        """
        try:
            # ``with``: an open iterator keeps the folder locked on Windows (A8-003).
            with os.scandir(folder) as scan:
                return [entry for entry in scan if entry.is_dir()]
        except OSError as exc:
            if root and isinstance(exc, FileNotFoundError):
                log.debug(
                    "project.scan.hierarchical_root_scan_failed",
                    project_path=str(folder),
                    exc_info=True,
                )
            else:
                log.warning("project.scan.folder_unreadable", folder=str(folder), error=str(exc))
                if problems is not None:
                    problems.append(str(folder))
            return []

    @staticmethod
    def _completed_trials_of_subject(
        subject_dir: Path, *, problems: list[str] | None = None
    ) -> set[int]:
        """The trials of a subject folder that have a session or a trajectory of their own."""
        done: set[int] = set()
        for trial_entry in MetadataManager._child_dirs(subject_dir, problems=problems):
            trial = trial_policy.parse_trial_dirname(trial_entry.name)
            if trial is None:
                continue
            trial_dir = Path(trial_entry.path)
            if (trial_dir / ".cancelled").exists():
                continue
            if MetadataManager._subject_dir_has_session(trial_dir, problems=problems) or any(
                trial_dir.glob("3_CoordMovimento_*.parquet")
            ):
                done.add(trial)
        return done

    @staticmethod
    def _subject_dir_has_session(subject_dir: Path, *, problems: list[str] | None = None) -> bool:
        """A subject folder counts as completed iff at least one nested
        session folder has a trajectory parquet AND is not marked as
        cancelled (``.cancelled`` marker file — audit Erro 1 round 4,
        2026-05-25).

        Only the trajectory (``3_CoordMovimento_*``) counts — an
        arena-only parquet (``1_ProcessingArea_*``) means a recording was
        merely *started* (``Recorder`` writes it as soon as a session
        folder opens, before any frame is captured/tracked) and interrupted
        before producing real data. Counting that as "completed" made the
        Progresso grid show a session as done (yellow/green, N/M videos)
        for a folder with zero actual frames or trajectory — misleading the
        user into thinking a video existed when only a stray, aborted
        session folder did.

        A multi-aquarium live session writes one trajectory per ``aquarium_N/``
        inside the session folder: those count too (until TASK-089 S5 such a cell
        never completed). An unreadable folder is a warning, appended to
        ``problems`` when given: it hides its sessions, it does not prove there
        are none."""
        try:
            # ``with``: returning from inside the loop left the iterator open,
            # and on Windows that keeps the subject folder locked (A8-003).
            with os.scandir(subject_dir) as entries:
                for session_entry in entries:
                    if not session_entry.is_dir():
                        continue
                    session_path = Path(session_entry.path)
                    if (session_path / ".cancelled").exists():
                        continue
                    if any(session_path.glob("3_CoordMovimento_*.parquet")) or any(
                        session_path.glob("aquarium_*/3_CoordMovimento_*.parquet")
                    ):
                        return True
        except OSError as exc:
            log.warning(
                "project.scan.hierarchical_session_scan_failed",
                subject_dir=str(subject_dir),
                error=str(exc),
            )
            if problems is not None:
                problems.append(str(subject_dir))
        return False

    @staticmethod
    def save_last_session_details(
        day: int,
        group: str,
        *,
        project_data: dict[str, Any],
        project_path: Path | str | None,
        save_project_fn: Callable[[], None],
    ) -> None:
        """Save the last selected day and group to the project config.

        Args:
            day: Day number.
            group: Group name.
            project_data: The project data dictionary.
            project_path: Path to the project root directory.
            save_project_fn: Callback to save the project.
        """
        if not project_path:
            return
        project_data["last_selected_day"] = day
        project_data["last_selected_group"] = group
        save_project_fn()

    @staticmethod
    def get_last_session_details(
        project_data: dict[str, Any],
    ) -> tuple[int | None, str | None]:
        """Retrieve the last selected day and group from the project config.

        Args:
            project_data: The project data dictionary.

        Returns:
            Tuple of (day, group), both None if not set.
        """
        if not project_data:
            return None, None

        day = project_data.get("last_selected_day")
        group = project_data.get("last_selected_group")
        return day, group

    # ------------------------------------------------------------------
    # Groups cache
    # ------------------------------------------------------------------

    @staticmethod
    def get_available_groups(
        project_data: dict[str, Any],
        metadata_df: Any | None,
        get_all_videos_fn: Callable[[], list[dict]],
    ) -> list[str]:
        """Collect all unique group names used in the project.

        Args:
            project_data: The project data dictionary.
            metadata_df: Loaded pandas DataFrame from metadata.csv, or None.
            get_all_videos_fn: Callback to get all video entries.

        Returns:
            Sorted list of unique group name strings.
        """
        groups: set[str] = set()

        # 0. Include groups defined in the project (from wizard)
        for g in project_data.get("groups", []):
            if g:
                groups.add(str(g))

        # 1. Scan video entries
        videos = get_all_videos_fn() or []
        for video in videos:
            metadata = video.get("metadata", {})

            if group := metadata.get("group"):
                groups.add(str(group))

            multi_outputs = video.get("multi_aquarium_outputs", {})
            for output in multi_outputs.values():
                if group := output.get("group"):
                    groups.add(str(group))

        # 2. Check metadata.csv if available
        if metadata_df is not None and "group" in metadata_df.columns:
            for g in metadata_df["group"].dropna().unique():
                groups.add(str(g))

        return sorted(list(groups))
