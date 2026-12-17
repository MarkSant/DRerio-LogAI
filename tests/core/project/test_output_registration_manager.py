"""
Extended unit tests for OutputRegistrationManager in project/output_registration_manager.py.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from zebtrack.core.detection import ZoneData
from zebtrack.core.project.output_registration_manager import (
    LEGACY_NO_DAY_DIRNAME,
    LEGACY_NO_GROUP_DIRNAME,
    LEGACY_NO_SUBJECT_DIRNAME,
    LIVE_REFERENCE_FRAME_STEM,
    REFERENCE_ZONES_DIRNAME,
    OutputRegistrationManager,
    resolve_entry_results_dir,
    should_use_per_video_results_dir,
)


class TestOutputRegistrationManagerExtended:
    """Test OutputRegistrationManager resolution and registration."""

    @pytest.fixture
    def manager(self) -> OutputRegistrationManager:
        return OutputRegistrationManager()

    def test_sanitize_path_component(self, manager: OutputRegistrationManager):
        res = manager._sanitize_path_component("Grupo 1 / Ação", fallback="indefinido")
        assert res == "Grupo_1_Acao"
        assert manager._sanitize_path_component("", fallback="indefinido") == "indefinido"
        assert manager._sanitize_path_component(None, fallback="default") == "default"

    def test_format_group_component(self, manager: OutputRegistrationManager):
        assert manager._format_group_component({"group": "Controle"}) == "Grupo_Controle"
        res = manager._format_group_component({"group_display_name": "Controle"})
        assert res == "Grupo_Controle"
        assert manager._format_group_component(None) == LEGACY_NO_GROUP_DIRNAME
        assert manager._format_group_component({}) == LEGACY_NO_GROUP_DIRNAME

    def test_format_day_component(self, manager: OutputRegistrationManager):
        assert manager._format_day_component({"day": 1}) == "Dia_01"
        assert manager._format_day_component({"day": "2"}) == "Dia_02"
        assert manager._format_day_component({"day": "Dia_03"}) == "Dia_03"
        assert manager._format_day_component(None) == LEGACY_NO_DAY_DIRNAME
        assert manager._format_day_component({}) == LEGACY_NO_DAY_DIRNAME

    def test_format_subject_component(self, manager: OutputRegistrationManager):
        assert manager._format_subject_component({"subject": 5}) == "Sujeito_05"
        assert manager._format_subject_component({"subject_id": "12"}) == "Sujeito_12"
        assert manager._format_subject_component({"animal": "3"}) == "Sujeito_03"
        assert manager._format_subject_component(None) == LEGACY_NO_SUBJECT_DIRNAME
        assert manager._format_subject_component({}) == LEGACY_NO_SUBJECT_DIRNAME

    def test_resolve_results_directory_live_reference_frame(
        self, manager: OutputRegistrationManager, tmp_path: Path
    ):
        res = manager.resolve_results_directory(
            LIVE_REFERENCE_FRAME_STEM,
            project_path=tmp_path,
        )
        assert res == tmp_path / REFERENCE_ZONES_DIRNAME

    def test_resolve_results_directory_with_metadata(
        self, manager: OutputRegistrationManager, tmp_path: Path
    ):
        meta = {"group": "CBD", "day": 1, "subject": 3}
        res = manager.resolve_results_directory(
            "exp1",
            project_path=tmp_path,
            metadata=meta,
        )
        expected = tmp_path / "Grupo_CBD" / "Dia_01" / "Sujeito_03"
        assert res == expected

    def test_resolve_results_directory_forwards_video_path_to_metadata_lookup(
        self, manager: OutputRegistrationManager, tmp_path: Path
    ):
        """The lookup must receive video_path, not just the (ambiguous) stem.

        The stem repeats across days in a longitudinal project, so a lookup by id
        alone resolves to whichever day comes first — and this directory is where
        the summary parquet is written, so day 2 would overwrite day 1.
        """
        by_path = {
            "/vids/Dia_1/CECT_4/CECT_4.mp4": {"group": "CEC", "day": 1, "subject": 4},
            "/vids/Dia_2/CECT_4/CECT_4.mp4": {"group": "CEC", "day": 2, "subject": 4},
        }

        def lookup(experiment_id, video_path=None):
            return by_path.get(str(video_path), by_path["/vids/Dia_1/CECT_4/CECT_4.mp4"])

        res = manager.resolve_results_directory(
            "CECT_4",
            project_path=tmp_path,
            video_path="/vids/Dia_2/CECT_4/CECT_4.mp4",
            get_metadata_for_experiment_fn=lookup,
        )

        assert res == tmp_path / "Grupo_CEC" / "Dia_02" / "Sujeito_04"

    def test_resolve_results_directory_explicit_metadata_skips_lookup(
        self, manager: OutputRegistrationManager, tmp_path: Path
    ):
        """Live sessions pass metadata explicitly; the lookup must not run."""
        lookup = MagicMock()

        res = manager.resolve_results_directory(
            "exp1",
            project_path=tmp_path,
            metadata={"group": "CBD", "day": 3, "subject": 7},
            get_metadata_for_experiment_fn=lookup,
        )

        lookup.assert_not_called()
        assert res == tmp_path / "Grupo_CBD" / "Dia_03" / "Sujeito_07"

    def test_resolve_results_directory_no_project_path(
        self, manager: OutputRegistrationManager, tmp_path: Path
    ):
        video = tmp_path / "video.mp4"
        res = manager.resolve_results_directory(
            "video",
            project_path=None,
            video_path=str(video),
        )
        assert res == tmp_path / "video_results"

    def test_register_batch_outputs_and_get(self, manager: OutputRegistrationManager):
        project_data: dict = {"project_name": "TestProj"}
        save_fn = MagicMock()

        manager.register_batch_outputs(
            batch_id="batch_01",
            unified_excel="/reports/summary.xlsx",
            session_count=5,
            project_data=project_data,
            project_path="/proj",
            save_project_fn=save_fn,
            group="Control",
        )

        reports = manager.get_batch_reports(project_data)
        assert "batch_01" in reports
        assert reports["batch_01"]["session_count"] == 5
        assert reports["batch_01"]["group"] == "Control"
        save_fn.assert_called_once()


# ---------------------------------------------------------------------------
# TASK-087: the Grupo_X/Dia_Y/Sujeito_Z contract and output registration.
# ---------------------------------------------------------------------------

REGEX_PATTERNS = {
    "group_pattern": "G(\\d+)",
    "day_pattern": "D(\\d+)",
    "subject_pattern": "S(\\d+)",
}


class TestFolderComponents:
    @pytest.mark.parametrize(
        ("metadata", "expected"),
        [
            ({"day": "Dia 3"}, "Dia_03"),
            ({"dia": "day12"}, "Dia_12"),
            ({"day_id": "Dia final"}, "Dia_Dia_final"),
            ({"day": 2.0}, "Dia_02"),
            ({"day": 2.5}, "Dia_2.5"),
            ({"day": "semana"}, "Dia_semana"),
            ({"day": ""}, "Dia_Indefinido"),
            (None, "Dia_Indefinido"),
        ],
    )
    def test_day_component(self, metadata, expected):
        assert OutputRegistrationManager()._format_day_component(metadata) == expected

    @pytest.mark.parametrize(
        ("metadata", "expected"),
        [
            ({"subject": 7}, "Sujeito_07"),
            ({"subject_id": "3.0"}, "Sujeito_03"),
            ({"animal": 1.5}, "Sujeito_1.5"),
            ({"sujeito": "Rato A"}, "Sujeito_Rato_A"),
            ({}, "Sujeito_Indefinido"),
        ],
    )
    def test_subject_component(self, metadata, expected):
        assert OutputRegistrationManager()._format_subject_component(metadata) == expected

    def test_group_display_name_wins_over_the_group_id(self):
        manager = OutputRegistrationManager()

        assert manager._format_group_component({"group": "G1", "group_display_name": "Ação 1"}) == (
            "Grupo_Acao_1"
        )
        assert manager._format_group_component({"group_label": "", "group": "B"}) == "Grupo_B"

    def test_homonymous_videos_resolve_to_their_own_day_folder(self, tmp_path):
        entries = {
            "Dia_1/CECT_4/CECT_4.mp4": {"day": 1, "group": "Ctrl", "subject": 4},
            "Dia_2/CECT_4/CECT_4.mp4": {"day": 2, "group": "Ctrl", "subject": 4},
        }

        def lookup(experiment_id, video_path):
            return entries[video_path]

        manager = OutputRegistrationManager()
        folders = [
            manager.resolve_results_directory(
                "CECT_4",
                project_path=tmp_path,
                video_path=path,
                get_metadata_for_experiment_fn=lookup,
            )
            for path in entries
        ]

        assert folders == [
            tmp_path / "Grupo_Ctrl" / "Dia_01" / "Sujeito_04",
            tmp_path / "Grupo_Ctrl" / "Dia_02" / "Sujeito_04",
        ]

    def test_derived_metadata_is_used_when_the_lookup_finds_nothing(self, tmp_path):
        manager = OutputRegistrationManager()

        folder = manager.resolve_results_directory(
            "v",
            project_path=tmp_path,
            video_path="C:/x/v.mp4",
            get_metadata_for_experiment_fn=lambda *a: {},
            derive_processing_metadata_fn=lambda exp, path: {"group": "G", "day": 1},
        )

        assert folder == tmp_path / "Grupo_G" / "Dia_01" / "Sujeito_Indefinido"

    def test_without_project_and_without_video(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        manager = OutputRegistrationManager()

        assert manager.resolve_results_directory("", project_path=None) == (
            tmp_path / "experimento_results"
        )
        assert manager.resolve_results_directory(
            "", project_path=None, metadata={"experiment_id": "E9"}
        ) == (tmp_path / "E9_results")
        assert manager.resolve_results_directory(
            "v_aq2", project_path=None, video_path=str(tmp_path / "v.mp4")
        ) == (tmp_path / "v_aq2_results")


class TestDeriveProcessingMetadata:
    def test_entry_values_fill_the_metadata_without_a_regex(self):
        meta = OutputRegistrationManager().derive_processing_metadata(
            "E1",
            None,
            project_data={},
            find_video_entry_fn=lambda **kw: {"metadata": {"group": "A"}, "day": 0, "group": "B"},
            get_available_groups_fn=list,
        )

        assert meta == {
            "group": "A",
            "day": 0,
            "experiment_id": "E1",
            "video_name": "E1",
            "group_id": "A",
        }

    def test_entry_values_and_the_wizard_regex_fill_the_gaps(self):
        project = {"_wizard_metadata": {"custom_regex_patterns": REGEX_PATTERNS}}

        meta = OutputRegistrationManager().derive_processing_metadata(
            "G2_D3_S4",
            "C:/v/G2_D3_S4.mp4",
            project_data=project,
            find_video_entry_fn=lambda **kw: {"metadata": {"note": "x"}, "day": 0, "subject": ""},
            get_available_groups_fn=lambda: ["G01", "G02"],
        )

        assert meta == {
            "note": "x",
            "day": "3",
            "group": "G02",
            "subject": "4",
            "experiment_id": "G2_D3_S4",
            "video_name": "G2_D3_S4",
            "group_id": "G02",
        }

    def test_display_name_becomes_the_label_and_bad_regex_is_ignored(self):
        project = {"_wizard_metadata": {"custom_regex_patterns": {"group_pattern": "("}}}

        meta = OutputRegistrationManager().derive_processing_metadata(
            "E1",
            "C:/v/E1.mp4",
            project_data=project,
            find_video_entry_fn=lambda **kw: {"group_display_name": "Nice"},
            get_available_groups_fn=list,
        )

        assert meta == {
            "group_display_name": "Nice",
            "group_label": "Nice",
            "experiment_id": "E1",
            "video_name": "E1",
        }

    @pytest.mark.parametrize(
        ("raw", "groups", "expected"),
        [
            ("", ["G01"], "Sem_Grupo"),
            ("3", [], "3"),
            ("G02", ["G02"], "G02"),
            ("2", ["Ctrl", "G2"], "G2"),
            ("x", ["G1"], "x"),
            ("9", ["G1"], "9"),
        ],
    )
    def test_resolve_group_name(self, raw, groups, expected):
        assert OutputRegistrationManager.resolve_group_name(raw, groups) == expected


class TestRegisterProcessingOutputs:
    def _register(self, tmp_path, entry, **kwargs):
        batches: list = []
        saves: list[int] = []

        def find(path=None, experiment_id=None):
            return entry if entry is not None and (entry.get("path") == path or batches) else None

        def add(videos, save_project=True):
            batches.append(videos)
            if entry is not None:
                entry.update(videos[0])

        ok = OutputRegistrationManager().register_processing_outputs(
            tmp_path / "v.mp4",
            project_path=tmp_path,
            find_video_entry_fn=find,
            add_video_batch_fn=add,
            get_zone_data_fn=lambda path, fallback_to_global: ZoneData(),
            save_project_fn=lambda: saves.append(1),
            **kwargs,
        )
        return ok, batches, saves

    def test_unknown_video_is_added_with_its_metadata(self, tmp_path):
        entry: dict = {"path": "never-matches"}

        ok, batches, saves = self._register(
            tmp_path,
            entry,
            group="Ctrl",
            day="2",
            subject_id="5",
            trajectory_path=str(tmp_path / "3.parquet"),
            polygon_source="auto",
        )

        assert ok is True
        assert batches == [
            [
                {
                    "path": (tmp_path / "v.mp4").as_posix(),
                    "status": "processing",
                    "group": "Ctrl",
                    "day": "2",
                    "subject": "5",
                }
            ]
        ]
        assert entry["metadata"] == {
            "group": "Ctrl",
            "day": "2",
            "subject": "5",
            "polygon_source": "auto",
        }
        assert entry["status"] == "processed"
        assert saves == [1]

    def test_video_that_cannot_be_added_is_not_registered(self, tmp_path):
        ok, batches, saves = self._register(tmp_path, None)

        assert ok is False
        assert batches == [[{"path": (tmp_path / "v.mp4").as_posix(), "status": "processing"}]]
        assert saves == []

    def test_zone_files_on_disk_set_the_flags_of_a_live_recording(self, tmp_path):
        results = tmp_path / "live_analysis_sessions" / "s1"
        results.mkdir(parents=True)
        (results / "1_ProcessingArea_s1.parquet").write_bytes(b"a")
        (results / "2_AreasOfInterest_s1.parquet").write_bytes(b"r")
        entry = {"path": (tmp_path / "v.mp4").as_posix(), "metadata": {"group": "Keep"}}

        ok, _batches, saves = self._register(
            tmp_path,
            entry,
            results_dir=str(results),
            group="Ignored",
            summary_excel=str(results / "s.xlsx"),
            report_path=str(results / "r.docx"),
        )

        assert ok is True
        assert entry["metadata"] == {"group": "Keep"}
        assert entry["results_dir"] == results.as_posix()
        assert entry["parquet_files"] == {
            "arena": (results / "1_ProcessingArea_s1.parquet").as_posix(),
            "rois": (results / "2_AreasOfInterest_s1.parquet").as_posix(),
            "summary_excel": (results / "s.xlsx").as_posix(),
            "report_docx": (results / "r.docx").as_posix(),
        }
        assert (entry["has_arena"], entry["has_rois"], entry["has_summary"]) == (True, True, True)
        assert "status" not in entry and saves == [1]

    def test_registering_the_same_outputs_twice_does_not_save_again(self, tmp_path):
        entry = {"path": (tmp_path / "v.mp4").as_posix()}
        traj = str(tmp_path / "3.parquet")
        self._register(tmp_path, entry, trajectory_path=traj, summary_parquet=traj)

        ok, _batches, saves = self._register(
            tmp_path, entry, trajectory_path=traj, summary_parquet=traj
        )

        assert ok is True and saves == []

    def test_missing_results_dir_is_skipped(self, tmp_path):
        entry = {"path": (tmp_path / "v.mp4").as_posix()}

        self._register(tmp_path, entry, results_dir=str(tmp_path / "nowhere"))

        assert "has_arena" not in entry

    def test_a_live_trial_is_stored_on_the_entry(self, tmp_path):
        """TASK-089 S5: the session's trial reaches the entry the reports read."""
        entry = {"path": (tmp_path / "v.mp4").as_posix()}
        traj = str(tmp_path / "3.parquet")

        ok, _batches, saves = self._register(tmp_path, entry, trajectory_path=traj, trial=2)

        assert ok is True
        assert entry["trial"] == 2 and entry["metadata"]["trial"] == 2
        assert saves == [1]

    def test_a_trial_alone_is_saved(self, tmp_path):
        entry = {"path": (tmp_path / "v.mp4").as_posix()}
        traj = str(tmp_path / "3.parquet")
        self._register(tmp_path, entry, trajectory_path=traj)

        _ok, _batches, saves = self._register(tmp_path, entry, trajectory_path=traj, trial=3)
        assert entry["metadata"]["trial"] == 3 and saves == [1]

        _ok, _batches, saves = self._register(tmp_path, entry, trajectory_path=traj, trial=3)
        assert saves == []

    def test_without_a_trial_no_key_is_written(self, tmp_path):
        entry = {"path": (tmp_path / "v.mp4").as_posix()}

        self._register(tmp_path, entry, trajectory_path=str(tmp_path / "3.parquet"))

        assert "trial" not in entry and "trial" not in entry.get("metadata", {})


