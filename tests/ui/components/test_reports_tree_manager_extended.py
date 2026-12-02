"""Extended unit tests for ui/components/project_views/reports_tree_manager.py."""

from __future__ import annotations

from unittest.mock import MagicMock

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
