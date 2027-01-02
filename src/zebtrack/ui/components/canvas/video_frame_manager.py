"""Video frame loading and analysis display for CanvasManager.

Extracted from canvas_manager.py (Phase 4.5) to reduce God Object complexity.
Handles video/image frame loading to canvas, analysis frame display with
detection overlays, and frame caching for re-rendering.

All methods access the parent CanvasManager via self.canvas_manager back-reference.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import TYPE_CHECKING

import cv2
import numpy as np
import structlog
from PIL import Image

from zebtrack.i18n import _
from zebtrack.ui.components.canvas.overlay_roles import frame_style
from zebtrack.ui.sentinels import all_tracks_label
from zebtrack.ui.video_tree_tags import NON_VIDEO_TAGS

if TYPE_CHECKING:
    from pathlib import Path

    from zebtrack.ui.components.canvas_manager import CanvasManager
    from zebtrack.ui.components.dialog_manager import DialogManager

log = structlog.get_logger()


class VideoFrameManager:
    """Manages video frame loading and analysis display for CanvasManager.

    Handles:
    - Loading video/image frames to the zone canvas (display_roi_video_frame,
      load_video_frame_to_canvas, load_selected_video_frame)
    - Background image drawing delegation to renderer
    - Canvas configure event handling
    - Analysis frame display with detection overlays (update_video_frame)
    - Track filtering and selection for analysis display
    - Detection overlay rendering on frames
    - Frame caching for re-rendering after settings changes
    """

    #: Delay (ms) for the deferred background repaint scheduled after loading a
    #: frame in ``display_roi_video_frame``. Exposed as a class constant so
    #: consumers that must run *after* this repaint (e.g. a live auto-detect
    #: zone-overlay refresh) can derive their own delay instead of hardcoding a
    #: magic number that silently drifts if this value changes.
    BG_REPAINT_DELAY_MS = 10

    def __init__(
        self, canvas_manager: CanvasManager, *, dialog_manager: DialogManager | None = None
    ) -> None:
        """Initialize VideoFrameManager.

        Args:
            canvas_manager: Reference to the parent CanvasManager instance.
            dialog_manager: Optional DialogManager for dependency injection.
        """
        self.canvas_manager = canvas_manager
        self._dialog_manager = dialog_manager

        # Analysis frame cache (moved from CanvasManager)
        self._last_analysis_frame: np.ndarray | None = None
        self._last_detections: list | None = None

    @property
    def gui(self):
        """Shortcut to parent CanvasManager's gui reference."""
        return self.canvas_manager.gui

    @property
    def dialog_manager(self) -> DialogManager:
        """Return injected DialogManager or fall back to gui.dialog_manager."""
        return self._dialog_manager or self.gui.dialog_manager

    def _draw_bg_image_to_canvas(self) -> None:
        """Draw the background image to canvas. Delegates to renderer."""
        self.canvas_manager.renderer.draw_bg_image()

    def on_canvas_configure(self, event=None) -> None:
        """Handle canvas resize events. Delegates to renderer logic."""
        self.canvas_manager.renderer.draw_bg_image()
        if hasattr(self.gui, "controller") and self.gui.controller:
            # With no video chosen there is nothing to redraw — and asking for
            # it anyway is not neutral: ``redraw_zones`` reacts to a missing
            # background by auto-loading the project's FIRST video, so merely
            # showing or resizing the tab would silently pick a video for the
            # user. Recenter the placeholder instead. This is also what draws
            # it at all when the tab was still hidden at project-open time.
            if self.canvas_manager.zone_editor.is_awaiting_video_selection():
                self.canvas_manager.renderer.draw_placeholder_logo()
                return
            self.canvas_manager.redraw_zones_from_project_data()

    def display_roi_video_frame(self, video_path: Path | str) -> None:
        """Load the first frame of a video, display it on the canvas, and adjust window size.

        Args:
            video_path: Path to the video file

        This method:
        - Loads the first frame from the video
        - Adjusts the main window size proportionally
        - Displays the frame on the canvas with proper scaling
        """
        try:
            if not video_path or not os.path.exists(video_path):
                log.error(
                    "gui.display_roi_frame.invalid_path",
                    path=video_path,
                )
                self.gui.controller.project_manager.set_active_zone_video(None)
                self.dialog_manager.show_error(
                    _("Error"),
                    _("The selected video was not found or is inaccessible."),
                )
                return

            video_path = str(video_path)
            self.gui.controller.project_manager.set_active_zone_video(video_path)
            self.gui.roi_template_manager.refresh_templates()

            # Check if file is an image or video
            lower_path = video_path.lower()
            if lower_path.endswith((".png", ".jpg", ".jpeg", ".bmp", ".tiff")):
                # It's an image - Use robust loading for Windows paths (unicode support)
                try:
                    # np.fromfile handles paths with special chars better than
                    # cv2.imread on Windows
                    file_data = np.fromfile(video_path, dtype=np.uint8)
                    frame = cv2.imdecode(file_data, cv2.IMREAD_COLOR)
                except Exception as e:
                    log.error(
                        "gui.display_roi_frame.image_load_failed",
                        error=str(e),
                        path=video_path,
                    )
                    frame = None

                if frame is None:
                    # Fallback to standard imread just in case
                    frame = cv2.imread(video_path)

                if frame is None:
                    self.dialog_manager.show_error(_("Error"), _("Could not read the image."))
                    return
                ret = True
            else:
                # Assume it's a video
                cap = cv2.VideoCapture(video_path)
                if not cap.isOpened():
                    self.dialog_manager.show_error(_("Error"), _("Could not open the video."))
                    return
                ret, frame = cap.read()
                cap.release()
                if not ret:
                    self.dialog_manager.show_error(
                        _("Error"), _("Could not read a frame from the video.")
                    )
                    return

            # Logic to display on the canvas. NOT ``h, w, _``: ``_`` is the gettext
            # callable in this module, and binding it here shadows every _() call
            # above and below inside this same function.
            h, w, _channels = frame.shape
            # Adjust the main window to a proportional size
            screen_w = self.gui.root.winfo_screenwidth()
            screen_h = self.gui.root.winfo_screenheight()
            win_w = min(int(screen_w * 0.8), w + 400)  # Account for controls space
            win_h = min(int(screen_h * 0.8), h + 150)  # Account for window decorations

            # Import the utility function
            from zebtrack.ui.window_utils import set_geometry_if_not_maximized

            set_geometry_if_not_maximized(self.gui.root, f"{win_w}x{win_h}")
            self.gui.root.update_idletasks()

            # Convert the frame for display
            frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            self.gui._original_image = Image.fromarray(frame_rgb)
            # Also store as _raw_bg_image as mentioned in requirements
            self.canvas_manager._raw_bg_image = self.gui._original_image

            # Wait for the canvas to be properly sized after geometry update, then draw
            # Force canvas update before drawing to ensure proper sizing
            self.gui.root.update_idletasks()

            # Draw immediately to prevent black canvas warnings
            self._draw_bg_image_to_canvas()

            # Schedule another redraw to ensure canvas is fully ready.
            self.gui.root.after(self.BG_REPAINT_DELAY_MS, lambda: self._draw_bg_image_to_canvas())

            # The active zone video just changed: the sidebar list and the
            # "Draw ROI" button still describe the PREVIOUS context. Deferred
            # past the repaint above, which would otherwise wipe the overlay
            # ``update_zone_listbox`` redraws.
            self._refresh_zone_list_for_active_video(
                delay_ms=self.BG_REPAINT_DELAY_MS + 50,
            )

        except Exception as e:
            self.dialog_manager.show_error(_("Error Displaying Frame"), str(e))

    def _refresh_zone_list_for_active_video(self, *, delay_ms: int = 0) -> None:
        """Re-render the zone sidebar (list + "Draw ROI" state) for the active video.

        Loading a frame changes the active zone video, but nothing else in the
        pre-recorded flow re-renders the sidebar: it is refreshed only by
        ``ZONES_UPDATED``, which fires when the user *saves* zones. A user who
        draws the arena by hand therefore never notices, while a project whose
        arenas came from imported parquets opened the Zones tab with an empty
        list and a permanently disabled "Draw ROI" button — the arena existed in
        ``project_data`` and in the video tree, only the sidebar never asked.

        ``update_zone_listbox`` also calls ``update_roi_button_state``, so this
        single call fixes both halves. Never raises: a sidebar refresh must not
        turn a loaded frame into a crash.
        """

        def _refresh() -> None:
            try:
                self.canvas_manager.update_zone_listbox()
            # except Exception justified: pure UI refresh — a failure here must
            # not propagate into the frame-loading path that called it.
            except Exception as exc:
                log.warning("gui.zone_list.refresh_failed", error=str(exc), exc_info=True)

        root = getattr(self.gui, "root", None)
        if delay_ms > 0 and root is not None and hasattr(root, "after"):
            root.after(delay_ms, _refresh)
            return
        _refresh()

    def update_video_frame(
        self,
        frame: np.ndarray,
        detections: list | None = None,
        class_roles: Mapping[int, str] | None = None,
    ) -> None:
        """Update the canvas with a raw video frame (numpy array).

        This method is called during video analysis to display frames.
        The frame already has overlays (arena, ROIs, bboxes) drawn by
        detector.draw_overlay().

        IMPORTANT: This should only display on the analysis tab widget,
        NOT on the zone canvas. The zone canvas should remain unchanged
        during analysis.

        Args:
            frame: The video frame as a numpy array (BGR format from OpenCV).
            detections: List of detections (not used - overlays already drawn
                on frame).
            class_roles: ``{class id: role token}`` the detector that produced
                ``detections`` resolved (#645). ``None`` falls back to the map
                the UI resolved for the project's weight; ``{}`` means the
                detector used a legacy map and keeps the 7.2 colours.
        """
        log.debug(
            "canvas_manager.update_video_frame.called",
            has_frame=frame is not None,
            analysis_active=self.gui.analysis_active
            if hasattr(self.gui, "analysis_active")
            else None,
            has_widget=bool(self.gui.analysis_display_widget)
            if hasattr(self.gui, "analysis_display_widget")
            else None,
        )

        if frame is None:
            return

        # Save for re-rendering if needed
        self._last_analysis_frame = frame.copy()
        self._last_detections = detections

        try:
            frame_for_display = frame.copy()

            if detections:
                selected_track = self._get_selected_analysis_track()
                filtered_detections = self._filter_detections_by_track(detections, selected_track)
                self._update_analysis_track_options_from_detections(detections)
                self._draw_detection_overlay_on_frame(
                    frame_for_display,
                    filtered_detections,
                    class_roles=(
                        class_roles
                        if class_roles is not None
                        else getattr(self.gui, "overlay_class_roles", None)
                    ),
                    class_names=getattr(self.gui, "overlay_class_names", None),
                )

            # Convert the frame for display (BGR -> RGB)
            frame_rgb = cv2.cvtColor(frame_for_display, cv2.COLOR_BGR2RGB)
            pil_image = Image.fromarray(frame_rgb)

            # ONLY display on Analysis Tab widget during analysis
            # Do NOT update zone canvas - it should remain showing the static
            # zone drawing
            if self.gui.analysis_active and self.gui.analysis_display_widget:
                # Dynamic sizing
                target_w, target_h = 640, 480

                # Try to get current container size if available
                if self.gui.analysis_display_widget.video_container:
                    w = self.gui.analysis_display_widget.video_container.winfo_width()
                    h = self.gui.analysis_display_widget.video_container.winfo_height()
                    if w > 100 and h > 100:
                        target_w, target_h = w, h

                try:
                    resampling = Image.Resampling.LANCZOS
                except AttributeError:
                    # Fallback for older Pillow versions if needed,
                    # though pyproject specifies ^10.4.0
                    resampling = Image.LANCZOS  # type: ignore[attr-defined]

                pil_image.thumbnail((target_w, target_h), resampling)
                self.gui.analysis_display_widget.update_frame(pil_image)
            else:
                log.debug(
                    "canvas_manager.update_video_frame.skipped",
                    analysis_active=self.gui.analysis_active,
                    has_widget=bool(self.gui.analysis_display_widget),
                )
            # NOTE: We intentionally do NOT update the zone canvas here.
            # During analysis, the zone canvas should keep its static state.

        except Exception as e:
            log.error("canvas_manager.update_video_frame.error", error=str(e))

    def _get_selected_analysis_track(self) -> str:
        """Return currently selected Track ID in analysis widget."""
        widget = getattr(self.gui, "analysis_display_widget", None)
        if widget and getattr(widget, "track_selector_var", None) is not None:
            selected = str(widget.track_selector_var.get()).strip()
            if selected:
                return selected
        return all_tracks_label()

    def _filter_detections_by_track(self, detections: list, selected_track: str) -> list:
        """Filter detections according to selected Track ID."""
        if selected_track == all_tracks_label():
            return detections

        filtered: list = []
        for det in detections:
            if not isinstance(det, tuple | list) or len(det) < 6:
                continue

            # Supported contracts:
            # - 6-tuple: (x1, y1, x2, y2, conf, track_id)
            # - 7-tuple: (x1, y1, x2, y2, conf, track_id, class_id)
            track_id = det[5]
            if len(det) >= 7:
                track_id = det[5]
            if str(track_id) == selected_track:
                filtered.append(det)
        return filtered

    def _update_analysis_track_options_from_detections(self, detections: list) -> None:
        """Refresh track selector options from current detections."""
        track_ids: set[str] = set()
        for det in detections:
            if isinstance(det, tuple | list) and len(det) >= 6:
                track_id = str(det[5]).strip()
                if track_id:
                    track_ids.add(track_id)

        options = [all_tracks_label(), *sorted(track_ids, key=lambda value: (len(value), value))]
        normalized = tuple(options)
        if getattr(self.gui, "_available_track_options", (all_tracks_label(),)) == normalized:
            return

        synchronizer = getattr(self.gui, "state_synchronizer", None)
        if synchronizer is not None and hasattr(synchronizer, "_update_track_options"):
            synchronizer._update_track_options(options)

    @staticmethod
    def _draw_detection_overlay_on_frame(
        frame: np.ndarray,
        detections: list,
        class_roles: Mapping[int, str] | None = None,
        class_names: Mapping[int, str] | None = None,
    ) -> None:
        """Draw detection rectangles and labels directly on frame.

        With an explicit role map (``class_roles``) colour and label follow the
        class ROLE; without one, the 7.2 colours (class 0 = aquarium) are kept.
        """
        for det in detections:
            if not isinstance(det, tuple | list) or len(det) < 6:
                continue

            x1, y1, x2, y2 = map(int, det[:4])
            class_id = 0
            track_id = det[5]
            if len(det) >= 7:
                class_id = int(det[6])
            confidence = float(det[4]) if len(det) >= 5 else None

            color, label = frame_style(
                class_id, track_id, class_roles=class_roles, class_names=class_names
            )
            cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)

            if confidence is not None:
                label = f"{label} ({int(confidence * 100)}%)"
            cv2.putText(
                frame,
                label,
                (x1, max(0, y1 - 8)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                color,
                1,
                cv2.LINE_AA,
            )

    def _render_last_analysis_frame(self) -> None:
        """Re-render the last analysis frame with current settings."""
        if self._last_analysis_frame is not None:
            log.debug("canvas_manager._render_last_analysis_frame.called")
            self.update_video_frame(self._last_analysis_frame, self._last_detections)

    def load_video_frame_to_canvas(
        self, video_path: Path | str | None = None, frame_number: int = 0
    ):
        """Load a video frame to the canvas.

        Args:
            video_path: Path to the video file (optional, will use
                pending/project video if None)
            frame_number: Frame number to load (default: 0)

        Returns:
            bool: True if frame was loaded successfully, False otherwise
        """
        if video_path is None:
            # 1. Try to use currently active zone video
            # (e.g. just set by display_roi_video_frame)
            active_video = self.gui.controller.project_manager.get_active_zone_video()
            if isinstance(active_video, str | os.PathLike) and os.path.exists(active_video):
                video_path = os.fspath(active_video)

            # 2. Try to use pending video (e.g. from wizard)
            elif (
                hasattr(self.gui, "pending_single_video_path")
                and self.gui.pending_single_video_path
            ):
                video_path = self.gui.pending_single_video_path

            # 3. Fallback to first video in project
            elif self.gui.controller.project_manager.project_path:
                videos = self.gui.controller.project_manager.get_all_videos()
                if videos:
                    video_path = videos[0].get("path")

        if video_path is not None and not isinstance(video_path, str | os.PathLike):
            log.error(
                "gui.load_frame.invalid_video_path_type",
                path_type=type(video_path).__name__,
            )
            self.gui.controller.project_manager.set_active_zone_video(None)
            return False

        if not video_path or not os.path.exists(os.fspath(video_path)):
            # Audit Erro 10 (2026-05-25): demoted from error to debug.
            # This is a legitimate case (e.g., user double-clicked a "Sessão
            # planejada" placeholder which has no real path) — not a fault.
            log.debug("gui.load_frame.no_video", path=str(video_path) if video_path else None)
            self.gui.controller.project_manager.set_active_zone_video(None)
            return False

        try:
            video_path = str(video_path)
            self.gui.controller.project_manager.set_active_zone_video(video_path)

            # Check if file is an image or video
            lower_path = video_path.lower()
            if lower_path.endswith((".png", ".jpg", ".jpeg", ".bmp", ".tiff")):
                # Handle image files (e.g., live camera reference frame)
                try:
                    # Robust loading for Windows paths
                    file_data = np.fromfile(video_path, dtype=np.uint8)
                    frame = cv2.imdecode(file_data, cv2.IMREAD_COLOR)

                    if frame is None:
                        # Fallback
                        frame = cv2.imread(video_path)

                    ret = frame is not None
                    if not ret:
                        log.error("gui.load_frame.image_load_failed", path=video_path)
                except Exception as e:
                    log.error(
                        "gui.load_frame.image_exception",
                        error=str(e),
                        path=video_path,
                    )
                    ret = False
                    frame = None
            else:
                # Handle video files
                cap = cv2.VideoCapture(video_path)
                cap.set(cv2.CAP_PROP_POS_FRAMES, frame_number)
                ret, frame = cap.read()
                cap.release()

            if not ret or frame is None:
                log.warning(
                    "gui.load_frame.failed_to_read",
                    path=video_path,
                    is_image=lower_path.endswith((".png", ".jpg")),
                )
                return False

            # Convert frame and store original
            frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            self.gui._original_image = Image.fromarray(frame_rgb)
            # Also store as _raw_bg_image as mentioned in requirements
            self.canvas_manager._raw_bg_image = self.gui._original_image

            # Display the image using proper canvas scaling
            self._draw_bg_image_to_canvas()

            log.info("gui.canvas.frame_loaded", video=video_path)
            return True

        except Exception as e:
            log.error("gui.load_frame.error", error=str(e))
            return False

    def load_selected_video_frame(self, event=None) -> None:
        """Load the frame from the selected video to the main canvas."""
        tree = self.gui.zone_controls.video_selector_tree if self.gui.zone_controls else None
        if not tree:
            return

        selection = tree.selection()
        if not selection:
            self.dialog_manager.show_warning(
                _("No Video Selected"),
                _("Please select a video from the list to load."),
            )
            return

        item_id = selection[0]
        tags = tree.item(item_id, "tags")

        if not tags or not tags[0]:
            self.dialog_manager.show_info(
                _("Select a Video"),
                _("Please choose an item with a fish icon (🐟) to load the frame."),
            )
            return

        video_path = tags[0]

        # Reject non-video rows (group, day, subject, trial) BEFORE the edit guard:
        # a row that cannot open a video must not ask the user to discard zone edits.
        if video_path in NON_VIDEO_TAGS:
            self.dialog_manager.show_info(
                _("Select a Video"),
                _("Please choose an item with a video icon (🎬) to load the frame."),
            )
            return

        if hasattr(self.gui, "zone_edit_guard") and self.gui.zone_edit_guard:
            should_continue = self.gui.zone_edit_guard.confirm_pending_zone_edit_before_navigation(
                context=_("open another video")
            )
            if not should_continue:
                return

        success = self.load_video_frame_to_canvas(video_path, frame_number=0)

        if success:
            self.dialog_manager.offer_zone_reuse(video_path)
            self.canvas_manager.redraw_zones_from_project_data()
            # ``load_video_frame_to_canvas`` paints the background synchronously
            # (no deferred repaint to wait for), so refresh the sidebar inline.
            self._refresh_zone_list_for_active_video()
            filename = os.path.basename(video_path)
            self.gui.set_status(_("✓ Frame loaded: {name}").format(name=filename))
            log.info("gui.video_selector.frame_loaded", path=video_path)
        else:
            self.dialog_manager.show_error(
                _("Error Loading"),
                _("Could not load the selected video.\n{path}").format(path=video_path),
            )