class TestMultiAquariumRegistration:
    def test_directories_are_created_only_for_aquariums_with_a_group(self, tmp_path):
        dirs = OutputRegistrationManager().resolve_multi_aquarium_results_directories(
            "v",
            [{"aquarium_id": 0, "group": "A", "subject_id": "1", "day": 2}, {"aquarium_id": 1}],
            project_path=tmp_path,
        )

        assert dirs == {
            0: tmp_path / "Grupo_A" / "Dia_02" / "Sujeito_01",
            1: tmp_path / "Grupo_Sem_Grupo" / "Dia_01" / "Sujeito_Indefinido",
        }
        assert dirs[0].is_dir() and not dirs[1].exists()
        assert (
            OutputRegistrationManager().resolve_multi_aquarium_results_directories(
                "v", [{}], project_path=None
            )
            == {}
        )

    def test_a_declared_trial_goes_under_every_aquarium_subject_folder(self, tmp_path):
        """TASK-089 (CONTRACTS 3.4): the batch sequential path gets Tentativa_N too."""
        configs: list[dict] = [
            {"aquarium_id": 0, "group": "A", "subject_id": "1", "day": 2},
            {"aquarium_id": 1},
        ]
        manager = OutputRegistrationManager()

        dirs = manager.resolve_multi_aquarium_results_directories(
            "v", configs, project_path=tmp_path, trial=3
        )

        assert dirs == {
            0: tmp_path / "Grupo_A" / "Dia_02" / "Sujeito_01" / "Tentativa_3",
            1: tmp_path / "Grupo_Sem_Grupo" / "Dia_01" / "Sujeito_Indefinido" / "Tentativa_3",
        }
        assert dirs[0].is_dir()
        assert manager.resolve_multi_aquarium_results_directories(
            "v", configs[:1], project_path=tmp_path, trial=None
        ) == {0: tmp_path / "Grupo_A" / "Dia_02" / "Sujeito_01"}

    def test_outputs_complete_only_when_every_aquarium_has_a_trajectory(self, tmp_path):
        entry: dict = {"num_aquariums": 2}
        saves: list[int] = []
        manager = OutputRegistrationManager()

        def register(outputs):
            return manager.register_multi_aquarium_outputs(
                "C:/v.mp4",
                outputs,
                project_path=tmp_path,
                find_video_entry_fn=lambda path: entry,
                save_project_fn=lambda: saves.append(1),
            )

        register(
            {0: {"results_dir": "C:\\r0", "parquet_files": {"trajectory": "C:\\t0", "x": None}}}
        )
        assert "status" not in entry and "has_summary" not in entry
        register({1: {"parquet_files": {"trajectory": "t1", "summary_excel": "s1"}, "group": "B"}})

        assert entry["status"] == "processed" and entry["has_trajectory"] is True
        assert entry["has_summary"] is True
        # Stored through Path(...).as_posix(): separators normalised on Windows,
        # left alone on POSIX, where a backslash is part of the name.
        assert entry["multi_aquarium_outputs"]["0"] == {
            "results_dir": Path("C:\\r0").as_posix(),
            "parquet_files": {"trajectory": Path("C:\\t0").as_posix(), "x": None},
            "group": "",
            "subject_id": "",
            "day": 1,
            "frame_crop_box": None,
        }
        assert (
            manager.get_multi_aquarium_outputs("C:/v.mp4", find_video_entry_fn=lambda path: entry)
            == entry["multi_aquarium_outputs"]
        )
        assert saves == [1, 1]

    def test_unknown_video_and_single_mode(self):
        manager = OutputRegistrationManager()

        assert (
            manager.register_multi_aquarium_outputs(
                "x.mp4",
                {},
                project_path=None,
                find_video_entry_fn=lambda path: None,
                save_project_fn=pytest.fail,
            )
            is False
        )
        assert (
            manager.get_multi_aquarium_outputs("x", find_video_entry_fn=lambda path: None) is None
        )
        assert manager.get_multi_aquarium_outputs("x", find_video_entry_fn=lambda path: {}) is None

    def test_batch_reports_need_a_project(self):
        manager = OutputRegistrationManager()

        assert (
            manager.register_batch_outputs(
                "b", "x.xlsx", 1, project_data={}, project_path=None, save_project_fn=pytest.fail
            )
            is False
        )
        assert OutputRegistrationManager.get_batch_reports({}) == {}


