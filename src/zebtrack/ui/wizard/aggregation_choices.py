"""The report aggregation choices of a project with trials (TASK-089, stage S2).

A project with trials must not count a trial as an animal, so its reports come at several
aggregation levels. Which ones, and with which statistics, is decided HERE, when the project
is created, and everything is on by default (CONTRACTS §5.2). The choices are stored by the
wizard as the dict ``aggregation_policy.set_report_aggregation`` writes
(``AGGREGATION_KEY`` in the wizard's data), and project creation copies them into
``project_data["report_aggregation"]`` only when the project declares trials.

This module holds

* :class:`AggregationChoicesFrame` — the widget (check buttons for the levels and the group
  statistics, a combo for the per-animal statistic and the confidence level, a toggle for
  the last − first difference);
* two pure converters between the widget's :class:`~zebtrack.analysis.aggregation_policy.
  ReportAggregation` and the wizard's stored dict, both going through the policy so nothing
  here re-derives its defaults or its validation;
* :func:`describe_aggregation`, the summary lines of the confirmation step.

The values the policy persists (``mean``, ``per_animal_day``, ``ci95`` …) are tokens and are
never translated; only the labels the user reads are.
"""

from __future__ import annotations

from collections.abc import Mapping
from tkinter import BooleanVar, Button, Checkbutton, Frame, Label, LabelFrame, StringVar, ttk
from typing import Any

import structlog

from zebtrack.analysis.aggregation_policy import (
    AGGREGATION_KEY,
    AGGREGATION_LEVELS,
    ANIMAL_STATISTICS,
    GROUP_STATISTICS,
    AggregationLevel,
    AnimalStatistic,
    GroupStatistic,
    ReportAggregation,
    default_report_aggregation,
    resolve_report_aggregation,
    set_report_aggregation,
)
from zebtrack.i18n import _

log = structlog.get_logger()

__all__ = [
    "CI_LEVEL_CHOICES",
    "AggregationChoicesFrame",
    "aggregation_from_wizard_value",
    "aggregation_to_wizard_value",
    "animal_statistic_labels",
    "choices_from_wizard_data",
    "describe_aggregation",
    "group_statistic_labels",
    "level_labels",
]

#: Confidence levels the combo offers; a loaded template may add its own.
CI_LEVEL_CHOICES: tuple[float, ...] = (0.90, 0.95, 0.99)


def level_labels() -> dict[AggregationLevel, str]:
    """What the user reads for each level, in the policy's order.

    A function, not a constant: ``_()`` resolves at call time. A level the policy gains
    that has no text yet shows its token instead of breaking the step.
    """
    texts: dict[str, str] = {
        "raw": _("Raw (one row per video)"),
        "per_animal_day": _("Per animal × day"),
        "group_day_trial": _("Group × day × trial"),
        "group_day": _("Group × day"),
        "learning_curve": _("Learning curve (by session)"),
        "wide": _("Wide table (one row per animal)"),
    }
    return {level: texts.get(level, level) for level in AGGREGATION_LEVELS}


def animal_statistic_labels() -> dict[AnimalStatistic, str]:
    """What the user reads for each per-animal statistic, in the policy's order."""
    texts: dict[str, str] = {
        "mean": _("Mean of the trials"),
        "median": _("Median of the trials"),
        "best": _("Best trial"),
        "first": _("First trial"),
        "last": _("Last trial"),
    }
    return {statistic: texts.get(statistic, statistic) for statistic in ANIMAL_STATISTICS}


def group_statistic_labels() -> dict[GroupStatistic, str]:
    """What the user reads for each group statistic, in the policy's order."""
    texts: dict[str, str] = {
        "mean": _("Mean"),
        "sd": _("SD"),
        "sem": _("SEM"),
        "median": _("Median"),
        "iqr": _("IQR"),
        "min": _("Min"),
        "max": _("Max"),
        "ci95": _("Confidence interval"),
        "n": _("n (animals)"),
    }
    return {statistic: texts.get(statistic, statistic) for statistic in GROUP_STATISTICS}


def aggregation_to_wizard_value(value: ReportAggregation) -> dict[str, Any]:
    """The dict the wizard stores (and a template saves): exactly what the policy persists."""
    scratch: dict[str, Any] = {}
    set_report_aggregation(scratch, value)
    stored: dict[str, Any] = scratch[AGGREGATION_KEY]
    return stored


