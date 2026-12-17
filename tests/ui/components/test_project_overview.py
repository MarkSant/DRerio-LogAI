"""
Tests for ProjectOverviewWidget component.
"""

from types import SimpleNamespace

import pytest

from zebtrack.ui.components.project_overview import ProjectOverviewWidget
from zebtrack.ui.event_bus_v2 import EventBusV2, UIEvents

pytestmark = pytest.mark.gui


@pytest.fixture
def event_bus():
    """Create an EventBusV2 instance."""
    return EventBusV2()


@pytest.fixture
def overview_widget(tkinter_root, event_bus):
    """Create a ProjectOverviewWidget instance for testing."""
    widget = ProjectOverviewWidget(tkinter_root, event_bus=event_bus)
    widget.pack()
    tkinter_root.update()
    return widget


def test_widget_initialization(overview_widget):
    """Test that widget initializes correctly."""
    assert overview_widget.project_overview_tree is not None
    assert overview_widget.status_cards_frame is not None
    assert overview_widget.project_status_vars is not None
    assert isinstance(overview_widget.project_status_vars, dict)


def test_status_vars_initialized(overview_widget):
    """Test that status variables are initialized with default values."""
    assert "total" in overview_widget.project_status_vars
    assert "pending" in overview_widget.project_status_vars
    assert "processing" in overview_widget.project_status_vars
    assert "processed" in overview_widget.project_status_vars
    assert "complete" in overview_widget.project_status_vars
    assert "failed" in overview_widget.project_status_vars

    # Check default values
    for key in ["total", "pending", "processing", "processed", "complete", "failed"]:
        assert overview_widget.project_status_vars[key].get() == "0"


def test_update_status_counts(overview_widget):
    """Test that update_status_counts updates the status variables."""
    test_counts = {
        "total": 10,
        "pending": 3,
        "processing": 2,
        "processed": 3,
        "complete": 1,
        "failed": 1,
    }

    overview_widget.update_status_counts(test_counts)

    assert overview_widget.project_status_vars["total"].get() == "10"
    assert overview_widget.project_status_vars["pending"].get() == "3"
    assert overview_widget.project_status_vars["processing"].get() == "2"
    assert overview_widget.project_status_vars["processed"].get() == "3"
    assert overview_widget.project_status_vars["complete"].get() == "1"
    assert overview_widget.project_status_vars["failed"].get() == "1"


def test_clear_tree(overview_widget):
    """Test that clear_tree removes all items from the tree."""
    # Add some test items
    overview_widget.add_tree_item("test1", "Test Item 1", values=("Status 1", "Data 1"))
    overview_widget.add_tree_item("test2", "Test Item 2", values=("Status 2", "Data 2"))

    # Verify items were added
    assert len(overview_widget.project_overview_tree.get_children()) == 2

    # Clear the tree
    overview_widget.clear_tree()

    # Verify tree is empty
    assert len(overview_widget.project_overview_tree.get_children()) == 0


def test_add_tree_item(overview_widget):
    """Test that add_tree_item adds items correctly."""
    overview_widget.add_tree_item("item1", "Test Item", values=("Status", "Data"))

    children = overview_widget.project_overview_tree.get_children()
    assert len(children) == 1
    assert children[0] == "item1"

    item_text = overview_widget.project_overview_tree.item(children[0], "text")
    assert item_text == "Test Item"

    item_values = overview_widget.project_overview_tree.item(children[0], "values")
    assert item_values == ("Status", "Data")


def test_add_tree_item_with_parent(overview_widget):
    """Test that add_tree_item can add child items."""
    # Add parent
    overview_widget.add_tree_item("parent", "Parent Item", values=("P Status", "P Data"))

    # Add child
    overview_widget.add_tree_item(
        "child", "Child Item", parent="parent", values=("C Status", "C Data")
    )

    # Verify parent-child relationship
    parent_children = overview_widget.project_overview_tree.get_children("parent")
    assert len(parent_children) == 1
    assert parent_children[0] == "child"


