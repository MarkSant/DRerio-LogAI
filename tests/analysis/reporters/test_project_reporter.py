"""Unit tests for ``zebtrack.analysis.reporters.project_reporter``.

Covers the project-level (aggregated) Word report and the multi-aquarium report
fan-out. ``export_project_report`` is exercised with a small aggregated frame
whose only metric is *not* in the boxplot list, so the matplotlib rendering path
is skipped (keeping the test fast and headless-safe). The generated ``.docx`` is
reopened with ``python-docx`` to assert the expected sections are present.

For ``export_multi_aquarium_reports`` the guard/skip branches are pinned (they
require no heavy ReporterContext).
"""

from __future__ import annotations

import pandas as pd
import pytest
from docx import Document

from zebtrack.analysis.reporters.project_reporter import (
    export_multi_aquarium_reports,
    export_project_report,
)


def _doc_text(path) -> str:
    doc = Document(str(path))
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            parts.extend(cell.text for cell in row.cells)
    return "\n".join(parts)


@pytest.fixture
def aggregated_df():
    # ``video_duration_s`` is a descriptive metric but NOT in the boxplot list,
    # so no matplotlib figures are generated.
    return pd.DataFrame(
        {
            "group_id": ["Control", "Control", "Treatment"],
            "video_duration_s": [120.0, 130.0, 110.0],
        }
    )


class TestExportProjectReport:
    def test_creates_docx_with_heading(self, aggregated_df, tmp_path):
        out = tmp_path / "project_report"
        export_project_report(aggregated_df, out)
        docx_path = tmp_path / "project_report.docx"
        assert docx_path.exists()
        assert "Aggregated Project Report" in _doc_text(docx_path)

    def test_descriptive_stats_section_present(self, aggregated_df, tmp_path):
        out = tmp_path / "r"
        export_project_report(aggregated_df, out)
        assert "Descriptive Statistics by Group" in _doc_text(tmp_path / "r.docx")

    def test_roi_color_legend_when_provided(self, aggregated_df, tmp_path):
        out = tmp_path / "r"
        export_project_report(aggregated_df, out, roi_colors={"Center": (255, 0, 0)})
        text = _doc_text(tmp_path / "r.docx")
        assert "ROI Color Legend" in text
        assert "Center" in text

    def test_detection_parameters_when_provided(self, aggregated_df, tmp_path):
        out = tmp_path / "r"
        export_project_report(aggregated_df, out, detector_params={"track_threshold": 0.25})
        assert "Detection Parameters" in _doc_text(tmp_path / "r.docx")

    def test_no_metrics_available_message(self, tmp_path):
        df = pd.DataFrame({"group_id": ["A", "B"]})  # no recognised metrics
        out = tmp_path / "r"
        export_project_report(df, out)
        assert "No metrics available" in _doc_text(tmp_path / "r.docx")

    def test_experiment_notes_section_when_provided(self, aggregated_df, tmp_path):
        notes = pd.DataFrame(
            [
                {
                    "day": "Dia_1",
                    "group": "Control",
                    "scope": "block",
                    "subject": "",
                    "note": "light flickered",
                    "updated_at": "2026-10-22T14:30:05",
                },
                {
                    "day": "Dia_1",
                    "group": "Control",
                    "scope": "subject",
                    "subject": "3",
                    "note": "jumped out",
                    "updated_at": "",
                },
            ]
        )
        out = tmp_path / "r"

        export_project_report(aggregated_df, out, experiment_notes=notes)

        doc = Document(str(tmp_path / "r.docx"))
        assert "Experiment Notes" in [p.text for p in doc.paragraphs]
        rows = [[cell.text for cell in row.cells] for row in doc.tables[-1].rows]
        assert rows == [
            ["Day", "Group", "Subject", "Note", "Last edited"],
            ["Dia_1", "Control", "(block)", "light flickered", "2026-10-22T14:30:05"],
            ["Dia_1", "Control", "3", "jumped out", "-"],
        ]

    @pytest.mark.parametrize("notes", [None, pd.DataFrame()])
    def test_no_experiment_notes_section_without_notes(self, aggregated_df, tmp_path, notes):
        out = tmp_path / "r"
        export_project_report(aggregated_df, out, experiment_notes=notes)
        assert "Experiment Notes" not in _doc_text(tmp_path / "r.docx")