class TestPerVideoResultsDirWithoutDesign:
    """A project without group/day/subject gives each video its own folder.

    Regression: a pre-recorded Barnes project created with no design sent every
    video to ``Grupo_Sem_Grupo/Dia_Indefinido/Sujeito_Indefinido``. The videos'
    outputs piled up in one folder.
    """

    @pytest.fixture
    def manager(self) -> OutputRegistrationManager:
        return OutputRegistrationManager()

    def test_no_design_resolves_to_a_folder_named_after_the_video(
        self, manager: OutputRegistrationManager, tmp_path: Path
    ):
        res = manager.resolve_results_directory(
            "WhatsApp Video 1",
            project_path=tmp_path,
            video_path="C:/videos/WhatsApp Video 1.mp4",
            metadata={"experiment_id": "WhatsApp Video 1", "video_name": "WhatsApp Video 1"},
            per_video_fallback=True,
        )
        assert res == tmp_path / "WhatsApp_Video_1"

    def test_two_videos_without_design_never_share_a_folder(
        self, manager: OutputRegistrationManager, tmp_path: Path
    ):
        first = manager.resolve_results_directory(
            "a", project_path=tmp_path, video_path="/v/a.mp4", per_video_fallback=True
        )
        second = manager.resolve_results_directory(
            "b", project_path=tmp_path, video_path="/v/b.mp4", per_video_fallback=True
        )
        assert first == tmp_path / "a"
        assert second == tmp_path / "b"

    def test_without_the_flag_the_legacy_hierarchy_stays(
        self, manager: OutputRegistrationManager, tmp_path: Path
    ):
        """Live and type-less projects keep their own rules."""
        res = manager.resolve_results_directory("a", project_path=tmp_path, video_path="/v/a.mp4")
        assert res == (
            tmp_path / LEGACY_NO_GROUP_DIRNAME / LEGACY_NO_DAY_DIRNAME / LEGACY_NO_SUBJECT_DIRNAME
        )

    def test_a_partial_design_keeps_the_hierarchy(
        self, manager: OutputRegistrationManager, tmp_path: Path
    ):
        res = manager.resolve_results_directory(
            "a",
            project_path=tmp_path,
            video_path="/v/a.mp4",
            metadata={"group": "CBD"},
            per_video_fallback=True,
        )
        assert res == tmp_path / "Grupo_CBD" / LEGACY_NO_DAY_DIRNAME / LEGACY_NO_SUBJECT_DIRNAME

    def test_metadata_without_design_still_runs_the_lookup(
        self, manager: OutputRegistrationManager, tmp_path: Path
    ):
        """An experiment id alone is no reason to skip the entry's design."""
        lookup = MagicMock(return_value={"group": "CBD", "day": 2, "subject": 5})

        res = manager.resolve_results_directory(
            "a",
            project_path=tmp_path,
            video_path="/v/a.mp4",
            metadata={"experiment_id": "a"},
            get_metadata_for_experiment_fn=lookup,
            per_video_fallback=True,
        )

        lookup.assert_called_once_with("a", "/v/a.mp4")
        assert res == tmp_path / "Grupo_CBD" / "Dia_02" / "Sujeito_05"

    def test_derived_design_is_used_when_the_lookup_has_none(
        self, manager: OutputRegistrationManager, tmp_path: Path
    ):
        derive = MagicMock(return_value={"group": "G", "day": 1, "subject": 2})

        res = manager.resolve_results_directory(
            "a",
            project_path=tmp_path,
            video_path="/v/a.mp4",
            get_metadata_for_experiment_fn=MagicMock(return_value={}),
            derive_processing_metadata_fn=derive,
            per_video_fallback=True,
        )

        assert res == tmp_path / "Grupo_G" / "Dia_01" / "Sujeito_02"

    def test_homonymous_videos_get_their_folder_name_appended(
        self, manager: OutputRegistrationManager, tmp_path: Path
    ):
        """The stem is not unique: Dia_1/rato.mp4 and Dia_2/rato.mp4."""
        siblings = ["/in/Dia_1/rato.mp4", "/in/Dia_2/rato.mp4", "/in/Dia_2/outro.mp4"]

        def resolve(video_path: str) -> Path:
            return manager.resolve_results_directory(
                Path(video_path).stem,
                project_path=tmp_path,
                video_path=video_path,
                per_video_fallback=True,
                sibling_video_paths_fn=lambda: siblings,
            )

        assert resolve("/in/Dia_1/rato.mp4") == tmp_path / "rato__Dia_1"
        assert resolve("/in/Dia_2/rato.mp4") == tmp_path / "rato__Dia_2"
        assert resolve("/in/Dia_2/outro.mp4") == tmp_path / "outro"

    def test_the_video_itself_is_not_its_own_homonym(
        self, manager: OutputRegistrationManager, tmp_path: Path
    ):
        res = manager.resolve_results_directory(
            "rato",
            project_path=tmp_path,
            video_path="/in/Dia_1/rato.mp4",
            per_video_fallback=True,
            sibling_video_paths_fn=lambda: ["/in/Dia_1/rato.mp4"],
        )
        assert res == tmp_path / "rato"

    def test_an_explicit_experiment_id_names_the_folder(
        self, manager: OutputRegistrationManager, tmp_path: Path
    ):
        """Sequential multi-aquarium passes <stem>_aqN: one folder per aquarium."""
        res = manager.resolve_results_directory(
            "a_aq2",
            project_path=tmp_path,
            video_path="/v/a.mp4",
            metadata={"group": "", "subject": "", "day": ""},
            per_video_fallback=True,
        )
        assert res == tmp_path / "a_aq2"

    @pytest.mark.parametrize(
        ("metadata", "expected"),
        [
            (None, False),
            ({}, False),
            ({"experiment_id": "a", "video_name": "a"}, False),
            ({"group": ""}, False),
            ({"group": "G"}, True),
            ({"day_id": 1}, True),
            ({"sujeito": "3"}, True),
        ],
    )
    def test_has_design_metadata(self, metadata, expected):
        assert OutputRegistrationManager.has_design_metadata(metadata) is expected

    @pytest.mark.parametrize(
        ("project_data", "expected"),
        [
            (None, False),
            ({}, False),
            ({"project_type": "live"}, False),
            ({"project_type": "pre-recorded"}, True),
        ],
    )
    def test_should_use_per_video_results_dir(self, project_data, expected):
        assert should_use_per_video_results_dir(project_data) is expected


