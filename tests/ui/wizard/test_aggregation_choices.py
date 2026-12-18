"""Tests for ui/wizard/aggregation_choices.py: the report aggregation choices (TASK-089 S2).

The widget is a thin view over ``analysis.aggregation_policy``: its defaults, its validation and
its serialisation are the policy's. These tests pin that the controls read back exactly what was
loaded, that "everything on" is the default, and that what the wizard stores is what the policy
persists (CONTRACTS §5.2).
"""

from __future__ import annotations

from tkinter import Frame

import pytest

from zebtrack.analysis.aggregation_policy import (
    AGGREGATION_LEVELS,
    ANIMAL_STATISTICS,
    GROUP_STATISTICS,
    ReportAggregation,
    default_report_aggregation,
    resolve_report_aggregation,
)
from zebtrack.ui.wizard.aggregation_choices import (
    AggregationChoicesFrame,
    _level_from_percent,
    _percent,
    aggregation_from_wizard_value,
    aggregation_to_wizard_value,
    animal_statistic_labels,
    choices_from_wizard_data,
    describe_aggregation,
    group_statistic_labels,
    level_labels,
)

DEFAULT_STORED = {
    "version": 1,
    "levels": {
        "raw": True,
        "per_animal_day": True,
        "group_day_trial": True,
        "group_day": True,
        "learning_curve": True,
        "wide": True,
    },
    "per_animal_statistic": "mean",
    "delta_last_first": True,
    "group_statistics": ["mean", "sd", "sem", "median", "iqr", "min", "max", "ci95", "n"],
    "ci_level": 0.95,
}

CUSTOM = ReportAggregation(
    enabled=True,
    levels=frozenset({"per_animal_day", "group_day"}),
    per_animal_statistic="best",
    delta_last_first=False,
    group_statistics=("mean", "sem", "n"),
    ci_level=0.99,
)


class TestLabels:
    def test_every_level_statistic_and_group_statistic_has_a_text_in_policy_order(self):
        assert list(level_labels()) == list(AGGREGATION_LEVELS)
        assert list(animal_statistic_labels()) == list(ANIMAL_STATISTICS)
        assert list(group_statistic_labels()) == list(GROUP_STATISTICS)

    def test_no_label_falls_back_to_its_token(self):
        for labels in (level_labels(), animal_statistic_labels(), group_statistic_labels()):
            assert all(text != token for token, text in labels.items())


class TestWizardValue:
    def test_the_default_is_the_contract_json_exactly(self):
        assert aggregation_to_wizard_value(default_report_aggregation()) == DEFAULT_STORED

    def test_what_is_stored_reads_back_unchanged(self):
        stored = aggregation_to_wizard_value(CUSTOM)

        assert aggregation_from_wizard_value(stored).model_copy(update={"enabled": True}) == CUSTOM

    def test_nothing_stored_means_everything_on(self):
        assert aggregation_from_wizard_value(None) == default_report_aggregation()

    @pytest.mark.parametrize("raw", ["mean", 3, ["raw"], {"version": 99, "levels": {"raw": False}}])
    def test_a_corrupt_or_foreign_value_means_everything_on(self, raw):
        assert aggregation_from_wizard_value(raw) == default_report_aggregation()

    def test_a_partial_value_keeps_what_it_states_and_defaults_the_rest(self):
        value = aggregation_from_wizard_value({"per_animal_statistic": "last"})

        assert value.per_animal_statistic == "last"
        assert value.levels == frozenset(AGGREGATION_LEVELS)

    def test_the_choices_come_from_the_wizards_data(self):
        assert choices_from_wizard_data(None) == default_report_aggregation()
        assert choices_from_wizard_data({}) == default_report_aggregation()
        stored = aggregation_to_wizard_value(CUSTOM)
        assert (
            choices_from_wizard_data({"report_aggregation": stored}).per_animal_statistic == "best"
        )

    def test_a_stored_value_resolves_like_a_project_would(self):
        stored = aggregation_to_wizard_value(CUSTOM)

        resolved = resolve_report_aggregation({"report_aggregation": stored})

        assert resolved.levels == CUSTOM.levels
        assert resolved.group_statistics == CUSTOM.group_statistics


class TestPercent:
    @pytest.mark.parametrize(
        ("level", "text"), [(0.9, "90 %"), (0.95, "95 %"), (0.99, "99 %"), (0.975, "97.5 %")]
    )
    def test_a_level_is_shown_as_a_percentage(self, level, text):
        assert _percent(level) == text

    @pytest.mark.parametrize(
        ("text", "level"), [("95 %", 0.95), ("97.5 %", 0.975), ("90", 0.9), (" 99% ", 0.99)]
    )
    def test_a_percentage_reads_back(self, text, level):
        assert _level_from_percent(text) == pytest.approx(level)

    @pytest.mark.parametrize("text", ["", "abc", "0", "100", "-5", "150 %"])
    def test_anything_else_is_none(self, text):
        assert _level_from_percent(text) is None


