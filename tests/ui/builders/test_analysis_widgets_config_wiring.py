"""A aba Configurações Avançadas precisa mostrar a falha, não engoli-la.

``ConfigEditorWidget`` publica ``CONFIG_VALIDATION_ERROR`` quando um campo não
converte. Enquanto ninguém assinava esse evento, ``EventBusV2.publish``
descartava em silêncio (``if not handlers: return``) e o botão "Salvar
Configurações" era literalmente inerte com um campo vazio — o pesquisador
concluía que tinha salvo.

Este arquivo cobre o lado do ASSINANTE. O lado do widget (publicar em vez de
levantar) está em ``tests/ui/components/test_config_editor.py``; os dois juntos
fecham o circuito, e nenhum sozinho prova que a mensagem chega à tela.
"""

from tkinter import ttk
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock

import pytest

from zebtrack.settings import load_settings
from zebtrack.ui import payloads
from zebtrack.ui.builders.analysis_widgets import AnalysisWidgetsBuilder
from zebtrack.ui.event_bus_v2 import EventBusV2, UIEvents

pytestmark = pytest.mark.gui


@pytest.fixture
def wired(tkinter_root):
    """Constrói a aba de configuração com um bus real e um dialog_manager falso.

    O bus é real de propósito: um ``MagicMock`` aceitaria qualquer publicação e
    o teste passaria mesmo com o assinante ausente — que é exatamente o bug.
    """
    event_bus = EventBusV2()
    dialog_manager = MagicMock()

    # Notebook REAL: ttkbootstrap inspeciona a classe do pai ao criar o widget,
    # e um MagicMock quebra em ``re.search`` antes de o teste começar.
    notebook = ttk.Notebook(tkinter_root)

    gui = SimpleNamespace(
        notebook=notebook,
        event_bus=event_bus,
        root=tkinter_root,
        dialog_manager=dialog_manager,
        config_editor_widget=None,
        _event_bus_handlers={},
        controller=SimpleNamespace(
            project_manager=SimpleNamespace(project_path=None, project_data={})
        ),
        _extract_setting=lambda _settings, _path, default: default,
        _open_global_model_configuration_window=MagicMock(),
    )

    builder = AnalysisWidgetsBuilder(
        cast(Any, gui),
        common_builder=MagicMock(),
        settings_obj=None,
        dialog_manager=dialog_manager,
    )
    builder.create_configuration_tab_widget()
    # ``settings_obj=None`` faz ``reload_config_editor_values_widget`` avisar
    # que não há settings; esse aviso não é o assunto aqui.
    dialog_manager.reset_mock()
    return gui, event_bus, dialog_manager


def test_validation_error_reaches_the_user(wired):
    _gui, event_bus, dialog_manager = wired

    event_bus.publish(
        UIEvents.CONFIG_VALIDATION_ERROR,
        payloads.ConfigValidationErrorPayload(error="invalid literal for int() with base 10: ''"),
    )

    dialog_manager.show_error.assert_called_once()
    _title, message = dialog_manager.show_error.call_args[0]
    assert "invalid literal" in message, "a causa precisa chegar ao texto do diálogo"


def test_saving_an_unreadable_field_end_to_end_shows_a_dialog(wired):
    """Do clique no botão até o diálogo, sem simular o meio do caminho."""
    gui, _event_bus, dialog_manager = wired

    gui.config_editor_widget.fps_var.set("")
    gui.config_editor_widget._on_save_clicked()

    dialog_manager.show_error.assert_called_once()


def test_the_three_config_events_are_all_subscribed(wired):
    """Salvar, recarregar e falhar: os três precisam de assinante."""
    _gui, event_bus, _dialog_manager = wired

    # ``EventBusV2`` não expõe contagem de assinantes; ler ``_subscribers`` é a
    # única forma de distinguir "ninguém assina" de "assina e não faz nada", que
    # é exatamente a distinção que este arquivo existe para fazer.
    for event in (
        UIEvents.CONFIG_SAVE_REQUESTED,
        UIEvents.CONFIG_RESET_REQUESTED,
        UIEvents.CONFIG_VALIDATION_ERROR,
    ):
        handlers = event_bus._subscribers.get(event, [])
        assert handlers, f"UIEvents.{event.name} sem assinante: o bus descarta em silêncio."


def test_rebuilding_the_tab_leaves_one_handler_per_event(wired):
    """Opening a second project rebuilt the tab and one Save ran (and asked) twice."""
    gui, event_bus, dialog_manager = wired
    builder = AnalysisWidgetsBuilder(
        cast(Any, gui),
        common_builder=MagicMock(),
        settings_obj=None,
        dialog_manager=dialog_manager,
    )

    builder.create_configuration_tab_widget()

    for event in (
        UIEvents.CONFIG_SAVE_REQUESTED,
        UIEvents.CONFIG_RESET_REQUESTED,
        UIEvents.CONFIG_OPEN_CALIBRATION_DIALOG,
        UIEvents.CONFIG_VALIDATION_ERROR,
    ):
        assert len(event_bus._subscribers[event]) == 1, event.name


