"""
Step 3: Physical Calibration Dialog.

Allows user to configure physical dimensions of the arena for pixel-to-cm conversion.
Provides input fields for aquarium dimensions and number of animals.
"""

import math
from tkinter import (
    DoubleVar,
    Entry,
    Frame,
    IntVar,
    Label,
    LabelFrame,
    StringVar,
    TclError,
)
from tkinter import (
    font as tkfont,
)
from typing import TYPE_CHECKING, Any

import structlog

from zebtrack.analysis.protocols.barnes.contract import parse_barnes_params, window_ceiling_s
from zebtrack.core.services.experiment_profile import AnimalModel, ExperimentProfile, ProtocolId
from zebtrack.core.services.wizard_service import WizardService
from zebtrack.i18n import _
from zebtrack.ui.components.behavioral_config_widget import (
    MAX_TRIAL_CEILING_LIMIT_S,
    BehavioralConfigWidget,
)
from zebtrack.ui.terminology import term
from zebtrack.ui.wizard.base import WizardStep
from zebtrack.ui.wizard.enums import ProjectType, WizardStepID
from zebtrack.ui.wizard.models import BARNES_ANALYSIS_INTERVAL_FRAMES
from zebtrack.ui.wizard.templates import format_template_banner
from zebtrack.ui.wizard.tooltip import ToolTip

if TYPE_CHECKING:
    from zebtrack.settings import Settings
    from zebtrack.ui.event_bus_v2 import EventBusV2

log = structlog.get_logger()

#: Two ceilings closer than this are the same ceiling (a spinbox float, not a choice).
_CEILING_TOL_S = 1e-6


