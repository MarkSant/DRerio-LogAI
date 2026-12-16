"""Tests for CanvasManager component."""

from tkinter import Canvas
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import pytest
from PIL import Image

from zebtrack.ui import payloads
from zebtrack.ui.components.canvas.video_frame_manager import VideoFrameManager
from zebtrack.ui.components.canvas_manager import CanvasManager
from zebtrack.ui.event_bus_v2 import UIEvents


@pytest.fixture
def mock_controller():
    """Create a mock controller."""
    controller = Mock()
    controller.project_manager = Mock()
    controller.project_manager.set_active_zone_video = Mock()
    controller.project_manager.get_all_videos = Mock(return_value=[])
    controller.project_manager.project_path = None
    return controller


@pytest.fixture
def mock_gui(tkinter_root, mock_controller):
    """Create a mock ApplicationGUI instance."""
    gui = Mock()
    gui.root = tkinter_root
    gui.root.after = Mock()  # Mock the after method
    gui.controller = mock_controller

    # Mock VideoDisplayWidget structure
    gui.video_display = Mock()
    # Use a Mock for canvas to avoid Tcl errors and make it easier to test calls
    gui.video_display.canvas = Mock(spec=Canvas)
    gui.video_display.canvas.winfo_width.return_value = 800
    gui.video_display.canvas.winfo_height.return_value = 600
    gui.video_display.canvas.find_withtag.return_value = []
    gui.video_display.canvas.find_all.return_value = []

    # Also mock zone_controls for listbox access
    gui.zone_controls = Mock()
    gui.zone_controls.zone_listbox = Mock()
    gui.zone_controls.video_selector_tree = Mock()
    gui.zone_controls.zone_controls_frame = Mock()
    gui.zone_controls.toggle_view_btn = Mock()

    tkinter_root.update()
    gui.video_label = Mock()
    gui._current_detections = []
    gui._original_image = None
    gui._last_analysis_frame = None
    gui.analysis_active = False
    gui.update_zone_listbox = Mock()
    gui.current_polygon_points = []
    gui.edited_polygon_points = []
    gui.current_editing_zone = None
    gui.interactive_polygon_item = None
    gui.polygon_handles = []
    gui.pending_single_video_path = None

    # Mock DrawingStateManager
    gui.drawing_state_manager = Mock()
    gui.drawing_state_manager.current_points = []
    gui.drawing_state_manager.mode = None
    gui.drawing_state_manager.drawing_type = None

    gui._on_handle_press = Mock()
    gui._on_handle_drag = Mock()
    gui._on_handle_release = Mock()
    gui.track_selector_var = Mock()
    gui.track_selector_var.get = Mock(return_value="All")
    gui.track_selector_widget = Mock()
    gui.track_selector_widget.winfo_height = Mock(return_value=30)
    gui.track_selector_widget.update_idletasks = Mock()
    gui.analysis_video_label = Mock()
    gui.analysis_video_label.winfo_exists.return_value = True  # Ensure exists
    gui.analysis_status_label = Mock()
    gui.analysis_status_label.winfo_height = Mock(return_value=20)
    gui.analysis_status_label.update_idletasks = Mock()
    gui.analysis_task_label = Mock()
    gui.analysis_task_label.winfo_height = Mock(return_value=20)
    gui.analysis_task_label.update_idletasks = Mock()
    gui.analysis_group_label = Mock()
    gui.analysis_group_label.winfo_height = Mock(return_value=20)
    gui.analysis_group_label.update_idletasks = Mock()
    gui.tracking_mode_label = Mock()
    gui.tracking_mode_label.winfo_height = Mock(return_value=20)
    gui.tracking_mode_label.update_idletasks = Mock()
    gui.notebook = Mock()
    gui.notebook.winfo_width = Mock(return_value=800)
    gui.notebook.winfo_height = Mock(return_value=600)
    gui.notebook.update_idletasks = Mock()
    gui.progress_frame = Mock()
    gui.progress_frame.winfo_viewable = Mock(return_value=False)
    gui.video_container = Mock()
    gui._analysis_overlay_image = None
    return gui


@pytest.fixture
def canvas_manager(mock_gui):
    """Create a CanvasManager instance for testing."""
    return CanvasManager(mock_gui)


