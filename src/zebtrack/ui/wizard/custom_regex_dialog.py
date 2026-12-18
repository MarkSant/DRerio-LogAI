"""
Custom Regex Patterns Dialog.

Allows user to define custom regex patterns for detecting groups, days, and subjects
from folder structure or filenames.
"""

import functools
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from tkinter import (
    Button,
    Entry,
    Frame,
    Label,
    StringVar,
    messagebox,
    ttk,
)
from tkinter import font as tkfont
from tkinter.simpledialog import Dialog

import structlog

from zebtrack.core.services.pattern_match import (
    compile_user_pattern,
    finditer_values,
    search_value,
)
from zebtrack.core.services.trial_policy import extract_trial
from zebtrack.i18n import _
from zebtrack.ui.wizard.trial_overview import trial_pattern_of, with_trial_pattern

log = structlog.get_logger()


def _field_labels() -> dict[str, str]:
    """Map a pattern field key to the label shown for it.

    Five copies of this dict used to live in this module (the heading, the
    per-field result line, the "waiting" placeholder, the validation error and
    the live preview). They are never compared against stored data, but they do
    have to agree with each other on screen, and a function is also the only way
    to translate them without resolving the catalogue at import time.
    """
    return {"group": _("Group"), "day": _("Day"), "subject": _("Subject"), "trial": _("Trial")}


#: The trial field's key in the dialog's own dicts. A constant, not a literal: the trial is
#: read through ``trial_policy`` everywhere else (tests/quality/test_single_source_rules.py),
#: and these dicts are UI bookkeeping, not project data.
TRIAL_FIELD = "trial"
PATTERN_KEYS = ("group", "day", "subject", TRIAL_FIELD)

#: Placeholder and example of the trial pattern. It is searched on the WHOLE path, so it
#: must anchor on the extension: ``-(\d+)$`` never matches ``GC1-1.mp4``.
TRIAL_PATTERN_EXAMPLE = r"-(\d+)\.\w+$"


def compile_patterns(
    patterns: Mapping[str, str],
) -> tuple[dict[str, re.Pattern[str]], dict[str, str]]:
    """Compile the non-blank patterns; collect the error text of invalid ones.

    Args:
        patterns: Pattern text by field key (``group``, ``day``, ``subject``).

    Returns:
        ``(compiled_by_key, error_text_by_key)``.
    """
    compiled: dict[str, re.Pattern[str]] = {}
    errors: dict[str, str] = {}
    for key in PATTERN_KEYS:
        pattern = patterns.get(key, "").strip()
        if not pattern:
            continue
        try:
            compiled[key] = compile_user_pattern(pattern)
        except re.error as exc:
            errors[key] = str(exc)
    return compiled, errors


def match_path_rows(
    path: Path | str,
    compiled: Mapping[str, re.Pattern[str]],
    errors: Mapping[str, str],
) -> list[dict[str, str]]:
    """One preview row per match of the patterns in ``path``.

    A name with several matches (``G1_D1_S1--G1_D1_S2``) yields one row per
    match; fields with fewer matches are padded with ``-``. An undefined
    pattern shows ``-`` and an invalid one shows ``Error``.
    """
    path = str(path)
    display_path = path
    if len(path) > 65:
        display_path = f"…{path[-64:]}"

    found: dict[str, list[str]] = {key: [] for key in PATTERN_KEYS}
    for key in PATTERN_KEYS:
        if errors.get(key):
            found[key].append(_("Error"))
            continue

        pattern = compiled.get(key)
        if not pattern:
            found[key].append("-")
            continue

        values = finditer_values(pattern, path)
        found[key].extend(values if values else ["-"])

    max_matches = max(len(values) for values in found.values())

    if max_matches <= 1:
        return [
            {
                "path": display_path,
                **{key: found[key][0] if found[key] else "-" for key in PATTERN_KEYS},
            }
        ]

    results = []
    for i in range(max_matches):
        if i == 0:
            path_display = f"{display_path} (match {i + 1})"
        else:
            path_display = f"  └─ (match {i + 1})"
        results.append(
            {
                "path": path_display,
                **{key: found[key][i] if i < len(found[key]) else "-" for key in PATTERN_KEYS},
            }
        )
    return results