class TestExportMultiAquariumReports:
    def test_none_result_is_skipped(self, tmp_path):
        result = export_multi_aquarium_reports(
            results_by_aquarium={0: None},
            output_dirs_by_aquarium={0: tmp_path},
            base_name="clip",
        )
        assert result == {}

    def test_missing_output_dir_is_skipped(self, tmp_path):
        result = export_multi_aquarium_reports(
            results_by_aquarium={0: object()},  # truthy result...
            output_dirs_by_aquarium={},  # ...but no output dir → skip
            base_name="clip",
        )
        assert result == {}


def test_caveats_are_written_into_the_document(tmp_path):
    """A caveat goes INSIDE the report: whoever reads it months later never saw
    the dialog (the same rule as the heterogeneous-duration caveat)."""
    out = tmp_path / "report"
    export_project_report(
        pd.DataFrame({"group_id": ["A"], "total_distance_cm": [1.0]}),
        out,
        caveats=["Distances of V1 are in pixels."],
    )

    assert "Distances of V1 are in pixels." in _doc_text(tmp_path / "report.docx")


def _trials_frame() -> pd.DataFrame:
    """Two animals x three trials: video durations 10/20/30 (animal 1), 40/50/60 (2)."""
    return pd.DataFrame(
        {
            "group_id": ["Control"] * 6,
            "subject": [1, 1, 1, 2, 2, 2],
            "day": [1] * 6,
            "trial": [1, 2, 3, 1, 2, 3],
            "video_duration_s": [10.0, 20.0, 30.0, 40.0, 50.0, 60.0],
        }
    )


def _by_group_row(path) -> list[str]:
    """The data row of the "Statistics for Video Duration (s)" table."""
    table = Document(str(path)).tables[0]
    assert [c.text for c in table.rows[0].cells] == ["Group", "Mean", "Std", "Count"]
    return [c.text for c in table.rows[1].cells]


def test_with_trials_the_group_statistics_count_animals(tmp_path):
    """TASK-089: three trials of an animal enter "by group" once, as their mean.

    Animal means 20 and 50: mean 35, SD 21.21, Count 2. Counting the six trials
    would give mean 35, SD 18.71 and Count 6.
    """
    from zebtrack.analysis.aggregation_policy import resolve_report_aggregation
    from zebtrack.analysis.reporters.trial_aggregates import compute_trial_aggregates

    frame = _trials_frame()
    aggregation = resolve_report_aggregation({"trials_per_day": 3})
    out = tmp_path / "trials"
    export_project_report(
        frame,
        out,
        trial_aggregates=compute_trial_aggregates(frame, aggregation),
        aggregation=aggregation,
    )
    path = tmp_path / "trials.docx"
    assert _by_group_row(path) == ["Control", "35.00", "21.21", "2.00"]
    text = _doc_text(path)
    assert "'Count' is a number of animals" in text
    assert "Trials: aggregation levels" in text


def test_without_trials_every_row_is_counted_as_before(tmp_path):
    """No aggregates (a project without trials): the table is today's, row by row."""
    export_project_report(_trials_frame(), tmp_path / "plain")
    path = tmp_path / "plain.docx"
    assert _by_group_row(path) == ["Control", "35.00", "18.71", "6.00"]
    text = _doc_text(path)
    assert "number of animals" not in text
    assert "Trials: aggregation levels" not in text


def test_with_trials_but_no_levels_the_group_statistics_still_count_animals(tmp_path):
    """The levels failed (``trial_aggregates=None``): the collapse does not need them."""
    from zebtrack.analysis.aggregation_policy import resolve_report_aggregation

    aggregation = resolve_report_aggregation({"trials_per_day": 3})
    export_project_report(_trials_frame(), tmp_path / "nolevels", aggregation=aggregation)
    path = tmp_path / "nolevels.docx"
    assert _by_group_row(path) == ["Control", "35.00", "21.21", "2.00"]
    text = _doc_text(path)
    assert "'Count' is a number of animals" in text
    assert "Trials: aggregation levels" not in text


def test_when_even_the_collapse_fails_the_document_says_count_is_recordings(tmp_path, monkeypatch):
    from zebtrack.analysis.aggregation_policy import resolve_report_aggregation
    from zebtrack.analysis.reporters import trial_aggregates

    def _boom(*_args, **_kwargs):
        raise ValueError("synthetic")

    monkeypatch.setattr(trial_aggregates, "collapse_trials", _boom)
    aggregation = resolve_report_aggregation({"trials_per_day": 3})
    export_project_report(_trials_frame(), tmp_path / "rows", aggregation=aggregation)
    path = tmp_path / "rows.docx"
    assert _by_group_row(path) == ["Control", "35.00", "18.71", "6.00"]
    text = _doc_text(path)
    assert "counts recordings (videos), not animals" in text
    assert "'Count' is a number of animals" not in text