class TestResolveEntryResultsDir:
    """Readers of results use the folder the worker wrote to."""

    def test_stored_results_dir_wins(self, tmp_path: Path):
        resolve = MagicMock()
        entry = {"results_dir": str(tmp_path / "Grupo_Sem_Grupo"), "metadata": {}}

        res = resolve_entry_results_dir("/v/a.mp4", entry, resolve_results_directory_fn=resolve)

        assert res == tmp_path / "Grupo_Sem_Grupo"
        resolve.assert_not_called()

    def test_registered_trajectory_folder_is_next(self, tmp_path: Path):
        resolve = MagicMock()
        trajectory = tmp_path / "x" / "3_CoordMovimento_a.parquet"
        entry = {"parquet_files": {"trajectory": str(trajectory)}}

        res = resolve_entry_results_dir("/v/a.mp4", entry, resolve_results_directory_fn=resolve)

        assert res == tmp_path / "x"
        resolve.assert_not_called()

    def test_resolver_gets_the_entry_design_and_no_placeholders(self, tmp_path: Path):
        resolve = MagicMock(return_value=tmp_path / "r")
        entry = {"group": "G", "subject": "S1", "metadata": {"day": "Dia_1"}}

        res = resolve_entry_results_dir(
            "/v/a.mp4", entry, experiment_id="exp", resolve_results_directory_fn=resolve
        )

        assert res == tmp_path / "r"
        resolve.assert_called_once_with(
            experiment_id="exp",
            video_path="/v/a.mp4",
            metadata={"day": "Dia_1", "group": "G", "subject": "S1"},
        )

    def test_without_an_entry_the_resolver_looks_it_up_itself(self, tmp_path: Path):
        resolve = MagicMock(return_value=tmp_path / "r")

        resolve_entry_results_dir("/v/a.mp4", None, resolve_results_directory_fn=resolve)

        resolve.assert_called_once_with(experiment_id="a", video_path="/v/a.mp4", metadata=None)