def evaluate_path(
    path: Path | str,
    patterns: Mapping[str, str],
    compiled: Mapping[str, re.Pattern[str]],
    errors: Mapping[str, str],
) -> dict[str, str]:
    """Per-field feedback line (plus ``summary``) for the test path.

    Args:
        path: Path typed in the test box.
        patterns: Pattern text by field key (decides "not defined").
        compiled: Patterns already compiled by ``compile_patterns``.
        errors: Compile errors by field key.
    """
    path = str(path)
    label_map = _field_labels()
    results: dict[str, str] = {}

    summary = "" if path else _("✗ Enter a path to test")

    for key, label in label_map.items():
        pattern_str = patterns.get(key, "").strip()
        if not pattern_str:
            results[key] = _("○ {label}: pattern not defined").format(label=label)
            continue

        error = errors.get(key)
        if error:
            results[key] = _("✗ {label}: invalid regex - {error}").format(label=label, error=error)
            continue

        pattern = compiled.get(key)
        if not pattern:
            try:
                pattern = compile_user_pattern(pattern_str)
            except re.error as exc:
                results[key] = _("✗ {label}: invalid regex - {error}").format(
                    label=label, error=exc
                )
                continue

        if not path:
            results[key] = _("✗ {label}: enter a path").format(label=label)
            continue

        value = search_value(pattern, path)
        if value is not None:
            results[key] = _("✓ {label}: '{value}'").format(label=label, value=value)
        else:
            results[key] = _("✗ {label}: no match").format(label=label)

    results["summary"] = summary
    return results


def trial_pattern_hint(text: str, error: str | None, sample_paths: Sequence[str]) -> str:
    """The line under the trial entry: what the pattern does to the user's videos.

    Empty for a blank pattern (no trials). An invalid regex shows its error as the user types.
    A valid one reports how many of the sample videos it finds a trial in; when it finds none
    it says why that usually happens (the pattern is searched on the whole path, so
    ``-(\\d+)$`` never matches a path that ends in ``.mp4``).
    """
    pattern = text.strip()
    if not pattern:
        return ""
    if error:
        return _("✗ Invalid regex - {error}").format(error=error)
    if not sample_paths:
        return ""
    matched = sum(1 for path in sample_paths if extract_trial(path, pattern) is not None)
    total = len(sample_paths)
    if matched == total:
        return _("✓ Found a trial in all {total} video(s).").format(total=total)
    if matched == 0:
        return _(
            "✗ No video matches. The pattern is searched on the whole path: anchor it on the "
            "extension, e.g. {example}"
        ).format(example=TRIAL_PATTERN_EXAMPLE)
    return _(
        "⚠ Found a trial in {matched} of {total} video(s); the others count as trial 1."
    ).format(matched=matched, total=total)