def aggregation_from_wizard_value(raw: object) -> ReportAggregation:
    """The choices a stored value stands for.

    ``None`` or a corrupt value gives the defaults (everything on); the policy warns about
    a corrupt field and drops an unknown one, so a template written by another version
    never reaches the widget half-read.
    """
    if raw is None:
        return default_report_aggregation()
    return resolve_report_aggregation({AGGREGATION_KEY: raw})


def _percent(level: float) -> str:
    """``0.95 -> "95 %"``; keeps one decimal only when the level needs it (``0.975``)."""
    percent = round(level * 100, 1)
    return f"{percent:g} %"


def _level_from_percent(text: str) -> float | None:
    """Inverse of :func:`_percent`; ``None`` for anything that is not a percentage in (0, 100)."""
    try:
        percent = float(text.replace("%", "").strip())
    except ValueError:
        return None
    return percent / 100 if 0 < percent < 100 else None


def describe_aggregation(value: ReportAggregation) -> list[str]:
    """Summary lines for the confirmation step."""
    levels = level_labels()
    chosen_levels = [levels[level] for level in AGGREGATION_LEVELS if level in value.levels]
    statistics = group_statistic_labels()
    chosen_statistics = [statistics[s] for s in value.group_statistics]
    lines = [
        _("  • Levels: {levels}").format(levels=", ".join(chosen_levels) or _("none")),
        _("  • Per-animal statistic: {statistic}").format(
            statistic=animal_statistic_labels()[value.per_animal_statistic]
        ),
        _("  • Difference last − first trial: {state}").format(
            state=_("yes") if value.delta_last_first else _("no")
        ),
        _("  • Group statistics: {statistics}").format(
            statistics=", ".join(chosen_statistics) or _("none")
        ),
        _("  • Confidence level: {level}").format(level=_percent(value.ci_level)),
    ]
    return lines