class TestProjectManagerResultsDirWiring:
    """ProjectManager turns the per-video folder on for non-live projects only."""

    @staticmethod
    def _manager(tmp_path: Path, project_type: str | None):
        from zebtrack.core.project.project_manager import ProjectManager

        pm = ProjectManager(settings_obj=None)
        pm.project_path = tmp_path
        pm.project_data = {
            "batches": [
                {
                    "videos": [
                        {"path": "/in/Dia_1/rato.mp4", "metadata": {}},
                        {"path": "/in/Dia_2/rato.mp4", "metadata": {}},
                        {"path": "/in/solo.mp4", "metadata": {}},
                    ]
                }
            ]
        }
        if project_type:
            pm.project_data["project_type"] = project_type
        return pm

    def test_prerecorded_project_without_design(self, tmp_path: Path):
        pm = self._manager(tmp_path, "pre-recorded")

        assert pm.resolve_results_directory("solo", video_path="/in/solo.mp4") == (
            tmp_path / "solo"
        )
        assert pm.resolve_results_directory("rato", video_path="/in/Dia_2/rato.mp4") == (
            tmp_path / "rato__Dia_2"
        )

    def test_live_project_keeps_the_legacy_layout(self, tmp_path: Path):
        pm = self._manager(tmp_path, "live")

        assert pm.resolve_results_directory("solo", video_path="/in/solo.mp4") == (
            tmp_path / LEGACY_NO_GROUP_DIRNAME / LEGACY_NO_DAY_DIRNAME / LEGACY_NO_SUBJECT_DIRNAME
        )

    def test_copying_zones_leaves_the_target_active(self, tmp_path: Path):
        """The copy activates the source to sync it; the target must be active after."""
        pm = self._manager(tmp_path, "pre-recorded")
        pm.parquet_io_manager = MagicMock()
        pm.parquet_io_manager.copy_zone_parquet_files.side_effect = (
            lambda source, target, **kw: kw["set_active_zone_video_fn"](source) or {}
        )

        pm.copy_zone_parquet_files("/in/Dia_1/rato.mp4", "/in/solo.mp4", persist=False)

        from zebtrack.core.project.video_manager import VideoManager

        assert pm.get_active_zone_video() == VideoManager.normalize_path("/in/solo.mp4")