class CustomRegexDialog(Dialog):
    r"""
    Dialog for defining custom regex patterns for design detection.

    Allows user to specify regex patterns for:
    - Groups: e.g., (Control|Treatment|Group\d+)
    - Days: e.g., Day(\d+) or D(\d+)
    - Subjects: e.g., S(\d+) or Subject(\d+)
    - Trials (optional): e.g., -(\d+)\.\w+$ — blank means the project has no trials

    Args:
        parent: Parent window
        current_patterns: Current custom patterns (if any)

    Returns:
        Dict with custom patterns or None if cancelled
    """

    def __init__(
        self,
        parent,
        current_patterns: dict | None = None,
        sample_paths: list[str] | None = None,
    ):
        """
        Initialize custom regex dialog.

        Args:
            parent: Parent window
            current_patterns: Dict with keys:
                - group_pattern: str (regex for groups)
                - day_pattern: str (regex for days)
                - subject_pattern: str (regex for subjects)
                - trial_pattern: str (regex for trials; absent = no trials)
        """
        self.current_patterns = current_patterns or {}
        self.result_patterns: dict[str, str | None] | None = None
        self.sample_paths = (sample_paths or [])[:50]
        self._live_update_job: str | None = None
        self._compiled_patterns: dict[str, re.Pattern] = {}
        self._pattern_errors: dict[str, str] = {}
        self._geometry_initialized = False

        self.group_pattern_var = StringVar(
            value=self.current_patterns.get("group_pattern", "") or ""
        )
        self.day_pattern_var = StringVar(value=self.current_patterns.get("day_pattern", "") or "")
        self.subject_pattern_var = StringVar(
            value=self.current_patterns.get("subject_pattern", "") or ""
        )
        # Read through trial_policy (the single reader); an invalid stored one reads blank.
        self.trial_pattern_var = StringVar(value=trial_pattern_of(self.current_patterns) or "")

        # Use real path from sample_paths if available
        if self.sample_paths:
            default_preview_path = self.sample_paths[0]
            log.info(
                "custom_regex.init",
                sample_count=len(self.sample_paths),
                using_real_path=True,
            )
        else:
            default_preview_path = "/Control/Day01/Subject_S01.mp4"
            log.warning(
                "custom_regex.init",
                sample_count=0,
                using_real_path=False,
                message="No sample paths provided, using default example",
            )

        self.test_path_var = StringVar(value=default_preview_path)

        super().__init__(parent, title=_("Configure Custom Regex Patterns"))

    def body(self, master):
        """Build dialog UI."""
        # Enable resizing
        try:
            self.resizable(True, True)
        except Exception as exc:
            log.warning("custom_regex.geometry.resizable_failed", error=str(exc))

        # Title (full width)
        title_font = tkfont.Font(size=10, weight="bold")
        Label(
            master,
            text=_("Custom Regex Patterns"),
            font=title_font,
        ).pack(pady=(0, 2))

        subtitle = Label(
            master,
            text=_(
                "Define regexes to detect groups, days and subjects. "
                "Use capture groups () or named ones (?P<name>) to extract the values."
            ),
            fg="gray",
            wraplength=760,
            justify="left",
            font=("TkDefaultFont", 8),
        )
        subtitle.pack(pady=(0, 5))

        # HORIZONTAL 2-COLUMN LAYOUT
        content_frame = Frame(master)
        content_frame.pack(fill="both", expand=True, padx=5, pady=(0, 5))
        content_frame.columnconfigure(0, weight=11, minsize=440)  # Left 55%
        content_frame.columnconfigure(1, weight=9, minsize=360)  # Right 45%
        content_frame.rowconfigure(0, weight=1)

        # LEFT COLUMN: Tips + Examples + Pattern fields
        left_panel = Frame(content_frame)
        left_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 5))

        tips_frame = ttk.LabelFrame(left_panel, text=_("Quick tips"), padding=(6, 4))
        tips_frame.pack(fill="x", pady=(0, 5))
        Label(
            tips_frame,
            text=_(
                "• Empty fields leave the design unchanged.\n"
                "• \\d captures digits (0-9); \\w covers letters, digits and _.\n"
                "• The anchors ^ (start) and $ (end) pin the whole pattern.\n"
                "• The preview recalculates automatically after each edit."
            ),
            justify="left",
            wraplength=420,
            fg="#4a4a4a",
            font=("TkDefaultFont", 8),
        ).pack(anchor="w")

        # Examples section
        examples_frame = ttk.LabelFrame(left_panel, text=_("📚 Common Examples"), padding=(6, 4))
        examples_frame.pack(fill="x", pady=(0, 5))

        # Define common examples
        examples = [
            {
                "desc": _("Group in the file name"),
                "pattern": r"(Control|Treatment)",
                "example": "Video_Control_Day1.mp4",
                "field": "group",
            },
            {
                "desc": _("Day with a number"),
                "pattern": r"Day(\d+)",
                "example": "Day01_Subject_S1.mp4",
                "field": "day",
            },
            {
                "desc": _("Subject with an S prefix"),
                "pattern": r"S(\d+)",
                "example": "Group1_Day2_S03.mp4",
                "field": "subject",
            },
            {
                "desc": _("Group in a folder (any word)"),
                "pattern": r"(\w+)",
                "example": "/Control/Day1/Video.mp4",
                "field": "group",
            },
            {
                "desc": _("Trial after a dash"),
                "pattern": TRIAL_PATTERN_EXAMPLE,
                "example": "GC1-2.mp4",
                "field": "trial",
            },
        ]

        for _i, ex in enumerate(examples):
            row = Frame(examples_frame)
            row.pack(fill="x", pady=1)

            # Description
            desc_label = Label(
                row,
                text=f"{ex['desc']}:",
                width=22,
                anchor="w",
                font=("TkDefaultFont", 8),
            )
            desc_label.pack(side="left", padx=(0, 3))

            # Pattern display
            pattern_label = Label(
                row,
                text=ex["pattern"],
                fg="#0066cc",
                font=("Courier", 8),
                anchor="w",
                width=18,
            )
            pattern_label.pack(side="left", padx=(0, 3))

            # Use button
            use_btn = Button(
                row,
                text=_("Use"),
                command=functools.partial(self._apply_example_pattern, ex["field"], ex["pattern"]),
                width=5,
                font=("TkDefaultFont", 8),
            )
            use_btn.pack(side="left", padx=(0, 3))

            # Example filename
            ex_label = Label(
                row,
                text=_("E.g. {example}").format(example=ex["example"]),
                fg="gray",
                font=("TkDefaultFont", 7),
                anchor="w",
            )
            ex_label.pack(side="left")

        # Group pattern
        group_frame = Frame(left_panel)
        group_frame.pack(fill="x", pady=(0, 4))

        Label(
            group_frame,
            text=_("Group pattern:"),
            font=("TkDefaultFont", 10, "bold"),
        ).pack(anchor="w")
        Label(
            group_frame,
            text=_("E.g. (Control|Treatment|Group\\d+) or (\\w+)_Group"),
            fg="gray",
            font=("TkDefaultFont", 8),
        ).pack(anchor="w")

        self.group_pattern_entry = Entry(
            group_frame,
            width=42,
            textvariable=self.group_pattern_var,
        )
        self.group_pattern_entry.pack(fill="x", pady=2)

        # Day pattern
        day_frame = Frame(left_panel)
        day_frame.pack(fill="x", pady=(0, 4))

        Label(
            day_frame,
            text=_("Day pattern:"),
            font=("TkDefaultFont", 10, "bold"),
        ).pack(anchor="w")
        Label(
            day_frame,
            text=_("E.g. Day(\\d+) or D(\\d+) or (\\d{4}-\\d{2}-\\d{2})"),
            fg="gray",
            font=("TkDefaultFont", 8),
        ).pack(anchor="w")

        self.day_pattern_entry = Entry(
            day_frame,
            width=42,
            textvariable=self.day_pattern_var,
        )
        self.day_pattern_entry.pack(fill="x", pady=2)

        # Subject pattern
        subject_frame = Frame(left_panel)
        subject_frame.pack(fill="x", pady=(0, 0))

        Label(
            subject_frame,
            text=_("Subject pattern:"),
            font=("TkDefaultFont", 10, "bold"),
        ).pack(anchor="w")
        Label(
            subject_frame,
            text=_("E.g. S(\\d+) or Subject(\\d+) or Animal_(\\w+)"),
            fg="gray",
            font=("TkDefaultFont", 8),
        ).pack(anchor="w")

        self.subject_pattern_entry = Entry(
            subject_frame,
            width=42,
            textvariable=self.subject_pattern_var,
        )
        self.subject_pattern_entry.pack(fill="x", pady=2)

        # Trial pattern (optional fourth dimension; blank = the project has no trials)
        trial_frame = Frame(left_panel)
        trial_frame.pack(fill="x", pady=(4, 0))

        Label(
            trial_frame,
            text=_("Trial pattern (optional):"),
            font=("TkDefaultFont", 10, "bold"),
        ).pack(anchor="w")
        Label(
            trial_frame,
            text=_(
                "E.g. {example} - searched on the whole path, so anchor it on the "
                "extension. Leave empty if the animals are recorded once a day."
            ).format(example=TRIAL_PATTERN_EXAMPLE),
            fg="gray",
            font=("TkDefaultFont", 8),
            wraplength=420,
            justify="left",
        ).pack(anchor="w")

        self.trial_pattern_entry = Entry(
            trial_frame,
            width=42,
            textvariable=self.trial_pattern_var,
        )
        self.trial_pattern_entry.pack(fill="x", pady=2)

        self._trial_hint_var = StringVar(value="")
        self._trial_hint_label = Label(
            trial_frame,
            textvariable=self._trial_hint_var,
            fg="#666666",
            font=("TkDefaultFont", 8),
            wraplength=420,
            justify="left",
        )
        self._trial_hint_label.pack(anchor="w")

        # RIGHT COLUMN: Test + Results + Preview
        right_panel = Frame(content_frame)
        right_panel.grid(row=0, column=1, sticky="nsew")

        # Test section
        test_frame = Frame(right_panel)
        test_frame.pack(fill="both", expand=True)

        Label(
            test_frame,
            text=_("Test patterns:"),
            font=("TkDefaultFont", 9, "bold"),
        ).pack(anchor="w")

        test_input_frame = Frame(test_frame)
        test_input_frame.pack(fill="x", pady=2)

        self.test_path_entry = Entry(
            test_input_frame,
            width=28,
            textvariable=self.test_path_var,
        )
        self.test_path_entry.pack(side="left", fill="x", expand=True, padx=(0, 3))

        Button(
            test_input_frame,
            text=_("Test"),
            command=self._test_patterns,
        ).pack(side="left")

        # Test results displayed side by side
        results_container = ttk.Frame(test_frame)
        results_container.pack(fill="x", pady=(4, 2))
        results_container.columnconfigure(0, weight=1)
        results_container.columnconfigure(1, weight=1)
        results_container.columnconfigure(2, weight=1)
        results_container.columnconfigure(3, weight=1)

        self._test_result_vars: dict[str, StringVar] = {}
        for idx, (key, label_text) in enumerate(_field_labels().items()):
            slot = ttk.Frame(results_container, padding=(6, 4))
            slot.grid(row=0, column=idx, sticky="nsew")
            ttk.Label(slot, text=label_text, font=("TkDefaultFont", 8, "bold")).pack(anchor="w")
            value_var = StringVar(value=_("○ {label}: waiting").format(label=label_text))
            Label(
                slot,
                textvariable=value_var,
                justify="left",
                wraplength=120,
                fg="#333333",
                font=("TkDefaultFont", 8),
            ).pack(anchor="w")
            self._test_result_vars[key] = value_var

        self._test_summary_var = StringVar(value="")
        Label(
            test_frame,
            textvariable=self._test_summary_var,
            fg="#666666",
            font=("TkDefaultFont", 8),
            justify="left",
            wraplength=340,
        ).pack(anchor="w", pady=(0, 2))
        Label(
            test_frame,
            text=_("Legend: ✓ matched • ✗ failed • ○ not defined"),
            fg="gray",
            font=("TkDefaultFont", 8),
        ).pack(anchor="w", pady=(0, 2))

        # Live preview (in right panel)
        preview_frame = Frame(right_panel)
        preview_frame.pack(fill="both", expand=True, pady=(5, 0))

        Label(
            preview_frame,
            text=_("Automatic preview (up to 15 paths)"),
            font=("TkDefaultFont", 9, "bold"),
        ).pack(anchor="w")

        tree_outer = Frame(preview_frame)
        tree_outer.pack(fill="both", expand=True, pady=(2, 0))

        self.preview_tree = ttk.Treeview(
            tree_outer,
            columns=("path", "group", "day", "subject", "trial"),
            show="headings",
            height=7,
        )
        self.preview_tree.heading("path", text=_("Path"))
        field_labels = _field_labels()
        self.preview_tree.heading("group", text=field_labels["group"])
        self.preview_tree.heading("day", text=field_labels["day"])
        self.preview_tree.heading("subject", text=field_labels["subject"])
        self.preview_tree.heading("trial", text=field_labels[TRIAL_FIELD])
        self.preview_tree.column("path", width=140, anchor="w")
        self.preview_tree.column("group", width=60, anchor="center")
        self.preview_tree.column("day", width=50, anchor="center")
        self.preview_tree.column("subject", width=55, anchor="center")
        self.preview_tree.column("trial", width=50, anchor="center")
        self.preview_tree.pack(side="left", fill="both", expand=True)

        preview_scroll = ttk.Scrollbar(
            tree_outer,
            orient="vertical",
            command=self.preview_tree.yview,
        )
        preview_scroll.pack(side="right", fill="y")
        self.preview_tree.configure(yscrollcommand=preview_scroll.set)

        self._schedule_live_update(immediate=True)

        self.group_pattern_var.trace_add("write", self._on_pattern_change)
        self.day_pattern_var.trace_add("write", self._on_pattern_change)
        self.subject_pattern_var.trace_add("write", self._on_pattern_change)
        self.trial_pattern_var.trace_add("write", self._on_pattern_change)
        self.test_path_var.trace_add("write", self._on_pattern_change)

        # Initialize geometry after widgets are realized
        self.after_idle(self._initialize_geometry)

        return self.group_pattern_entry  # Initial focus

    def _apply_example_pattern(self, field: str, pattern: str):
        """
        Apply an example pattern to the corresponding field.

        Args:
            field: Field name ('group', 'day', 'subject' or 'trial')
            pattern: Regex pattern to apply
        """
        if field == "group":
            self.group_pattern_var.set(pattern)
            self.group_pattern_entry.focus_set()
        elif field == "day":
            self.day_pattern_var.set(pattern)
            self.day_pattern_entry.focus_set()
        elif field == "subject":
            self.subject_pattern_var.set(pattern)
            self.subject_pattern_entry.focus_set()
        elif field == "trial":
            self.trial_pattern_var.set(pattern)
            self.trial_pattern_entry.focus_set()

        # Trigger live update
        self._schedule_live_update()

        log.info(
            "custom_regex.example_applied",
            field=field,
            pattern=pattern,
        )

    def buttonbox(self):
        """Override to add OK and Cancel buttons."""
        box = Frame(self)

        Button(
            box,
            text=_("Save"),
            width=10,
            command=self.ok,
            default="active",
        ).pack(side="left", padx=5, pady=5)
        Button(
            box,
            text=_("Cancel"),
            width=10,
            command=self.cancel,
        ).pack(side="left", padx=5, pady=5)
        Button(
            box,
            text=_("Clear All"),
            width=12,
            command=self._clear_all,
        ).pack(side="left", padx=5, pady=5)

        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)

        box.pack()

    def _test_patterns(self):
        """Test the regex patterns against the test path."""
        test_path = self.test_path_entry.get().strip()
        if not test_path:
            messagebox.showwarning(
                _("Empty Path"),
                _("Enter a path to test."),
                parent=self,
            )
            return
        self._schedule_live_update(immediate=True)

    def _clear_all(self):
        """Clear all pattern entries."""
        self.group_pattern_entry.delete(0, "end")
        self.day_pattern_entry.delete(0, "end")
        self.subject_pattern_entry.delete(0, "end")
        self.trial_pattern_entry.delete(0, "end")
        self.test_path_entry.delete(0, "end")
        default_preview_path = (
            self.sample_paths[0] if self.sample_paths else "/Control/Day01/Subject_S01.mp4"
        )
        self.test_path_entry.insert(0, default_preview_path)
        for key, var in self._test_result_vars.items():
            label_name = _field_labels().get(key, key)
            var.set(_("○ {label}: waiting").format(label=label_name))
        self._test_summary_var.set("")
        self._schedule_live_update(immediate=True)

    def validate(self):
        """Validate regex patterns before saving."""
        group_pattern = self.group_pattern_var.get().strip()
        day_pattern = self.day_pattern_var.get().strip()
        subject_pattern = self.subject_pattern_var.get().strip()
        trial_pattern = self.trial_pattern_var.get().strip()

        # Test each pattern for validity
        field_labels = _field_labels()
        for name, pattern in [
            (field_labels["group"], group_pattern),
            (field_labels["day"], day_pattern),
            (field_labels["subject"], subject_pattern),
            (field_labels[TRIAL_FIELD], trial_pattern),
        ]:
            if pattern:
                try:
                    re.compile(pattern)
                except re.error as e:
                    messagebox.showerror(
                        _("Invalid Regex"),
                        _("Invalid {label} pattern:\n{pattern}\n\nError: {error}").format(
                            label=name, pattern=pattern, error=e
                        ),
                        parent=self,
                    )
                    return False

        return True

    def apply(self):
        """Apply changes (called when OK is clicked)."""
        # The trial key is present only when there is a trial pattern: a project with no
        # trials never gets it, not even as None.
        self.result_patterns = with_trial_pattern(
            {
                "group_pattern": self.group_pattern_var.get().strip() or None,
                "day_pattern": self.day_pattern_var.get().strip() or None,
                "subject_pattern": self.subject_pattern_var.get().strip() or None,
            },
            self.trial_pattern_var.get(),
        )

        # Log if any custom patterns were set
        active_patterns = [k for k, v in self.result_patterns.items() if v]
        if active_patterns:
            log.info(
                "custom_regex.saved",
                patterns=active_patterns,
            )

    def get_result(self):
        """Get custom patterns (call after dialog closes)."""
        return self.result_patterns

    def _initialize_geometry(self):
        """
        Configure initial geometry with conservative height.

        Sets a fixed height to ensure buttons remain visible above taskbar.
        """
        if self._geometry_initialized or not self.winfo_exists():
            return

        try:
            self.resizable(True, True)
        except Exception:
            return

        self.update_idletasks()

        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()

        # Reserve space for taskbar and decorations
        usable_w = screen_w - 80
        usable_h = screen_h - 160

        # Target size: Reduced to fit 1080p screens with taskbar/scaling
        # Previous: 800x960 (too tall for 1080p)
        # New: 800x780 (fits comfortably with taskbar)
        target_width = 800
        target_height = 780

        # Don't exceed available space on smaller screens
        width = min(target_width, usable_w)
        height = min(target_height, usable_h)

        # Ensure absolute minimums
        width = max(width, 700)
        height = max(height, 580)

        # Set resizable bounds
        min_width = max(int(target_width * 0.85), 650)
        min_height = max(int(target_height * 0.75), 550)
        max_width = int(target_width * 1.25)
        max_height = min(int(target_height * 1.15), max(usable_h, height))

        # Center on screen, but shift UP to avoid taskbar
        x = max((screen_w - width) // 2, 0)
        y = max((screen_h - height - 100) // 2, 0)  # Shift 100px higher

        self.geometry(f"{int(width)}x{int(height)}+{int(x)}+{int(y)}")
        self.minsize(int(min_width), int(min_height))
        self.maxsize(int(max_width), int(max_height))

        self._geometry_initialized = True
        log.info(
            "custom_regex.geometry_initialized",
            size=f"{int(width)}x{int(height)}",
            screen=f"{screen_w}x{screen_h}",
            position=f"+{int(x)}+{int(y)}",
        )

    # ------------------------------------------------------------------
    # Live preview helpers

    def _on_pattern_change(self, *_args):
        self._schedule_live_update()

    def _schedule_live_update(self, *, immediate: bool = False):
        if self._live_update_job is not None:
            try:
                self.after_cancel(self._live_update_job)
            except Exception:
                log.debug("custom_regex.cancel_live_update.error", exc_info=True)
            self._live_update_job = None

        delay = 0 if immediate else 150
        self._live_update_job = self.after(delay, self._refresh_live_previews)

    def _refresh_live_previews(self):
        self._live_update_job = None
        compiled, errors = self._compile_patterns()
        self._compiled_patterns = compiled
        self._pattern_errors = errors

        self._render_test_feedback()
        self._update_live_preview()
        self._update_trial_hint()

    def _pattern_texts(self) -> dict[str, str]:
        return {
            "group": self.group_pattern_var.get(),
            "day": self.day_pattern_var.get(),
            "subject": self.subject_pattern_var.get(),
            "trial": self.trial_pattern_var.get(),
        }

    def _compile_patterns(self) -> tuple[dict[str, re.Pattern], dict[str, str]]:
        return compile_patterns(self._pattern_texts())

    def _render_test_feedback(self, preset_results: dict[str, str] | None = None):
        if preset_results is None:
            test_path = self.test_path_var.get().strip()
            results = self._evaluate_path(test_path)
        else:
            results = preset_results

        label_map = _field_labels()
        for key, label_name in label_map.items():
            value = results.get(key) or _("○ {label}: waiting").format(label=label_name)
            var = self._test_result_vars.get(key)
            if var is not None:
                var.set(value)

        summary_text = results.get("summary", "")
        self._test_summary_var.set(summary_text)

    def _evaluate_path(self, path: Path | str) -> dict[str, str]:
        return evaluate_path(
            path, self._pattern_texts(), self._compiled_patterns, self._pattern_errors
        )

    def _update_live_preview(self):
        for item in self.preview_tree.get_children():
            self.preview_tree.delete(item)

        if not self.sample_paths:
            self.preview_tree.insert(
                "",
                "end",
                values=(
                    _("Add videos in the previous step"),
                    "-",
                    "-",
                    "-",
                    "-",
                ),
            )
            return

        display_paths = self.sample_paths[:15]
        for path in display_paths:
            matches = self._match_path_all(path)
            for result in matches:
                self.preview_tree.insert(
                    "",
                    "end",
                    values=(
                        result["path"],
                        result["group"],
                        result["day"],
                        result["subject"],
                        result[TRIAL_FIELD],
                    ),
                )

        if len(self.sample_paths) > len(display_paths):
            remaining = len(self.sample_paths) - len(display_paths)
            self.preview_tree.insert(
                "",
                "end",
                values=(
                    _("… 1 additional path")
                    if remaining == 1
                    else _("… {count} additional paths").format(count=remaining),
                    "",
                    "",
                    "",
                    "",
                ),
            )

    def _update_trial_hint(self):
        """Tell the user, as they type, whether the trial pattern finds a trial in their videos."""
        self._trial_hint_var.set(
            trial_pattern_hint(
                self.trial_pattern_var.get(),
                self._pattern_errors.get(TRIAL_FIELD),
                self.sample_paths,
            )
        )

    def _match_path_all(self, path: Path | str) -> list[dict[str, str]]:
        """Match all occurrences of the patterns in the path.

        Returns a list of dictionaries, one per match found.
        If patterns match multiple times (e.g., G1_D1_S1--G1_D1_S2),
        returns multiple results.
        """
        return match_path_rows(path, self._compiled_patterns, self._pattern_errors)
