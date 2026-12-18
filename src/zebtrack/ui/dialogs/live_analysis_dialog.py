"""
Dialog for configuring and starting live camera analysis sessions.

This dialog allows users to:
- Select a camera device
- Set analysis duration
- Configure analysis parameters
- Start immediate analysis from camera feed
"""

import math
from collections.abc import Callable, Mapping
from pathlib import Path
from tkinter import (
    BooleanVar,
    Button,
    DoubleVar,
    Frame,
    IntVar,
    Label,
    Spinbox,
    StringVar,
    messagebox,
    ttk,
)
from tkinter.simpledialog import Dialog
from typing import TYPE_CHECKING, Any

import structlog

if TYPE_CHECKING:
    from zebtrack.core.conditions import WindowSpec
    from zebtrack.settings import Settings
    from zebtrack.ui.event_bus_v2 import EventBusV2

from zebtrack.analysis.behavioral_policy import freezing_defaults
from zebtrack.core.recording.live_output_paths import default_live_sessions_dir
from zebtrack.core.services.experiment_profile import AnimalModel, ExperimentProfile, ProtocolId
from zebtrack.core.services.external_trigger_gate import (
    ExternalTriggerDecision,
    conflicting_triggers_message,
    decide_external_trigger,
    normalize_arduino_port,
)
from zebtrack.core.services.wizard_service import WizardService
from zebtrack.i18n import _
from zebtrack.settings import DEFAULT_MAX_PLAUSIBLE_SPEED_CM_S
from zebtrack.ui.background_task import run_in_background
from zebtrack.ui.components.analysis_window_panel import AnalysisWindowPanel, SpecBuildError
from zebtrack.ui.components.behavioral_config_widget import BehavioralConfigWidget
from zebtrack.ui.terminology import term
from zebtrack.ui.wizard.models import BARNES_ANALYSIS_INTERVAL_FRAMES
from zebtrack.ui.wizard.tooltip import ToolTip, create_help_label, set_help_text

log = structlog.get_logger()

#: The open project's keys the external-trigger gate reads. Only these travel
#: into the dialog: it decides, it never writes back.
TRIGGER_CONTEXT_KEYS = ("external_trigger_mode", "use_arduino", "arduino_port")


def window_trigger_rejection(
    decision: ExternalTriggerDecision, trigger_context: Mapping[str, Any]
) -> str | None:
    """Why the dialog refuses its window under ``decision``; ``None`` = allowed.

    Only the refusals that concern a window that waits for the Arduino stop the
    dialog. ``ARM_AND_WAIT`` (the project's legacy trigger, with a window that
    does not wait for the Arduino) is the coordinator's to confirm, as before.
    """
    if decision is ExternalTriggerDecision.REJECT_CONFLICTING_TRIGGERS:
        return conflicting_triggers_message()
    if decision is ExternalTriggerDecision.REJECT_NO_ARDUINO:
        return _(
            "This analysis window waits for an Arduino code, but no Arduino is "
            "enabled for this session, so the code could never arrive.\n\n"
            "Remove the Arduino condition from the analysis window, or open a "
            "project with the Arduino enabled."
        )
    if decision is ExternalTriggerDecision.REJECT_ARDUINO_OFFLINE:
        port = normalize_arduino_port(trigger_context.get("arduino_port"))
        port_suffix = _(" (port {port})").format(port=port) if port else ""
        return _(
            "This analysis window waits for an Arduino code, but the Arduino is "
            "not connected{port}.\n\n"
            "Check the cable and whether another program holds the port, or "
            "remove the Arduino condition from the analysis window."
        ).format(port=port_suffix)
    return None


