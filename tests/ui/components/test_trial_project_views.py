"""The project views with the Trial dimension (TASK-089, stage S4).

A 2-subject x 3-trial project (the lab's ``GC1-1.mp4`` ... shape) and the same project
without trials: the report tree gains a Trial level, the overview says which trial each
video is and how many a subject has, the video selector snapshot names the trial, and the
two warnings (a video that defaulted to trial 1, a cell with two videos) are listed. A
project without trials draws exactly what it drew before.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from zebtrack.ui.components.project_views.report_tree_builder import ReportTreeBuilder
from zebtrack.ui.components.validation_manager import ValidationManager

PATTERN = r"-(\d+)\.\w+$"
TRIALS = {"_wizard_metadata": {"custom_regex_patterns": {"trial_pattern": PATTERN}}}


class FakeTree:
    """The ``insert`` surface of a Treeview, remembering order."""

    def __init__(self) -> None:
        self.nodes: dict[str, dict[str, Any]] = {}
        self.children: dict[str, list[str]] = {"": []}

    def insert(self, parent, index, iid, text, values=(), open=False):
        assert iid not in self.nodes, f"duplicate iid {iid}"
        self.nodes[iid] = {"parent": parent, "text": text, "values": tuple(values)}
        self.children.setdefault(parent, []).append(iid)
        self.children.setdefault(iid, [])
        return iid

    def texts(self, parent: str) -> list[str]:
        return [self.nodes[iid]["text"] for iid in self.children.get(parent, [])]


class _Factory:
    @staticmethod
    def build_processing_report_artifact_id(parent_id: str, file_path: str) -> str:
        return f"{parent_id}::{Path(file_path).name}"


class _ProjectManager:
    def __init__(self, videos, project_data, project_path=None, project_type="prerecorded"):
        self._videos = videos
        self.project_data = project_data
        self.project_path = project_path
        self._type = project_type

    def get_all_videos(self):
        return self._videos

    def get_project_type(self):
        return self._type

    def find_video_entry(self, path=None, **_kwargs):
        return next((v for v in self._videos if v["path"] == str(path)), None)

    def resolve_results_directory(self, experiment_id=None, video_path=None, metadata=None):
        return ""

    def get_zone_data(self, **_kwargs):
        return None


def _video(
    name: str,
    *,
    subject: str = "1",
    trial: int | None = None,
    results_dir: Path | None = None,
    done: bool = True,
    day: int | str = 1,
) -> dict:
    entry: dict = {
        "path": f"C:/lab/{name}",
        "filename": name,
        "metadata": {"group": "GC", "day": day, "subject": subject},
        "has_arena": True,
        "has_rois": True,
        "has_trajectory": done,
        "has_summary": done,
        "status": "complete" if done else "pending",
        "results_dir": str(results_dir) if results_dir else None,
    }
    if trial is not None:
        entry["metadata"]["trial"] = trial
        entry["trial"] = trial
    return entry


def _lab_videos(root: Path | None = None) -> list[dict]:
    """2 animals x 3 trials, the way the lab records them."""
    videos = []
    for subject in ("1", "2"):
        for trial in (1, 2, 3):
            folder = None
            if root is not None:
                folder = root / "Grupo_GC" / "Dia_01" / f"Sujeito_0{subject}" / f"Tentativa_{trial}"
                folder.mkdir(parents=True, exist_ok=True)
                (folder / f"4_Relatorio_GC{subject}-{trial}.docx").write_bytes(b"x")
                (folder / f"4_Relatorio_GC{subject}-{trial}.xlsx").write_bytes(b"x")
            videos.append(_video(f"GC{subject}-{trial}.mp4", subject=subject, results_dir=folder))
    return videos


def _gui(pm: _ProjectManager) -> SimpleNamespace:
    return SimpleNamespace(
        controller=SimpleNamespace(project_manager=pm),
        _overview_video_index={},
        dialog_manager=None,
    )


@pytest.fixture(autouse=True)
def _stub_gui_module(monkeypatch):
    """The tree builder reads STATUS_SYMBOLS from the GUI module; keep it out of this test."""
    stub = types.SimpleNamespace(
        STATUS_SYMBOLS={"arena": "A", "rois": "R", "trajectory": "T", "summary": "S"}
    )
    monkeypatch.setitem(sys.modules, "zebtrack.ui.gui", stub)


def _tree_for(videos: list[dict], project_data: dict, project_path=None) -> tuple[FakeTree, dict]:
    pm = _ProjectManager(videos, project_data, project_path)
    manager = ValidationManager(_gui(pm))
    builder = ReportTreeBuilder(
        project_manager_getter=lambda: pm,
        validation_manager=manager,
        widget_factory=cast(Any, _Factory()),
        tree_metadata={},
    )
    hierarchy = manager._build_video_hierarchy_data(videos, "")
    builder._load_trial_warnings(videos)
    tree, store = FakeTree(), builder._tree_metadata
    builder.populate_from_hierarchy(tree, hierarchy, "", store)
    builder._insert_trial_warnings_node(tree, store)
    return tree, store


def _subject_node(tree: FakeTree, subject: str) -> str:
    return next(
        iid
        for iid, node in tree.nodes.items()
        if iid.endswith(f"_subject_{subject}") and "_trial_" not in iid
    )


class TestReportTreeWithTrials:
    def test_each_subject_has_a_trial_level_sorted_numerically(self):
        videos = [*_lab_videos(), _video("GC1-10.mp4", subject="1")]

        tree, _store = _tree_for(videos, TRIALS)

        subject = _subject_node(tree, "1")
        assert tree.texts(subject) == [
            "🔁 Trial 1",
            "🔁 Trial 2",
            "🔁 Trial 3",
            "🔁 Trial 10",  # numeric, not "1, 10, 2, 3"
        ]

    def test_the_order_of_the_trials_does_not_depend_on_the_order_of_the_videos(self):
        videos = [_video(f"GC1-{trial}.mp4") for trial in (10, 3, 1, 2)]

        tree, _store = _tree_for(videos, TRIALS)

        assert tree.texts(_subject_node(tree, "1")) == [
            "🔁 Trial 1",
            "🔁 Trial 2",
            "🔁 Trial 3",
            "🔁 Trial 10",
        ]

    def test_the_hierarchy_is_group_day_subject_trial_video(self):
        tree, store = _tree_for(_lab_videos(), TRIALS)

        group = tree.children[""][0]
        assert store[group]["type"] == "group"
        day = tree.children[group][0]
        assert store[day]["type"] == "day"
        subjects = [iid for iid in tree.children[day] if store[iid]["type"] == "subject"]
        assert len(subjects) == 2
        trial = tree.children[subjects[0]][0]
        assert store[trial] == {
            "type": "trial",
            "group_id": "GC",
            "day_id": "Dia_1",
            "subject_id": "1",
            "trial_number": 1,
        }
        (video,) = tree.children[trial]
        assert store[video]["type"] == "video"
        assert store[video]["video_path"] == "C:/lab/GC1-1.mp4"

    def test_every_video_sits_under_the_trial_of_its_own_name(self):
        tree, store = _tree_for(_lab_videos(), TRIALS)

        for iid, meta in store.items():
            if meta["type"] != "video":
                continue
            trial_node = tree.nodes[iid]["parent"]
            expected = int(Path(meta["video_path"]).stem.rsplit("-", 1)[1])
            assert store[trial_node]["trial_number"] == expected

    def test_every_asset_of_every_trial_is_reachable(self, tmp_path):
        videos = _lab_videos(tmp_path)

        tree, store = _tree_for(videos, TRIALS)

        files = sorted(
            Path(meta["file_path"]).relative_to(tmp_path).as_posix()
            for meta in store.values()
            if meta["type"] == "file"
        )
        assert files == sorted(
            f"Grupo_GC/Dia_01/Sujeito_0{s}/Tentativa_{t}/4_Relatorio_GC{s}-{t}.{ext}"
            for s in (1, 2)
            for t in (1, 2, 3)
            for ext in ("docx", "xlsx")
        )
        # each file hangs from the video of ITS trial
        for iid, meta in store.items():
            if meta["type"] != "file":
                continue
            video = tree.nodes[iid]["parent"]
            assert Path(store[video]["video_path"]).stem in Path(meta["file_path"]).name

    def test_the_old_per_aquarium_report_name_is_listed_like_the_new_one(self, tmp_path):
        folder = tmp_path / "Tentativa_1"
        folder.mkdir()
        (folder / "4_Relatorio_CTRL_1_Dia1.docx").write_bytes(b"x")  # processed by 8.1
        (folder / "4_Relatorio_GC1-1_aquarium_2_Tentativa_1.xlsx").write_bytes(b"x")  # 8.2
        videos = [_video("GC1-1.mp4", results_dir=folder)]

        _tree, store = _tree_for(videos, TRIALS)

        names = sorted(Path(m["file_path"]).name for m in store.values() if m["type"] == "file")
        assert names == [
            "4_Relatorio_CTRL_1_Dia1.docx",
            "4_Relatorio_GC1-1_aquarium_2_Tentativa_1.xlsx",
        ]

    def test_a_trial_node_shows_the_status_of_all_its_videos(self):
        videos = [
            _video("GC1-1.mp4", done=True),
            _video("GC1-2.mp4", done=False),
        ]

        tree, store = _tree_for(videos, TRIALS)

        trials = {
            meta["trial_number"]: tree.nodes[iid]
            for iid, meta in store.items()
            if meta["type"] == "trial"
        }
        assert trials[1]["values"] == ("A", "R", "T", "S", "Processed", "")
        assert trials[2]["values"] == ("A", "R", "", "", "Not processed", "")

    def test_a_trial_with_an_unprocessed_video_among_processed_ones_is_not_processed(self):
        videos = [
            _video("GC1-1.mp4", done=True),
            _video("GC1-1b.mp4", done=False),
        ]
        videos[1]["metadata"]["trial"] = 1

        tree, store = _tree_for(videos, TRIALS)

        (trial_iid,) = [i for i, m in store.items() if m["type"] == "trial"]
        assert tree.nodes[trial_iid]["values"][2] == ""  # trajectory: not EVERY video has it
        assert tree.nodes[trial_iid]["values"][4] == "Not processed"

    def test_a_video_without_arena_marks_its_trial_no_arena(self):
        video = _video("GC1-1.mp4")
        video["has_arena"] = False

        tree, store = _tree_for([video], TRIALS)

        (trial_iid,) = [i for i, m in store.items() if m["type"] == "trial"]
        assert tree.nodes[trial_iid]["values"][0] == ""
        assert tree.nodes[trial_iid]["values"][4] == "No Arena"

    def test_a_clean_project_has_no_warning_node(self):
        tree, store = _tree_for(_lab_videos(), TRIALS)

        assert "trial_warnings" not in tree.nodes
        assert not any(meta["type"] == "trial_warnings" for meta in store.values())


class TestTrialWarningsInTheTree:
    def test_a_video_the_pattern_missed_is_listed_and_marked(self):
        videos = [*_lab_videos(), _video("GC2_final.mp4", subject="2")]

        tree, store = _tree_for(videos, TRIALS)

        assert tree.nodes["trial_warnings"]["text"] == "⚠️ Trial warnings"
        listed = [t for t in tree.texts("trial_warnings") if "assumed" in t]
        assert listed == ["GC2_final.mp4: trial 1 assumed (no trial was recorded or found)"]
        marked = [
            node["text"]
            for iid, node in tree.nodes.items()
            if store.get(iid, {}).get("video_path") == "C:/lab/GC2_final.mp4"
            and store[iid]["type"] == "video"
        ]
        assert len(marked) == 1 and "⚠️ trial 1 assumed" in marked[0]

    def test_it_defaulted_to_trial_one_and_was_not_renumbered(self):
        videos = [*_lab_videos(), _video("GC2_final.mp4", subject="2")]

        tree, store = _tree_for(videos, TRIALS)

        video_iid = next(
            i for i, m in store.items() if m.get("video_path") == "C:/lab/GC2_final.mp4"
        )
        trial_iid = tree.nodes[video_iid]["parent"]
        assert store[trial_iid]["trial_number"] == 1
        # ... next to the video that really is trial 1 of that animal: a duplicate cell.
        assert len(tree.children[trial_iid]) == 2

    def test_a_cell_with_two_videos_is_listed_with_both_names(self):
        videos = [_video("GC1-2.mp4"), _video("GC1-2_retake.mp4", trial=2)]

        tree, store = _tree_for(videos, TRIALS)

        listed = [t for t in tree.texts("trial_warnings") if "videos" in t]
        assert listed == ["GC, Day 01, subject 01, Trial 2: 2 videos (GC1-2.mp4, GC1-2_retake.mp4)"]
        (trial_iid,) = [i for i, m in store.items() if m["type"] == "trial"]
        assert tree.nodes[trial_iid]["text"] == "🔁 Trial 2 ⚠️ 2 videos in this trial"

    def test_warning_rows_are_not_actionable_nodes(self):
        videos = [_video("GC1-2.mp4"), _video("GC1-2_retake.mp4", trial=2)]

        _tree, store = _tree_for(videos, TRIALS)

        assert store["trial_warnings"] == {"type": "trial_warnings"}
        assert {m["type"] for i, m in store.items() if i.startswith("trial_warnings_")} == {
            "trial_warning"
        }


class TestReportTreeWithoutTrials:
    def test_the_tree_is_group_day_subject_video_and_nothing_else(self):
        videos = [
            _video("A.mp4", subject="1"),
            _video("B.mp4", subject="1"),
            _video("C.mp4", subject="2"),
        ]

        tree, store = _tree_for(videos, {})

        assert {meta["type"] for meta in store.values()} == {"group", "day", "subject", "video"}
        subject = _subject_node(tree, "1")
        assert [store[i]["type"] for i in tree.children[subject]] == ["video", "video"]
        assert "trial_warnings" not in tree.nodes

    def test_hierarchy_entries_carry_no_trial_key(self):
        pm = _ProjectManager([_video("A.mp4"), _video("B.mp4")], {})

        hierarchy = ValidationManager(_gui(pm))._build_video_hierarchy_data(pm.get_all_videos(), "")

        entries = [
            entry
            for group in hierarchy.values()
            for subjects in group["days"].values()
            for videos in subjects.values()
            for entry in videos
        ]
        assert len(entries) == 2 and all("resolved_trial" not in entry for entry in entries)

    def test_a_video_name_that_looks_like_a_trial_is_not_one_without_a_pattern(self):
        tree, store = _tree_for([_video("GC1-2.mp4")], {})

        assert not any(meta["type"] == "trial" for meta in store.values())
        assert tree.texts("trial_warnings") == []

    def test_a_multi_subject_video_alone_still_skips_the_subject_node(self):
        video = _video("multi.mp4")
        video["metadata"].update(
            is_multi_subject=True,
            subject_entries=[
                {"subject": "1", "group": "GC", "day": 1, "aquarium_id": 0},
                {"subject": "2", "group": "GC", "day": 1, "aquarium_id": 1},
            ],
        )

        tree, store = _tree_for([video], {})

        day = next(i for i, m in store.items() if m["type"] == "day")
        # two videos (one per aquarium row) hang from the day: no subject node in between
        assert [store[i]["type"] for i in tree.children[day]] == ["video", "video"]


class TestOverviewWithTrials:
    @staticmethod
    def _overview(videos, project_data):
        pm = _ProjectManager(videos, project_data, project_path=None)
        return ValidationManager(_gui(pm)).prepare_overview_hierarchy_for_widget(videos)

    def test_a_video_says_its_trial_and_videos_are_ordered_by_trial(self):
        videos = [_video(f"GC1-{t}.mp4") for t in (3, 1, 2)]

        result = self._overview(videos, TRIALS)

        subject = result["groups"][0]["days"][0]["subjects"][0]
        names = [v["display_name"] for v in subject["videos"]]
        assert [n.split("[")[0].strip() for n in names] == [
            "🎬 GC1-1.mp4",
            "🎬 GC1-2.mp4",
            "🎬 GC1-3.mp4",
        ]
        assert [n.rsplit(" T:", 1)[1].rstrip("]") for n in names] == ["1", "2", "3"]

    def test_videos_follow_the_trial_even_when_the_names_say_otherwise(self):
        videos = [
            _video("a_second_take.mp4", trial=2),
            _video("b_first_take.mp4", trial=1),
        ]

        result = self._overview(videos, TRIALS)

        subject = result["groups"][0]["days"][0]["subjects"][0]
        names = [v["display_name"].split("[")[0].strip() for v in subject["videos"]]
        assert names == ["🎬 b_first_take.mp4", "🎬 a_second_take.mp4"]

    def test_the_subject_status_counts_the_trials_with_data(self):
        videos = [
            _video("GC1-1.mp4", done=True),
            _video("GC1-2.mp4", done=True),
            _video("GC1-3.mp4", done=False),
        ]

        result = self._overview(videos, TRIALS)

        subject = result["groups"][0]["days"][0]["subjects"][0]
        assert subject["status"].endswith("| Trials: 2/3")

    def test_the_declared_trials_per_day_is_the_total(self):
        videos = [_video("live.mp4", trial=1)]

        result = self._overview(videos, {"trials_per_day": 3})

        subject = result["groups"][0]["days"][0]["subjects"][0]
        assert subject["status"].endswith("Trials: 1/3")

    def test_warned_videos_carry_the_warning_text(self):
        videos = [_video("GC1-1.mp4"), _video("GC1_final.mp4")]

        result = self._overview(videos, TRIALS)

        subject = result["groups"][0]["days"][0]["subjects"][0]
        by_name = {
            v["display_name"].split("[")[0].strip(): v["display_name"] for v in subject["videos"]
        }
        parsed = by_name["🎬 GC1-1.mp4"]
        assert "trial 1 assumed" not in parsed  # its trial was read from the name
        assert "another video has the same trial" in parsed
        final = by_name["🎬 GC1_final.mp4"]
        assert "⚠️ trial 1 assumed: no trial was recorded or found" in final
        assert "another video has the same trial" in final  # it collides with GC1-1.mp4

    def test_without_trials_the_overview_is_what_it_was(self):
        videos = [_video("GC1-1.mp4"), _video("GC1-2.mp4")]

        result = self._overview(videos, {})

        subject = result["groups"][0]["days"][0]["subjects"][0]
        assert "Trials" not in subject["status"]
        for video in subject["videos"]:
            assert " T:" not in video["display_name"] and "⚠️" not in video["display_name"]


class TestVideoSnapshotWithTrials:
    def test_the_selector_names_the_trial_of_each_video(self):
        pm = _ProjectManager(_lab_videos(), TRIALS)
        manager = ValidationManager(_gui(pm))

        snapshot = manager.build_video_hierarchy_snapshot()

        subject = snapshot[0]["children"][0]["children"][0]
        assert [c["label"] for c in subject["children"]] == [
            "🎬 GC1-1.mp4 (Trial 1)",
            "🎬 GC1-2.mp4 (Trial 2)",
            "🎬 GC1-3.mp4 (Trial 3)",
        ]

    def test_without_trials_the_label_is_the_file_name(self):
        pm = _ProjectManager([_video("A.mp4")], {})

        snapshot = ValidationManager(_gui(pm)).build_video_hierarchy_snapshot()

        assert snapshot[0]["children"][0]["children"][0]["children"][0]["label"] == "🎬 A.mp4"


class TestLivePlannedSessions:
    @staticmethod
    def _live(videos, project_data):
        data = {
            "groups": ["CTRL"],
            "experiment_days": 1,
            "subjects_per_group": 2,
            "detection_zones": {},
            **project_data,
        }
        pm = _ProjectManager(videos, data, project_type="live")
        return ValidationManager(_gui(pm))._build_video_hierarchy_data(videos, "")

    @staticmethod
    def _cells(hierarchy):
        out = {}
        for group in hierarchy.values():
            for subjects in group["days"].values():
                for subject, videos in subjects.items():
                    out[subject] = sorted((v.get("resolved_trial"), v["status"]) for v in videos)
        return out

    def test_a_live_subject_is_planned_once_per_trial_that_is_not_recorded(self):
        recorded = {
            "path": "C:/s/live_1.mp4",
            "filename": "live_1.mp4",
            "metadata": {"group": "CTRL", "day": "Dia_1", "subject": "01", "trial": 2},
            "status": "complete",
            "has_trajectory": True,
        }

        cells = self._cells(self._live([recorded], {"trials_per_day": 3}))

        assert cells["01"] == [(1, "planejado"), (2, "complete"), (3, "planejado")]
        assert cells["02"] == [(1, "planejado"), (2, "planejado"), (3, "planejado")]

    def test_without_trials_a_subject_is_one_planned_session(self):
        cells = self._cells(self._live([], {}))

        assert cells == {"01": [(None, "planejado")], "02": [(None, "planejado")]}

    def test_a_recorded_subject_without_trials_has_no_placeholder(self):
        recorded = {
            "path": "C:/s/live_1.mp4",
            "filename": "live_1.mp4",
            "metadata": {"group": "CTRL", "day": "Dia_1", "subject": "01"},
            "status": "complete",
        }

        cells = self._cells(self._live([recorded], {}))

        assert cells["01"] == [(None, "complete")]
        assert cells["02"] == [(None, "planejado")]


class TestTrialProjectData:
    def test_a_project_with_trials_hands_its_data_over(self):
        pm = _ProjectManager([], TRIALS)

        assert ValidationManager(_gui(pm)).trial_project_data() is TRIALS

    def test_a_project_without_trials_hands_over_nothing(self):
        pm = _ProjectManager([], {"trials_per_day": 1})

        assert ValidationManager(_gui(pm)).trial_project_data() is None

    def test_a_window_with_no_project_manager_reads_as_no_trials(self):
        assert ValidationManager(SimpleNamespace()).trial_project_data() is None


@pytest.mark.gui
class TestTrialTreeInARealTreeview:
    """The same tree on a real ``ttk.Treeview``: iids, nesting and open state hold up."""

    def test_the_lab_project_nests_group_day_subject_trial_video(self, tkinter_root):
        from tkinter import ttk

        tree = ttk.Treeview(
            tkinter_root, columns=("a", "b", "c", "d", "status", "path"), show="tree headings"
        )
        videos = [*_lab_videos(), _video("GC1-10.mp4", subject="1")]
        pm = _ProjectManager(videos, TRIALS)
        manager = ValidationManager(_gui(pm))
        builder = ReportTreeBuilder(
            project_manager_getter=lambda: pm,
            validation_manager=manager,
            widget_factory=cast(Any, _Factory()),
            tree_metadata={},
        )
        builder._load_trial_warnings(videos)
        store: dict = {}
        builder.populate_from_hierarchy(
            tree, manager._build_video_hierarchy_data(videos, ""), "", store
        )

        (group,) = tree.get_children("")
        (day,) = tree.get_children(group)
        subject = next(iid for iid in tree.get_children(day) if iid.endswith("_subject_1"))
        assert [tree.item(i, "text") for i in tree.get_children(subject)] == [
            "🔁 Trial 1",
            "🔁 Trial 2",
            "🔁 Trial 3",
            "🔁 Trial 10",
        ]
        trial_two = tree.get_children(subject)[1]
        (video,) = tree.get_children(trial_two)
        assert store[video]["video_path"] == "C:/lab/GC1-2.mp4"
        assert tree.item(trial_two, "open")

    def test_without_trials_the_subject_holds_its_videos_directly(self, tkinter_root):
        from tkinter import ttk

        tree = ttk.Treeview(
            tkinter_root, columns=("a", "b", "c", "d", "status", "path"), show="tree headings"
        )
        videos = [_video("A.mp4"), _video("B.mp4")]
        pm = _ProjectManager(videos, {})
        manager = ValidationManager(_gui(pm))
        builder = ReportTreeBuilder(
            project_manager_getter=lambda: pm,
            validation_manager=manager,
            widget_factory=cast(Any, _Factory()),
            tree_metadata={},
        )
        store: dict = {}
        builder.populate_from_hierarchy(
            tree, manager._build_video_hierarchy_data(videos, ""), "", store
        )

        assert {meta["type"] for meta in store.values()} == {"group", "day", "subject", "video"}


class TestOverviewSnapshotTrialLevel:
    """The overview snapshot groups a subject's videos under their Trial."""

    @staticmethod
    def _subject(videos, project_data):
        pm = _ProjectManager(videos, project_data)
        result = ValidationManager(_gui(pm)).prepare_overview_hierarchy_for_widget(videos)
        return result["groups"][0]["days"][0]["subjects"][0]

    def test_a_subject_lists_one_node_per_trial_in_numeric_order(self):
        videos = [_video(f"GC1-{t}.mp4") for t in (10, 2, 1)]

        subject = self._subject(videos, TRIALS)

        assert [t["id"] for t in subject["trials"]] == [1, 2, 10]
        assert [t["label"] for t in subject["trials"]] == [
            "🔁 Trial 1",
            "🔁 Trial 2",
            "🔁 Trial 10",
        ]

    def test_a_trial_names_the_ids_of_its_own_videos(self):
        videos = [_video(f"GC1-{t}.mp4") for t in (1, 2, 3)]

        subject = self._subject(videos, TRIALS)

        by_id = {v["id"]: v["path"] for v in subject["videos"]}
        assert [by_id[i] for t in subject["trials"] for i in t["video_ids"]] == [
            "C:/lab/GC1-1.mp4",
            "C:/lab/GC1-2.mp4",
            "C:/lab/GC1-3.mp4",
        ]
        assert [len(t["video_ids"]) for t in subject["trials"]] == [1, 1, 1]

    def test_two_videos_of_one_trial_share_its_node(self):
        videos = [_video("a.mp4", trial=2), _video("b.mp4", trial=2), _video("c.mp4", trial=1)]

        subject = self._subject(videos, TRIALS)

        assert [(t["id"], len(t["video_ids"])) for t in subject["trials"]] == [(1, 1), (2, 2)]

    def test_the_flat_video_list_is_untouched_so_old_readers_still_work(self):
        videos = [_video(f"GC1-{t}.mp4") for t in (1, 2)]

        subject = self._subject(videos, TRIALS)

        assert len(subject["videos"]) == 2

    def test_a_trial_status_counts_only_its_own_videos(self):
        videos = [_video("GC1-1.mp4", done=True), _video("GC1-2.mp4", done=False)]

        subject = self._subject(videos, TRIALS)

        first, second = subject["trials"]
        assert first["status"] and second["status"]
        assert first["status"] != second["status"]

    def test_without_trials_a_subject_has_no_trial_list(self):
        subject = self._subject([_video("A.mp4"), _video("B.mp4")], {})

        assert "trials" not in subject
        assert len(subject["videos"]) == 2