class CalibrationStep(WizardStep):
    """
    Physical Calibration step - configure arena dimensions and animal count.

    Questions:
        - How many videos will be analyzed?
        - How many animals per video?
        - What are the physical dimensions of the arena?

    Output:
        {
            "num_aquariums": int,  # Number of videos to analyze
            "animals_per_aquarium": int,
            "aquarium_width_cm": float,
            "aquarium_height_cm": float,
        }
    """

    def __init__(
        self,
        parent: "Frame",
        wizard_data: dict[str, Any],
        event_bus: "EventBusV2 | None" = None,
        settings_obj: "Settings | None" = None,
    ):
        """Initialize calibration step."""
        super().__init__(parent, wizard_data)
        self.step_id = WizardStepID.CALIBRATION
        self.event_bus = event_bus
        self.settings_obj = settings_obj

        # UI state
        self.num_aquariums_var = IntVar(value=1)
        self.animals_per_aquarium_var = IntVar(value=1)
        self.aquarium_width_var = DoubleVar(value=10.0)
        self.aquarium_height_var = DoubleVar(value=10.0)
        # Processing intervals — now consolidated here for ALL project types
        # (live and pre-recorded). Initial value is the pre-recorded default
        # (5); ``on_show`` upgrades it to 10 for live projects on first visit
        # when ``wizard_data`` doesn't already carry a saved value.
        self.analysis_interval_var = IntVar(value=5)
        self.display_interval_var = IntVar(value=5)
        self.template_info_var = StringVar(value="")
        self.template_info_label: Label | None = None

        # Behavioral analysis widget reference
        self.behavioral_config_widget: BehavioralConfigWidget | None = None

        # Barnes protocol (ADR-014): one "Table diameter" replaces width and height.
        self.table_diameter_var = DoubleVar(value=parse_barnes_params(None)[0].table_diameter_cm)
        self._barnes_active = False
        #: The analysis interval the user had before Barnes pinned it to one frame.
        self._interval_before_barnes: int | None = None
        self._width_row: Frame | None = None
        self._height_row: Frame | None = None
        self._table_row: Frame | None = None
        self._analysis_entry: Entry | None = None
        # Rows whose wording follows the animal model (ui/terminology).
        self._count_label: Label | None = None
        self._animals_label: Label | None = None
        self._count_tip: ToolTip | None = None
        self._animals_tip: ToolTip | None = None
        #: The trial ceiling the wizard's Barnes window follows: the field's value
        #: when the step was shown (seeded from the window when only the window
        #: carried a choice). Only a window still at it is re-applied.
        self._followed_ceiling: float | None = None

    def build_ui(self):
        """Build calibration UI - horizontal 2-column layout for better space usage."""
        # Title (full width)
        title_font = tkfont.Font(size=14, weight="bold")
        title = Label(self, text=_("Physical Calibration"), font=title_font)
        title.pack(pady=(0, 5))

        subtitle = Label(
            self,
            text=_("Set the physical dimensions of the arena to convert pixels into centimetres."),
            fg="gray",
            wraplength=700,
        )
        subtitle.pack(pady=(0, 10))

        self.template_info_label = Label(
            self,
            textvariable=self.template_info_var,
            fg="#555555",
            wraplength=700,
            justify="left",
        )
        self.template_info_label.pack_forget()

        # HORIZONTAL 2-COLUMN LAYOUT: Basic config (left) + Behavioral (right)
        content_frame = Frame(self)
        content_frame.pack(fill="both", expand=True, pady=(5, 0))
        content_frame.columnconfigure(0, weight=1, minsize=420)  # Left column (45%)
        content_frame.columnconfigure(1, weight=1, minsize=580)  # Right column (55%)
        content_frame.rowconfigure(0, weight=1)

        # LEFT COLUMN: Basic configuration sections (stacked vertically)
        left_panel = Frame(content_frame)
        left_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 10))

        # Video and animal configuration
        video_frame = LabelFrame(
            left_panel, text=_("Video and Animal Configuration"), padx=10, pady=8
        )
        video_frame.pack(fill="x", pady=(0, 8))

        # Number of aquariums (videos)
        aquarium_row = Frame(video_frame)
        aquarium_row.pack(fill="x", pady=3)

        # The wording of these two rows follows the animal model (ui/terminology);
        # ``_apply_terms`` re-words them when the profile changes.
        self._count_label = Label(
            aquarium_row, text=term("calibration.count_label"), width=30, anchor="w"
        )
        self._count_label.pack(side="left")
        aquarium_entry = Entry(aquarium_row, textvariable=self.num_aquariums_var, width=10)
        aquarium_entry.pack(side="left", padx=(5, 0))
        self._count_tip = ToolTip(aquarium_entry, term("calibration.count_help"))

        # Animals per aquarium
        animals_row = Frame(video_frame)
        animals_row.pack(fill="x", pady=3)

        self._animals_label = Label(
            animals_row, text=term("calibration.animals_label"), width=30, anchor="w"
        )
        self._animals_label.pack(side="left")
        animals_entry = Entry(animals_row, textvariable=self.animals_per_aquarium_var, width=10)
        animals_entry.pack(side="left", padx=(5, 0))
        self._animals_tip = ToolTip(animals_entry, term("calibration.animals_help"))

        # Physical dimensions
        dimensions_frame = LabelFrame(
            left_panel, text=_("Physical Arena Dimensions"), padx=10, pady=8
        )
        dimensions_frame.pack(fill="x", pady=(0, 8))

        # Width
        width_row = Frame(dimensions_frame)
        width_row.pack(fill="x", pady=3)
        self._width_row = width_row

        Label(width_row, text=_("Width (cm):"), width=30, anchor="w").pack(side="left")
        width_entry = Entry(width_row, textvariable=self.aquarium_width_var, width=10)
        width_entry.pack(side="left", padx=(5, 0))
        ToolTip(
            width_entry,
            _(
                "📏 Arena Width (horizontal axis)\n\n"
                "The REAL physical size of the arena visible in the video, in centimetres.\n\n"
                "How to measure:\n"
                "  1. Identify the area visible in the video (inside the field of view)\n"
                "  2. Measure the HORIZONTAL width of that area with a ruler/tape\n"
                "  3. Measure in a straight line, from the left side to the right\n\n"
                "Typical values:\n"
                "  • Zebrafish larvae (Petri dish): 5-10 cm\n"
                "  • Adult zebrafish (small to medium tank): 15-50 cm\n"
                "  • Rodent open field (top view): 40-100 cm\n"
                "  • Barnes maze (top view): the table diameter, 120-185 cm\n\n"
                "Use in the analysis:\n"
                "  • Converts pixel coordinates → centimetres\n"
                "  • Allows real travelled distances to be computed\n"
                "  • Essential for speed (cm/s) and acceleration\n"
                "  • Required to compare experiments filmed with different cameras\n\n"
                "💡 Tip: if you do not know exactly, use an estimate. "
                "You can adjust it later."
            ),
        )

        # Height
        height_row = Frame(dimensions_frame)
        height_row.pack(fill="x", pady=3)
        self._height_row = height_row

        Label(height_row, text=_("Height (cm):"), width=30, anchor="w").pack(side="left")
        height_entry = Entry(height_row, textvariable=self.aquarium_height_var, width=10)
        height_entry.pack(side="left", padx=(5, 0))
        ToolTip(
            height_entry,
            _(
                "📏 Arena Height (vertical axis)\n\n"
                "The REAL physical size of the arena visible in the video, in centimetres.\n\n"
                "How to measure:\n"
                "  1. Identify the area visible in the video (inside the field of view)\n"
                "  2. Measure the VERTICAL height of that area with a ruler/tape\n"
                "  3. Measure in a straight line, from top to bottom\n\n"
                "Typical values:\n"
                "  • Zebrafish larvae (Petri dish): 5-10 cm\n"
                "  • Adult zebrafish, side view of the tank: 10-40 cm\n"
                "  • Rodent open field (top view): 40-100 cm\n"
                "  • Barnes maze (top view): the table diameter, 120-185 cm\n\n"
                "Use in the analysis:\n"
                "  • Converts pixel coordinates → centimetres\n"
                "  • Allows real vertical distances to be computed\n"
                "  • Essential for heatmaps at real scale\n"
                "  • Required for spatial metrics (time in zones, etc.)\n\n"
                "⚠️ IMPORTANT: width and height must describe the SAME arena.\n"
                "Use the dimensions of the area VISIBLE in the video, "
                "not of the whole apparatus.\n\n"
                "💡 Tip: for a top-down camera, width ≈ height "
                "(a square/rectangular field of view)."
            ),
        )

        # Barnes maze: a round table has ONE size. Built hidden; shown (instead of
        # width and height) once the profile's protocol is Barnes.
        self._table_row = Frame(dimensions_frame)
        Label(self._table_row, text=_("Table diameter (cm):"), width=30, anchor="w").pack(
            side="left"
        )
        table_entry = Entry(self._table_row, textvariable=self.table_diameter_var, width=10)
        table_entry.pack(side="left", padx=(5, 0))
        ToolTip(
            table_entry,
            _(
                "📏 Table Diameter\n\n"
                "The REAL diameter of the Barnes table, edge to edge, in centimetres.\n\n"
                "It converts pixels into centimetres for the whole project (distances, "
                "speeds, paths). The lab's table measures 184 cm.\n\n"
                "💡 Tip: measure the table itself, not the visible area of the video."
            ),
        )

        # Advanced processing settings (shown for both live and pre-recorded
        # projects so the intervals live in a single place in the wizard).
        advanced_frame = LabelFrame(
            left_panel,
            text=_("⚙️ Advanced Settings"),
            padx=10,
            pady=8,
        )
        advanced_frame.pack(fill="x", pady=(0, 8))

        # Analysis interval
        analysis_row = Frame(advanced_frame)
        analysis_row.pack(fill="x", pady=3)

        Label(analysis_row, text=_("Analysis interval (frames):"), width=30, anchor="w").pack(
            side="left"
        )
        analysis_entry = Entry(analysis_row, textvariable=self.analysis_interval_var, width=10)
        analysis_entry.pack(side="left", padx=(5, 0))
        self._analysis_entry = analysis_entry
        ToolTip(
            analysis_entry,
            _(
                "🎬 Analysis Interval\n\n"
                "Processes 1 frame out of every N original frames.\n\n"
                "• N=1: analyzes every frame (maximum precision, slowest)\n"
                "• N=10: analyzes 1 frame and skips 9 (faster, ideal for long videos)\n\n"
                "💡 Tip: use 5 or 10 for a good balance between speed and precision."
            ),
        )

        # O "Intervalo de Exibição" NÃO aparece aqui de propósito: ele só regula
        # a frequência com que o overlay/preview é redesenhado na tela (ver
        # ``processing_worker`` e ``frame_processing_pipeline``) e nunca afeta os
        # dados gravados nem as métricas. Como decisão de criação de projeto ele
        # só confundia; quem precisa aliviar a UI em máquina modesta ajusta no
        # Editor de Configurações. ``display_interval_var`` segue viva e é
        # exportada por ``get_data`` para o valor continuar fluindo ao projeto.

        # RIGHT COLUMN: Behavioral analysis configuration (full height)
        behavioral_frame = LabelFrame(
            content_frame, text=_("🧠 Behavioural Analysis"), padx=10, pady=8
        )
        behavioral_frame.grid(row=0, column=1, sticky="nsew")

        # Defaults come from the injected settings (A7-02); only a step built
        # without them (tests, a bare wizard) loads them itself.
        settings = self.settings_obj
        if settings is None:
            from zebtrack.settings import load_settings

            settings = load_settings()

        def_thig = settings.behavioral_analysis.default_thigmotaxis_distance_cm
        def_geo = settings.behavioral_analysis.default_geotaxis_distance_cm
        def_geo_zones = settings.behavioral_analysis.default_geotaxis_num_zones
        def_geo_btm = settings.behavioral_analysis.default_geotaxis_bottom_zones

        # Defaults for perspective and mode (added in Phase 9)
        def_perspective = "lateral"
        def_geotaxis_mode = "zones"
        if hasattr(settings.behavioral_analysis, "aquarium_perspective"):
            def_perspective = settings.behavioral_analysis.aquarium_perspective
        if hasattr(settings.behavioral_analysis, "geotaxis_mode"):
            def_geotaxis_mode = settings.behavioral_analysis.geotaxis_mode

        self.behavioral_config_widget = BehavioralConfigWidget(
            behavioral_frame,
            default_thigmotaxis_cm=def_thig,
            default_geotaxis_cm=def_geo,
            default_num_zones=def_geo_zones,
            default_bottom_zones=def_geo_btm,
            default_perspective=def_perspective,
            default_geotaxis_mode=def_geotaxis_mode,
            default_max_speed_cm_s=settings.behavioral_analysis.max_plausible_speed_cm_s,
            event_bus=self.event_bus,
            # The Discovery step already asked animal model and protocol; the widget
            # only carries them (and locks the view for Barnes), it does not re-ask.
            show_profile=False,
            on_profile_changed=self._sync_profile_ui,
        )
        self.behavioral_config_widget.pack(fill="x", expand=True)
        self.behavioral_config_widget.trial_ceiling_var.trace_add(
            "write", lambda *_args: self._refresh_ceiling_notice()
        )

        # Help text
        help_frame = LabelFrame(self, text=_("About Calibration"), padx=15, pady=10)
        help_frame.pack(fill="x", pady=(15, 0))

        help_text = Label(
            help_frame,
            text=_(
                "Physical calibration makes it possible to convert pixel coordinates "
                "into centimetres.\n\n"
                "This is needed to:\n"
                "• Compute real travelled distances\n"
                "• Compute speeds in cm/s\n"
                "• Compare results across different camera setups\n\n"
                "💡 Tip: if you do not know the exact dimensions, you can use "
                "the default values and adjust them later in the project settings."
            ),
            fg="gray",
            wraplength=500,
            justify="left",
        )
        help_text.pack()
        self._update_template_banner()
        self._sync_profile_ui(self.behavioral_config_widget.current_profile())

    def _sync_profile_ui(self, profile: ExperimentProfile) -> None:
        """Show what the experiment profile's protocol decides for this step.

        Barnes: one "Table diameter" field replaces width and height (the table is
        round), seeded from the project's declared diameter (else the protocol's
        default), and the analysis interval is pinned to one frame. Any other
        protocol shows the usual fields.
        """
        self._apply_terms(profile.animal_model)
        barnes = profile.protocol is ProtocolId.BARNES
        if self._width_row is None or self._height_row is None or self._table_row is None:
            return
        if barnes:
            self._width_row.pack_forget()
            self._height_row.pack_forget()
            if not self._table_row.winfo_manager():
                self._table_row.pack(fill="x", pady=3)
            params, _warnings = parse_barnes_params(profile.protocol_params)
            if "table_diameter_cm" in profile.protocol_params or not self._barnes_active:
                self.table_diameter_var.set(params.table_diameter_cm)
            if not self._barnes_active:
                try:
                    self._interval_before_barnes = int(self.analysis_interval_var.get())
                except TclError:
                    self._interval_before_barnes = None
            self.analysis_interval_var.set(BARNES_ANALYSIS_INTERVAL_FRAMES)
        else:
            if self._barnes_active and self._interval_before_barnes is not None:
                self.analysis_interval_var.set(self._interval_before_barnes)
            self._interval_before_barnes = None
            self._table_row.pack_forget()
            if not self._width_row.winfo_manager():
                self._width_row.pack(fill="x", pady=3)
                self._height_row.pack(fill="x", pady=3)
        if self._analysis_entry is not None:
            self._analysis_entry.configure(state="disabled" if barnes else "normal")
        self._barnes_active = barnes

    def _apply_terms(self, animal_model: AnimalModel) -> None:
        """Word the video-count and animals rows for the project's animal model.

        Display only: the variables behind them stay ``num_aquariums`` and
        ``animals_per_aquarium`` (ADR-012).
        """
        if self._count_label is not None:
            self._count_label.configure(text=term("calibration.count_label", animal_model))
        if self._animals_label is not None:
            self._animals_label.configure(text=term("calibration.animals_label", animal_model))
        if self._count_tip is not None:
            self._count_tip.text = term("calibration.count_help", animal_model)
        if self._animals_tip is not None:
            self._animals_tip.text = term("calibration.animals_help", animal_model)

    def _is_barnes(self) -> bool:
        widget = self.behavioral_config_widget
        return widget is not None and widget.current_profile().protocol is ProtocolId.BARNES

    def validate(self) -> tuple[bool, str]:
        """
        Validate calibration using WizardService.

        Returns:
            tuple[bool, str]: (True, "") if all inputs are valid,
                             (False, error_message) otherwise
        """
        try:
            # Get current data and use WizardService for validation
            data = self.get_data()
            if self._is_barnes() and not 0 < float(data["aquarium_width_cm"]):
                return (False, _("The table diameter must be greater than zero."))
            if self._is_barnes() and self.behavioral_config_widget is not None:
                ceiling = self.behavioral_config_widget.trial_ceiling_s()
                if ceiling is None or ceiling > MAX_TRIAL_CEILING_LIMIT_S:
                    return (
                        False,
                        _(
                            "The Barnes trial ceiling must be greater than 0 and at most "
                            "{maximum} s"
                        ).format(maximum=format(MAX_TRIAL_CEILING_LIMIT_S, "g")),
                    )
            is_valid, error_msg = WizardService.validate_basic_calibration(data)

            return (is_valid, error_msg)

        except Exception as e:
            return (False, _("Error validating data: {error}").format(error=str(e)))

    def get_data(self) -> dict[str, Any]:
        """
        Extract calibration data.

        Returns:
            dict: Calibration data with keys:
                - num_aquariums (int)
                - animals_per_aquarium (int)
                - aquarium_width_cm (float)
                - aquarium_height_cm (float)
                - behavioral_analysis (dict)
        """
        data: dict[str, Any] = {
            "num_aquariums": self.num_aquariums_var.get(),
            "animals_per_aquarium": self.animals_per_aquarium_var.get(),
            "aquarium_width_cm": self.aquarium_width_var.get(),
            "aquarium_height_cm": self.aquarium_height_var.get(),
            "analysis_interval_frames": self.analysis_interval_var.get(),
            "display_interval_frames": self.display_interval_var.get(),
        }

        # Barnes: the table diameter is the one field; the persisted keys stay the
        # same (ADR-012), and the diameter is also kept as a protocol parameter.
        if self._is_barnes():
            diameter = float(self.table_diameter_var.get())
            data["aquarium_width_cm"] = diameter
            data["aquarium_height_cm"] = diameter
            data["analysis_interval_frames"] = BARNES_ANALYSIS_INTERVAL_FRAMES
            if self.behavioral_config_widget:
                self.behavioral_config_widget.set_protocol_param("table_diameter_cm", diameter)

        # Add behavioral analysis configuration
        if self.behavioral_config_widget:
            data["behavioral_analysis"] = self.behavioral_config_widget.get_values()
            if self._is_barnes():
                window = self._window_with_trial_ceiling()
                if window is not None:
                    data["analysis_window"] = window

        return data

    def _window_with_trial_ceiling(self) -> dict[str, Any] | None:
        """The wizard's Barnes window re-applied with the trial ceiling of the field.

        ``None`` (leave the window alone) when the ceiling is unreadable, the window
        already has it, the window is not a Barnes preset exactly as applied (one the
        researcher edited stays theirs), or the window's ceiling is not the one the
        field was shown with: then the window was not following the field (a template,
        an update to preset v2) and its ceiling is the researcher's choice too, which
        is never replaced silently (:meth:`_refresh_ceiling_notice` names both).
        """
        # The spec pulls in the metrics (numpy/pandas): only a Barnes project pays it.
        from zebtrack.analysis.protocols.barnes.spec import barnes_window_with_ceiling

        widget = self.behavioral_config_widget
        ceiling = widget.trial_ceiling_s() if widget is not None else None
        if widget is None or ceiling is None:
            return None
        current = self.wizard_data.get("analysis_window")
        if not self._window_follows_field(window_ceiling_s(current)):
            log.info(
                "calibration_step.trial_ceiling.window_kept",
                window_s=window_ceiling_s(current),
                field_s=ceiling,
            )
            return None
        window = barnes_window_with_ceiling(current, ceiling)
        return None if window is None or window == current else window

    def _followed(self) -> float | None:
        """The ceiling the window follows (before :meth:`on_show`: the stored one)."""
        if self._followed_ceiling is not None:
            return self._followed_ceiling
        widget = self.behavioral_config_widget
        return None if widget is None else widget.stored_trial_ceiling_s()

    def _window_follows_field(self, window_s: float | None) -> bool:
        followed = self._followed()
        return (
            window_s is None
            or followed is None
            or math.isclose(window_s, followed, abs_tol=_CEILING_TOL_S)
        )

    def _align_trial_ceiling_with_window(self) -> None:
        """On show: make the field and the Barnes window agree, or say why not.

        A window whose ceiling differs from the field while the project stores no
        ceiling of its own (the field shows the default) carries the only choice: the
        field takes the window's value. When both were chosen, both are kept and the
        notice names them. Either way the field's value is what the window follows.
        """
        widget = self.behavioral_config_widget
        self._followed_ceiling = None
        if widget is None or not self._is_barnes():
            return
        field = widget.trial_ceiling_s()
        window = window_ceiling_s(self.wizard_data.get("analysis_window"))
        if (
            window is not None
            and field is not None
            and not math.isclose(window, field, abs_tol=_CEILING_TOL_S)
            and not widget.has_stored_trial_ceiling()
        ):
            log.info("calibration_step.trial_ceiling.seeded", window_s=window, default_s=field)
            widget.trial_ceiling_var.set(window)
            field = window
        self._followed_ceiling = field
        self._refresh_ceiling_notice()

    def _refresh_ceiling_notice(self) -> None:
        """Say, under the field, what the trial ceiling will do to the Barnes window."""
        widget = self.behavioral_config_widget
        if widget is None:
            return
        field = widget.trial_ceiling_s()
        window = window_ceiling_s(self.wizard_data.get("analysis_window"))
        if (
            not self._is_barnes()
            or field is None
            or window is None
            or math.isclose(window, field, abs_tol=_CEILING_TOL_S)
        ):
            widget.set_trial_ceiling_notice("")
            return
        if self._window_follows_field(window):
            text = _(
                "The Barnes analysis window will be re-applied with this ceiling ({field} s)."
            ).format(field=f"{field:g}")
        else:
            text = _(
                "The analysis window of this project stops at most {window} s after the "
                "start, but the trial ceiling is {field} s. The window is kept as it is; "
                "the Barnes metrics will use the shorter, {used} s, and the report will "
                "say so. Edit the analysis window in the last step of the wizard to change it."
            ).format(window=f"{window:g}", field=f"{field:g}", used=f"{min(window, field):g}")
        widget.set_trial_ceiling_notice(text)

    def set_data(self, data: dict[str, Any]) -> None:
        """
        Restore UI from data (for back navigation).

        Args:
            data: Previously collected calibration data
        """
        if "num_aquariums" in data:
            self.num_aquariums_var.set(data["num_aquariums"])

        if "animals_per_aquarium" in data:
            self.animals_per_aquarium_var.set(data["animals_per_aquarium"])

        if "aquarium_width_cm" in data:
            self.aquarium_width_var.set(data["aquarium_width_cm"])

        if "aquarium_height_cm" in data:
            self.aquarium_height_var.set(data["aquarium_height_cm"])

        if "analysis_interval_frames" in data:
            self.analysis_interval_var.set(data["analysis_interval_frames"])

        if "display_interval_frames" in data:
            self.display_interval_var.set(data["display_interval_frames"])

        # Restore behavioral analysis configuration
        if "behavioral_analysis" in data and self.behavioral_config_widget:
            self.behavioral_config_widget.set_values(data["behavioral_analysis"])

        self._update_template_banner()

    def on_show(self) -> None:
        """Execute actions when step becomes visible."""
        self._update_template_banner()

        if "num_aquariums" in self.wizard_data:
            self.num_aquariums_var.set(self.wizard_data["num_aquariums"])

        if "animals_per_aquarium" in self.wizard_data:
            self.animals_per_aquarium_var.set(self.wizard_data["animals_per_aquarium"])

        if "aquarium_width_cm" in self.wizard_data:
            self.aquarium_width_var.set(self.wizard_data["aquarium_width_cm"])

        if "aquarium_height_cm" in self.wizard_data:
            self.aquarium_height_var.set(self.wizard_data["aquarium_height_cm"])

        # Pick the right interval default once project_type is known. Live
        # projects get 10/10 (lighter real-time load); pre-recorded keeps the
        # 5/5 default. Persisted wizard_data values always win so back/forward
        # navigation preserves user edits.
        live_default = 10 if self._is_live_project() else 5
        self.analysis_interval_var.set(
            self.wizard_data.get("analysis_interval_frames", live_default)
        )
        self.display_interval_var.set(self.wizard_data.get("display_interval_frames", live_default))

        # Auto-detect number of aquariums from video count
        video_count = self.wizard_data.get("video_count", 0)
        if video_count > 0 and "num_aquariums" not in self.wizard_data:
            # Only set if user hasn't modified it yet
            current_value = self.num_aquariums_var.get()
            if current_value == 1 and video_count > 1:
                self.num_aquariums_var.set(video_count)

        # Restore behavioral analysis configuration
        if "behavioral_analysis" in self.wizard_data and self.behavioral_config_widget:
            self.behavioral_config_widget.set_values(self.wizard_data["behavioral_analysis"])
        self._align_trial_ceiling_with_window()

    def _update_template_banner(self):
        banner_text = format_template_banner(self.wizard_data.get("template_metadata"))

        if banner_text:
            self.template_info_var.set(banner_text)
            if self.template_info_label and not self.template_info_label.winfo_ismapped():
                self.template_info_label.pack(pady=(0, 10))
        else:
            self.template_info_var.set("")
            if self.template_info_label and self.template_info_label.winfo_ismapped():
                self.template_info_label.pack_forget()

    def _is_live_project(self) -> bool:
        """Return True when current wizard flow is for live projects."""
        return self.wizard_data.get("project_type") == ProjectType.LIVE.value