class LiveAnalysisDialog(Dialog):
    """
    Dialog for configuring live camera analysis sessions.

    Provides an interface to:
    - Detect and select available cameras
    - Set analysis duration and intervals
    - Configure recording options
    - Configure calibration parameters
    - Configure behavioral analysis parameters
    - Configure trajectory smoothing
    - Configure detection methods
    - Start immediate analysis

    Result:
        dict with keys:
            - camera_index: int
            - duration_s: float
            - analysis_interval_frames: int
            - display_interval_frames: int
            - record_video: bool
            - use_countdown: bool
            - countdown_duration_s: int
            - output_folder: str | None  (None = the default sessions folder)
            - experiment_id: str
            - num_aquariums: int
            - animals_per_aquarium: int
            - aquarium_width_cm: float
            - aquarium_height_cm: float
            - sharp_turn_threshold_deg_s: float
            - freezing_velocity_threshold: float
            - freezing_min_duration_s: float
            - smoothing_window_length: int
            - smoothing_polyorder: int
            - aquarium_method: str
            - animal_method: str
            - use_openvino: bool
            - use_single_subject_tracker: bool
            - behavioral_analysis: dict
            - analysis_window: dict | None  (``WindowSpec`` JSON; None = whole recording)
        or None if cancelled
    """

    def __init__(
        self,
        parent: Any,
        settings_obj: "Settings | None" = None,
        event_bus: "EventBusV2 | None" = None,
        *,
        trigger_context: Mapping[str, Any] | None = None,
        arduino_manager: Any = None,
        roi_names_provider: Callable[[], list[str]] | None = None,
    ) -> None:
        """
        Initialize live analysis dialog.

        Args:
            parent: Parent Tkinter widget
            settings_obj: Settings instance for defaults
            event_bus: Optional event bus instance
            trigger_context: The open project's external-trigger flags
                (``TRIGGER_CONTEXT_KEYS``), read-only; ``None`` = no project.
            arduino_manager: Probed for connectivity when the window waits for
                the Arduino (``decide_external_trigger``).
            roi_names_provider: ROI names of the ad-hoc session's zones, for the
                window editor's ROI lines and its missing-ROI warning.
        """
        self.settings = settings_obj
        self.event_bus = event_bus
        self.result: dict[str, Any] | None = None
        self.behavioral_config_widget: BehavioralConfigWidget | None = None
        self.analysis_window_panel: AnalysisWindowPanel | None = None
        self._trigger_context: dict[str, Any] = {
            key: value
            for key, value in (trigger_context or {}).items()
            if key in TRIGGER_CONTEXT_KEYS
        }
        self._arduino_manager = arduino_manager
        self._roi_names_provider = roi_names_provider
        # Set by ``validate`` and read by ``apply`` (Tk calls them in that order).
        self._analysis_window_spec: WindowSpec | None = None

        # UI state
        self.camera_selection_var = StringVar(value="")
        self.camera_index_map: dict[str, int] = {}
        self.duration_var = DoubleVar(
            value=settings_obj.live_analysis.default_duration_s if settings_obj else 300.0
        )
        self.analysis_interval_var = IntVar(value=5)
        self.display_interval_var = IntVar(value=5)
        self.record_video_var = BooleanVar(value=True)
        # Contagem regressiva antes de gravar: OPT-IN (default desligado). O
        # laco de contagem bombeia o event loop do Tk enquanto espera, entao e
        # oferecido, nao imposto. A duracao vem das settings.
        self.use_countdown_var = BooleanVar(value=False)
        self._countdown_seconds = int(
            getattr(getattr(settings_obj, "live_analysis", None), "countdown_duration_s", 5) or 5
        )
        self.experiment_id_var = StringVar(value="")
        # Pasta de saída escolhida pelo usuário. Nasce PREENCHIDA com o padrão
        # (``~/ZebTrack/live_analysis_sessions``) em vez de vazia: um campo em
        # branco não dizia onde a gravação ia parar, e a resposta era "no
        # diretório de trabalho do processo" — imprevisível e, num app
        # instalado, às vezes sem permissão de escrita.
        self.output_folder_var = StringVar(value=str(default_live_sessions_dir()))

        # Calibration parameters
        self.num_aquariums_var = IntVar(value=1)
        self.animals_per_aquarium_var = IntVar(value=1)
        self.aquarium_width_var = DoubleVar(value=10.0)
        self.aquarium_height_var = DoubleVar(value=10.0)

        # Behavior analysis parameters
        sharp_turn_default = 180.0
        freeze_thresh_default = 0.5
        freeze_dur_default = 1.0
        if settings_obj and hasattr(settings_obj, "video_processing"):
            sharp_turn_default = settings_obj.video_processing.sharp_turn_threshold_deg_s
            freeze_thresh_default = settings_obj.video_processing.freezing_velocity_threshold
            freeze_dur_default = settings_obj.video_processing.freezing_min_duration_s

        self.sharp_turn_var = DoubleVar(value=sharp_turn_default)
        self.freeze_thresh_var = DoubleVar(value=freeze_thresh_default)
        self.freeze_dur_var = DoubleVar(value=freeze_dur_default)
        # What the freezing fields hold for the zebrafish baseline: the experiment
        # profile's animal model swaps them for its own numbers and back.
        self._freezing_baseline = (float(freeze_thresh_default), float(freeze_dur_default))
        self._profile_animal = AnimalModel.ZEBRAFISH
        # Rows whose wording follows the animal model (ui/terminology).
        self._count_label: ttk.Label | None = None
        self._count_help: Label | None = None
        self._animals_label: ttk.Label | None = None
        self._animals_help: Label | None = None
        self._one_arena_notice: Label | None = None
        #: The analysis interval before Barnes pinned it to one frame (None: not pinned).
        self._interval_before_barnes: int | None = None

        # Smoothing parameters
        smoothing_window_default = 5
        smoothing_polyorder_default = 2
        if settings_obj and hasattr(settings_obj, "trajectory_smoothing"):
            smoothing_window_default = settings_obj.trajectory_smoothing.window_length
            smoothing_polyorder_default = settings_obj.trajectory_smoothing.polyorder

        self.smoothing_window_var = IntVar(value=smoothing_window_default)
        self.smoothing_polyorder_var = IntVar(value=smoothing_polyorder_default)

        # Detection method parameters
        aquarium_method_default = "seg"
        animal_method_default = "seg"
        use_openvino_default = True
        if settings_obj and hasattr(settings_obj, "model_selection"):
            aquarium_method_default = settings_obj.model_selection.aquarium_method
            animal_method_default = settings_obj.model_selection.animal_method
            use_openvino_default = settings_obj.model_selection.use_openvino

        self.aquarium_method_var = StringVar(value=aquarium_method_default)
        self.animal_method_var = StringVar(value=animal_method_default)
        self.use_openvino_var = BooleanVar(value=use_openvino_default)
        # Seeded from the global default, exactly as the single-video dialog
        # does, so both ad-hoc flows start where the wizard's projects do. The
        # value travels in the returned config under the SAME key the project
        # file uses (``preserve_real_aquarium_shape``), so one resolver reads
        # both.
        self.preserve_real_shape_var = BooleanVar(
            value=bool(
                getattr(
                    getattr(settings_obj, "detection_zones", None),
                    "preserve_real_aquarium_shape",
                    False,
                )
            )
        )

        super().__init__(parent, title=_("Analyze Live Camera"))

        # Set application icon
        from zebtrack.ui.icon_utils import set_window_icon

        set_window_icon(self)

    def body(self, master: Frame) -> Any:
        """Create dialog body."""
        # Main container with padding
        container = ttk.Frame(master, padding=10)
        container.pack(fill="both", expand=True)

        # Title
        title = Label(
            container,
            text=_("Live Camera Analysis"),
            font=("TkDefaultFont", 12, "bold"),
        )
        title.pack(pady=(0, 5))

        subtitle = Label(
            container,
            text=_("Set up and start a real-time analysis session."),
            fg="gray",
        )
        subtitle.pack(pady=(0, 15))

        # --- Camera Selection (Top) ---
        camera_frame = ttk.LabelFrame(container, text=_("Camera Selection"), padding=10)
        camera_frame.pack(fill="x", pady=(0, 10))

        # Grid for camera selection
        camera_frame.columnconfigure(1, weight=1)

        ttk.Label(camera_frame, text=_("Device:")).grid(row=0, column=0, padx=5, sticky="w")

        self.camera_combo = ttk.Combobox(
            camera_frame,
            textvariable=self.camera_selection_var,
            state="readonly",
        )
        self.camera_combo.grid(row=0, column=1, padx=5, sticky="ew")
        ToolTip(self.camera_combo, _("Select the camera for live analysis."))

        ttk.Button(camera_frame, text=_("🔍 Detect"), command=self._detect_cameras, width=10).grid(
            row=0, column=2, padx=5
        )

        self.camera_status_label = Label(camera_frame, text="", fg="gray")
        self.camera_status_label.grid(row=1, column=1, sticky="w", padx=5)

        # --- Configuration Grid (2 Columns) ---
        config_container = ttk.Frame(container)
        config_container.pack(fill="both", expand=True)
        config_container.columnconfigure(0, weight=1)
        config_container.columnconfigure(1, weight=1)

        # Left Column: Timing & Processing
        left_col = ttk.Frame(config_container)
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 5))

        # Duration Settings
        duration_frame = ttk.LabelFrame(left_col, text=_("Timing and Processing"), padding=10)
        duration_frame.pack(fill="x", pady=(0, 10))

        # Grid: Label | Help | Entry
        duration_frame.columnconfigure(1, weight=0)
        duration_frame.columnconfigure(2, weight=1)

        # Duration
        ttk.Label(duration_frame, text=_("Duration (s):")).grid(
            row=0, column=0, padx=(5, 2), pady=2, sticky="w"
        )
        create_help_label(
            duration_frame,
            _(
                "Recording/Analysis Time\n\n"
                "Sets how long the live session will last, in seconds.\n"
                "• 60s = 1 minute.\n"
                "• 300s = 5 minutes."
            ),
        ).grid(row=0, column=1, padx=2)
        duration_spin = Spinbox(
            duration_frame,
            from_=10,
            to=7200,
            textvariable=self.duration_var,
            width=8,
        )
        duration_spin.grid(row=0, column=2, padx=5, pady=2, sticky="w")

        # Quick buttons for duration
        quick_btns = ttk.Frame(duration_frame)
        quick_btns.grid(row=0, column=3, padx=5, pady=2)
        ttk.Button(quick_btns, text="1m", width=4, command=lambda: self.duration_var.set(60)).pack(
            side="left", padx=1
        )
        ttk.Button(quick_btns, text="5m", width=4, command=lambda: self.duration_var.set(300)).pack(
            side="left", padx=1
        )

        # Analysis Interval
        ttk.Label(duration_frame, text=_("Analysis interval:")).grid(
            row=1, column=0, padx=(5, 2), pady=2, sticky="w"
        )
        create_help_label(
            duration_frame,
            _(
                "Analysis Interval (frames)\n\n"
                "Processes 1 frame out of every N frames from the camera.\n"
                "• Low values require a powerful computer.\n"
                "• Recommended for live: 1 or 2."
            ),
        ).grid(row=1, column=1, padx=2)
        analysis_spin = Spinbox(
            duration_frame,
            from_=1,
            to=60,
            textvariable=self.analysis_interval_var,
            width=8,
        )
        analysis_spin.grid(row=1, column=2, padx=5, pady=2, sticky="w")

        # O campo "Display interval" foi REMOVIDO daqui.
        #
        # Ele nunca foi uma segunda decisão: o preview repinta no ritmo da
        # análise. Mantê-lo separado criava uma armadilha real — com análise=10 e
        # exibição=5, o overlay repintava em quadros SEM detecção nova, e a tela
        # mostrava uma caixa velha em metade dos quadros, indistinguível de um
        # rastreador que parou de atualizar.
        #
        # O valor agora sai de ``resolve_processing_intervals``, o mesmo
        # resolvedor do pré-gravado, onde ``display`` é uma propriedade que
        # devolve ``analysis`` — nenhum chamador consegue montar um par
        # divergente. A criação de projeto e o diálogo de vídeo único já haviam
        # largado esse campo pelo mesmo motivo.

        # Analysis window (#634): the zone tab's Start/Stop editor, compact and
        # detached from any project. Its lines become ``result["analysis_window"]``,
        # which ``start_session(analysis_window=...)`` hands to the ConditionRuntime
        # — by argument, never through the shared Settings.
        self.analysis_window_panel = AnalysisWindowPanel.compact_for_session(
            left_col,
            roi_names_provider=self._roi_names_provider,
        )
        self.analysis_window_panel.pack(fill="x", pady=(0, 10))

        # Right Column: Options & ID
        right_col = ttk.Frame(config_container)
        right_col.grid(row=0, column=1, sticky="nsew", padx=(5, 0))

        # Options Settings
        options_frame = ttk.LabelFrame(right_col, text=_("Session Options"), padding=10)
        options_frame.pack(fill="x", pady=(0, 10))

        # Grid: Label | Help | Entry
        options_frame.columnconfigure(1, weight=0)
        options_frame.columnconfigure(2, weight=1)

        # Experiment ID
        ttk.Label(options_frame, text=_("Experiment ID:")).grid(
            row=0, column=0, padx=(5, 2), pady=5, sticky="w"
        )
        create_help_label(
            options_frame,
            _(
                "Experiment Identifier\n\n"
                "Name used to organize the output files.\n"
                "• If left blank, the system generates a name from the date and time."
            ),
        ).grid(row=0, column=1, padx=2)
        id_entry = ttk.Entry(options_frame, textvariable=self.experiment_id_var)
        id_entry.grid(row=0, column=2, padx=5, pady=5, sticky="ew")

        # Checkboxes
        ttk.Checkbutton(
            options_frame,
            text=_("Record video with overlay"),
            variable=self.record_video_var,
        ).grid(row=1, column=0, columnspan=3, padx=5, pady=5, sticky="w")

        # OpenVINO Option
        ttk.Checkbutton(
            options_frame,
            text=_("Use OpenVINO acceleration"),
            variable=self.use_openvino_var,
        ).grid(row=2, column=0, columnspan=3, padx=5, pady=5, sticky="w")

        # Countdown before recording. Opt-in: the countdown loop pumps the Tk
        # event loop while it waits, so it is offered rather than imposed. The
        # service side already supported it — this flow simply never sent the
        # flag, leaving working code unreachable.
        ttk.Checkbutton(
            options_frame,
            text=_("Countdown of {seconds}s before starting").format(
                seconds=self._countdown_seconds
            ),
            variable=self.use_countdown_var,
        ).grid(row=3, column=0, columnspan=3, padx=5, pady=(0, 5), sticky="w")

        # Output folder selection (mesma ideia do fluxo de projeto: o usuário
        # escolhe ONDE salvar; vazio = pasta padrão ``live_analysis_sessions/``).
        output_row = ttk.Frame(options_frame)
        output_row.grid(row=3, column=0, columnspan=3, padx=5, pady=5, sticky="ew")
        output_row.columnconfigure(1, weight=1)
        ttk.Label(output_row, text=_("Output folder:")).grid(
            row=0, column=0, padx=(0, 5), sticky="w"
        )
        ttk.Entry(output_row, textvariable=self.output_folder_var).grid(
            row=0, column=1, sticky="ew"
        )
        ttk.Button(
            output_row, text=_("Browse..."), command=self._select_output_folder, width=11
        ).grid(row=0, column=2, padx=(5, 0))
        create_help_label(
            output_row,
            _(
                "Directory where the results will be saved.\n"
                "• If left blank, uses the default folder "
                "'~/ZebTrack/live_analysis_sessions'."
            ),
        ).grid(row=0, column=3, padx=(5, 0))

        # --- Calibration & Detection (Bottom, simplified) ---
        adv_frame = ttk.LabelFrame(
            container, text=_("Advanced AI and Setup Parameters"), padding=10
        )
        adv_frame.pack(fill="x", pady=(0, 10))

        # Grid: Label | Help | Entry | Label | Help | Entry
        adv_frame.columnconfigure(1, weight=0)
        adv_frame.columnconfigure(2, weight=1)
        adv_frame.columnconfigure(4, weight=0)
        adv_frame.columnconfigure(5, weight=1)

        # Row 0: Model Methods
        ttk.Label(adv_frame, text=_("Arena AI:")).grid(row=0, column=0, padx=(5, 2), sticky="w")
        create_help_label(
            adv_frame,
            _(
                "Segmentation or Detection model for the arena.\n"
                "• seg: slower, but outlines the edges better.\n"
                "• det: very fast."
            ),
        ).grid(row=0, column=1, padx=2)
        # Nomeado (era inline) para que o checkbox de forma real possa seguir a
        # sua seleção — preservar a máscara só existe com um modelo 'seg'.
        aquarium_method_combo = ttk.Combobox(
            adv_frame,
            textvariable=self.aquarium_method_var,
            values=["seg", "det"],
            width=8,
            state="readonly",
        )
        aquarium_method_combo.grid(row=0, column=2, padx=5, sticky="w")

        ttk.Label(adv_frame, text=_("Animal AI:")).grid(row=0, column=3, padx=(15, 2), sticky="w")
        create_help_label(
            adv_frame,
            _("Model for the animal.\n• Use 'seg' if there is more than one animal per arena."),
        ).grid(row=0, column=4, padx=2)
        ttk.Combobox(
            adv_frame,
            textvariable=self.animal_method_var,
            values=["seg", "det"],
            width=8,
            state="readonly",
        ).grid(row=0, column=5, padx=5, sticky="w")

        # Row 1: Keep the real aquarium outline.
        #
        # Existia só no SingleVideoConfigDialog. Sem ele, a única forma de pedir
        # a máscara neste fluxo era editar ``config.local.yaml`` à mão — e o
        # default é ``false``, então a auto-detecção entregava um retângulo de 4
        # cantos mesmo com um modelo de segmentação carregado. Num labirinto em
        # cruz medido de cima isso não é cosmético: a bbox cobria 61% do quadro
        # contra 37% da máscara real, e os ~39% de diferença são os cantos
        # vazios entre os braços, onde um artefato parado entra como objeto
        # DENTRO da arena.
        #
        # Só faz sentido com modelo de segmentação — um modelo de caixa não tem
        # máscara a preservar — então o checkbox acompanha o combo em vez de
        # aceitar em silêncio uma escolha que não pode ter efeito.
        self._preserve_real_shape_check = ttk.Checkbutton(
            adv_frame,
            text=_("Preserve the real arena shape (mask)"),
            variable=self.preserve_real_shape_var,
        )
        self._preserve_real_shape_check.grid(
            row=1, column=0, columnspan=3, sticky="w", padx=5, pady=(2, 6)
        )
        create_help_label(
            adv_frame,
            _(
                "Arena Outline\n\n"
                "• Checked: keeps the segmentation mask outline, for round, "
                "hexagonal, maze-shaped or perspective-skewed arenas.\n"
                "• Unchecked: reduces the detection to a 4-corner rectangle.\n\n"
                "Requires the 'seg' arena model."
            ),
        ).grid(row=1, column=3, padx=2, sticky="w")
        aquarium_method_combo.bind(
            "<<ComboboxSelected>>", lambda *_a: self._sync_preserve_real_shape_state()
        )
        self._sync_preserve_real_shape_state()

        # Row 2: Physical setup
        #
        # Nº de aquários fica DESABILITADO neste fluxo. A análise ao vivo sem
        # projeto é single-arena de ponta a ponta: a calibração ao vivo detecta
        # UM polígono, ``ProjectManager.get_zone_data()`` (o shim legado que o
        # pipeline consulta) devolve sempre ``ZoneData`` simples, e o ramo
        # multi-aquário do pipeline nunca é alcançado. Aceitar "2" aqui
        # produzia um campo validado que não mudava nada — pior que dizer que
        # a função não existe. Multi-aquário requer um projeto.
        self._count_label = ttk.Label(adv_frame, text=term("live.count_label"))
        self._count_label.grid(row=2, column=0, padx=(5, 2), pady=5, sticky="w")
        self._count_help = create_help_label(adv_frame, term("live.count_help"))
        self._count_help.grid(row=2, column=1, padx=2)
        Spinbox(
            adv_frame,
            from_=1,
            to=1,
            textvariable=self.num_aquariums_var,
            width=8,
            state="disabled",
        ).grid(row=2, column=2, padx=5, sticky="w")

        self._animals_label = ttk.Label(adv_frame, text=term("live.animals_label"))
        self._animals_label.grid(row=2, column=3, padx=(15, 2), pady=5, sticky="w")
        self._animals_help = create_help_label(adv_frame, term("live.animals_help"))
        self._animals_help.grid(row=2, column=4, padx=2)
        Spinbox(
            adv_frame, from_=1, to=100, textvariable=self.animals_per_aquarium_var, width=8
        ).grid(row=2, column=5, padx=5, sticky="w")

        # Row 3: Dimensões REAIS do aquário.
        #
        # As variáveis existiam desde sempre, eram validadas e chegavam ao
        # ``analysis_config`` — mas nenhum widget as expunha, então ficavam
        # travadas no default 10,0 x 10,0 e não havia como corrigi-las pela
        # interface. É desse par que sai o ``pixelcm`` da pós-análise
        # (``resolve_live_pixel_per_cm``), logo toda distância, velocidade e
        # métrica em cm do relatório depende dele.
        #
        # Numa sessão real medida, o labirinto tinha proporção ~1,63 e o padrão
        # quadrado produziu 95,8 px/cm em X contra 60,1 em Y: um deslocamento
        # horizontal e um vertical do MESMO tamanho real viravam números
        # diferentes. O erro é anisotrópico, então não dá para corrigir depois
        # multiplicando por uma constante.
        ttk.Label(adv_frame, text=_("Arena width (cm):")).grid(
            row=3, column=0, padx=(5, 2), pady=5, sticky="w"
        )
        create_help_label(
            adv_frame,
            _(
                "Real WIDTH of the arena, in centimetres.\n\n"
                "Together with the height it converts pixels to cm, so every "
                "distance, speed and cm-based metric in the report depends on "
                "this pair.\n\n"
                "Measure the apparatus — do not leave the default. The two "
                "px/cm values reported in the log should come out close to each "
                "other; far apart means the proportions entered do not match "
                "the real ones."
            ),
        ).grid(row=3, column=1, padx=2)
        Spinbox(
            adv_frame,
            from_=0.1,
            to=1000.0,
            increment=0.5,
            textvariable=self.aquarium_width_var,
            width=8,
        ).grid(row=3, column=2, padx=5, sticky="w")

        ttk.Label(adv_frame, text=_("Arena height (cm):")).grid(
            row=3, column=3, padx=(15, 2), pady=5, sticky="w"
        )
        create_help_label(
            adv_frame,
            _(
                "Real HEIGHT of the arena, in centimetres — the vertical "
                "extent as the camera sees it.\n\n"
                "For a top-down view this is the depth of the apparatus on the "
                "bench (for a fish tank, not the water column)."
            ),
        ).grid(row=3, column=4, padx=2)
        Spinbox(
            adv_frame,
            from_=0.1,
            to=1000.0,
            increment=0.5,
            textvariable=self.aquarium_height_var,
            width=8,
        ).grid(row=3, column=5, padx=5, sticky="w")

        # Aviso VISÍVEL (não só no tooltip): o campo desabilitado sozinho parece
        # defeito. Vários animais no MESMO aquário continuam suportados.
        self._one_arena_notice = Label(
            adv_frame,
            text=term("live.one_arena_notice"),
            fg="gray",
            justify="left",
        )
        self._one_arena_notice.grid(row=4, column=0, columnspan=6, padx=5, pady=(0, 5), sticky="w")

        # --- Behavioral Analysis Widget (New) ---
        behavior_frame = ttk.LabelFrame(container, text=_("Behavioural Analysis"), padding=10)
        behavior_frame.pack(fill="x", pady=(0, 10))

        # Determine defaults
        def_thig = 1.5
        def_geo = 1.5
        def_geo_zones = 3
        def_geo_btm = 1
        def_perspective = "lateral"
        def_geotaxis_mode = "zones"
        def_max_speed = DEFAULT_MAX_PLAUSIBLE_SPEED_CM_S

        if self.settings and hasattr(self.settings, "behavioral_analysis"):
            def_thig = self.settings.behavioral_analysis.default_thigmotaxis_distance_cm
            def_geo = self.settings.behavioral_analysis.default_geotaxis_distance_cm
            def_geo_zones = self.settings.behavioral_analysis.default_geotaxis_num_zones
            def_geo_btm = self.settings.behavioral_analysis.default_geotaxis_bottom_zones
            # Added in Phase 9
            if hasattr(self.settings.behavioral_analysis, "aquarium_perspective"):
                def_perspective = self.settings.behavioral_analysis.aquarium_perspective
            if hasattr(self.settings.behavioral_analysis, "geotaxis_mode"):
                def_geotaxis_mode = self.settings.behavioral_analysis.geotaxis_mode
            def_max_speed = getattr(
                self.settings.behavioral_analysis, "max_plausible_speed_cm_s", def_max_speed
            )

        self.behavioral_config_widget = BehavioralConfigWidget(
            behavior_frame,
            default_thigmotaxis_cm=def_thig,
            default_geotaxis_cm=def_geo,
            default_num_zones=def_geo_zones,
            default_bottom_zones=def_geo_btm,
            default_perspective=def_perspective,
            default_geotaxis_mode=def_geotaxis_mode,
            default_max_speed_cm_s=def_max_speed,
            event_bus=self.event_bus,
            # Ad-hoc live: no wizard asked, so the profile is chosen here, and the
            # trial type is the session default (there is no video entry yet; §2.4).
            show_profile=True,
            show_trial_type=True,
            on_profile_changed=self._on_profile_changed,
        )
        self.behavioral_config_widget.pack(fill="x", expand=True)

        # Auto-detect on open (schedule immediately for test determinism)
        self.after(0, self._detect_cameras)

        return self.camera_combo

    def _apply_terms(self) -> None:
        """Word the arena/animal rows for the current animal model (display only)."""
        model = self._profile_animal
        if self._count_label is not None:
            self._count_label.configure(text=term("live.count_label", model))
        if self._count_help is not None:
            set_help_text(self._count_help, term("live.count_help", model))
        if self._animals_label is not None:
            self._animals_label.configure(text=term("live.animals_label", model))
        if self._animals_help is not None:
            set_help_text(self._animals_help, term("live.animals_help", model))
        if self._one_arena_notice is not None:
            self._one_arena_notice.configure(text=term("live.one_arena_notice", model))

    def _on_profile_changed(self, profile: ExperimentProfile) -> None:
        """Follow the experiment profile: the animal's freezing numbers, Barnes interval.

        The freezing fields change only when the animal model does (a hand-edited
        value survives a protocol or trial-type change); Barnes pins the analysis
        interval to one frame and leaving it puts the earlier value back.
        """
        if profile.animal_model is not self._profile_animal:
            self._profile_animal = profile.animal_model
            velocity, duration = freezing_defaults(profile.animal_model, *self._freezing_baseline)
            self.freeze_thresh_var.set(velocity)
            self.freeze_dur_var.set(duration)
        self._apply_terms()
        if profile.protocol is ProtocolId.BARNES:
            if self._interval_before_barnes is None:
                self._interval_before_barnes = int(self.analysis_interval_var.get())
            self.analysis_interval_var.set(BARNES_ANALYSIS_INTERVAL_FRAMES)
        elif self._interval_before_barnes is not None:
            self.analysis_interval_var.set(self._interval_before_barnes)
            self._interval_before_barnes = None

    def buttonbox(self) -> None:
        """Create custom button box with Start and Cancel."""
        box = Frame(self)

        Button(box, text=_("Start Analysis"), width=15, command=self.ok, default="active").pack(
            side="left", padx=5, pady=5
        )
        Button(box, text=_("Cancel"), width=10, command=self.cancel).pack(
            side="left", padx=5, pady=5
        )

        self.bind("<Return>", lambda e: self.ok())
        self.bind("<Escape>", lambda e: self.cancel())

        box.pack()

    def _select_output_folder(self) -> None:
        """Abre um seletor de diretório para a pasta de saída dos resultados."""
        from tkinter import filedialog

        initial = self.output_folder_var.get().strip() or None
        folder = filedialog.askdirectory(
            title=_("Select the output folder for the results"),
            initialdir=initial,
            parent=self,
        )
        if folder:
            self.output_folder_var.set(folder)

    def _detect_cameras(self) -> None:
        """Detect available cameras using WizardService, off the Tk thread.

        Runs automatically when the dialog opens. Enumeration opens each camera
        index and waits up to 3 s for a frame (audit A6-04), so it runs on a
        daemon thread; ``_apply_detected_cameras`` / ``_on_camera_detection_error``
        apply the outcome on Tk. A second request while one is in flight is
        ignored.
        """
        if getattr(self, "_camera_detection_pending", False):
            return
        self._camera_detection_pending = True
        self.camera_status_label.config(text=_("Detecting..."), fg="blue")

        def _done(cameras: list[dict[str, Any]]) -> None:
            self._camera_detection_pending = False
            self._apply_detected_cameras(cameras)

        def _failed(exc: BaseException) -> None:
            self._camera_detection_pending = False
            self._on_camera_detection_error(exc)

        run_in_background(
            self,
            WizardService.detect_available_cameras,
            _done,
            _failed,
            name="live-dialog-cameras",
        )

    def _apply_detected_cameras(self, cameras: list[dict[str, Any]]) -> None:
        """Fill the camera combo and status label (Tk thread only)."""
        if cameras:
            # Build display names and index map
            self.camera_index_map.clear()
            display_names = []

            for cam in cameras:
                index = cam["index"]
                # Mesmo método de nomeação do wizard de projeto
                # (LiveConfigStep._detect_cameras): usar o campo
                # ``description`` que o WizardService já formata
                # (ex.: "HD Webcam [index 0] - HD (1280x720)"). Os campos
                # ``name``/``resolution`` não existem no dict retornado.
                display_name = cam.get("description", _("Camera {index}").format(index=index))
                display_names.append(display_name)
                self.camera_index_map[display_name] = index

            self.camera_combo["values"] = display_names

            # Auto-select first camera
            if display_names and not self.camera_selection_var.get():
                self.camera_selection_var.set(display_names[0])

            self.camera_status_label.config(
                text=(
                    _("✓ 1 camera detected")
                    if len(cameras) == 1
                    else _("✓ {count} cameras detected").format(count=len(cameras))
                ),
                fg="green",
            )
        else:
            self.camera_combo["values"] = []
            self.camera_status_label.config(
                text=_("✗ No camera detected"),
                fg="red",
            )

    def _on_camera_detection_error(self, e: BaseException) -> None:
        """Report a failed camera enumeration (Tk thread only)."""
        log.error("live_analysis_dialog.camera_detection_error", error=str(e), exc_info=e)
        self.camera_status_label.config(
            text=_("✗ Error detecting cameras"),
            fg="red",
        )
        messagebox.showerror(
            _("Detection Error"),
            _("Failed to detect cameras:\n{error}").format(error=e),
            parent=self,
        )

    def _validate_output_folder(self) -> bool:
        """Ensure the chosen output folder exists and accepts writes.

        Blank stays valid: the service then applies the same default this
        dialog shows. What must not happen is discovering at the END of a
        recording that the destination was never writable.
        """
        raw = self.output_folder_var.get().strip()
        if not raw:
            return True

        folder = Path(raw)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            probe = folder / ".zebtrack_write_test"
            probe.write_text("", encoding="utf-8")
            probe.unlink()
        except OSError as exc:
            log.warning(
                "live_analysis_dialog.output_folder_unusable",
                folder=str(folder),
                error=str(exc),
            )
            messagebox.showerror(
                _("Invalid Output Folder"),
                _(
                    "Cannot write to the output folder:\n{folder}\n\n{error}\n\n"
                    "Pick another folder before starting the recording."
                ).format(folder=folder, error=exc),
                parent=self,
            )
            return False

        return True

    def _validate_smoothing_parameters(self) -> bool:
        """Validate Savitzky-Golay window/order and the behavioural config.

        Extracted verbatim from ``validate`` — same checks, same messages —
        only so the caller stays under the complexity gate.
        """
        try:
            smoothing_window = int(self.smoothing_window_var.get())
            smoothing_polyorder = int(self.smoothing_polyorder_var.get())

            if smoothing_window < 3:
                raise ValueError(_("The smoothing window must be >= 3"))
            if smoothing_window % 2 == 0:
                raise ValueError(_("The smoothing window must be odd"))
            if smoothing_polyorder < 1:
                raise ValueError(_("The polynomial order must be >= 1"))
            if smoothing_polyorder >= smoothing_window:
                raise ValueError(_("The polynomial order must be smaller than the window"))

            # Validate behavioral config
            if self.behavioral_config_widget:
                is_valid, errors = self.behavioral_config_widget.validate()
                if not is_valid:
                    raise ValueError("\n".join(errors))

        except (ValueError, TypeError) as e:
            messagebox.showerror(
                _("Invalid Parameter"),
                _("Validation error:\n{error}").format(error=e),
                parent=self,
            )
            return False

        return True

    def validate(self) -> bool:
        """Validate inputs before accepting."""
        # Check camera selection
        selected = self.camera_selection_var.get().strip()
        if not selected:
            messagebox.showwarning(
                _("No Camera Selected"),
                _("Please select a camera for the analysis."),
                parent=self,
            )
            return False

        camera_index = self.camera_index_map.get(selected)
        if camera_index is None:
            messagebox.showerror(
                _("Invalid Camera"),
                _("Camera index not found for: {camera}").format(camera=selected),
                parent=self,
            )
            return False

        # Check duration
        try:
            duration = float(self.duration_var.get())
            if duration <= 0:
                raise ValueError(_("Duration must be positive"))

            max_duration = self.settings.live_analysis.max_duration_s if self.settings else 7200.0
            if duration > max_duration:
                messagebox.showwarning(
                    _("Duration Too Long"),
                    _("Maximum allowed duration: {value}s\nAdjusting to the maximum...").format(
                        value=max_duration
                    ),
                    parent=self,
                )
                self.duration_var.set(max_duration)
                duration = max_duration

        except (ValueError, TypeError) as e:
            messagebox.showerror(
                _("Invalid Duration"),
                _("Duration must be a positive number:\n{error}").format(error=e),
                parent=self,
            )
            return False

        # Validate the output folder BEFORE the camera opens. A folder that
        # cannot be created (or written to) used to surface only after the
        # recording had already run, with the data gone.
        if not self._validate_output_folder():
            return False

        # Validate intervals
        try:
            analysis_interval = int(self.analysis_interval_var.get())

            if analysis_interval < 1:
                raise ValueError(_("Intervals must be >= 1"))

        except (ValueError, TypeError) as e:
            messagebox.showerror(
                _("Invalid Interval"),
                _("Intervals must be positive whole numbers:\n{error}").format(error=e),
                parent=self,
            )
            return False

        # Validate calibration parameters
        try:
            num_aquariums = int(self.num_aquariums_var.get())
            animals_per_aquarium = int(self.animals_per_aquarium_var.get())
            aquarium_width = float(self.aquarium_width_var.get())
            aquarium_height = float(self.aquarium_height_var.get())

            if num_aquariums < 1 or animals_per_aquarium < 1:
                raise ValueError(term("live.count_error", self._profile_animal))
            if aquarium_width <= 0 or aquarium_height <= 0:
                raise ValueError(_("The arena dimensions must be positive"))

        except (ValueError, TypeError) as e:
            messagebox.showerror(
                _("Invalid Calibration Parameter"),
                _("Calibration error:\n{error}").format(error=e),
                parent=self,
            )
            return False

        # Validate behavior parameters
        try:
            sharp_turn = float(self.sharp_turn_var.get())
            freeze_thresh = float(self.freeze_thresh_var.get())
            freeze_dur = float(self.freeze_dur_var.get())

            if sharp_turn < 0 or freeze_thresh < 0 or freeze_dur < 0:
                raise ValueError(_("Behavioural parameters must be non-negative"))

        except (ValueError, TypeError) as e:
            messagebox.showerror(
                _("Invalid Behavioural Parameter"),
                _("Error in the behavioural parameters:\n{error}").format(error=e),
                parent=self,
            )
            return False

        if not self._validate_smoothing_parameters():
            return False
        return self._validate_analysis_window()

    def _validate_analysis_window(self) -> bool:
        """Read the editor's window and run it through the external-trigger gate.

        Same rule as the two project recording paths (``decide_external_trigger``):
        a window that waits for the Arduino is refused HERE, with the reason, when
        the open project's legacy trigger is on or no usable Arduino can deliver
        the code. Without a window nothing is checked, exactly as before #634.
        """
        self._analysis_window_spec = None
        panel = self.analysis_window_panel
        if panel is None:
            return True
        try:
            spec = panel.current_spec()
        except SpecBuildError as exc:
            messagebox.showerror(_("Invalid Analysis Window"), str(exc), parent=self)
            return False
        if spec is None:
            return True

        decision = decide_external_trigger(
            {
                **self._trigger_context,
                "analysis_window": spec.model_dump(mode="json", by_alias=True),
            },
            self._arduino_manager,
        )
        reason = window_trigger_rejection(decision, self._trigger_context)
        if reason is not None:
            log.warning("live_analysis_dialog.analysis_window.rejected", reason=decision.value)
            messagebox.showerror(_("Analysis Window Not Allowed"), reason, parent=self)
            return False
        if not self._confirm_barnes_ceiling(spec.model_dump(mode="json", by_alias=True)):
            return False
        self._analysis_window_spec = spec
        return True

    def _confirm_barnes_ceiling(self, window_json: Mapping[str, Any]) -> bool:
        """Barnes: ask BEFORE Start when the window's ceiling is not the trial ceiling.

        A live session the window stops early is data lost for good: nothing can
        record that rat's trial again. ``True`` (start) when they agree, when either
        is unknown, or when the user confirms.
        """
        from zebtrack.analysis.protocols.barnes.contract import window_ceiling_s

        widget = self.behavioral_config_widget
        if widget is None or widget.current_profile().protocol is not ProtocolId.BARNES:
            return True
        field = widget.trial_ceiling_s()
        window = window_ceiling_s(window_json)
        if field is None or window is None or math.isclose(window, field, abs_tol=1e-6):
            return True
        log.warning("live_analysis_dialog.barnes_ceiling_mismatch", window_s=window, field_s=field)
        if window < field:
            message = _(
                "The analysis window stops the session at most {window} s after the start, "
                "before the Barnes trial ceiling of {field} s. A live session that stops "
                "early cannot be recorded again: the time after {window} s is lost, and the "
                "Barnes metrics will use {window} s.\n\nStart anyway?"
            )
        else:
            message = _(
                "The analysis window runs until {window} s after the start, past the Barnes "
                "trial ceiling of {field} s: the Barnes metrics will stop at {field} s."
                "\n\nStart anyway?"
            )
        return bool(
            messagebox.askyesno(
                _("Barnes Trial Ceiling"),
                message.format(window=f"{window:g}", field=f"{field:g}"),
                icon="warning",
                parent=self,
            )
        )

    def _sync_preserve_real_shape_state(self) -> None:
        """Enable the mask checkbox only while the aquarium model is 'seg'.

        O valor guardado NÃO é limpo ao trocar para 'det': voltar para 'seg'
        deve restaurar a escolha anterior em vez de perdê-la em silêncio. O
        resolvedor já ignora a flag para um modelo de caixa, então um ``True``
        parado é inerte, não errado.
        """
        check = getattr(self, "_preserve_real_shape_check", None)
        if check is None:
            return
        is_seg = self.aquarium_method_var.get() == "seg"
        try:
            check.config(state="normal" if is_seg else "disabled")
        # except Exception justified: o widget Tk pode já ter sido destruído
        # quando o trace dispara no teardown; o estado aqui é cosmético.
        except Exception:
            log.debug("live_analysis_dialog.preserve_real_shape.state_sync_failed", exc_info=True)

    def apply(self) -> None:
        """Build result dictionary and update settings."""
        selected = self.camera_selection_var.get().strip()
        camera_index = self.camera_index_map[selected]

        experiment_id = self.experiment_id_var.get().strip()
        if not experiment_id:
            from datetime import datetime

            experiment_id = f"camera_{datetime.now().strftime('%Y%m%d_%H%M%S')}"

        analysis_interval = int(self.analysis_interval_var.get())
        # O preview repinta no ritmo da ANÁLISE. Emitir o mesmo número nas duas
        # chaves mantém o config coerente com o que
        # ``resolve_processing_intervals`` vai devolver, em vez de carregar um
        # valor que ninguém lê.
        display_interval = analysis_interval
        num_aquariums = int(self.num_aquariums_var.get())
        animals_per_aquarium = int(self.animals_per_aquarium_var.get())

        behavioral_config = {}
        if self.behavioral_config_widget:
            behavioral_config = self.behavioral_config_widget.get_values()

        # Update the shared settings object to ensure consistency in other UI tabs
        if self.settings:
            try:
                if hasattr(self.settings, "video_processing"):
                    self.settings.video_processing.processing_interval = analysis_interval
                    self.settings.video_processing.display_interval = display_interval
                    self.settings.video_processing.sharp_turn_threshold_deg_s = float(
                        self.sharp_turn_var.get()
                    )
                    self.settings.video_processing.freezing_velocity_threshold = float(
                        self.freeze_thresh_var.get()
                    )
                    self.settings.video_processing.freezing_min_duration_s = float(
                        self.freeze_dur_var.get()
                    )

                if hasattr(self.settings, "trajectory_smoothing"):
                    self.settings.trajectory_smoothing.window_length = int(
                        self.smoothing_window_var.get()
                    )
                    self.settings.trajectory_smoothing.polyorder = int(
                        self.smoothing_polyorder_var.get()
                    )

                if hasattr(self.settings, "model_selection"):
                    from typing import Literal, cast

                    self.settings.model_selection.aquarium_method = cast(
                        Literal["seg", "det"], self.aquarium_method_var.get()
                    )
                    self.settings.model_selection.animal_method = cast(
                        Literal["seg", "det"], self.animal_method_var.get()
                    )
                    self.settings.model_selection.use_openvino = bool(self.use_openvino_var.get())

                if hasattr(self.settings, "analysis_config"):
                    self.settings.analysis_config.num_aquariums = num_aquariums

                if hasattr(self.settings, "tracking"):
                    self.settings.tracking.use_single_subject_tracker = animals_per_aquarium == 1

                log.info("live_analysis_dialog.apply.settings_updated")
            except Exception as e:
                log.warning("live_analysis_dialog.apply.settings_update_failed", error=str(e))

        window_spec = getattr(self, "_analysis_window_spec", None)
        self.result = {
            "camera_index": camera_index,
            "duration_s": float(self.duration_var.get()),
            "analysis_interval_frames": analysis_interval,
            "display_interval_frames": display_interval,
            "record_video": bool(self.record_video_var.get()),
            "use_countdown": bool(self.use_countdown_var.get()),
            "countdown_duration_s": self._countdown_seconds,
            "experiment_id": experiment_id,
            # Calibration parameters
            "num_aquariums": num_aquariums,
            "animals_per_aquarium": animals_per_aquarium,
            "aquarium_width_cm": float(self.aquarium_width_var.get()),
            "aquarium_height_cm": float(self.aquarium_height_var.get()),
            # Behavior parameters
            "sharp_turn_threshold_deg_s": float(self.sharp_turn_var.get()),
            "freezing_velocity_threshold": float(self.freeze_thresh_var.get()),
            "freezing_min_duration_s": float(self.freeze_dur_var.get()),
            # Smoothing parameters
            "smoothing_window_length": int(self.smoothing_window_var.get()),
            "smoothing_polyorder": int(self.smoothing_polyorder_var.get()),
            # Detection methods
            "aquarium_method": self.aquarium_method_var.get(),
            "animal_method": self.animal_method_var.get(),
            "use_openvino": bool(self.use_openvino_var.get()),
            # MESMA chave que o arquivo de projeto usa, para que
            # ``resolve_arena_detection`` leia as duas origens sem traduzir
            # nomes. Viaja por argumento, NÃO pelo ``Settings`` compartilhado:
            # escrever ali seria a 13ª escrita global, exatamente o que
            # ``tests/quality/test_shared_settings_mutations.py`` existe para
            # impedir.
            "preserve_real_aquarium_shape": bool(self.preserve_real_shape_var.get()),
            "use_single_subject_tracker": animals_per_aquarium == 1,
            "behavioral_analysis": behavioral_config,
            # Pasta de saída escolhida pelo usuário (None = padrão).
            "output_folder": self.output_folder_var.get().strip() or None,
            # Analysis window (#634), validated by ``validate``. Travels by
            # argument to ``start_session``; None = whole recording (pre-#634).
            "analysis_window": (
                None if window_spec is None else window_spec.model_dump(mode="json", by_alias=True)
            ),
        }

        if self.result is not None:
            log.info(
                "live_analysis_dialog.configured",
                camera_index=camera_index,
                duration_s=self.result["duration_s"],
                experiment_id=experiment_id,
                num_aquariums=self.result["num_aquariums"],
                animals_per_aquarium=self.result["animals_per_aquarium"],
            )


if __name__ == "__main__":
    """Test LiveAnalysisDialog."""
    import tkinter as tk

    from zebtrack.settings import load_settings

    print("Testing LiveAnalysisDialog...")

    try:
        settings = load_settings()
        root = tk.Tk()
        root.withdraw()

        dialog = LiveAnalysisDialog(root, settings_obj=settings)

        if dialog.result:
            print("\nDialog Result:")
            for key, value in dialog.result.items():
                print(f"  {key}: {value}")
        else:
            print("\nDialog cancelled")

        root.destroy()

    except Exception as e:
        print(f"Error: {e}")
        import traceback

        traceback.print_exc()

    print("\nLiveAnalysisDialog test finished.")