class TestSelectorTreeTrialLevel:
    """The Zones video selector nests Group > Day > Subject > Trial > video."""

    @staticmethod
    def _populated(tkinter_root, videos, project_data):
        from tkinter import ttk

        from zebtrack.ui.components.project_views.video_selector_tree_manager import (
            VideoSelectorTreeManager,
        )

        tree = ttk.Treeview(tkinter_root, columns=("status", "filename"), show="tree headings")
        pm = _ProjectManager(videos, project_data)
        gui = _gui(pm)
        gui.validation_manager = ValidationManager(gui)
        gui.zone_controls = SimpleNamespace(video_selector_tree=tree)
        VideoSelectorTreeManager(gui)._populate_video_selector_tree()
        return tree

    @staticmethod
    def _subject_row(tree):
        (group,) = tree.get_children("")
        (day,) = tree.get_children(group)
        return next(row for row in tree.get_children(day) if tree.item(row, "tags")[0] == "subject")

    def test_a_subject_holds_its_trials_and_each_trial_its_video(self, tkinter_root):
        tree = self._populated(tkinter_root, [_video(f"GC1-{t}.mp4") for t in (3, 1, 2)], TRIALS)

        subject = self._subject_row(tree)
        trials = tree.get_children(subject)

        assert [tree.item(t, "text") for t in trials] == ["🔁 Trial 1", "🔁 Trial 2", "🔁 Trial 3"]
        assert [tree.item(t, "tags") for t in trials] == [
            ("trial", "GC", "Dia_1", "1", "1"),
            ("trial", "GC", "Dia_1", "1", "2"),
            ("trial", "GC", "Dia_1", "1", "3"),
        ]
        (video,) = tree.get_children(trials[1])
        assert tree.item(video, "tags") == ("C:/lab/GC1-2.mp4",)
        assert tree.item(video, "text") == "🎬 GC1-2.mp4"

    def test_trials_follow_their_number_not_the_file_names(self, tkinter_root):
        videos = [_video("a_second_take.mp4", trial=2), _video("b_first_take.mp4", trial=1)]
        tree = self._populated(tkinter_root, videos, TRIALS)

        trials = tree.get_children(self._subject_row(tree))

        assert [tree.item(t, "text") for t in trials] == ["🔁 Trial 1", "🔁 Trial 2"]

    def test_a_trial_row_is_not_a_video_and_has_no_delete_menu(self, tkinter_root):
        from zebtrack.ui.components.zone_controls import ZoneControlsWidget

        tree = self._populated(tkinter_root, [_video("GC1-1.mp4")], TRIALS)
        trial = tree.get_children(self._subject_row(tree))[0]
        probe = SimpleNamespace(
            video_selector_tree=tree,
            _HIERARCHY_TAG_PREFIXES=ZoneControlsWidget._HIERARCHY_TAG_PREFIXES,
            _NON_VIDEO_TAG_PREFIXES=ZoneControlsWidget._NON_VIDEO_TAG_PREFIXES,
        )

        assert ZoneControlsWidget._get_hierarchy_node_info(cast(Any, probe), trial) is None
        assert ZoneControlsWidget._get_video_path_from_item(cast(Any, probe), trial) is None

    def test_a_trial_lights_a_status_only_when_every_video_has_it(self, tkinter_root):
        videos = [
            _video("a.mp4", trial=1, done=True),
            _video("b.mp4", trial=1, done=False),
            _video("c.mp4", trial=2, done=True),
        ]
        tree = self._populated(tkinter_root, videos, TRIALS)

        first, second = tree.get_children(self._subject_row(tree))

        assert "T" not in tree.item(first, "values")[0]  # b.mp4 has no trajectory
        assert "T" in tree.item(second, "values")[0]

    def test_without_trials_the_subject_holds_its_videos_directly(self, tkinter_root):
        tree = self._populated(tkinter_root, [_video("A.mp4"), _video("B.mp4")], {})

        subject = self._subject_row(tree)

        assert [tree.item(v, "text") for v in tree.get_children(subject)] == [
            "🎬 A.mp4",
            "🎬 B.mp4",
        ]
        for video in tree.get_children(subject):
            assert tree.item(video, "tags")[0] not in {"trial", "subject"}