def test_expand_tree_item(overview_widget):
    """Test expand functionality."""
    # Add parent and child
    overview_widget.add_tree_item("parent", "Parent", values=("", ""))
    overview_widget.add_tree_item("child", "Child", parent="parent", values=("", ""))

    overview_widget.expand_tree_item("parent")
    is_open = overview_widget.project_overview_tree.item("parent", "open")
    assert is_open == 1 or is_open is True  # Tk returns 1 or True depending on version


def test_event_emission_on_refresh(overview_widget, event_bus):
    """Test that clicking refresh emits the correct event."""
    events_received = []

    def handler(data):
        events_received.append(("project.refresh_requested", data))

    # Subscribe to the widget's event bus
    overview_widget.event_bus.subscribe(UIEvents.PROJECT_REFRESH_REQUESTED, handler)

    # Trigger refresh (simulate button click)
    overview_widget._on_refresh_clicked()

    # EventBusV2 dispatches synchronously — handler already called
    assert len(events_received) == 1, f"Expected 1 event but got {len(events_received)}"
    assert events_received[0][0] == "project.refresh_requested"


def test_tree_has_correct_columns(overview_widget):
    """Test that tree has the correct columns configured."""
    tree = overview_widget.project_overview_tree

    # Check columns
    columns = tree["columns"]
    assert "status" in columns
    assert "metadata" in columns

    # Check headings
    assert tree.heading("#0")["text"] == "Videos"
    assert tree.heading("status")["text"] == "Status"
    assert tree.heading("metadata")["text"] == "Metadata"


def test_multiple_status_updates(overview_widget):
    """Test that multiple consecutive status updates work correctly."""
    # First update
    overview_widget.update_status_counts({"total": 5, "pending": 5})
    assert overview_widget.project_status_vars["total"].get() == "5"
    assert overview_widget.project_status_vars["pending"].get() == "5"

    # Second update
    overview_widget.update_status_counts({"total": 10, "pending": 3, "complete": 7})
    assert overview_widget.project_status_vars["total"].get() == "10"
    assert overview_widget.project_status_vars["pending"].get() == "3"
    assert overview_widget.project_status_vars["complete"].get() == "7"

    # Third update (partial)
    overview_widget.update_status_counts({"processing": 2})
    assert overview_widget.project_status_vars["processing"].get() == "2"
    # Previous values should remain unchanged
    assert overview_widget.project_status_vars["total"].get() == "10"


def test_complex_tree_hierarchy(overview_widget):
    """Test building a complex tree hierarchy."""
    # Group 1
    overview_widget.add_tree_item("group1", "🏷️ Group 1", values=("10 videos", ""))
    overview_widget.add_tree_item("day1", "📅 Day 1", parent="group1", values=("5 videos", ""))
    overview_widget.add_tree_item(
        "video1", "🐟 Subject 1", parent="day1", values=("✅", "Arena ROI")
    )

    # Group 2
    overview_widget.add_tree_item("group2", "🏷️ Group 2", values=("5 videos", ""))
    overview_widget.add_tree_item("day2", "📅 Day 1", parent="group2", values=("5 videos", ""))
    overview_widget.add_tree_item("video2", "🐟 Subject 1", parent="day2", values=("⏳", ""))

    # Verify structure
    root_children = overview_widget.project_overview_tree.get_children()
    assert len(root_children) == 2

    group1_children = overview_widget.project_overview_tree.get_children("group1")
    assert len(group1_children) == 1

    day1_children = overview_widget.project_overview_tree.get_children("day1")
    assert len(day1_children) == 1