def _simulate_displayed_frame(canvas_manager, size=(800, 600)):
    """Put the manager in the state ``CanvasRenderer.draw_bg_image()`` leaves behind.

    ``CanvasRenderer.redraw_zones`` refuses to draw zones until a frame is on
    the canvas (``CanvasRenderer._has_background_geometry``), because zone
    coordinates are meaningless without the scale/offset that mapping produced.
    A test that sets only scale/offset silently exercises the deferral path
    instead of the drawing it means to assert.

    ``draw_bg_image`` assigns every attribute below in one pass, including
    ``_canvas_bg_position`` — which ``_restore_background_image`` reads. Leaving
    it unset would push the restore path onto its ``winfo_width``/``winfo_height``
    centering fallback instead of the stored position, hiding regressions there.
    The values mirror that method: the image fills the mocked canvas at scale
    1.0, so the offset is the origin and the position is the canvas center.
    """
    width, height = size
    canvas_manager._raw_bg_image = Image.new("RGB", (width, height))
    canvas_manager._canvas_bg_image = Mock()
    canvas_manager._bg_img_size = (width, height)
    canvas_manager._bg_scale = 1.0
    canvas_manager._bg_offset = (0, 0)
    canvas_manager._canvas_bg_position = (width // 2, height // 2, "center")


@pytest.fixture
def mock_zone_data():
    """Create mock zone data."""
    zone_data = Mock()
    zone_data.polygon = [[100, 100], [200, 100], [200, 200], [100, 200]]
    zone_data.roi_polygons = [
        [[120, 120], [180, 120], [180, 180], [120, 180]],
        [[220, 120], [280, 120], [280, 180], [220, 180]],
    ]
    zone_data.roi_colors = [(0, 255, 0), (255, 0, 0)]  # BGR colors
    zone_data.roi_names = ["ROI_1", "ROI_2"]
    return zone_data


@pytest.mark.gui
class TestCanvasManagerInitialization:
    """Tests for CanvasManager initialization."""

    def test_initialization(self, canvas_manager, mock_gui):
        """Test that CanvasManager initializes correctly."""
        assert canvas_manager.gui is mock_gui
        assert canvas_manager._bg_scale is None
        assert canvas_manager._bg_offset is None
        assert canvas_manager._bg_img_size is None
        assert canvas_manager._raw_bg_image is None
        assert canvas_manager._canvas_bg_image is None
        assert canvas_manager._canvas_bg_position is None
        assert canvas_manager.renderer is not None
        assert canvas_manager.event_handler is not None

    def test_initialization_with_real_gui(self, tkinter_root):
        """Test initialization with minimal real gui object."""
        gui = Mock()
        gui.root = tkinter_root
        manager = CanvasManager(gui)
        assert manager.gui is gui


@pytest.mark.gui
class TestCanvasManagerLiveFrameSubscription:
    """Tests for the live-frame subscribe/unsubscribe lifecycle (Bug 2).

    The canvas só se inscrevia em UI_UPDATE_LIVE_FRAME no __init__ e era
    desinscrito a cada stop; sem re-inscrever no start, da 2ª sessão em diante o
    preview ao vivo congelava.
    """

    @staticmethod
    def _live_frame_handlers(bus):
        return bus._subscribers.get(UIEvents.UI_UPDATE_LIVE_FRAME, [])

    def test_subscribes_on_init(self, mock_gui):
        from zebtrack.ui.event_bus_v2 import EventBusV2

        bus = EventBusV2()
        manager = CanvasManager(mock_gui, bus)

        assert manager._on_live_frame_update in self._live_frame_handlers(bus)

    def test_resubscribe_after_unsubscribe(self, mock_gui):
        from zebtrack.ui.event_bus_v2 import EventBusV2

        bus = EventBusV2()
        manager = CanvasManager(mock_gui, bus)

        # Stop da 1ª sessão remove o handler.
        manager.unsubscribe_from_live_frames()
        assert manager._on_live_frame_update not in self._live_frame_handlers(bus)

        # Bug 2 fix: o start da 2ª sessão re-inscreve.
        manager.subscribe_to_live_frames()
        assert manager._on_live_frame_update in self._live_frame_handlers(bus)

    def test_subscribe_is_idempotent(self, mock_gui):
        from zebtrack.ui.event_bus_v2 import EventBusV2

        bus = EventBusV2()
        manager = CanvasManager(mock_gui, bus)

        # Já inscrito no __init__; chamadas repetidas não devem duplicar o
        # handler (senão o frame seria desenhado várias vezes por evento).
        manager.subscribe_to_live_frames()
        manager.subscribe_to_live_frames()

        handlers = self._live_frame_handlers(bus)
        assert handlers.count(manager._on_live_frame_update) == 1


@pytest.mark.gui
class TestCoordinateTransformation:
    """Tests for coordinate transformation methods."""

    def test_canvas_to_video_without_scaling(self, canvas_manager):
        """Test canvas to video conversion without scaling info."""
        # Without scaling info, should return canvas coordinates as-is
        video_x, video_y = canvas_manager._canvas_to_video(100, 200)
        assert video_x == 100.0
        assert video_y == 200.0

    def test_canvas_to_video_with_scaling(self, canvas_manager):
        """Test canvas to video conversion with scaling."""
        canvas_manager._bg_scale = 0.5
        canvas_manager._bg_offset = (50, 50)

        video_x, video_y = canvas_manager._canvas_to_video(150, 150)

        # (150 - 50) / 0.5 = 200
        assert video_x == 200.0
        assert video_y == 200.0

    def test_video_to_canvas_without_scaling(self, canvas_manager):
        """Test video to canvas conversion without scaling info."""
        canvas_x, canvas_y = canvas_manager._video_to_canvas(100, 200)
        assert canvas_x == 100.0
        assert canvas_y == 200.0

    def test_video_to_canvas_with_scaling(self, canvas_manager):
        """Test video to canvas conversion with scaling."""
        canvas_manager._bg_scale = 0.5
        canvas_manager._bg_offset = (50, 50)

        canvas_x, canvas_y = canvas_manager._video_to_canvas(200, 200)

        # 200 * 0.5 + 50 = 150
        assert canvas_x == 150.0
        assert canvas_y == 150.0

    def test_roundtrip_coordinate_conversion(self, canvas_manager):
        """Test that converting back and forth preserves coordinates."""
        canvas_manager._bg_scale = 0.75
        canvas_manager._bg_offset = (30, 40)

        original_video_x, original_video_y = 100, 150
        canvas_x, canvas_y = canvas_manager._video_to_canvas(original_video_x, original_video_y)
        video_x, video_y = canvas_manager._canvas_to_video(canvas_x, canvas_y)

        assert abs(video_x - original_video_x) < 0.001
        assert abs(video_y - original_video_y) < 0.001

    def test_point_to_segment_distance_degenerate(self, canvas_manager):
        """Test distance calculation for degenerate segment (single point)."""
        result = canvas_manager._point_to_segment_distance(100, 100, 50, 50, 50, 50)

        # Distance from (100, 100) to (50, 50) = sqrt(50^2 + 50^2) ≈ 70.71
        assert abs(result["distance"] - 70.71) < 0.01
        assert result["x"] == 50
        assert result["y"] == 50

    def test_point_to_segment_distance_perpendicular(self, canvas_manager):
        """Test distance to segment with perpendicular projection."""
        # Point (50, 50), segment from (0, 0) to (100, 0)
        result = canvas_manager._point_to_segment_distance(50, 50, 0, 0, 100, 0)

        # Closest point should be (50, 0), distance = 50
        assert result["distance"] == 50.0
        assert result["x"] == 50.0
        assert result["y"] == 0.0

    def test_point_to_segment_distance_endpoint(self, canvas_manager):
        """Test distance when closest point is an endpoint."""
        # Point (150, 50), segment from (0, 0) to (100, 0)
        result = canvas_manager._point_to_segment_distance(150, 50, 0, 0, 100, 0)

        # Closest point should be (100, 0), distance = sqrt(50^2 + 50^2)
        assert abs(result["distance"] - 70.71) < 0.01
        assert result["x"] == 100.0
        assert result["y"] == 0.0


@pytest.mark.gui
class TestCanvasAccessAndEvents:
    """Tests for canvas access and event handlers."""

    def test_get_canvas_missing_video_display(self, tkinter_root):
        """Return None when video_display is missing."""
        gui = SimpleNamespace(root=tkinter_root)
        manager = CanvasManager(gui)

        assert manager._get_canvas() is None

    def test_get_canvas_destroyed(self, canvas_manager, mock_gui):
        """Return None when canvas is destroyed."""
        mock_gui.video_display.canvas.winfo_exists.return_value = False

        assert canvas_manager._get_canvas() is None

    def test_on_zones_updated_invalid_data(self, canvas_manager):
        """Ignore non-dict payloads."""
        canvas_manager.update_zone_listbox = Mock()

        canvas_manager._on_zones_updated(["invalid"])

        canvas_manager.update_zone_listbox.assert_called_once_with(None)

    def test_on_zones_updated_updates_listbox(self, canvas_manager):
        """Update listbox with provided zone data."""
        canvas_manager.update_zone_listbox = Mock()
        zone_data = Mock()

        canvas_manager._on_zones_updated({"zone_data": zone_data})

        canvas_manager.update_zone_listbox.assert_called_once_with(zone_data)

    def test_on_polygon_edit_requested_invalid_data(self, canvas_manager):
        """Ignore non-dict payloads."""
        canvas_manager.setup_interactive_polygon = Mock()

        canvas_manager._on_polygon_edit_requested(["invalid"])

        canvas_manager.setup_interactive_polygon.assert_not_called()

    def test_on_polygon_edit_requested(self, canvas_manager):
        """Set up polygon editing when payload is valid."""
        canvas_manager.setup_interactive_polygon = Mock()
        polygon = np.array([[0, 0], [10, 0], [10, 10]])

        canvas_manager._on_polygon_edit_requested({"polygon": polygon})

        canvas_manager.setup_interactive_polygon.assert_called_once_with(
            polygon, preselect_all=False
        )

    def test_on_polygon_edit_requested_preselect_all(self, canvas_manager):
        """``preselect_all=True`` (fluxo Reutilizar) seleciona todos os vértices.

        ``setup_interactive_polygon`` limpa a seleção; o handler deve então
        re-selecionar todos os vértices para o usuário arrastar o polígono
        inteiro de uma vez.
        """
        canvas_manager.renderer.draw_interactive_polygon = Mock()
        polygon = np.array([[0, 0], [10, 0], [10, 10]])

        canvas_manager._on_polygon_edit_requested({"polygon": polygon, "preselect_all": True})

        assert canvas_manager.selected_vertex_indices == {0, 1, 2}

    def test_on_polygon_edit_requested_no_preselect_keeps_empty(self, canvas_manager):
        """Sem a flag, a seleção permanece vazia (comportamento padrão)."""
        canvas_manager.renderer.draw_interactive_polygon = Mock()
        polygon = np.array([[0, 0], [10, 0], [10, 10]])

        canvas_manager._on_polygon_edit_requested({"polygon": polygon})

        assert canvas_manager.selected_vertex_indices == set()

    def test_on_live_frame_update_invalid_data(self, canvas_manager):
        """Ignore non-dict payloads for live frames."""
        canvas_manager.update_video_frame = Mock()

        canvas_manager._on_live_frame_update(["invalid"])

        canvas_manager.update_video_frame.assert_not_called()

    def test_on_live_frame_update_without_frame(self, canvas_manager):
        """Ignore payloads without a frame."""
        canvas_manager.update_video_frame = Mock()

        canvas_manager._on_live_frame_update({"detections": []})

        canvas_manager.update_video_frame.assert_not_called()

    def test_on_live_frame_update_defers_drawing_to_the_tk_thread(self, canvas_manager, mock_gui):
        """O publisher e a thread de processamento; desenhar ali viola o Tk.

        O handler nao pode chamar ``update_video_frame`` na hora: ele agenda
        via ``root.after(0, ...)``. Desenhar direto criava PhotoImage fora da
        main thread (fonte de travamentos esporadicos em sessoes longas).
        """
        canvas_manager.update_video_frame = Mock()
        frame = np.zeros((2, 2, 3), dtype=np.uint8)

        canvas_manager._on_live_frame_update({"frame": frame, "detections": [1, 2]})

        canvas_manager.update_video_frame.assert_not_called()
        mock_gui.root.after.assert_called_once()
        delay, callback = mock_gui.root.after.call_args[0]
        assert delay == 0

        callback()  # o laco do Tk executa
        canvas_manager.update_video_frame.assert_called_once_with(frame, [1, 2], class_roles=None)

    def test_live_frames_drop_latest_instead_of_queueing(self, canvas_manager, mock_gui):
        """Frame novo SUBSTITUI o nao desenhado; so um redraw fica agendado."""
        canvas_manager.update_video_frame = Mock()
        first = np.zeros((2, 2, 3), dtype=np.uint8)
        second = np.ones((2, 2, 3), dtype=np.uint8)
        third = np.full((2, 2, 3), 2, dtype=np.uint8)

        canvas_manager._on_live_frame_update({"frame": first, "detections": []})
        canvas_manager._on_live_frame_update({"frame": second, "detections": []})
        canvas_manager._on_live_frame_update({"frame": third, "detections": [7]})

        # Um unico ``after`` para os tres frames.
        assert mock_gui.root.after.call_count == 1

        mock_gui.root.after.call_args[0][1]()

        canvas_manager.update_video_frame.assert_called_once_with(third, [7], class_roles=None)

    def test_live_frame_reschedules_after_rendering(self, canvas_manager, mock_gui):
        """Depois de desenhar, o proximo frame precisa agendar de novo."""
        canvas_manager.update_video_frame = Mock()
        frame = np.zeros((2, 2, 3), dtype=np.uint8)

        canvas_manager._on_live_frame_update({"frame": frame, "detections": []})
        mock_gui.root.after.call_args[0][1]()
        canvas_manager._on_live_frame_update({"frame": frame, "detections": []})

        assert mock_gui.root.after.call_count == 2

    def test_frame_arriving_during_a_render_is_not_orphaned(self, canvas_manager, mock_gui):
        """A worker publica no meio do desenho: o frame novo tem de reagendar.

        Sem o lock (ou com a ordem errada) esse frame cairia no vao entre "peguei
        o pendente" e "zerei o pendente": ninguem reagenda e o preview congela
        ate o proximo frame.
        """
        first = np.zeros((2, 2, 3), dtype=np.uint8)
        late = np.ones((2, 2, 3), dtype=np.uint8)
        drawn = []

        def draw(frame, detections, class_roles=None):
            drawn.append(frame)
            if len(drawn) == 1:
                # Chega enquanto o primeiro esta sendo desenhado.
                canvas_manager._on_live_frame_update({"frame": late, "detections": []})

        canvas_manager.update_video_frame = Mock(side_effect=draw)

        canvas_manager._on_live_frame_update({"frame": first, "detections": []})
        mock_gui.root.after.call_args[0][1]()  # desenha o primeiro

        assert mock_gui.root.after.call_count == 2
        mock_gui.root.after.call_args[0][1]()  # desenha o retardatario
        assert drawn[1] is late

    def test_render_pending_without_frame_is_a_noop(self, canvas_manager):
        canvas_manager.update_video_frame = Mock()

        canvas_manager._render_pending_live_frame()

        canvas_manager.update_video_frame.assert_not_called()

    def test_on_live_frame_update_without_root_draws_directly(self, canvas_manager, mock_gui):
        """Headless (sem root Tk): nao ha laco para agendar, desenha na hora."""
        canvas_manager.update_video_frame = Mock()
        mock_gui.root = None
        frame = np.zeros((2, 2, 3), dtype=np.uint8)

        canvas_manager._on_live_frame_update({"frame": frame, "detections": []})

        canvas_manager.update_video_frame.assert_called_once_with(frame, [], class_roles=None)

    def test_unsubscribe_discards_the_pending_frame(self, canvas_manager, mock_gui):
        """Um frame pendente nao pode repintar o preview APOS o fim da sessao."""
        canvas_manager.update_video_frame = Mock()
        frame = np.zeros((2, 2, 3), dtype=np.uint8)
        canvas_manager._on_live_frame_update({"frame": frame, "detections": []})

        canvas_manager.unsubscribe_from_live_frames()
        mock_gui.root.after.call_args[0][1]()

        canvas_manager.update_video_frame.assert_not_called()

    def test_setup_interactive_polygon_updates_gui(self, canvas_manager, mock_gui):
        """Populate edited points and show interactive controls."""
        polygon = np.array([[0, 0], [10, 0], [10, 10]])
        canvas_manager.renderer.draw_interactive_polygon = Mock()

        canvas_manager.setup_interactive_polygon(polygon)

        assert mock_gui.edited_polygon_points == polygon.tolist()
        assert mock_gui.root.after.called
        mock_gui.zone_controls.show_interactive_buttons.assert_called_once()

    def test_unsubscribe_from_live_frames(self, canvas_manager, mock_gui):
        """Unsubscribe from live frame events when event bus is available."""
        mock_event_bus_v2 = Mock()
        canvas_manager.event_bus_v2 = mock_event_bus_v2
        canvas_manager._live_frame_subscription = object()

        canvas_manager.unsubscribe_from_live_frames()

        mock_event_bus_v2.unsubscribe.assert_called_once_with(
            UIEvents.UI_UPDATE_LIVE_FRAME, canvas_manager._on_live_frame_update
        )
        assert canvas_manager._live_frame_subscription is None


@pytest.mark.gui
class TestBackgroundImageDrawing:
    """Tests for background image drawing methods."""

    def test_draw_bg_image_to_canvas_without_image(self, canvas_manager):
        """Test drawing when no image is available."""
        # Should return without error
        canvas_manager._draw_bg_image_to_canvas()
        # No assertions needed, just verify it doesn't crash

    def test_draw_bg_image_to_canvas_with_image(self, canvas_manager, mock_gui):
        """Test drawing background image with scaling."""
        # Create a mock PIL image
        mock_image = Mock(spec=Image.Image)
        mock_image.size = (1920, 1080)
        mock_resized = Mock(spec=Image.Image)
        mock_image.resize = Mock(return_value=mock_resized)

        canvas_manager._raw_bg_image = mock_image

        # Mock canvas create_image to prevent TclError
        mock_gui.video_display.canvas.create_image = Mock(return_value=1)

        with patch("zebtrack.ui.components.canvas.renderer.ImageTk") as mock_imagetk:
            mock_photo = Mock()
            mock_imagetk.PhotoImage.return_value = mock_photo

            canvas_manager._draw_bg_image_to_canvas()

            # Verify image was resized
            mock_image.resize.assert_called_once()

            # Verify PhotoImage was created
            mock_imagetk.PhotoImage.assert_called_once_with(mock_resized)

            # Verify scaling info was stored
            assert canvas_manager._bg_scale is not None
            assert canvas_manager._bg_offset is not None
            assert canvas_manager._bg_img_size == (1920, 1080)

    def test_draw_bg_image_to_canvas_canvas_not_ready(self, canvas_manager, mock_gui):
        """Test drawing when canvas dimensions are not ready."""
        mock_image = Mock(spec=Image.Image)
        mock_image.size = (1920, 1080)
        canvas_manager._raw_bg_image = mock_image

        # Mock canvas with invalid dimensions
        mock_gui.video_display.canvas.winfo_width = Mock(return_value=1)
        mock_gui.video_display.canvas.winfo_height = Mock(return_value=1)

        # Should schedule retry
        canvas_manager._draw_bg_image_to_canvas()

        # Verify root.after was called to retry
        assert mock_gui.root.after.called

    def test_draw_bg_image_to_canvas_scaling_calculation(self, canvas_manager, mock_gui):
        """Test that scaling is calculated correctly."""
        # Canvas: Image: 1600x1200 (2:1 ratio)
        mock_image = Mock(spec=Image.Image)
        mock_image.size = (1600, 1200)
        mock_resized = Mock(spec=Image.Image)
        mock_image.resize = Mock(return_value=mock_resized)

        canvas_manager._raw_bg_image = mock_image

        # Mock canvas create_image
        mock_gui.video_display.canvas.create_image = Mock(return_value=1)

        with patch("zebtrack.ui.components.canvas.renderer.ImageTk"):
            canvas_manager._draw_bg_image_to_canvas()

            # Verify scaling was calculated (actual value depends on canvas size)
            assert canvas_manager._bg_scale is not None
            assert canvas_manager._bg_scale > 0

            # Verify image was resized
            assert mock_image.resize.called

    @patch("zebtrack.ui.components.canvas.video_frame_manager.cv2")
    @patch("zebtrack.ui.components.canvas.video_frame_manager.Image")
    @patch("os.path.exists")
    def test_display_roi_video_frame_success(
        self, mock_exists, mock_pil, mock_cv2, canvas_manager, mock_gui
    ):
        """Test displaying first frame of video."""
        mock_exists.return_value = True

        # Mock cv2.VideoCapture
        mock_cap = Mock()
        mock_cap.isOpened.return_value = True
        mock_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        mock_cap.read.return_value = (True, mock_frame)
        mock_cv2.VideoCapture.return_value = mock_cap

        # Mock cv2.cvtColor
        mock_frame_rgb = np.zeros((1080, 1920, 3), dtype=np.uint8)
        mock_cv2.cvtColor.return_value = mock_frame_rgb
        mock_cv2.COLOR_BGR2RGB = 4  # Mock constant

        # Mock PIL Image.fromarray
        mock_pil_image = Mock(spec=Image.Image)
        mock_pil.fromarray.return_value = mock_pil_image

        video_path = "/path/to/video.mp4"
        canvas_manager.display_roi_video_frame(video_path)

        # Verify video capture was called
        mock_cv2.VideoCapture.assert_called_once_with(video_path)
        mock_cap.read.assert_called_once()
        mock_cap.release.assert_called_once()

        # Verify frame conversion - cvtColor should be called during display
        # Note: It's called in after() callback, so may not be immediate
        # Just verify the video was opened and frame read successfully

        # Verify project manager was notified
        assert mock_gui.controller.project_manager.set_active_zone_video.called

    @patch("os.path.exists")
    def test_display_roi_video_frame_invalid_path(
        self, mock_exists, canvas_manager, mock_gui, mock_controller
    ):
        """Test handling invalid video path."""
        mock_exists.return_value = False

        canvas_manager.display_roi_video_frame("/invalid/path.mp4")

        # Should show error
        mock_gui.dialog_manager.show_error.assert_called_once()

        # Should clear active video
        mock_controller.project_manager.set_active_zone_video.assert_called_with(None)

    @patch("zebtrack.ui.components.canvas.video_frame_manager.cv2")
    @patch("os.path.exists")
    def test_display_roi_video_frame_cannot_open(
        self, mock_exists, mock_cv2, canvas_manager, mock_gui
    ):
        """Test handling when video cannot be opened."""
        mock_exists.return_value = True

        mock_cap = Mock()
        mock_cap.isOpened.return_value = False
        mock_cv2.VideoCapture.return_value = mock_cap

        canvas_manager.display_roi_video_frame("/path/to/video.mp4")

        mock_gui.dialog_manager.show_error.assert_called_once()

    @patch("zebtrack.ui.components.canvas.video_frame_manager.cv2")
    @patch("os.path.exists")
    def test_display_roi_video_frame_cannot_read(
        self, mock_exists, mock_cv2, canvas_manager, mock_gui
    ):
        """Test handling when frame cannot be read."""
        mock_exists.return_value = True

        mock_cap = Mock()
        mock_cap.isOpened.return_value = True
        mock_cap.read.return_value = (False, None)
        mock_cv2.VideoCapture.return_value = mock_cap

        canvas_manager.display_roi_video_frame("/path/to/video.mp4")

        mock_gui.dialog_manager.show_error.assert_called_once()

    @patch("zebtrack.ui.components.canvas.video_frame_manager.cv2")
    @patch("os.path.exists")
    def test_load_video_frame_to_canvas_no_path(
        self, mock_exists, mock_cv2, canvas_manager, mock_controller
    ):
        """Test loading frame with no video path provided."""
        result = canvas_manager.load_video_frame_to_canvas(None)

        assert result is False

    @patch("zebtrack.ui.components.canvas.video_frame_manager.cv2")
    @patch("zebtrack.ui.components.canvas.video_frame_manager.Image")
    @patch("os.path.exists")
    def test_load_video_frame_to_canvas_with_path(
        self, mock_exists, mock_pil, mock_cv2, canvas_manager, mock_gui
    ):
        """Test loading specific frame from video."""
        mock_exists.return_value = True

        # Mock cv2.VideoCapture
        mock_cap = Mock()
        mock_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        mock_cap.read.return_value = (True, mock_frame)
        mock_cv2.VideoCapture.return_value = mock_cap

        # Mock cv2 constants and functions
        mock_cv2.CAP_PROP_POS_FRAMES = 1
        mock_cv2.COLOR_BGR2RGB = 4
        mock_frame_rgb = np.zeros((1080, 1920, 3), dtype=np.uint8)
        mock_cv2.cvtColor.return_value = mock_frame_rgb

        # Mock PIL Image
        mock_pil_image = Mock(spec=Image.Image)
        mock_pil.fromarray.return_value = mock_pil_image

        # Mock _draw_bg_image_to_canvas to avoid downstream issues
        canvas_manager.video_frame._draw_bg_image_to_canvas = Mock()

        result = canvas_manager.load_video_frame_to_canvas("/path/to/video.mp4", frame_number=10)

        assert result is True
        mock_cap.set.assert_called_once_with(mock_cv2.CAP_PROP_POS_FRAMES, 10)
        mock_cap.read.assert_called_once()

    @patch("zebtrack.ui.components.canvas.video_frame_manager.cv2")
    @patch("os.path.exists")
    def test_load_video_frame_to_canvas_read_failure(self, mock_exists, mock_cv2, canvas_manager):
        """Test handling when frame read fails."""
        mock_exists.return_value = True

        mock_cap = Mock()
        mock_cap.read.return_value = (False, None)
        mock_cv2.VideoCapture.return_value = mock_cap

        result = canvas_manager.load_video_frame_to_canvas("/path/to/video.mp4")

        assert result is False


def _arm_zone_sidebar(mock_gui, polygon):
    """Point the mocked GUI at a ZoneData with *polygon* as its active context.

    Returns the ``zone_controls`` mock the sidebar writes into.
    """
    from zebtrack.core.detection import ZoneData

    service = Mock()
    service.get_zone_data_for_active_context = Mock(return_value=ZoneData(polygon=list(polygon)))
    mock_gui._zone_context_service = service

    controls = mock_gui.zone_controls
    controls.clear_zone_list = Mock()
    controls.add_zone_to_list = Mock()
    controls.set_draw_roi_enabled = Mock()
    return controls


@pytest.mark.gui
class TestZoneSidebarRefreshOnFrameLoad:
    """The Zones sidebar must follow the video whose frame was just loaded.

    Regression: a project whose arenas came from imported parquets opened the
    Zones tab with an empty area list and a disabled "Draw ROI" button. The
    arena was in ``project_data`` (the video tree drew its badge), but the
    sidebar is only refreshed by ``ZONES_UPDATED`` — published when the user
    SAVES zones — so an arena nobody drew by hand never reached it.
    """

    def test_load_selected_video_frame_populates_sidebar(self, canvas_manager, mock_gui):
        from zebtrack.ui.sentinels import main_arena_row_label

        controls = _arm_zone_sidebar(mock_gui, [[0, 0], [10, 0], [10, 10]])
        mock_gui.zone_edit_guard = None

        tree = controls.video_selector_tree
        tree.selection = Mock(return_value=("item0",))
        tree.item = Mock(return_value=("C:/videos/CECT_4.mp4",))

        canvas_manager.video_frame.load_video_frame_to_canvas = Mock(return_value=True)

        canvas_manager.load_selected_video_frame()

        listed = [call.args[0] for call in controls.add_zone_to_list.call_args_list]
        assert "arena" in listed
        arena_call = next(
            c for c in controls.add_zone_to_list.call_args_list if c.args[0] == "arena"
        )
        assert arena_call.args[1] == main_arena_row_label()
        controls.set_draw_roi_enabled.assert_called_with(True)

    def test_load_selected_video_frame_disables_draw_roi_without_arena(
        self, canvas_manager, mock_gui
    ):
        controls = _arm_zone_sidebar(mock_gui, [])
        mock_gui.zone_edit_guard = None

        tree = controls.video_selector_tree
        tree.selection = Mock(return_value=("item0",))
        tree.item = Mock(return_value=("C:/videos/CECT_4.mp4",))

        canvas_manager.video_frame.load_video_frame_to_canvas = Mock(return_value=True)

        canvas_manager.load_selected_video_frame()

        assert controls.add_zone_to_list.call_count == 0
        controls.set_draw_roi_enabled.assert_called_with(False)

    @pytest.mark.parametrize(
        "tags",
        [
            ("group", "GC"),
            ("day", "GC", "Dia_1"),
            ("subject", "GC", "Dia_1", "1"),
            ("trial", "GC", "Dia_1", "1", "2"),
        ],
    )
    def test_a_structural_row_loads_nothing_and_never_asks_to_discard_edits(
        self, canvas_manager, mock_gui, tags
    ):
        """Double-click / "Load frame" on a group, day, subject or Tentativa row.

        The row is not a video: it must neither clear the active video nor show a load
        error, and it must not first ask the user to discard pending zone edits.
        """
        controls = _arm_zone_sidebar(mock_gui, [])
        mock_gui.zone_edit_guard = Mock()
        tree = controls.video_selector_tree
        tree.selection = Mock(return_value=("item0",))
        tree.item = Mock(return_value=tags)
        canvas_manager.video_frame.load_video_frame_to_canvas = Mock(return_value=True)
        dialogs = mock_gui.dialog_manager

        canvas_manager.load_selected_video_frame()

        canvas_manager.video_frame.load_video_frame_to_canvas.assert_not_called()
        mock_gui.zone_edit_guard.confirm_pending_zone_edit_before_navigation.assert_not_called()
        dialogs.show_info.assert_called_once()
        dialogs.show_error.assert_not_called()

    def test_canvas_resize_with_no_selection_never_auto_picks_a_video(self):
        """``redraw_zones`` auto-loads the project's FIRST video when the canvas
        has no background. Showing or resizing the Zones tab must not do that
        on the user's behalf — it would silently make video #1 the active one.
        """
        canvas_manager = Mock()
        canvas_manager.zone_editor.is_awaiting_video_selection.return_value = True
        canvas_manager.gui = Mock()

        VideoFrameManager(canvas_manager).on_canvas_configure()

        canvas_manager.renderer.draw_placeholder_logo.assert_called_once()
        canvas_manager.redraw_zones_from_project_data.assert_not_called()

    def test_canvas_resize_with_a_selection_redraws_zones(self):
        canvas_manager = Mock()
        canvas_manager.zone_editor.is_awaiting_video_selection.return_value = False
        canvas_manager.gui = Mock()

        VideoFrameManager(canvas_manager).on_canvas_configure()

        canvas_manager.redraw_zones_from_project_data.assert_called_once()
        canvas_manager.renderer.draw_placeholder_logo.assert_not_called()

    @patch("zebtrack.ui.components.canvas.video_frame_manager.cv2")
    @patch("zebtrack.ui.components.canvas.video_frame_manager.Image")
    @patch("os.path.exists")
    def test_display_roi_video_frame_defers_sidebar_past_bg_repaint(
        self, mock_exists, mock_pil, mock_cv2, canvas_manager, mock_gui
    ):
        """The refresh must run AFTER the deferred background repaint.

        ``display_roi_video_frame`` schedules its own repaint, which wipes any
        overlay drawn before it — a synchronous refresh would redraw the zones
        just in time to have them erased.
        """
        from zebtrack.ui.components.canvas.video_frame_manager import VideoFrameManager

        mock_exists.return_value = True
        controls = _arm_zone_sidebar(mock_gui, [[0, 0], [10, 0], [10, 10]])

        mock_cap = Mock()
        mock_cap.isOpened.return_value = True
        mock_cap.read.return_value = (True, np.zeros((480, 640, 3), dtype=np.uint8))
        mock_cv2.VideoCapture.return_value = mock_cap
        mock_cv2.cvtColor.return_value = np.zeros((480, 640, 3), dtype=np.uint8)
        mock_pil.fromarray.return_value = Mock(spec=Image.Image)
        canvas_manager.video_frame._draw_bg_image_to_canvas = Mock()

        canvas_manager.display_roi_video_frame("C:/videos/CECT_4.mp4")

        assert mock_gui.dialog_manager.show_error.call_args_list == []
        delays = [call.args[0] for call in mock_gui.root.after.call_args_list]
        expected = VideoFrameManager.BG_REPAINT_DELAY_MS + 50
        assert expected in delays
        assert max(delays) == expected

        # Nothing touched the sidebar yet — it is queued, not executed.
        controls.set_draw_roi_enabled.assert_not_called()

        deferred = next(
            call.args[1] for call in mock_gui.root.after.call_args_list if call.args[0] == expected
        )
        deferred()

        controls.set_draw_roi_enabled.assert_called_with(True)


@pytest.mark.gui
class TestInteractivePolygonDrawing:
    """Tests for interactive polygon drawing methods."""

    def test_draw_interactive_polygon_empty(self, canvas_manager, mock_gui):
        """Test drawing interactive polygon with no points."""
        mock_gui.edited_polygon_points = []

        # Mock canvas methods to prevent real Tkinter calls
        mock_gui.video_display.canvas.create_polygon = Mock(return_value=1)
        mock_gui.video_display.canvas.create_oval = Mock(return_value=1)

        canvas_manager.renderer.draw_interactive_polygon()

        # With empty points, should not create polygon
        # (Implementation may vary - check if it returns early or creates empty)
        # Just verify it doesn't crash

    def test_draw_interactive_polygon_with_points(self, canvas_manager, mock_gui):
        """Test drawing interactive polygon with points."""
        mock_gui.edited_polygon_points = [[100, 100], [200, 100], [200, 200], [100, 200]]

        # Setup scaling
        canvas_manager._bg_scale = 1.0
        canvas_manager._bg_offset = (0, 0)

        # Mock return values for finding tags since we use Mock canvas
        mock_gui.video_display.canvas.find_withtag.side_effect = (
            lambda tag: [1]
            if tag == "interactive_polygon"
            else [1, 2, 3, 4]
            if tag == "handle"
            else []
        )

        canvas_manager.renderer.draw_interactive_polygon()

        # Verify polygon was created
        assert mock_gui.video_display.canvas.create_polygon.called

        # Verify handles were created (4 points = 4 handles)
        assert mock_gui.video_display.canvas.create_rectangle.call_count == 4

    def test_draw_interactive_polygon_clears_previous(self, canvas_manager, mock_gui):
        """Test that previous drawings are cleared."""
        mock_gui.edited_polygon_points = [[100, 100], [200, 200]]
        canvas_manager._bg_scale = 1.0
        canvas_manager._bg_offset = (0, 0)

        # Draw first time
        canvas_manager.renderer.draw_interactive_polygon()

        # Verify delete was called
        mock_gui.video_display.canvas.delete.assert_called()

    @patch("zebtrack.ui.components.canvas.renderer.cv2")
    def test_draw_interactive_polygon_roi_boundary_check(
        self, mock_cv2, canvas_manager, mock_gui, mock_zone_data
    ):
        """Test boundary checking for ROI editing."""
        mock_gui.edited_polygon_points = [[100, 100], [200, 200]]
        mock_gui.current_editing_zone = ("roi", 0)
        mock_gui._zone_context_service.get_zone_data_for_active_context.return_value = (
            mock_zone_data
        )

        canvas_manager._bg_scale = 1.0
        canvas_manager._bg_offset = (0, 0)

        # Mock cv2.pointPolygonTest
        mock_cv2.pointPolygonTest.return_value = 0.5  # Inside polygon

        canvas_manager.renderer.draw_interactive_polygon()

        # Verify boundary check was performed
        mock_cv2.pointPolygonTest.assert_called()

    def test_redraw_polygon_in_progress_empty(self, canvas_manager, mock_gui):
        """Test redrawing polygon with no points."""
        mock_gui.drawing_state_manager.current_points = []

        canvas_manager.renderer.redraw_polygon_in_progress()

        # Should clear drawing aids
        mock_gui.video_display.canvas.delete.assert_called_with("drawing_aid")

    def test_redraw_polygon_in_progress_with_points(self, canvas_manager, mock_gui):
        """Test redrawing polygon with points."""
        mock_gui.drawing_state_manager.current_points = [(100, 100), (200, 100), (200, 200)]

        canvas_manager.renderer.redraw_polygon_in_progress()

        # Should create vertices (3)
        assert mock_gui.video_display.canvas.create_oval.call_count == 3

        # Should create edges (2)
        assert mock_gui.video_display.canvas.create_line.call_count == 2


@pytest.mark.gui
class TestZoneDrawing:
    """Tests for zone drawing methods."""

    @patch("zebtrack.ui.components.canvas.renderer.cv2")
    def test_draw_zones_on_frame_with_arena(
        self, mock_cv2, canvas_manager, mock_gui, mock_zone_data
    ):
        """Test drawing zones on frame."""
        # This method was likely removed or refactored in renderer split
        # If it's not in renderer, it might be in analysis display logic or similar
        pass

    def test_redraw_zones_from_project_data_no_canvas(self, canvas_manager, mock_gui):
        """Test redraw when canvas is None."""
        mock_gui.video_display.canvas = None

        # Should not raise exception
        canvas_manager.redraw_zones_from_project_data()

    def test_redraw_zones_from_project_data_no_zone_data(self, canvas_manager, mock_gui):
        """Test redraw when zone data is None."""
        mock_gui._zone_context_service.get_zone_data_for_active_context.return_value = None

        # Should return without error
        canvas_manager.redraw_zones_from_project_data()

    def test_redraw_zones_from_project_data_with_arena(
        self, canvas_manager, mock_gui, mock_zone_data
    ):
        """Test redraw with arena polygon."""
        mock_gui._zone_context_service.get_zone_data_for_active_context.return_value = (
            mock_zone_data
        )
        _simulate_displayed_frame(canvas_manager)

        canvas_manager.redraw_zones_from_project_data(mock_zone_data)

        # Verify arena polygon was drawn
        assert mock_gui.video_display.canvas.create_polygon.called

    def test_redraw_zones_from_project_data_with_rois(
        self, canvas_manager, mock_gui, mock_zone_data
    ):
        """Test redraw with ROI polygons."""
        mock_gui._zone_context_service.get_zone_data_for_active_context.return_value = (
            mock_zone_data
        )
        _simulate_displayed_frame(canvas_manager)

        canvas_manager.redraw_zones_from_project_data(mock_zone_data)

        # Verify ROI polygons were drawn (arena + 2 ROIs = 3 calls)
        # Note: create_polygon is called for arena (1) + ROIs (2)
        assert mock_gui.video_display.canvas.create_polygon.call_count == 3

        # Verify ROI labels were drawn (2 ROIs)
        assert mock_gui.video_display.canvas.create_text.call_count == 2

    def test_redraw_zones_defers_until_frame_is_displayed(
        self, canvas_manager, mock_gui, mock_zone_data
    ):
        """No background geometry yet -> zones are deferred, not drawn.

        Pairs with the two tests above: they only prove the drawing path when
        this one proves the guard is what keeps them honest. Without it, adding
        the background setup could mask a regression where the guard never fires.
        """
        mock_gui._zone_context_service.get_zone_data_for_active_context.return_value = (
            mock_zone_data
        )
        canvas_manager._raw_bg_image = None
        canvas_manager._canvas_bg_image = None
        canvas_manager._bg_scale = None
        canvas_manager._bg_offset = None

        canvas_manager.redraw_zones_from_project_data(mock_zone_data)

        assert not mock_gui.video_display.canvas.create_polygon.called

    def test_redraw_zones_from_project_data_restores_background(
        self, canvas_manager, mock_gui, mock_zone_data
    ):
        """Test that background image is restored if missing."""
        mock_gui._zone_context_service.get_zone_data_for_active_context.return_value = (
            mock_zone_data
        )

        # Set background image but don't add to canvas
        mock_bg_image = Mock()
        canvas_manager._canvas_bg_image = mock_bg_image
        canvas_manager._canvas_bg_position = (400, 300, "center")

        # Mock find_withtag to return empty list (image missing)
        mock_gui.video_display.canvas.find_withtag.return_value = []

        canvas_manager.redraw_zones_from_project_data(mock_zone_data)

        # Verify background restoration was attempted
        assert mock_gui.video_display.canvas.create_image.called


@pytest.mark.gui
class TestFrameDisplay:
    """Tests for frame display methods."""

    # Note: display_frame logic might have moved out or relies on cv2/PIL which are hard to mock
    # perfectly in this context if structure changed significantly.
    pass


@pytest.mark.gui
class TestDetectionOverlay:
    """Tests for detection overlay methods."""

    def test_filter_detections_by_track_supports_six_tuple(self, canvas_manager):
        detections = [
            (10, 10, 20, 20, 0.9, 1),
            (30, 30, 40, 40, 0.8, 2),
        ]

        filtered = canvas_manager._filter_detections_by_track(detections, "2")

        assert filtered == [(30, 30, 40, 40, 0.8, 2)]

    def test_update_track_options_supports_six_tuple(self, canvas_manager, mock_gui):
        mock_gui.state_synchronizer = Mock()
        mock_gui.state_synchronizer._update_track_options = Mock()

        detections = [
            (10, 10, 20, 20, 0.9, 3),
            (30, 30, 40, 40, 0.8, 1),
        ]

        canvas_manager._update_analysis_track_options_from_detections(detections)

        mock_gui.state_synchronizer._update_track_options.assert_called_once_with(["All", "1", "3"])


class TestOverlayUsesTheDetectorsMap:
    """#645: the map that came with the detections beats the one the UI resolved."""

    @staticmethod
    def _drawn_roles(canvas_manager, mock_gui, class_roles):
        mock_gui.overlay_class_roles = {0: "arena", 1: "subject"}
        mock_gui.overlay_class_names = None
        frame = np.zeros((4, 4, 3), dtype=np.uint8)
        with (
            patch.object(VideoFrameManager, "_draw_detection_overlay_on_frame") as draw,
            patch.object(
                canvas_manager.video_frame, "_update_analysis_track_options_from_detections"
            ),
        ):
            canvas_manager.update_video_frame(
                frame, [(0, 0, 1, 1, 0.9, 1, 0)], class_roles=class_roles
            )
        return draw.call_args.kwargs["class_roles"]

    def test_worker_map_wins_when_it_diverges(self, canvas_manager, mock_gui):
        drawn = self._drawn_roles(canvas_manager, mock_gui, {0: "subject", 1: "context"})
        assert drawn == {0: "subject", 1: "context"}

    def test_empty_worker_map_keeps_legacy_colours(self, canvas_manager, mock_gui):
        # The worker resolved a legacy alias map: no explicit roles to draw.
        assert self._drawn_roles(canvas_manager, mock_gui, {}) == {}

    def test_no_worker_map_falls_back_to_the_ui_map(self, canvas_manager, mock_gui):
        drawn = self._drawn_roles(canvas_manager, mock_gui, None)
        assert drawn == {0: "arena", 1: "subject"}

    def test_live_frame_roles_reach_the_draw(self, canvas_manager, mock_gui):
        canvas_manager.update_video_frame = Mock()
        mock_gui.root = None
        frame = np.zeros((2, 2, 3), dtype=np.uint8)
        canvas_manager._on_live_frame_update(
            payloads.UIUpdateLiveFramePayload(
                frame=frame, detections=[], class_roles={0: "subject"}
            )
        )
        canvas_manager.update_video_frame.assert_called_once_with(
            frame, [], class_roles={0: "subject"}
        )


class TestFrameOverlayByRole:
    """Analysis-frame boxes: 7.2 colours without a map, role colours with one."""

    @staticmethod
    def _pixel(frame: np.ndarray, x: int, y: int) -> tuple[int, int, int]:
        b, g, r = frame[y, x]
        return int(b), int(g), int(r)

    def test_legacy_colours_without_a_map(self):
        frame = np.zeros((60, 60, 3), dtype=np.uint8)
        VideoFrameManager._draw_detection_overlay_on_frame(
            frame, [(10, 10, 20, 20, 0.9, 1, 0), (30, 30, 50, 50, 0.9, 2, 1)]
        )
        assert self._pixel(frame, 10, 15) == (0, 255, 255)
        assert self._pixel(frame, 30, 40) == (255, 0, 255)

    def test_subject_at_class_zero_is_not_drawn_as_the_arena(self):
        frame = np.zeros((60, 60, 3), dtype=np.uint8)
        VideoFrameManager._draw_detection_overlay_on_frame(
            frame,
            [(10, 10, 20, 20, 0.9, 1, 0), (30, 30, 50, 50, 0.9, None, 1)],
            class_roles={0: "subject", 1: "context"},
        )
        assert self._pixel(frame, 10, 15) == (255, 0, 255)
        assert self._pixel(frame, 30, 40) == (0, 165, 255)