@pytest.fixture
def tabs(tkinter_root):
    """A builder with a real notebook and bus for the analysis and report tabs."""
    event_bus = EventBusV2()
    gui = MagicMock()
    gui.notebook = ttk.Notebook(tkinter_root)
    gui.event_bus = gui.event_bus_v2 = event_bus
    gui._event_bus_handlers = {}
    gui._available_track_options = []
    gui.processing_reports_tab_frame = None
    gui.analysis_view_controller._is_live_session_active.return_value = True
    gui.dialog_manager.ask_yes_no.return_value = True
    return gui, AnalysisWidgetsBuilder(gui, MagicMock(), settings_obj=None)


def test_the_analysis_tab_handles_each_event_once_after_a_second_project(tabs):
    """The old tab's local handlers stayed subscribed, one more per project opened."""
    gui, builder = tabs
    builder.create_analysis_tab_widget()
    builder.create_analysis_tab_widget()

    gui.event_bus.publish(UIEvents.ANALYSIS_CANCEL_REQUESTED, payloads.EmptyPayload())
    gui.event_bus.publish(UIEvents.LIVE_SESSION_FINISH_REQUESTED, payloads.EmptyPayload())
    gui.event_bus.publish(UIEvents.ANALYSIS_TRACK_SELECTED, payloads.TrackIdPayload(track_id=1))

    gui.dialog_manager.ask_yes_no.assert_called_once()
    gui.event_dispatcher.publish_event.assert_called_once()
    coordinator = gui.controller.live_camera_session_coordinator
    coordinator.stop_live_session.assert_called_once_with(discard=False)
    gui.canvas_manager._render_last_analysis_frame.assert_called_once_with()
    assert len(gui.event_bus._subscribers[UIEvents.PROJECT_VIDEO_SELECTED]) == 1


def test_the_analysis_tab_takes_what_was_published_before_it_existed(tabs):
    gui, builder = tabs

    builder.create_analysis_tab_widget()

    gui.event_dispatcher.drain_pending_to_widget.assert_called_once_with()
    assert gui.notebook.tab(0, "text") == "Video Analysis"


def test_a_failing_drain_does_not_cost_the_tab(tabs):
    gui, builder = tabs
    gui.event_dispatcher.drain_pending_to_widget.side_effect = RuntimeError("boom")

    builder.create_analysis_tab_widget()

    assert gui.notebook.index("end") == 1
    assert gui.event_bus._subscribers[UIEvents.ANALYSIS_CANCEL_REQUESTED]


def test_the_report_tab_is_replaced_and_its_buttons_reach_the_managers(tabs):
    gui, builder = tabs
    builder.create_processing_reports_tab()
    builder.create_processing_reports_tab()

    assert gui.notebook.index("end") == 1
    widget = gui.processing_reports_widget
    videos, reports = gui.video_selector_manager, gui.reports_tree_manager
    for button, callback in (
        (widget.btn_generate_trajectories, videos.trigger_batch_trajectory_processing),
        (widget.btn_export_summaries, videos.trigger_parquet_summaries),
        (widget.btn_generate_partial, reports.on_processing_reports_generate_partial),
        (widget.btn_generate_unified, reports.generate_unified_report),
    ):
        button.configure(state="normal")
        button.invoke()
        callback.assert_called_once()
    assert reports.refresh_processing_reports_tab.call_count == 2


def test_without_a_notebook_no_tab_is_built(tabs):
    gui, builder = tabs
    gui.notebook = None
    gui.config_editor_widget = gui.analysis_display_widget = gui.processing_reports_widget = None

    builder.create_analysis_tab_widget()
    builder.create_processing_reports_tab()
    builder.create_configuration_tab_widget()

    assert gui.config_editor_widget is None
    assert gui.analysis_display_widget is None
    assert gui.processing_reports_widget is None


def test_the_reload_button_restores_the_form_and_says_so(wired):
    gui, event_bus, dialog_manager = wired
    builder_settings = load_settings()
    builder = AnalysisWidgetsBuilder(
        cast(Any, gui), MagicMock(), builder_settings, dialog_manager=dialog_manager
    )
    builder.create_configuration_tab_widget()
    gui.config_editor_widget.fps_var.set("999")
    gui.config_editor_widget.polyorder_var.set("5")

    event_bus.publish(UIEvents.CONFIG_RESET_REQUESTED, payloads.EmptyPayload())

    assert gui.config_editor_widget.fps_var.get() != "999"
    assert gui.config_editor_widget.polyorder_var.get() != "5"
    dialog_manager.show_info.assert_called_once()


def test_the_calibration_request_opens_the_model_window(wired):
    gui, event_bus, _dialog_manager = wired

    event_bus.publish(UIEvents.CONFIG_OPEN_CALIBRATION_DIALOG, payloads.EmptyPayload())

    gui._open_global_model_configuration_window.assert_called_once_with()