@pytest.mark.parametrize(
    "status_key,expected_value",
    [
        ("total", "0"),
        ("pending", "0"),
        ("processing", "0"),
        ("processed", "0"),
        ("complete", "0"),
        ("failed", "0"),
    ],
)
def test_initial_status_values(overview_widget, status_key, expected_value):
    """Test that all status variables have correct initial values."""
    assert overview_widget.project_status_vars[status_key].get() == expected_value


def test_populate_tree_with_hierarchy(overview_widget):
    """Test populate_tree_with_hierarchy method."""
    hierarchy_data = {
        "groups": [
            {
                "id": "group1",
                "display": "Group 1",
                "status_summary": "5 videos",
                "data_summary": "Arena 3/5",
                "days": [
                    {
                        "id": "day1",
                        "title": "Day 1",
                        "status": "Complete",
                        "data": "Arena ROI",
                        "subjects": [
                            {
                                "id": "subj1",
                                "label": "🐟 Sujeito subj1",
                                "status": "",
                                "data": "",
                                "videos": [
                                    {
                                        "id": "video1",
                                        "display_name": "Subject 1",
                                        "status": "Complete",
                                        "data_badges": "✓",
                                        "path": "/path/to/video1.mp4",
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        ]
    }
    video_index = {"/path/to/video1.mp4": {"status": "complete"}}

    overview_widget.populate_tree_with_hierarchy(hierarchy_data, video_index)

    # Verify tree was populated
    root_children = overview_widget.project_overview_tree.get_children()
    assert len(root_children) == 1  # One group

    # Verify group has children (days)
    group_children = overview_widget.project_overview_tree.get_children(root_children[0])
    assert len(group_children) == 1  # One day

    # Verify day has children (subjects)
    day_children = overview_widget.project_overview_tree.get_children(group_children[0])
    assert len(day_children) == 1  # One subject

    # Verify subject has children (videos)
    subject_children = overview_widget.project_overview_tree.get_children(day_children[0])
    assert len(subject_children) == 1  # One video


def _populate_scope_hierarchy(overview_widget):
    hierarchy_data = {
        "groups": [
            {
                "id": "GrupoA",
                "display": "Grupo A",
                "status_summary": "",
                "data_summary": "",
                "days": [
                    {
                        "id": "Dia_3",
                        "title": "Dia 3",
                        "status": "",
                        "data": "",
                        "subjects": [
                            {
                                "id": "02",
                                "label": "🐟 Sujeito 02",
                                "status": "",
                                "data": "",
                                "videos": [
                                    {
                                        "id": "video1",
                                        "display_name": "Sessão planejada",
                                        "status": "planejado",
                                        "data_badges": "",
                                        "path": "planned_grupoa_day03_subject02",
                                    }
                                ],
                            }
                        ],
                        "partial_reports": [
                            {
                                "id": "partial_1",
                                "label": "📊 report.xlsx",
                                "file_name": "report.xlsx",
                                "file_path": "/tmp/report.xlsx",
                            }
                        ],
                    }
                ],
            }
        ]
    }
    overview_widget.populate_tree_with_hierarchy(hierarchy_data, video_index={})


def test_get_selected_scope_none_without_selection(overview_widget):
    """No selection in the tree resolves to no scope."""
    _populate_scope_hierarchy(overview_widget)
    assert overview_widget.get_selected_scope() is None


def test_get_selected_scope_for_subject_node(overview_widget):
    """Selecting a subject node resolves the full group/day/subject scope."""
    _populate_scope_hierarchy(overview_widget)
    subject_iid = "subject_GrupoA_Dia_3_02"
    overview_widget.project_overview_tree.selection_set(subject_iid)

    scope = overview_widget.get_selected_scope()

    assert scope == {"group": "GrupoA", "day": "Dia_3", "subject": "02"}


def test_get_selected_scope_for_video_leaf_inherits_subject(overview_widget):
    """Selecting a video/placeholder leaf inherits its subject ancestor's scope."""
    _populate_scope_hierarchy(overview_widget)
    overview_widget.project_overview_tree.selection_set("video1")

    scope = overview_widget.get_selected_scope()

    assert scope == {"group": "GrupoA", "day": "Dia_3", "subject": "02"}


def test_get_selected_scope_for_partial_report_leaf_inherits_day(overview_widget):
    """Selecting a partial-report leaf inherits its day ancestor's scope (no subject)."""
    _populate_scope_hierarchy(overview_widget)
    overview_widget.project_overview_tree.selection_set("partial_1")

    scope = overview_widget.get_selected_scope()

    assert scope == {"group": "GrupoA", "day": "Dia_3", "subject": None}


def test_get_selected_scope_for_group_node_has_no_day_or_subject(overview_widget):
    """Selecting a bare group node resolves only the group."""
    _populate_scope_hierarchy(overview_widget)
    overview_widget.project_overview_tree.selection_set("group_GrupoA")

    scope = overview_widget.get_selected_scope()

    assert scope == {"group": "GrupoA", "day": None, "subject": None}


def test_get_selected_scope_resets_on_repopulate(overview_widget):
    """Stale iid → scope mappings from a prior population must not leak."""
    _populate_scope_hierarchy(overview_widget)
    overview_widget.populate_tree_with_hierarchy({"groups": []}, video_index={})

    assert overview_widget._iid_to_scope == {}


def test_populate_tree_with_hierarchy_adds_partial_report_nodes(overview_widget):
    """Day nodes should render block-level partial report children when present."""
    hierarchy_data = {
        "groups": [
            {
                "id": "G1",
                "display": "Controle",
                "status_summary": "",
                "data_summary": "",
                "days": [
                    {
                        "id": "Dia_1",
                        "title": "Dia 1",
                        "status": "",
                        "data": "",
                        "subjects": [],
                        "partial_reports": [
                            {
                                "id": "partial_G1_Dia_1_0",
                                "label": "📊 PartialReport_Dia1_Controle.xlsx",
                                "file_name": "PartialReport_Dia1_Controle.xlsx",
                                "file_path": "/tmp/PartialReport_Dia1_Controle.xlsx",
                            },
                            {
                                "id": "partial_G1_Dia_1_1",
                                "label": "📝 PartialReport_Dia1_Controle.docx",
                                "file_name": "PartialReport_Dia1_Controle.docx",
                                "file_path": "/tmp/PartialReport_Dia1_Controle.docx",
                            },
                        ],
                    }
                ],
            }
        ]
    }

    overview_widget.populate_tree_with_hierarchy(hierarchy_data, video_index={})

    root_children = overview_widget.project_overview_tree.get_children()
    group_children = overview_widget.project_overview_tree.get_children(root_children[0])
    day_children = overview_widget.project_overview_tree.get_children(group_children[0])
    partial_root_id = day_children[0]

    assert overview_widget.project_overview_tree.item(partial_root_id, "text") == (
        "🧾 Partial Reports"
    )
    partial_children = overview_widget.project_overview_tree.get_children(partial_root_id)
    assert len(partial_children) == 2
    assert overview_widget.project_overview_tree.item(partial_children[0], "text") == (
        "📊 PartialReport_Dia1_Controle.xlsx"
    )
    assert overview_widget._iid_to_report_path[partial_children[0]] == (
        "/tmp/PartialReport_Dia1_Controle.xlsx"
    )


def test_populate_tree_with_empty_hierarchy(overview_widget):
    """Test populate_tree_with_hierarchy with empty data."""
    hierarchy_data: dict[str, object] = {"groups": []}
    video_index: dict[str, object] = {}

    overview_widget.populate_tree_with_hierarchy(hierarchy_data, video_index)

    # Verify tree is empty
    root_children = overview_widget.project_overview_tree.get_children()
    assert len(root_children) == 0


def test_on_video_selected_emits_event(overview_widget):
    """Test selection handler emits typed ProjectVideoSelectedPayload."""
    from zebtrack.ui.payloads import ProjectVideoSelectedPayload

    events_received = []

    def handler(data):
        events_received.append(data)

    overview_widget.event_bus.subscribe(UIEvents.PROJECT_VIDEO_SELECTED, handler)
    overview_widget.add_tree_item("video_test", "Video 1", values=("", ""))
    overview_widget._iid_to_path["video_test"] = "/path/to/video.mp4"
    overview_widget.project_overview_tree.selection_set("video_test")

    overview_widget._on_video_selected(SimpleNamespace())

    assert len(events_received) == 1
    payload = events_received[0]
    assert isinstance(payload, ProjectVideoSelectedPayload)
    assert payload.video_path == "/path/to/video.mp4"


def test_on_video_selected_no_event_for_non_video_node(overview_widget):
    """Test selection of non-video nodes (groups/days) does not emit event."""
    events_received = []

    def handler(data):
        events_received.append(data)

    overview_widget.event_bus.subscribe(UIEvents.PROJECT_VIDEO_SELECTED, handler)
    overview_widget.add_tree_item("group_G1", "Group 1", values=("", ""))
    overview_widget.project_overview_tree.selection_set("group_G1")

    overview_widget._on_video_selected(SimpleNamespace())

    assert len(events_received) == 0


def test_on_video_double_click_emits_event(overview_widget):
    """Test double click handler emits event."""
    events_received = []

    def handler(data):
        events_received.append(data)

    overview_widget.event_bus.subscribe(UIEvents.PROJECT_VIDEO_DOUBLE_CLICK_WIDGET, handler)
    overview_widget.add_tree_item("item1", "Video 1", values=("", ""))
    overview_widget.project_overview_tree.selection_set("item1")

    overview_widget._on_video_double_click(SimpleNamespace())

    assert len(events_received) >= 1


def test_on_video_right_click_emits_event(overview_widget):
    """Test right click handler emits event with coordinates."""
    events_received = []

    def handler(data):
        events_received.append(data)

    overview_widget.event_bus.subscribe(UIEvents.PROJECT_VIDEO_RIGHT_CLICK_WIDGET, handler)
    overview_widget.add_tree_item("item1", "Video 1", values=("", ""))
    overview_widget.project_overview_tree.identify_row = lambda _y: "item1"

    overview_widget._on_video_right_click(SimpleNamespace(y=5, x_root=10, y_root=20))

    assert len(events_received) >= 1
    payload = events_received[0]
    item_id = getattr(payload, "item_id", None)
    if item_id is None and hasattr(payload, "data") and isinstance(payload.data, dict):
        item_id = payload.data.get("item_id")
    assert item_id == "item1"


def test_update_tree_builds_video_index(overview_widget):
    """Test update_tree builds video index for videos with paths."""
    overview_widget.update_tree(
        [
            {
                "id": "G1",
                "display": "G1",
                "days": [
                    {
                        "id": "D1",
                        "title": "Dia 1",
                        "status": "",
                        "data": "",
                        "subjects": [
                            {
                                "id": "S1",
                                "label": "🐟 Sujeito S1",
                                "status": "",
                                "data": "",
                                "videos": [
                                    {
                                        "id": "V1",
                                        "display_name": "Video 1",
                                        "status": "",
                                        "data_badges": "",
                                        "path": "/path/video.mp4",
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        ]
    )

    assert "/path/video.mp4" in overview_widget._video_index
    assert overview_widget._iid_to_path["V1"] == "/path/video.mp4"


# ======================================================================
# Canonical selection resolution
# ======================================================================
#
# These pin the bug that made "Load video" a no-op: rows are inserted with
# (status, metadata) values and NO tags, so any resolver reading tags or
# values[5] silently found nothing.


def test_rows_carry_no_tags_so_tag_based_resolution_cannot_work(overview_widget):
    """Guards the premise the resolvers depend on."""
    overview_widget.add_tree_item(item_id="V1", text="video.mp4", values=("pending", ""))

    assert overview_widget.project_overview_tree.item("V1", "tags") == ""
    assert len(overview_widget.project_overview_tree.item("V1", "values")) == 2


def test_resolve_video_path_uses_the_iid_map(overview_widget):
    overview_widget.add_tree_item(item_id="V1", text="video.mp4", values=("pending", ""))
    overview_widget._iid_to_path["V1"] = "/path/video.mp4"

    assert overview_widget.resolve_video_path("V1") == "/path/video.mp4"


def test_resolve_video_path_returns_none_for_a_non_video_row(overview_widget):
    overview_widget.add_tree_item(item_id="GROUP", text="Control", values=("", ""))

    assert overview_widget.resolve_video_path("GROUP") is None


def test_resolve_video_path_handles_empty_item_id(overview_widget):
    assert overview_widget.resolve_video_path("") is None


def test_resolve_selected_video_paths_returns_the_selected_video(overview_widget):
    overview_widget.add_tree_item(item_id="V1", text="a.mp4", values=("pending", ""))
    overview_widget._iid_to_path["V1"] = "/path/a.mp4"
    overview_widget.project_overview_tree.selection_set("V1")

    assert overview_widget.resolve_selected_video_paths() == ["/path/a.mp4"]


def test_resolve_selected_video_paths_expands_a_parent_row(overview_widget):
    """Selecting a subject must analyse every video under it, not nothing."""
    overview_widget.add_tree_item(item_id="S1", text="Subject 1", values=("", ""))
    overview_widget.add_tree_item(item_id="V1", parent="S1", text="a.mp4", values=("", ""))
    overview_widget.add_tree_item(item_id="V2", parent="S1", text="b.mp4", values=("", ""))
    overview_widget._iid_to_path.update({"V1": "/path/a.mp4", "V2": "/path/b.mp4"})
    overview_widget.project_overview_tree.selection_set("S1")

    assert overview_widget.resolve_selected_video_paths() == ["/path/a.mp4", "/path/b.mp4"]


def test_resolve_selected_video_paths_deduplicates_parent_and_child(overview_widget):
    overview_widget.add_tree_item(item_id="S1", text="Subject 1", values=("", ""))
    overview_widget.add_tree_item(item_id="V1", parent="S1", text="a.mp4", values=("", ""))
    overview_widget._iid_to_path["V1"] = "/path/a.mp4"
    overview_widget.project_overview_tree.selection_set("S1", "V1")

    assert overview_widget.resolve_selected_video_paths() == ["/path/a.mp4"]


def test_resolve_selected_video_paths_is_empty_without_selection(overview_widget):
    overview_widget.add_tree_item(item_id="V1", text="a.mp4", values=("", ""))
    overview_widget._iid_to_path["V1"] = "/path/a.mp4"

    assert overview_widget.resolve_selected_video_paths() == []


def test_tree_allows_multiple_selection(overview_widget):
    """ "Analyse Selected Video(s)" is plural; "browse" would cap it at one."""
    overview_widget.add_tree_item(item_id="V1", text="a.mp4", values=("", ""))
    overview_widget.add_tree_item(item_id="V2", text="b.mp4", values=("", ""))
    overview_widget._iid_to_path.update({"V1": "/path/a.mp4", "V2": "/path/b.mp4"})

    overview_widget.project_overview_tree.selection_set("V1", "V2")

    assert overview_widget.resolve_selected_video_paths() == ["/path/a.mp4", "/path/b.mp4"]


def _trial_snapshot(*, with_trials: bool) -> list[dict]:
    """One subject with three videos; ``with_trials`` hangs them under three trials."""
    videos = [
        {
            "id": f"video_C:/lab/GC1-{n}.mp4",
            "display_name": f"🎬 GC1-{n}.mp4",
            "status": "done",
            "data_badges": "T",
            "path": f"C:/lab/GC1-{n}.mp4",
        }
        for n in (1, 2, 3)
    ]
    subject: dict = {"id": "1", "label": "🐟 1", "status": "s", "data": "d", "videos": videos}
    if with_trials:
        subject["trials"] = [
            {
                "id": n,
                "label": f"🔁 Trial {n}",
                "status": f"trial-{n}",
                "data": f"data-{n}",
                "video_ids": [videos[n - 1]["id"]],
            }
            for n in (1, 2, 3)
        ]
    day = {"id": "Dia_1", "title": "Dia 1", "status": "", "data": "", "subjects": [subject]}
    return [{"id": "GC", "display": "GC", "days": [day]}]


class TestTrialLevel:
    """Group > Day > Subject > Trial > video, only when the subject has trials."""

    @staticmethod
    def _subject_iid(widget):
        return "subject_GC_Dia_1_1"

    def test_each_trial_is_a_node_under_the_subject_holding_its_video(self, overview_widget):
        overview_widget.update_tree(_trial_snapshot(with_trials=True))
        tree = overview_widget.project_overview_tree

        trials = tree.get_children(self._subject_iid(overview_widget))

        assert [tree.item(t, "text") for t in trials] == ["🔁 Trial 1", "🔁 Trial 2", "🔁 Trial 3"]
        assert tree.item(trials[1], "values") == ("trial-2", "data-2")
        assert [tree.item(v, "text") for v in tree.get_children(trials[1])] == ["🎬 GC1-2.mp4"]

    def test_a_video_under_a_trial_still_resolves_to_its_path(self, overview_widget):
        overview_widget.update_tree(_trial_snapshot(with_trials=True))
        tree = overview_widget.project_overview_tree
        trial = tree.get_children(self._subject_iid(overview_widget))[2]
        (video,) = tree.get_children(trial)

        tree.selection_set(video)

        assert overview_widget.resolve_selected_video_paths() == ["C:/lab/GC1-3.mp4"]

    def test_selecting_a_trial_resolves_to_its_videos_and_its_subjects_scope(self, overview_widget):
        overview_widget.update_tree(_trial_snapshot(with_trials=True))
        tree = overview_widget.project_overview_tree
        trial = tree.get_children(self._subject_iid(overview_widget))[0]

        tree.selection_set(trial)

        assert overview_widget.resolve_selected_video_paths() == ["C:/lab/GC1-1.mp4"]
        # S5: the trial row adds its trial, so a recording started from it records it.
        assert overview_widget.get_selected_scope() == {
            "group": "GC",
            "day": "Dia_1",
            "subject": "1",
            "trial": 1,
        }

    def test_a_video_under_a_trial_takes_its_trials_scope(self, overview_widget):
        overview_widget.update_tree(_trial_snapshot(with_trials=True))
        tree = overview_widget.project_overview_tree
        trial = tree.get_children(self._subject_iid(overview_widget))[1]
        (video,) = tree.get_children(trial)

        tree.selection_set(video)

        assert (overview_widget.get_selected_scope() or {}).get("trial") == 2

    def test_the_subject_row_of_a_trials_project_has_no_trial(self, overview_widget):
        overview_widget.update_tree(_trial_snapshot(with_trials=True))
        tree = overview_widget.project_overview_tree

        tree.selection_set(self._subject_iid(overview_widget))

        assert "trial" not in (overview_widget.get_selected_scope() or {})

    def test_without_trials_the_subject_holds_its_videos_directly(self, overview_widget):
        overview_widget.update_tree(_trial_snapshot(with_trials=False))
        tree = overview_widget.project_overview_tree

        children = tree.get_children(self._subject_iid(overview_widget))

        assert [tree.item(c, "text") for c in children] == [
            "🎬 GC1-1.mp4",
            "🎬 GC1-2.mp4",
            "🎬 GC1-3.mp4",
        ]