class TestDescribe:
    def test_the_default_lists_everything(self):
        assert describe_aggregation(default_report_aggregation()) == [
            "  \u2022 Levels: Raw (one row per video), Per animal \u00d7 day, "
            "Group \u00d7 day \u00d7 trial, "
            "Group \u00d7 day, Learning curve (by session), Wide table (one row per animal)",
            "  \u2022 Per-animal statistic: Mean of the trials",
            "  \u2022 Difference last \u2212 first trial: yes",
            "  \u2022 Group statistics: Mean, SD, SEM, Median, IQR, Min, Max, "
            "Confidence interval, n (animals)",
            "  \u2022 Confidence level: 95 %",
        ]

    def test_a_custom_choice_lists_only_what_was_chosen(self):
        assert describe_aggregation(CUSTOM) == [
            "  \u2022 Levels: Per animal \u00d7 day, Group \u00d7 day",
            "  \u2022 Per-animal statistic: Best trial",
            "  \u2022 Difference last \u2212 first trial: no",
            "  \u2022 Group statistics: Mean, SEM, n (animals)",
            "  \u2022 Confidence level: 99 %",
        ]

    def test_an_empty_choice_says_none(self):
        empty = default_report_aggregation().model_copy(
            update={"levels": frozenset(), "group_statistics": ()}
        )

        lines = describe_aggregation(empty)

        assert lines[0] == "  \u2022 Levels: none"
        assert lines[3] == "  \u2022 Group statistics: none"


@pytest.fixture
def frame(tkinter_root):
    parent = Frame(tkinter_root)
    widget = AggregationChoicesFrame(parent)
    yield widget
    parent.destroy()


@pytest.mark.gui
class TestWidget:
    def test_everything_is_on_by_default(self, frame):
        assert frame.get_aggregation() == default_report_aggregation().model_copy(
            update={"enabled": True}
        )
        assert all(var.get() for var in frame.level_vars.values())
        assert all(var.get() for var in frame.group_statistic_vars.values())
        assert frame.animal_statistic_var.get() == "Mean of the trials"
        assert frame.delta_var.get() is True
        assert frame.ci_var.get() == "95 %"

    def test_the_default_widget_stores_the_contract_json(self, frame):
        assert frame.to_wizard_value() == DEFAULT_STORED

    def test_unticking_a_level_drops_it(self, frame):
        frame.level_vars["wide"].set(False)

        assert "wide" not in frame.get_aggregation().levels
        assert frame.to_wizard_value()["levels"]["wide"] is False

    def test_the_statistic_is_the_one_the_combo_shows(self, frame):
        frame.animal_statistic_combo.set("Best trial")
        frame.animal_statistic_var.set("Best trial")

        assert frame.get_aggregation().per_animal_statistic == "best"

    def test_group_statistics_keep_the_policys_order_not_the_order_ticked(self, frame):
        for var in frame.group_statistic_vars.values():
            var.set(False)
        frame.group_statistic_vars["n"].set(True)
        frame.group_statistic_vars["mean"].set(True)

        assert frame.get_aggregation().group_statistics == ("mean", "n")

    def test_set_aggregation_loads_every_control_and_reads_back_the_same(self, frame):
        frame.set_aggregation(CUSTOM)

        assert frame.get_aggregation() == CUSTOM
        assert frame.animal_statistic_var.get() == "Best trial"
        assert frame.delta_var.get() is False
        assert frame.ci_var.get() == "99 %"

    def test_the_initial_choices_are_loaded_at_construction(self, tkinter_root):
        parent = Frame(tkinter_root)
        widget = AggregationChoicesFrame(parent, CUSTOM)

        assert widget.get_aggregation() == CUSTOM
        parent.destroy()

    def test_a_confidence_level_the_combo_does_not_offer_is_added_not_lost(self, frame):
        frame.set_aggregation(default_report_aggregation().model_copy(update={"ci_level": 0.975}))

        assert frame.ci_var.get() == "97.5 %"
        assert "97.5 %" in frame.ci_combo.cget("values")
        assert frame.get_aggregation().ci_level == pytest.approx(0.975)

    def test_an_unreadable_confidence_level_falls_back_to_the_default(self, frame):
        frame.ci_var.set("abc")

        assert frame.get_aggregation().ci_level == 0.95

    def test_restore_defaults_turns_everything_back_on(self, frame):
        frame.set_aggregation(CUSTOM)

        frame.restore_defaults()

        assert frame.get_aggregation() == default_report_aggregation().model_copy(
            update={"enabled": True}
        )

    def test_a_choice_with_a_level_is_valid(self, frame):
        assert frame.validate() == (True, "")

    def test_a_choice_with_no_level_is_refused(self, frame):
        for var in frame.level_vars.values():
            var.set(False)

        assert frame.validate() == (False, "Choose at least one aggregation level for the reports.")

    def test_no_group_statistic_is_allowed_but_warned_about(self, frame):
        for var in frame.group_statistic_vars.values():
            var.set(False)
        frame._refresh_warning()

        assert frame.validate() == (True, "")
        assert "group tables would be empty" in frame._warning_var.get()

    def test_no_level_is_warned_about_as_the_user_unticks(self, frame):
        for var in frame.level_vars.values():
            var.set(False)
        frame._refresh_warning()

        assert "no table" in frame._warning_var.get()

    def test_a_full_choice_shows_no_warning(self, frame):
        assert frame._warning_var.get() == ""
