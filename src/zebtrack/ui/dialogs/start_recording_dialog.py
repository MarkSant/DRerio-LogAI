"""
StartRecordingDialog.

Extracted from gui.py for better modularity.
"""

from collections.abc import Callable
from tkinter import (
    BooleanVar,
    Button,
    Checkbutton,
    Label,
    OptionMenu,
    StringVar,
    Toplevel,
    messagebox,
    simpledialog,
    ttk,
)
from typing import Any

from zebtrack.core.services import live_trial, trial_policy
from zebtrack.i18n import _
from zebtrack.ui.background_task import run_in_background


class StartRecordingDialog(simpledialog.Dialog):
    """Dialog for initiating a new recording session.

    Allows users to select day, group, and subject for starting a new
    live camera recording session with smart state retention.

    Also exposes the camera saved in the project and lets the user override
    it for the current session — optionally persisting the choice as the
    new project default.
    """

    def __init__(
        self,
        parent,
        project_manager,
        camera_provider: Callable[[], list[dict[str, Any]]] | None = None,
    ):
        """Initialize the start recording dialog.

        Args:
            parent: Parent widget.
            project_manager: Project manager instance for accessing project data.
            camera_provider: Callable returning the current list of detected
                cameras (each dict has at least ``index``, ``friendly_name``,
                ``description``). Injected so the dialog stays decoupled from
                ``WizardService``. ``None`` disables the "Trocar câmera" button.
        """
        self.pm = project_manager
        self.camera_provider = camera_provider
        self.result: dict[str, Any] | None = None

        # Camera override state (None = use project default).
        self._camera_index_override: int | None = None
        self._camera_friendly_name_override: str | None = None
        self._persist_camera_var: BooleanVar | None = None
        self._camera_label: Label | None = None
        # Camera enumeration in flight (audit A6-04): a second click is ignored.
        self._camera_detection_pending = False
        # Trial choice (TASK-089): only in a project that declares trials_per_day.
        self.trial_var: StringVar | None = None

        super().__init__(parent, _("Start a New Recording Session"))

    def body(self, master):
        """Create dialog body with recording session selection options.

        Args:
            master: Parent widget for dialog body.

        Returns:
            The initial focus widget.
        """
        # Get data from project manager
        days = self.pm.project_data.get("experiment_days", 1)
        groups = self.pm.project_data.get("groups", [])
        subjects = self.pm.project_data.get("subjects_per_group", 1)
        last_day, last_group = self.pm.get_last_session_details()

        # Create variables
        self.day_var = StringVar()
        self.group_var = StringVar()
        self.subject_var = StringVar()

        # Set initial values for smart state retention
        day_opts = [str(d) for d in range(1, days + 1)]
        if last_day and str(last_day) in day_opts:
            self.day_var.set(str(last_day))
        elif day_opts:
            self.day_var.set(day_opts[0])

        if last_group and last_group in groups:
            self.group_var.set(last_group)
        elif groups:
            self.group_var.set(groups[0])

        # --- Layout ---
        # Day Dropdown
        Label(master, text=_("Select the Day:")).grid(row=0, column=0, sticky="w", padx=5, pady=5)
        day_menu = OptionMenu(master, self.day_var, *day_opts)
        day_menu.grid(row=0, column=1, sticky="ew", padx=5)

        # Group Dropdown
        Label(master, text=_("Select the Group:")).grid(row=1, column=0, sticky="w", padx=5, pady=5)
        group_menu = OptionMenu(master, self.group_var, *groups)
        group_menu.grid(row=1, column=1, sticky="ew", padx=5)

        # Subject Dropdown
        Label(master, text=_("Select the Subject:")).grid(
            row=2, column=0, sticky="w", padx=5, pady=5
        )
        subject_opts = [str(s) for s in range(1, subjects + 1)]
        subject_menu = OptionMenu(master, self.subject_var, *subject_opts)
        subject_menu.grid(row=2, column=1, sticky="ew", padx=5)
        if subject_opts:
            self.subject_var.set(subject_opts[0])

        # Camera section (shows project default + optional per-session override).
        Label(master, text=_("Camera:")).grid(row=3, column=0, sticky="w", padx=5, pady=(10, 5))
        self._camera_label = Label(master, text=self._format_current_camera(), anchor="w")
        self._camera_label.grid(row=3, column=1, sticky="ew", padx=5, pady=(10, 5))

        if self.camera_provider is not None:
            Button(master, text="Trocar...", command=self._open_camera_chooser).grid(
                row=3, column=2, padx=5, pady=(10, 5)
            )

        self._build_trial_choice(master, row=4)

        return subject_menu  # Initial focus

    def _automatic_trial_label(self) -> str:
        return _("Next missing trial")

    def _build_trial_choice(self, master, *, row: int) -> None:
        """The trial dropdown, only when the project declares trials (TASK-089).

        "Next missing trial" lets the coordinator suggest it; a number records that
        trial. A trial already recorded for the selected animal reads
        "2 (recorded — replaces)", and choosing it asks before replacing it
        (:meth:`validate`). The marks follow the day/group/subject selection.
        """
        planned = trial_policy.trials_per_day(self.pm.project_data)
        if planned is None:
            return
        automatic = self._automatic_trial_label()
        self.trial_var = StringVar(value=automatic)
        self._trials_planned = planned
        # One folder scan per dialog: the marks only re-filter it per animal.
        self._trial_scan = live_trial.completed_trials_for(self.pm, self.pm.project_data)
        Label(master, text=_("Trial:")).grid(row=row, column=0, sticky="w", padx=5, pady=5)
        self._trial_menu = OptionMenu(master, self.trial_var, automatic)
        self._trial_menu.grid(row=row, column=1, sticky="ew", padx=5)
        self._refresh_trial_options()
        for var in (self.day_var, self.group_var, self.subject_var):
            var.trace_add("write", lambda *_args: self._refresh_trial_options())

    def _trial_options(self) -> dict[str, int]:
        """Label -> trial for the selected animal, recorded trials marked."""
        planned = getattr(self, "_trials_planned", None)
        if not planned:
            return {}
        scan = getattr(self, "_trial_scan", None) or live_trial.TrialScan(frozenset())
        options: dict[str, int] = {}
        for trial in range(1, planned + 1):
            recorded = live_trial.trial_recorded_state(
                scan,
                day=self.day_var.get(),
                group=self.group_var.get(),
                subject=self.subject_var.get(),
                trial=trial,
            )
            options[live_trial.recorded_trials_label(trial, recorded is True)] = trial
        return options

    def _refresh_trial_options(self) -> None:
        """Rebuild the trial list for the selected animal, keeping the chosen trial."""
        if self.trial_var is None:
            return
        previous = self.chosen_trial()
        automatic = self._automatic_trial_label()
        self._trial_labels = self._trial_options()
        menu = self._trial_menu["menu"]
        menu.delete(0, "end")
        for label in (automatic, *self._trial_labels):
            menu.add_command(label=label, command=lambda value=label: self.trial_var.set(value))
        selected = next(
            (label for label, trial in self._trial_labels.items() if trial == previous),
            automatic,
        )
        self.trial_var.set(selected)

    def chosen_trial(self) -> int | None:
        """The trial picked in the dropdown; ``None`` = automatic or no trials."""
        if self.trial_var is None:
            return None
        picked = self.trial_var.get()
        if picked == self._automatic_trial_label():
            return None
        labels = getattr(self, "_trial_labels", None) or {}
        if picked in labels:
            return labels[picked]
        return trial_policy.parse_trial(picked)

    def _format_current_camera(self) -> str:
        """Render the camera label: override (if set) or project default."""
        if self._camera_index_override is not None:
            name = self._camera_friendly_name_override or ""
            suffix = f" — {name}" if name else ""
            return _("[Session] Index {index}{suffix}").format(
                index=self._camera_index_override, suffix=suffix
            )

        saved_index = self.pm.project_data.get("camera_index", 0)
        saved_name = self.pm.project_data.get("camera_friendly_name", "") or ""
        if saved_name:
            return _("{name} (index {index})").format(name=saved_name, index=saved_index)
        return _("Index {index}").format(index=saved_index)

    def _open_camera_chooser(self) -> None:
        """Modal sub-dialog: detect + pick a camera, with optional persistence."""
        if self.camera_provider is None:
            return

        if self._camera_detection_pending:
            return
        self._camera_detection_pending = True
        if self._camera_label is not None:
            self._camera_label.config(text=_("Detecting..."))

        def _settle() -> None:
            self._camera_detection_pending = False
            if self._camera_label is not None:
                self._camera_label.config(text=self._format_current_camera())

        def _done(cameras: list[dict[str, Any]]) -> None:
            _settle()
            self._show_camera_chooser(cameras)

        def _failed(exc: BaseException) -> None:
            _settle()
            messagebox.showerror(
                _("Detection failed"),
                _("Could not detect cameras:\n\n{error}").format(error=exc),
                parent=self,
            )

        # Enumeration opens each camera index and waits up to 3 s for a frame
        # (audit A6-04): run it off the Tk thread, open the chooser on Tk.
        run_in_background(self, self.camera_provider, _done, _failed, name="camera-chooser")

    def _show_camera_chooser(self, cameras: list[dict[str, Any]]) -> None:
        """Modal chooser over an already-detected camera list (Tk thread only)."""
        if not cameras:
            messagebox.showwarning(
                _("No camera"),
                _("No camera was detected on this system."),
                parent=self,
            )
            return

        chooser = Toplevel(self)
        chooser.title(_("Change the camera for this session"))
        chooser.transient(self)
        chooser.grab_set()

        Label(chooser, text=_("Select the camera:")).grid(
            row=0, column=0, sticky="w", padx=10, pady=(10, 0)
        )

        descriptions = [
            c.get("description", _("Camera {index}").format(index=c["index"])) for c in cameras
        ]
        index_map = {desc: int(cameras[i]["index"]) for i, desc in enumerate(descriptions)}
        name_map = {
            desc: cameras[i].get("friendly_name", "") for i, desc in enumerate(descriptions)
        }

        selection_var = StringVar(value=descriptions[0])
        combo = ttk.Combobox(
            chooser,
            values=descriptions,
            textvariable=selection_var,
            state="readonly",
            width=60,
        )
        combo.grid(row=1, column=0, columnspan=2, sticky="ew", padx=10, pady=5)

        persist_var = BooleanVar(value=False)
        Checkbutton(
            chooser,
            text=_("Save as the default camera for this project"),
            variable=persist_var,
        ).grid(row=2, column=0, columnspan=2, sticky="w", padx=10, pady=5)

        confirmed = {"ok": False}

        def _on_ok() -> None:
            confirmed["ok"] = True
            chooser.destroy()

        def _on_cancel() -> None:
            chooser.destroy()

        button_row = ttk.Frame(chooser)
        button_row.grid(row=3, column=0, columnspan=2, pady=(5, 10))
        Button(button_row, text="OK", command=_on_ok, width=10).pack(side="left", padx=5)
        Button(button_row, text=_("Cancel"), command=_on_cancel, width=10).pack(side="left", padx=5)

        chooser.wait_window()

        if not confirmed["ok"]:
            return

        chosen = selection_var.get()
        self._camera_index_override = index_map.get(chosen, 0)
        self._camera_friendly_name_override = name_map.get(chosen, "")
        self._persist_camera_var = persist_var
        if self._camera_label is not None:
            self._camera_label.config(text=self._format_current_camera())

    def validate(self):
        """Validate that day, group, and subject are selected.

        Returns:
            True if all selections are valid, False otherwise.
        """
        if not all([self.day_var.get(), self.group_var.get(), self.subject_var.get()]):
            messagebox.showerror(_("Error"), _("All fields are required."))
            return False
        # A trial that is already recorded is never recorded again silently: the
        # same question as "Redo trial…"; "No" keeps the dialog open and starts
        # nothing. The zone and trigger replays of this start do not ask again.
        question = live_trial.replace_confirmation(
            self.pm,
            self.pm.project_data,
            day=self.day_var.get(),
            group=self.group_var.get(),
            subject=self.subject_var.get(),
            trial=self.chosen_trial(),
        )
        if question is not None and not messagebox.askyesno(_("Redo trial"), question, parent=self):
            return False
        return True

    def apply(self):
        """Apply the selected recording session parameters to result."""
        persist = bool(self._persist_camera_var.get()) if self._persist_camera_var else False
        self.result = {
            "day": int(self.day_var.get()),
            "group": self.group_var.get(),
            "cobaia": self.subject_var.get(),
            "camera_index_override": self._camera_index_override,
            "camera_friendly_name_override": self._camera_friendly_name_override,
            "persist_camera": persist,
        }
        # ``trial`` only when one was picked: ``RecordingSessionCoordinator`` reads it
        # as ``details["trial"]`` (CONTRACTS §4.1).
        live_trial.stamp_session_trial(self.result, self.chosen_trial())
