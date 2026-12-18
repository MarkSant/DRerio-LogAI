"""Extended unit tests for ui/components/project_views/reports_tree_manager.py."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from zebtrack.ui.components.project_views.reports_tree_manager import (
    ReportsTreeManager,
    hierarchy_label,
)


class TestReportsTreeManagerExtended2:
    """Test ReportsTreeManager hierarchy labels, node types, and DI properties."""

    def test_hierarchy_label(self):
        assert hierarchy_label("group") in ("group", "grupo")
        assert hierarchy_label("day") in ("day", "dia")
        assert hierarchy_label("subject") in ("subject", "sujeito")
        assert hierarchy_label("unknown") in ("item", "item")

    def test_node_types_constants(self):
        assert "group" in ReportsTreeManager._HIERARCHY_NODE_TYPES
        assert "day" in ReportsTreeManager._HIERARCHY_NODE_TYPES
        assert "subject" in ReportsTreeManager._HIERARCHY_NODE_TYPES
        assert ReportsTreeManager._AQUARIUM_NODE_TYPE == "aquarium"

    def test_dialog_manager_property_injected_and_fallback(self):
        gui = MagicMock()
        gui.dialog_manager = MagicMock()

        mock_dm = MagicMock()
        mgr_injected = ReportsTreeManager(gui, dialog_manager=mock_dm)
        assert mgr_injected.dialog_manager is mock_dm

        mgr_fallback = ReportsTreeManager(gui, dialog_manager=None)
        assert mgr_fallback.dialog_manager is gui.dialog_manager


class TestBarnesStrategyCorrectionWiring:
    """The right-click action: saves through the correction object and tells the user."""

    @staticmethod
    def _manager():
        gui = MagicMock()
        dialogs = MagicMock()
        manager = ReportsTreeManager(gui, dialog_manager=dialogs)
        manager._strategy_correction = MagicMock()
        return manager, dialogs

    def test_a_saved_correction_tells_the_user_to_regenerate(self):
        manager, dialogs = self._manager()
        manager._strategy_correction.set_override.return_value = True
        manager._strategy_correction.regenerate_message.return_value = "Regenerate it"

        manager._handle_set_strategy("a.mp4", "serial")

        manager._strategy_correction.set_override.assert_called_once_with("a.mp4", "serial")
        dialogs.show_info.assert_called_once_with("Search strategy", "Regenerate it")
        dialogs.show_error.assert_not_called()

    def test_a_failed_save_is_an_error_not_a_silent_success(self):
        manager, dialogs = self._manager()
        manager._strategy_correction.set_override.return_value = False

        manager._handle_set_strategy("a.mp4", None)

        dialogs.show_error.assert_called_once()
        assert "left unchanged" in dialogs.show_error.call_args.args[1]
        dialogs.show_info.assert_not_called()


class TestVideoPathForItem:
    """The tree manager owns the row-id -> video-path mapping and hands it to the widget."""

    def test_maps_a_video_row_and_ignores_the_rest(self):
        manager = ReportsTreeManager(MagicMock(), dialog_manager=MagicMock())
        manager._tree_metadata.clear()
        manager._tree_metadata.update(
            {
                "group_A_video_/v/a.mp4": {"type": "video", "video_path": "/v/a.mp4"},
                "group_A": {"type": "group"},
            }
        )

        assert manager.video_path_for_item("group_A_video_/v/a.mp4") == "/v/a.mp4"
        assert manager.video_path_for_item("group_A") is None
        assert manager.video_path_for_item("unknown") is None

    def test_refresh_installs_the_resolver_on_the_widget(self):
        gui = MagicMock()
        manager = ReportsTreeManager(gui, dialog_manager=MagicMock())
        manager._tree_builder = MagicMock()

        manager.refresh_processing_reports_tab()

        gui.processing_reports_widget.set_video_path_resolver.assert_called_once_with(
            manager.video_path_for_item
        )

    def test_update_installs_the_resolver_on_the_widget(self):
        gui = MagicMock()
        manager = ReportsTreeManager(gui, dialog_manager=MagicMock())
        manager._tree_builder = MagicMock()

        manager.update_reports_tree()

        gui.processing_reports_widget.set_video_path_resolver.assert_called_with(
            manager.video_path_for_item
        )


class TestTrialNodeContextMenu:
    """A right-click on a Tentativa row (TASK-089 S4).

    The trial row sits between the subject and its videos, so its descendants are
    exactly that trial's videos. It offers ONLY the reset of those videos' analyses:
    editing its group/day would pull one trial out of its own animal, and removing it
    from the project has no handler yet (a silent no-op after two confirmations).
    """

    TRIAL_ID = "subject_trial_2"

    @staticmethod
    def _manager():
        gui = MagicMock()
        manager = ReportsTreeManager(gui, dialog_manager=MagicMock())
        manager._tree_metadata.clear()
        manager._tree_metadata.update(
            {
                "subject_trial_2": {
                    "type": "trial",
                    "group_id": "G1",
                    "day_id": 1,
                    "subject_id": "GC1",
                    "trial_number": 2,
                },
                "subject_node": {
                    "type": "subject",
                    "group_id": "G1",
                    "day_id": 1,
                    "subject_id": "GC1",
                },
            }
        )
        manager._assets = MagicMock()
        manager._collect_descendant_video_paths = MagicMock(  # type: ignore[method-assign]
            return_value=["/v/GC1-2.mp4", "/v/GC1-2b.mp4"]
        )
        manager._collect_descendant_aquarium_ids = MagicMock(  # type: ignore[method-assign]
            return_value={}
        )
        manager._get_item_display_label = MagicMock(  # type: ignore[method-assign]
            return_value="Trial 2"
        )
        return manager

    def _right_click(self, manager, item_id):
        from zebtrack.ui import payloads

        with patch("zebtrack.ui.components.project_views.reports_tree_manager.Menu") as menu_cls:
            manager._on_processing_reports_right_click(
                payloads.ProjectContextMenuClickPayload(item_id=item_id, x=10, y=20)
            )
        return menu_cls

    def test_the_trial_row_posts_a_menu(self):
        menu_cls = self._right_click(self._manager(), self.TRIAL_ID)

        menu_cls.return_value.post.assert_called_once_with(10, 20)

    def test_the_menu_offers_only_the_analysis_reset(self):
        menu_cls = self._right_click(self._manager(), self.TRIAL_ID)

        commands = menu_cls.return_value.add_command.call_args_list
        assert len(commands) == 1
        assert "Reset Analyses" in commands[0].kwargs["label"]
        menu_cls.return_value.add_separator.assert_not_called()

    def test_the_reset_covers_the_videos_of_that_trial_only(self):
        manager = self._manager()
        menu_cls = self._right_click(manager, self.TRIAL_ID)

        menu_cls.return_value.add_command.call_args.kwargs["command"]()

        manager._collect_descendant_video_paths.assert_called_once_with(self.TRIAL_ID)
        manager._assets.reset_analysis_data_for_videos.assert_called_once_with(
            ["/v/GC1-2.mp4", "/v/GC1-2b.mp4"], target_label="Trial 2", aquarium_ids={}
        )

    def test_the_reset_of_a_multi_subject_row_stays_in_its_aquarium(self):
        """A video of two animals sits under each animal's trial: resetting one trial must
        not wipe the other aquarium, which is another animal."""
        manager = self._manager()
        manager._collect_descendant_aquarium_ids.return_value = {"/v/GC1-2.mp4": 1}
        menu_cls = self._right_click(manager, self.TRIAL_ID)

        menu_cls.return_value.add_command.call_args.kwargs["command"]()

        manager._assets.reset_analysis_data_for_videos.assert_called_once_with(
            ["/v/GC1-2.mp4", "/v/GC1-2b.mp4"],
            target_label="Trial 2",
            aquarium_ids={"/v/GC1-2.mp4": 1},
        )

    def test_the_aquarium_ids_are_read_from_the_video_rows_of_the_trial(self):
        manager = ReportsTreeManager(MagicMock(), dialog_manager=MagicMock())
        tree = MagicMock()
        tree.get_children.side_effect = lambda node: {
            "trial": ["v_aq1", "v_plain"],
            "v_aq1": [],
            "v_plain": [],
        }[node]
        manager.gui.processing_reports_widget.tree = tree
        manager._tree_metadata.clear()
        manager._tree_metadata.update(
            {
                "v_aq1": {"type": "video", "video_path": "/v/a.mp4", "aquarium_id": 0},
                "v_plain": {"type": "video", "video_path": "/v/b.mp4"},
            }
        )

        assert manager._collect_descendant_aquarium_ids("trial") == {"/v/a.mp4": 0}

    def test_a_trial_without_videos_resets_nothing(self):
        manager = self._manager()
        manager._collect_descendant_video_paths.return_value = []
        menu_cls = self._right_click(manager, self.TRIAL_ID)

        menu_cls.return_value.add_command.call_args.kwargs["command"]()

        manager._assets.reset_analysis_data_for_videos.assert_not_called()

    def test_the_trial_row_never_reaches_the_edit_and_delete_menu(self):
        manager = self._manager()
        manager._show_hierarchy_context_menu = MagicMock()

        self._right_click(manager, self.TRIAL_ID)

        manager._show_hierarchy_context_menu.assert_not_called()

    def test_the_subject_row_keeps_its_edit_and_delete_menu(self):
        manager = self._manager()
        manager._show_hierarchy_context_menu = MagicMock()

        self._right_click(manager, "subject_node")

        manager._show_hierarchy_context_menu.assert_called_once()