class TestTrialFolders:
    """``Tentativa_N/`` under the design folder, only in a trials project (TASK-089, C§3)."""

    LAB_PATTERN = r"-(\d+)\.\w+$"

    def _manager(self, tmp_path: Path, *, pattern: str | None = LAB_PATTERN, **project):
        from zebtrack.core.project.project_manager import ProjectManager

        pm = ProjectManager(settings_obj=None)
        pm.project_path = tmp_path
        design = {"group": "GC", "day": 1, "subject": 1}
        pm.project_data = {
            "project_type": "pre-recorded",
            "batches": [
                {
                    "videos": [
                        {"path": "/in/VideosGC-Dia1/GC1-1.mp4", "metadata": dict(design)},
                        {"path": "/in/VideosGC-Dia1/GC1-2.mp4", "metadata": dict(design)},
                        {"path": "/in/VideosGC-Dia1/GC1-3.mp4", "metadata": {**design, "trial": 1}},
                        {"path": "/in/VideosGC-Dia1/solo-2.mp4", "metadata": {}},
                    ]
                }
            ],
            **project,
        }
        if pattern is not None:
            pm.project_data["_wizard_metadata"] = {
                "custom_regex_patterns": {"trial_pattern": pattern}
            }
        return pm

    @staticmethod
    def _subject(tmp_path: Path) -> Path:
        return tmp_path / "Grupo_GC" / "Dia_01" / "Sujeito_01"

    def test_each_trial_gets_its_own_folder_from_the_pattern(self, tmp_path: Path):
        pm = self._manager(tmp_path)

        for trial in (1, 2):
            path = f"/in/VideosGC-Dia1/GC1-{trial}.mp4"
            assert pm.resolve_results_directory(f"GC1-{trial}", video_path=path) == (
                self._subject(tmp_path) / f"Tentativa_{trial}"
            )

    def test_the_stored_trial_wins_over_the_pattern(self, tmp_path: Path):
        pm = self._manager(tmp_path)

        assert pm.resolve_results_directory("GC1-3", video_path="/in/VideosGC-Dia1/GC1-3.mp4") == (
            self._subject(tmp_path) / "Tentativa_1"
        )

    @staticmethod
    def _corrupt_trial_warnings(logs: list) -> list[tuple]:
        return [
            (e["event"], e.get("path"), e.get("value"))
            for e in logs
            if e["event"] == "trial_policy.entry_trial.invalid"
        ]

    def test_a_corrupt_stored_trial_is_warned_once_naming_the_video(self, tmp_path: Path):
        """Hub review #5: the warning names the video, and the caller passing the
        entry's own metadata does not make it a second, path-less "explicit" read."""
        import structlog.testing

        pm = self._manager(tmp_path)
        video = "/in/VideosGC-Dia1/GC1-2.mp4"
        entry = pm.find_video_entry(path=video)
        assert entry is not None
        entry["metadata"]["trial"] = "x"

        with structlog.testing.capture_logs() as logs:
            res = pm.resolve_results_directory(
                "GC1-2", video_path=video, metadata=entry["metadata"]
            )
            derived = pm.derive_processing_metadata(video_path=video, experiment_id="GC1-2")

        assert res == self._subject(tmp_path) / "Tentativa_2"  # falls to the pattern
        assert derived["trial"] == 2
        assert self._corrupt_trial_warnings(logs) == [
            ("trial_policy.entry_trial.invalid", video, "'x'"),
            ("trial_policy.entry_trial.invalid", video, "'x'"),
        ]  # one per call, never path-less

    def test_a_corrupt_explicit_trial_names_the_video(self, tmp_path: Path):
        import structlog.testing

        pm = self._manager(tmp_path)
        video = "/in/VideosGC-Dia1/GC1-2.mp4"

        with structlog.testing.capture_logs() as logs:
            res = pm.resolve_results_directory(
                "GC1-2",
                video_path=video,
                metadata={"group": "GC", "day": 1, "subject": 1, "trial": 0},
            )

        assert res == self._subject(tmp_path) / "Tentativa_2"
        assert self._corrupt_trial_warnings(logs) == [
            ("trial_policy.entry_trial.invalid", video, "0")
        ]

    def test_a_trial_in_the_callers_metadata_is_explicit(self, tmp_path: Path):
        pm = self._manager(tmp_path)

        res = pm.resolve_results_directory(
            "GC1-2",
            video_path="/in/VideosGC-Dia1/GC1-2.mp4",
            metadata={"group": "GC", "day": 1, "subject": 1, "trial": 3},
        )

        assert res == self._subject(tmp_path) / "Tentativa_3"

    def test_the_entry_found_by_path_gives_its_stored_trial_to_a_design_caller(
        self, tmp_path: Path
    ):
        """The sequential path passes the aquarium's design, never the trial: the
        video's entry (found by path) still decides it, even stored at top level."""
        pm = self._manager(tmp_path)
        entry = pm.find_video_entry(path="/in/VideosGC-Dia1/GC1-2.mp4")
        assert entry is not None
        entry["trial"] = 3

        res = pm.resolve_results_directory(
            "GC1-2_aq1",
            video_path="/in/VideosGC-Dia1/GC1-2.mp4",
            metadata={"group": "CTRL", "day": 1, "subject": 4},
        )

        assert res == tmp_path / "Grupo_CTRL" / "Dia_01" / "Sujeito_04" / "Tentativa_3"

    def test_an_unregistered_video_reads_the_pattern_on_its_own_path(self, tmp_path: Path):
        pm = self._manager(tmp_path)

        res = pm.resolve_results_directory(
            "GC9-2",
            video_path="/elsewhere/GC9-2.mp4",
            metadata={"group": "GC", "day": 1, "subject": 9},
        )

        assert res == tmp_path / "Grupo_GC" / "Dia_01" / "Sujeito_09" / "Tentativa_2"

    def test_a_video_the_pattern_misses_defaults_to_trial_one(self, tmp_path: Path):
        pm = self._manager(tmp_path)

        res = pm.resolve_results_directory(
            "GC9", video_path="/elsewhere/GC9.mp4", metadata={"group": "GC", "subject": 9}
        )

        assert res == tmp_path / "Grupo_GC" / "Dia_Indefinido" / "Sujeito_09" / "Tentativa_1"

    def test_a_design_less_video_keeps_its_per_video_folder(self, tmp_path: Path):
        pm = self._manager(tmp_path)

        assert pm.resolve_results_directory(
            "solo-2", video_path="/in/VideosGC-Dia1/solo-2.mp4"
        ) == (tmp_path / "solo-2")

    def test_a_live_session_without_a_design_gets_no_trial_folder(self, tmp_path: Path):
        """A live project has no per-video fallback: a design-less result goes to the
        legacy ``Grupo_Sem_Grupo/Dia_Indefinido/Sujeito_Indefinido`` and never under
        a trial (no design, no trial, CONTRACTS §3.2)."""
        pm = self._manager(tmp_path, pattern=None, trials_per_day=3, project_type="live")

        res = pm.resolve_results_directory("orphan-2", video_path="/elsewhere/orphan-2.mp4")

        assert res == (
            tmp_path / LEGACY_NO_GROUP_DIRNAME / LEGACY_NO_DAY_DIRNAME / LEGACY_NO_SUBJECT_DIRNAME
        )

    def test_a_live_project_with_trials_per_day_defaults_to_trial_one(self, tmp_path: Path):
        pm = self._manager(tmp_path, pattern=None, trials_per_day=3, project_type="live")
        design = {"group": "CTRL", "day": "Dia_1", "subject_id": 2}

        assert pm.resolve_results_directory("day1_CTRL_2", metadata=design) == (
            tmp_path / "Grupo_CTRL" / "Dia_01" / "Sujeito_02" / "Tentativa_1"
        )
        assert pm.resolve_results_directory("day1_CTRL_2_t2", metadata={**design, "trial": 2}) == (
            tmp_path / "Grupo_CTRL" / "Dia_01" / "Sujeito_02" / "Tentativa_2"
        )

    @pytest.mark.parametrize("project", [{}, {"trials_per_day": 1}])
    def test_a_project_without_trials_never_gets_the_level(self, tmp_path: Path, project):
        pm = self._manager(tmp_path, pattern=None, **project)

        for name in ("GC1-1", "GC1-2", "GC1-3"):
            res = pm.resolve_results_directory(name, video_path=f"/in/VideosGC-Dia1/{name}.mp4")
            assert res == self._subject(tmp_path), f"{name} got a trial folder"
        res = pm.resolve_results_directory(
            "GC1-2", metadata={"group": "GC", "day": 1, "subject": 1, "trial": 2}
        )
        assert res == self._subject(tmp_path)

    def test_resolve_entry_results_dir_learns_the_trial_only_in_the_resolver(self, tmp_path):
        pm = self._manager(tmp_path)
        entry = pm.find_video_entry(path="/in/VideosGC-Dia1/GC1-2.mp4")

        assert resolve_entry_results_dir(
            "/in/VideosGC-Dia1/GC1-2.mp4",
            entry,
            resolve_results_directory_fn=pm.resolve_results_directory,
        ) == (self._subject(tmp_path) / "Tentativa_2")

        entry["results_dir"] = str(tmp_path / "kept")
        assert resolve_entry_results_dir(
            "/in/VideosGC-Dia1/GC1-2.mp4",
            entry,
            resolve_results_directory_fn=pm.resolve_results_directory,
        ) == (tmp_path / "kept")

    def test_resolving_never_writes_a_trial_to_the_entry(self, tmp_path: Path):
        import copy

        pm = self._manager(tmp_path)
        before = copy.deepcopy(pm.project_data)

        pm.resolve_results_directory("GC1-2", video_path="/in/VideosGC-Dia1/GC1-2.mp4")
        pm.derive_processing_metadata("GC1-2", "/in/VideosGC-Dia1/GC1-2.mp4")

        assert pm.project_data == before

    def test_derived_metadata_carries_the_trial_only_with_trials(self, tmp_path: Path):
        pm = self._manager(tmp_path)
        assert pm.derive_processing_metadata("GC1-2", "/in/VideosGC-Dia1/GC1-2.mp4")["trial"] == 2
        assert pm.derive_processing_metadata("GC1-3", "/in/VideosGC-Dia1/GC1-3.mp4")["trial"] == 1

        plain = self._manager(tmp_path, pattern=None)
        assert "trial" not in plain.derive_processing_metadata(
            "GC1-2", "/in/VideosGC-Dia1/GC1-2.mp4"
        )

    def test_the_bare_manager_without_project_data_has_no_trials(self, tmp_path: Path):
        manager = OutputRegistrationManager()

        res = manager.resolve_results_directory(
            "GC1-2",
            project_path=tmp_path,
            video_path="/in/GC1-2.mp4",
            metadata={"group": "GC", "day": 1, "subject": 1, "trial": 2},
        )

        assert res == self._subject(tmp_path)