class AggregationChoicesFrame(LabelFrame):
    """The aggregation choices as a widget. Every control starts on (the contract's default).

    ``get_aggregation`` reads the controls back into a :class:`ReportAggregation`;
    ``set_aggregation`` loads one (a template, or the user coming back to the step).
    """

    def __init__(
        self,
        parent: Frame | LabelFrame,
        initial: ReportAggregation | None = None,
        **kwargs: Any,
    ):
        kwargs.setdefault("text", _("Report aggregation"))
        kwargs.setdefault("padx", 10)
        kwargs.setdefault("pady", 6)
        super().__init__(parent, **kwargs)

        self.level_vars: dict[AggregationLevel, BooleanVar] = {}
        self.group_statistic_vars: dict[GroupStatistic, BooleanVar] = {}
        self.animal_statistic_var = StringVar()
        self.delta_var = BooleanVar(value=True)
        self.ci_var = StringVar()
        self._warning_var = StringVar(value="")

        self._animal_labels = animal_statistic_labels()
        self._build()
        self.set_aggregation(initial or default_report_aggregation())

    def _build(self) -> None:
        Label(
            self,
            text=_(
                "This project has trials. Choose which tables the reports include; the "
                "statistics count animals, never trials."
            ),
            fg="gray",
            justify="left",
            wraplength=640,
        ).pack(anchor="w", pady=(0, 4))

        levels_frame = Frame(self)
        levels_frame.pack(fill="x")
        Label(levels_frame, text=_("Levels:"), font=("TkDefaultFont", 9, "bold")).grid(
            row=0, column=0, sticky="w", columnspan=3
        )
        for index, (level, label) in enumerate(level_labels().items()):
            var = BooleanVar(value=True)
            self.level_vars[level] = var
            Checkbutton(
                levels_frame, text=label, variable=var, anchor="w", command=self._refresh_warning
            ).grid(row=1 + index // 3, column=index % 3, sticky="w", padx=(0, 12))

        animal_frame = Frame(self)
        animal_frame.pack(fill="x", pady=(6, 0))
        Label(
            animal_frame, text=_("Per-animal statistic:"), font=("TkDefaultFont", 9, "bold")
        ).pack(side="left")
        self.animal_statistic_combo = ttk.Combobox(
            animal_frame,
            textvariable=self.animal_statistic_var,
            values=list(self._animal_labels.values()),
            state="readonly",
            width=22,
        )
        self.animal_statistic_combo.pack(side="left", padx=(6, 12))
        Checkbutton(
            animal_frame, text=_("Difference last − first trial"), variable=self.delta_var
        ).pack(side="left")

        stats_frame = Frame(self)
        stats_frame.pack(fill="x", pady=(6, 0))
        Label(stats_frame, text=_("Group statistics:"), font=("TkDefaultFont", 9, "bold")).grid(
            row=0, column=0, sticky="w", columnspan=5
        )
        for index, (statistic, label) in enumerate(group_statistic_labels().items()):
            var = BooleanVar(value=True)
            self.group_statistic_vars[statistic] = var
            Checkbutton(
                stats_frame, text=label, variable=var, anchor="w", command=self._refresh_warning
            ).grid(row=1 + index // 5, column=index % 5, sticky="w", padx=(0, 12))

        footer = Frame(self)
        footer.pack(fill="x", pady=(6, 0))
        Label(footer, text=_("Confidence level:"), font=("TkDefaultFont", 9, "bold")).pack(
            side="left"
        )
        self.ci_combo = ttk.Combobox(
            footer,
            textvariable=self.ci_var,
            values=[_percent(level) for level in CI_LEVEL_CHOICES],
            state="readonly",
            width=8,
        )
        self.ci_combo.pack(side="left", padx=(6, 12))
        Button(footer, text=_("Restore defaults"), command=self.restore_defaults).pack(side="right")

        Label(
            self, textvariable=self._warning_var, fg="#9a6700", justify="left", wraplength=640
        ).pack(anchor="w", pady=(4, 0))

    # ------------------------------------------------------------------
    # Reading and loading the choices

    def get_aggregation(self) -> ReportAggregation:
        """The choices as the controls show them (``enabled`` is True: the widget is shown)."""
        animal_statistic = next(
            (
                token
                for token, label in self._animal_labels.items()
                if label == self.animal_statistic_var.get()
            ),
            default_report_aggregation().per_animal_statistic,
        )
        ci_level = _level_from_percent(self.ci_var.get())
        return ReportAggregation(
            enabled=True,
            levels=frozenset(level for level, var in self.level_vars.items() if var.get()),
            per_animal_statistic=animal_statistic,
            delta_last_first=bool(self.delta_var.get()),
            group_statistics=tuple(
                statistic for statistic, var in self.group_statistic_vars.items() if var.get()
            ),
            ci_level=ci_level if ci_level is not None else default_report_aggregation().ci_level,
        )

    def set_aggregation(self, value: ReportAggregation) -> None:
        """Load ``value`` into the controls."""
        for level, var in self.level_vars.items():
            var.set(level in value.levels)
        for statistic, var in self.group_statistic_vars.items():
            var.set(statistic in value.group_statistics)
        self.animal_statistic_var.set(self._animal_labels[value.per_animal_statistic])
        self.delta_var.set(value.delta_last_first)

        percent_labels = [_percent(level) for level in CI_LEVEL_CHOICES]
        current = _percent(value.ci_level)
        if current not in percent_labels:
            percent_labels = sorted({*percent_labels, current}, key=lambda t: float(t[:-2]))
        self.ci_combo.configure(values=percent_labels)
        self.ci_var.set(current)
        self._refresh_warning()

    def restore_defaults(self) -> None:
        """Everything on again."""
        self.set_aggregation(default_report_aggregation())

    def to_wizard_value(self) -> dict[str, Any]:
        """What the wizard stores for these choices."""
        return aggregation_to_wizard_value(self.get_aggregation())

    # ------------------------------------------------------------------
    # Validation

    def validate(self) -> tuple[bool, str]:
        """A report with no level at all has nothing to show: the user must pick one."""
        if not any(var.get() for var in self.level_vars.values()):
            return (False, _("Choose at least one aggregation level for the reports."))
        return (True, "")

    def _refresh_warning(self) -> None:
        """Say, as the user ticks, what an empty choice would leave out."""
        warnings: list[str] = []
        if not any(var.get() for var in self.level_vars.values()):
            warnings.append(_("⚠ No level chosen: the reports would have no table."))
        if not any(var.get() for var in self.group_statistic_vars.values()):
            warnings.append(_("⚠ No group statistic chosen: the group tables would be empty."))
        self._warning_var.set("\n".join(warnings))


def choices_from_wizard_data(wizard_data: Mapping[str, Any] | None) -> ReportAggregation:
    """The choices the wizard's data holds (a loaded template, or an earlier visit)."""
    return aggregation_from_wizard_value((wizard_data or {}).get(AGGREGATION_KEY))