class TestAquariumNodeListsOnlyItsOwnDocuments:
    """Two aquariums of one video share a folder; each node shows only its own reports.

    Since S3 every per-aquarium report is ``4_Relatorio_<stem>_aq<N>_<group>_<subject>_Dia<d>``
    (``_Tentativa<t>`` with trials), so a shared folder holds both aquariums' files and a
    node that listed the whole folder showed aquarium 2's report under aquarium 1.
    """

    @staticmethod
    def _tank(folder: Path, name: str = "tank.mp4") -> dict:
        entry = _video(name, trial=1)
        entry["multi_aquarium_outputs"] = {
            str(aq): {
                "results_dir": str(folder),
                "group": "GC",
                "subject_id": str(aq + 1),
                "parquet_files": {},
            }
            for aq in (0, 1)
        }
        return entry

    @staticmethod
    def _names_under(tree: FakeTree, store: dict, aquarium_iid: str) -> list[str]:
        return sorted(
            Path(store[iid]["file_path"]).name
            for iid in tree.children[aquarium_iid]
            if store[iid]["type"] == "file"
        )

    @staticmethod
    def _aquarium_iid(tree: FakeTree, aq_id: int) -> str:
        return next(iid for iid in tree.nodes if iid.endswith(f"_aquarium_{aq_id}"))

    def _folder(self, tmp_path: Path, *names: str) -> Path:
        folder = tmp_path / "Grupo_GC" / "Dia_01" / "Sujeito_01" / "Tentativa_1"
        folder.mkdir(parents=True)
        for name in names:
            (folder / name).write_bytes(b"x")
        return folder

    def test_each_aquarium_lists_its_own_report_only(self, tmp_path):
        folder = self._folder(
            tmp_path,
            "4_Relatorio_tank_aq1_GC_1_Dia1_Tentativa1.docx",
            "4_Relatorio_tank_aq1_GC_1_Dia1_Tentativa1.xlsx",
            "4_Relatorio_tank_aq2_GC_2_Dia1_Tentativa1.docx",
        )

        tree, store = _tree_for([self._tank(folder)], TRIALS)

        assert self._names_under(tree, store, self._aquarium_iid(tree, 0)) == [
            "4_Relatorio_tank_aq1_GC_1_Dia1_Tentativa1.docx",
            "4_Relatorio_tank_aq1_GC_1_Dia1_Tentativa1.xlsx",
        ]
        assert self._names_under(tree, store, self._aquarium_iid(tree, 1)) == [
            "4_Relatorio_tank_aq2_GC_2_Dia1_Tentativa1.docx"
        ]

    def test_a_report_of_a_project_processed_before_stays_visible_under_both(self, tmp_path):
        folder = self._folder(
            tmp_path,
            "4_Relatorio_GC_1_Dia1.docx",  # 8.1: carries no stem, so no owner can be told
            "4_Relatorio_tank_aq2_GC_2_Dia1_Tentativa1.docx",
        )

        tree, store = _tree_for([self._tank(folder)], TRIALS)

        assert self._names_under(tree, store, self._aquarium_iid(tree, 0)) == [
            "4_Relatorio_GC_1_Dia1.docx"
        ]
        assert self._names_under(tree, store, self._aquarium_iid(tree, 1)) == [
            "4_Relatorio_GC_1_Dia1.docx",
            "4_Relatorio_tank_aq2_GC_2_Dia1_Tentativa1.docx",
        ]

    def test_a_report_of_another_video_in_the_folder_is_not_listed(self, tmp_path):
        folder = self._folder(
            tmp_path,
            "4_Relatorio_tank_aq1_GC_1_Dia1_Tentativa1.docx",
            "4_Relatorio_other_aq1_GC_1_Dia1_Tentativa1.docx",
        )
        videos = [self._tank(folder), self._tank(folder, "other.mp4")]
        videos[1]["metadata"]["subject"] = "2"

        tree, store = _tree_for(videos, TRIALS)

        tank_aq1 = next(
            iid for iid in tree.nodes if "tank.mp4" in iid and iid.endswith("_aquarium_0")
        )
        assert self._names_under(tree, store, tank_aq1) == [
            "4_Relatorio_tank_aq1_GC_1_Dia1_Tentativa1.docx"
        ]

    def test_without_the_new_names_every_file_is_listed_as_before(self, tmp_path):
        folder = self._folder(tmp_path, "4_Relatorio_GC_1_Dia1.docx", "4_Relatorio_GC_2_Dia1.docx")

        tree, store = _tree_for([self._tank(folder)], {})

        for aq in (0, 1):
            assert self._names_under(tree, store, self._aquarium_iid(tree, aq)) == [
                "4_Relatorio_GC_1_Dia1.docx",
                "4_Relatorio_GC_2_Dia1.docx",
            ]

    def test_a_multi_subject_row_lists_only_its_aquariums_documents(self, tmp_path):
        folder = self._folder(
            tmp_path,
            "4_Relatorio_tank_aq1_GC_1_Dia1_Tentativa1.docx",
            "4_Relatorio_tank_aq2_GC_2_Dia1_Tentativa1.docx",
        )
        entry = self._tank(folder)
        entry["metadata"].update(
            {
                "is_multi_subject": True,
                "subject_entries": [
                    {"aquarium_id": 0, "subject": "1", "group": "GC", "day": 1},
                    {"aquarium_id": 1, "subject": "2", "group": "GC", "day": 1},
                ],
            }
        )

        tree, store = _tree_for([entry], TRIALS)

        by_row = {
            store[iid]["aquarium_id"]: self._names_under(tree, store, iid)
            for iid, meta in store.items()
            if meta["type"] == "video"
        }
        assert by_row == {
            0: ["4_Relatorio_tank_aq1_GC_1_Dia1_Tentativa1.docx"],
            1: ["4_Relatorio_tank_aq2_GC_2_Dia1_Tentativa1.docx"],
        }

    def test_reports_named_after_the_experiment_id_are_told_apart_too(self, tmp_path):
        folder = self._folder(
            tmp_path,
            "4_Relatorio_EXP7_aq1_GC_1_Dia1_Tentativa1.docx",
            "4_Relatorio_EXP7_aq2_GC_2_Dia1_Tentativa1.docx",
        )
        entry = self._tank(folder)
        entry["metadata"]["experiment_id"] = "EXP7"  # the file stem is "tank"

        tree, store = _tree_for([entry], TRIALS)

        assert self._names_under(tree, store, self._aquarium_iid(tree, 0)) == [
            "4_Relatorio_EXP7_aq1_GC_1_Dia1_Tentativa1.docx"
        ]
        assert self._names_under(tree, store, self._aquarium_iid(tree, 1)) == [
            "4_Relatorio_EXP7_aq2_GC_2_Dia1_Tentativa1.docx"
        ]
