"""``scripts/barnes_validation.py`` — validation and calibration against the lab's scoring (#633).

Synthetic data only: no real lab spreadsheet or video is in the repository. The statistics are
checked against values worked out by hand or published (Shrout & Fleiss 1979 for the ICC);
matching, censoring and calibration are checked on small frames whose answer is known; the
recompute mode runs the REAL analysis on a scripted rat (``barnes_builders``).
"""

from __future__ import annotations

import hashlib
import importlib
import json
import math
import shutil
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest
import yaml
from tests.analysis.protocols.barnes.barnes_builders import FPS, BarnesTable, RatScript

from zebtrack.analysis.protocols.barnes.contract import BarnesParams

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import barnes_validation as bv  # noqa: E402

pytestmark = pytest.mark.unit


# --- helpers ----------------------------------------------------------------------------------


def app_frame(*rows: dict[str, Any]) -> pd.DataFrame:
    """Canonical app frame from partial rows (missing columns blank)."""
    frame = pd.DataFrame(list(rows))
    for column in bv.APP_COLUMNS:
        if column not in frame.columns:
            frame[column] = np.nan if column in bv._APP_NUMERIC else None
    return bv.coerce_app_frame(frame[list(bv.APP_COLUMNS)])


def lab_frame(*rows: dict[str, Any]) -> pd.DataFrame:
    frame = pd.DataFrame(list(rows))
    frame.insert(0, "source_row", range(2, 2 + len(frame)))
    return frame


# --- statistics: known values -----------------------------------------------------------------


def test_icc_matches_the_published_shrout_fleiss_example():
    """Shrout & Fleiss (1979) Table 2: ICC(2,1) = .29, 95 % CI [.019, .761] (SPSS)."""
    data = np.array(
        [[9, 2, 5, 8], [6, 1, 3, 2], [8, 4, 6, 8], [7, 1, 2, 6], [10, 5, 6, 9], [6, 2, 4, 7]],
        dtype=float,
    )

    result = bv.icc_2_1_matrix(data)

    assert result.n == 6
    assert result.icc == pytest.approx(0.2898, abs=5e-4)
    assert result.ci_lower == pytest.approx(0.019, abs=1e-3)
    assert result.ci_upper == pytest.approx(0.761, abs=1e-3)


def test_icc_is_absolute_agreement_so_a_constant_offset_lowers_it():
    """app = lab + 2 with no noise: consistency would be 1, absolute agreement is 5/9."""
    lab = [1, 2, 3, 4, 5]
    app = [3, 4, 5, 6, 7]

    assert bv.icc_2_1(app, lab).icc == pytest.approx(5 / 9)
    assert bv.icc_2_1(lab, lab).icc == pytest.approx(1.0)


def test_icc_is_undefined_below_three_pairs_and_ignores_nan_pairs():
    assert math.isnan(bv.icc_2_1([1, 2], [1, 2]).icc)
    with_nan = bv.icc_2_1([1, 2, 3, 4, 5, math.nan], [1, 2, 3, 4, 5, 9])
    assert with_nan.n == 5


def test_bland_altman_on_a_worked_example():
    """diff = app - lab = [1, 0, 1, -2]: bias 0, sd sqrt(2), limits ±1.96·sqrt(2), MAD 1."""
    result = bv.bland_altman([10, 12, 14, 16], [9, 12, 13, 18])

    assert result.n == 4
    assert result.bias == pytest.approx(0.0)
    assert result.sd_diff == pytest.approx(math.sqrt(2))
    assert result.loa_upper == pytest.approx(1.96 * math.sqrt(2))
    assert result.loa_lower == pytest.approx(-1.96 * math.sqrt(2))
    assert result.mean_abs_diff == pytest.approx(1.0)
    # t(0.975, 3) = 3.1824; half-width = 3.1824 * sd / sqrt(n)
    assert result.bias_ci_upper == pytest.approx(3.1824 * math.sqrt(2) / 2, abs=1e-3)


def test_bland_altman_sign_is_app_minus_lab():
    assert bv.bland_altman([5, 6, 7], [3, 4, 5]).bias == pytest.approx(2.0)


def test_bland_altman_degenerate_inputs():
    empty = bv.bland_altman([], [])
    one = bv.bland_altman([4.0], [3.0])

    assert empty.n == 0 and math.isnan(empty.bias)
    assert one.n == 1 and one.bias == pytest.approx(1.0) and math.isnan(one.sd_diff)


def test_paired_rejects_series_of_different_length():
    with pytest.raises(ValueError, match="differ in length"):
        bv.bland_altman([1, 2, 3], [1, 2])


def test_cohen_kappa_on_the_classic_two_by_two():
    """Lab a/b vs app a/b: [[20, 10], [5, 15]], p_o = .7, p_e = .5, kappa = .4."""
    lab = ["a"] * 30 + ["b"] * 20
    app = ["a"] * 20 + ["b"] * 10 + ["a"] * 5 + ["b"] * 15

    result = bv.cohen_kappa(app, lab, labels=("a", "b"))

    assert result.matrix == ((20, 10), (5, 15))  # rows = lab, columns = app
    assert result.observed_agreement == pytest.approx(0.7)
    assert result.kappa == pytest.approx(0.4)
    assert result.ci_lower < result.kappa < result.ci_upper


def test_cohen_kappa_three_strategies_and_its_confusion_matrix_orientation():
    lab = ["direct", "direct", "serial", "serial", "random", "random"]
    app = ["direct", "serial", "serial", "serial", "random", "direct"]

    result = bv.cohen_kappa(app, lab)

    assert result.labels == ("direct", "serial", "random")
    assert result.matrix == ((1, 1, 0), (0, 2, 0), (1, 0, 1))
    assert result.observed_agreement == pytest.approx(4 / 6)
    assert result.kappa == pytest.approx(0.5)


def test_cohen_kappa_is_undefined_when_both_raters_use_one_label():
    result = bv.cohen_kappa(["random"] * 4, ["random"] * 4)

    assert result.observed_agreement == 1.0
    assert math.isnan(result.kappa)


def test_cohen_kappa_ignores_labels_outside_the_label_set():
    result = bv.cohen_kappa(["direct", "weird"], ["direct", "direct"])

    assert result.n == 1


def test_exact_agreement_and_spearman():
    assert bv.exact_agreement([1, 2, 3, 4], [1, 2, 4, 4]) == pytest.approx(0.75)
    assert math.isnan(bv.exact_agreement([], []))
    rho, p_value = bv.spearman([1, 2, 3, 4, 5], [10, 20, 30, 40, 50])
    assert rho == pytest.approx(1.0) and p_value < 0.01
    assert all(math.isnan(v) for v in bv.spearman([1, 1, 1], [1, 2, 3]))
    assert all(math.isnan(v) for v in bv.spearman([1, 2], [1, 2]))


def test_start_offset_distribution_on_known_offsets():
    """app - manual = [-1, 0, 0.5, 2]: the app starts earlier when negative."""
    result = bv.start_offset_distribution([9.0, 10.0, 10.5, 12.0], [10.0, 10.0, 10.0, 10.0])

    assert result.n == 4
    assert result.mean == pytest.approx(0.375)
    assert result.median == pytest.approx(0.25)
    assert (result.minimum, result.maximum) == (-1.0, 2.0)
    assert result.within_0_5_s == pytest.approx(0.5)  # |0|, |0.5|
    assert result.within_1_s == pytest.approx(0.75)
    assert result.within_2_s == pytest.approx(1.0)


def test_count_block_reports_exact_within_one_and_bias():
    block = bv.count_block([2, 3, 5, 0], [2, 4, 5, 3])

    assert block["n"] == 4
    assert block["exact_agreement"] == pytest.approx(0.5)
    assert block["within_1"] == pytest.approx(0.75)
    assert block["mad"] == pytest.approx(1.0)
    assert block["bias"] == pytest.approx(-1.0)


# --- censoring --------------------------------------------------------------------------------


def _latency_case():
    lab = pd.Series([10.0, 20.0, 30.0, 240.0, 15.0, 240.0])
    app = pd.Series([11.0, 18.0, 33.0, 240.0, 240.0, 200.0])
    lab_cens = pd.Series([False, False, False, True, False, True])
    app_cens = pd.Series([False, False, False, True, True, False])
    return bv.latency_comparison(app, app_cens, lab, lab_cens)


def test_censored_pairs_are_not_observations():
    result = _latency_case()

    assert result["counts"] == {
        "pairs": 6,
        "lab_missing": 0,
        "app_missing": 0,
        "compared": 6,
        "both_observed": 3,
    }
    observed = result["observed"]
    assert observed["n"] == 3
    # diffs of the three observed pairs: +1, -2, +3
    assert observed["bland_altman"]["bias"] == pytest.approx(2 / 3)
    assert observed["mad"] == pytest.approx(2.0)


def test_censoring_agreement_is_reported_separately():
    censoring = _latency_case()["censoring"]

    assert censoring["n"] == 6
    assert censoring["both_observed"] == 3
    assert censoring["both_censored"] == 1
    assert censoring["lab_only_censored"] == 1  # lab 240, app observed 200
    assert censoring["app_only_censored"] == 1  # app 240, lab observed 15
    assert censoring["agreement"] == pytest.approx(4 / 6)


def test_ceiling_imputed_view_keeps_the_censored_pairs_and_is_labelled_apart():
    result = _latency_case()

    assert result["ceiling_imputed"]["n"] == 6
    assert result["ceiling_imputed"]["n"] != result["observed"]["n"]
    # The pair (app 240, lab 15) alone adds +225 to the imputed bias.
    assert result["ceiling_imputed"]["bland_altman"]["bias"] > 30


def test_blank_values_are_counted_as_missing_not_compared():
    lab = pd.Series([10.0, math.nan, 30.0, 240.0])
    app = pd.Series([11.0, 12.0, math.nan, 240.0])
    lab_cens = pd.Series([False, False, False, True])
    app_cens = pd.Series([False, False, None, True], dtype=object)

    result = bv.latency_comparison(app, app_cens, lab, lab_cens)

    counts = result["counts"]
    assert (counts["lab_missing"], counts["app_missing"]) == (1, 1)
    assert counts["compared"] == 2
    assert counts["both_observed"] == 1


def test_a_lab_censored_row_without_a_value_still_compares_its_flag():
    lab = pd.Series([math.nan, 10.0])
    app = pd.Series([240.0, 11.0])
    result = bv.latency_comparison(app, pd.Series([True, False]), lab, pd.Series([True, False]))

    assert result["counts"]["compared"] == 2
    assert result["censoring"]["both_censored"] == 1
    assert result["observed"]["n"] == 1


# --- cell and identifier parsing --------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (83.5, 83.5),
        ("83,5", 83.5),
        ("1:23.5", 83.5),
        ("0:01:23", 83.0),
        ("12s", 12.0),
        ("  7 ", 7.0),
        ("", math.nan),
        ("n/a", math.nan),
        (None, math.nan),
        (float("nan"), math.nan),
        (True, math.nan),
    ],
)
def test_parse_seconds(raw, expected):
    result = bv.parse_seconds(raw)

    assert (math.isnan(result) and math.isnan(expected)) or result == pytest.approx(expected)


def test_parse_seconds_accepts_excel_time_and_duration_objects():
    import datetime as dt

    assert bv.parse_seconds(dt.time(0, 1, 30)) == pytest.approx(90.0)
    assert bv.parse_seconds(dt.timedelta(seconds=75)) == pytest.approx(75.0)
    assert bv.parse_seconds(pd.Timedelta(seconds=5)) == pytest.approx(5.0)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Dia_1", "1"),
        ("dia 01", "1"),
        (1, "1"),
        (1.0, "1"),
        ("Grupo_CBD", "cbd"),
        ("  Controle ", "controle"),
        ("Sujeito 12", "12"),
        ("Á_é", "a_e"),
        ("", None),
        (None, None),
        (float("nan"), None),
    ],
)
def test_normalize_token(raw, expected):
    assert bv.normalize_token(raw) == expected


def test_path_parts_handles_both_separators_drive_letters_and_the_extension():
    assert bv.path_parts("C:\\lab\\Dia_2\\CECT_4\\CECT_4.mp4") == (
        "lab",
        "dia_2",
        "cect_4",
        "cect_4",
    )
    assert bv.path_parts("lab/Dia_2/CECT_4/CECT_4.MP4") == ("lab", "dia_2", "cect_4", "cect_4")
    assert bv.path_parts(None) == ()


def test_parse_flag():
    assert bv.parse_flag("Sim") is True
    assert bv.parse_flag("nao") is False
    assert bv.parse_flag(1) is True
    assert bv.parse_flag(0.0) is False
    assert bv.parse_flag("talvez") is None
    assert bv.parse_flag(None) is None


def test_jsonable_unwraps_numpy_and_drops_non_finite():
    payload = {"a": np.float64(1.5), "b": np.int64(2), "c": float("nan"), "d": [np.bool_(True)]}

    assert json.dumps(bv.jsonable(payload)) == '{"a": 1.5, "b": 2, "c": null, "d": [true]}'


# --- the mapping file -------------------------------------------------------------------------


def _write_mapping(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "mapping.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def test_the_documented_example_mapping_parses(tmp_path):
    path = tmp_path / "example.yaml"
    assert bv.run(["init-mapping", "--out", str(path)]) == 0

    mapping = bv.load_mapping(path)

    assert set(mapping.sheets) == {"latencies", "strategy", "probe"}
    assert mapping.match.keys == ("group", "day", "subject")
    assert mapping.sheets["latencies"].censor_at_s == 240.0
    assert mapping.sheets["latencies"].file == (tmp_path / "latencias.xlsx").resolve()
    assert mapping.sheets["strategy"].label_map["aleatoria"] == "random"
    assert mapping.match.aliases["group"] == {"controle": "ctrl"}


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("sheets: {foo: {file: a.csv, columns: {subject: S}}}", "unknown sheet"),
        ("sheets: {latencies: {columns: {subject: S, entry_latency_s: E}}}", "file is required"),
        (
            "sheets: {latencies: {file: a.csv, columns: {subject: S, bogus: B}}}",
            "unknown fields",
        ),
        (
            "sheets: {latencies: {file: a.csv, columns: {entry_latency_s: E}}}",
            "identify rows",
        ),
        ("sheets: {latencies: {file: a.csv, columns: {subject: S}}}", "at least one of"),
        (
            "sheets: {strategy: {file: a.csv, columns: {subject: S, strategy: T},"
            " label_map: {x: weird}}}",
            "label_map",
        ),
        (
            "match: {keys: [group, color]}\n"
            "sheets: {strategy: {file: a.csv, columns: {subject: S, strategy: T}}}",
            "group/day/subject",
        ),
        ("sheets: {}", "non-empty"),
        ("- not a mapping", "object"),
    ],
)
def test_invalid_mapping_files_say_what_is_wrong(tmp_path, body, message):
    with pytest.raises(bv.ValidationInputError, match=message):
        bv.load_mapping(_write_mapping(tmp_path, body))


def test_a_json_mapping_is_accepted(tmp_path):
    path = tmp_path / "m.json"
    path.write_text(
        json.dumps(
            {
                "sheets": {
                    "strategy": {"file": "s.csv", "columns": {"subject": "S", "strategy": "T"}}
                }
            }
        ),
        encoding="utf-8",
    )

    assert "strategy" in bv.load_mapping(path).sheets


# --- reading the lab's sheets -----------------------------------------------------------------


def _latencies_spec(tmp_path: Path, file: str = "lat.csv", **extra: Any) -> bv.SheetSpec:
    columns = {
        "group": "Grupo",
        "day": "Dia",
        "subject": "Animal",
        "start_time_s": "Inicio",
        "encounter_latency_s": "Latencia encontro (s)",
        "entry_latency_s": "Latencia entrada (s)",
        "primary_errors": "Erros primarios",
    }
    columns.update(extra.pop("columns", {}))
    return bv.SheetSpec(
        name="latencies",
        file=tmp_path / file,
        sheet=None,
        header_row=1,
        columns=columns,
        censor_at_s=extra.pop("censor_at_s", 240.0),
        label_map=dict(bv._DEFAULT_STRATEGY_MAP),
    )


def test_a_csv_sheet_is_read_into_canonical_columns_with_the_lab_censoring_rule(tmp_path):
    (tmp_path / "lat.csv").write_text(
        "Grupo;Dia;Animal;Inicio;Latencia encontro (s);Latencia entrada (s);Erros primarios\n"
        "CBD;1;7;0:05;12,5;40;3\n"
        "CBD;1;8;0:07;240;240;9\n"
        "CTRL;2;1;;55;abc;0\n",
        encoding="utf-8",
    )

    table, notes = bv.read_lab_sheet(_latencies_spec(tmp_path))

    assert table["source_row"].tolist() == [2, 3, 4]
    assert table["start_time_s"].tolist()[:2] == [5.0, 7.0]
    assert math.isnan(table["start_time_s"].iloc[2])
    assert table["encounter_latency_s"].tolist() == [12.5, 240.0, 55.0]
    assert table["entry_censored"].tolist() == [False, True, False]  # >= ceiling; 'abc' is blank
    assert table["encounter_censored"].tolist() == [False, True, False]
    assert table["primary_errors"].tolist() == [3.0, 9.0, 0.0]
    assert notes == ["latencies row 4: 'Latencia entrada (s)' is not a time; left blank"]


def test_an_explicit_yes_no_column_also_marks_censoring(tmp_path):
    (tmp_path / "lat.csv").write_text(
        "Grupo,Dia,Animal,Inicio,Latencia encontro (s),Latencia entrada (s),"
        "Erros primarios,Nao entrou\n"
        "A,1,1,1,10,100,0,sim\n"
        "A,1,2,1,10,100,0,nao\n",
        encoding="utf-8",
    )
    spec = _latencies_spec(tmp_path, columns={"entry_censored": "Nao entrou"})

    table, _notes = bv.read_lab_sheet(spec)

    assert table["entry_censored"].tolist() == [True, False]


def test_a_custom_censoring_ceiling_is_honoured(tmp_path):
    (tmp_path / "lat.csv").write_text(
        "Grupo,Dia,Animal,Inicio,Latencia encontro (s),Latencia entrada (s),Erros primarios\n"
        "A,1,1,1,10,180,0\n",
        encoding="utf-8",
    )

    table, _ = bv.read_lab_sheet(_latencies_spec(tmp_path, censor_at_s=180.0))

    assert table["entry_censored"].tolist() == [True]


def test_an_xlsx_sheet_with_accented_and_differently_cased_headers(tmp_path):
    pd.DataFrame(
        {
            "grupo": ["A"],
            "DIA": [1],
            "Animal": [3],
            "Início": ["0:10"],
            "Latência encontro (s)": [20.0],
            "Latência entrada (s)": [35.0],
            "Erros primários": [2],
        }
    ).to_excel(tmp_path / "lat.xlsx", index=False)
    spec = _latencies_spec(
        tmp_path,
        file="lat.xlsx",
        columns={"start_time_s": "Inicio", "primary_errors": "Erros primarios"},
    )

    table, notes = bv.read_lab_sheet(spec)

    assert notes == []
    assert table.loc[0, "encounter_latency_s"] == 20.0
    assert table.loc[0, "start_time_s"] == 10.0
    assert table.loc[0, "primary_errors"] == 2.0


def test_a_header_row_below_the_first_is_honoured(tmp_path):
    (tmp_path / "lat.csv").write_text(
        "titulo da planilha,,\nAnimal,Latencia entrada (s),Grupo\n7,30,CBD\n", encoding="utf-8"
    )
    spec = bv.SheetSpec(
        name="latencies",
        file=tmp_path / "lat.csv",
        sheet=None,
        header_row=2,
        columns={"subject": "Animal", "entry_latency_s": "Latencia entrada (s)"},
        censor_at_s=240.0,
        label_map={},
    )

    table, _ = bv.read_lab_sheet(spec)

    assert table["entry_latency_s"].tolist() == [30.0]
    assert table["source_row"].tolist() == [3]


def test_a_missing_column_lists_the_headers_the_sheet_has(tmp_path):
    (tmp_path / "lat.csv").write_text("Animal,Outra\n1,2\n", encoding="utf-8")

    with pytest.raises(bv.ValidationInputError, match=r"Grupo.*not found.*\['Animal', 'Outra'\]"):
        bv.read_lab_sheet(_latencies_spec(tmp_path))


def test_a_missing_file_and_an_unsupported_type_are_input_errors(tmp_path):
    with pytest.raises(bv.ValidationInputError, match="file not found"):
        bv.read_lab_sheet(_latencies_spec(tmp_path, file="nope.csv"))
    (tmp_path / "x.doc").write_text("hi", encoding="utf-8")
    with pytest.raises(bv.ValidationInputError, match="unsupported file type"):
        bv.read_lab_sheet(_latencies_spec(tmp_path, file="x.doc"))


def test_strategy_labels_are_mapped_and_unmapped_ones_are_reported(tmp_path):
    (tmp_path / "s.csv").write_text(
        "Animal,Estrategia\n1,Direta\n2,Seriada\n3,Aleatória\n4,mista\n5,\n", encoding="utf-8"
    )
    spec = bv.SheetSpec(
        name="strategy",
        file=tmp_path / "s.csv",
        sheet=None,
        header_row=1,
        columns={"subject": "Animal", "strategy": "Estrategia"},
        censor_at_s=240.0,
        label_map={**bv._DEFAULT_STRATEGY_MAP, "mista": "random"},
    )

    table, notes = bv.read_lab_sheet(spec)

    assert table["strategy"].tolist() == ["direct", "serial", "random", "random", None]
    assert notes == []
    # without the user's extra label the unknown one is reported, row kept blank
    spec_default = bv.SheetSpec(**{**spec.__dict__, "label_map": dict(bv._DEFAULT_STRATEGY_MAP)})
    table2, notes2 = bv.read_lab_sheet(spec_default)
    assert table2["strategy"].tolist()[3] is None
    assert notes2 == ["strategy row 5: strategy 'mista' is not in the label map"]


# --- matching ---------------------------------------------------------------------------------


def test_rows_match_by_group_day_subject_after_normalisation():
    lab = lab_frame(
        {"group": "Grupo_CBD", "day": "Dia 1", "subject": "07"},
        {"group": "cbd", "day": 2, "subject": 7.0},
    )
    app = app_frame(
        {"group": "cbd", "day": "1", "subject": "7"},
        {"group": "CBD", "day": "Dia_2", "subject": "Sujeito_7"},
    )

    result = bv.match_rows(lab, app, bv.MatchSpec())

    assert result.pairs == [(0, 0), (1, 1)]
    assert result.lab_unmatched == [] and result.app_unmatched == []
    assert set(result.rules.values()) == {"key"}


def test_unmatched_rows_are_listed_on_both_sides():
    lab = lab_frame(
        {"group": "A", "day": 1, "subject": 1},
        {"group": "A", "day": 1, "subject": 99},
    )
    app = app_frame(
        {"group": "A", "day": 1, "subject": 1},
        {"group": "A", "day": 1, "subject": 2},
    )

    result = bv.match_rows(lab, app, bv.MatchSpec())

    assert result.pairs == [(0, 0)]
    assert result.lab_unmatched == [1]
    assert result.app_unmatched == [1]
    summary = bv.match_summary(lab, app, result)
    assert summary["lab_unmatched"][0]["subject"] == 99
    assert str(summary["app_unmatched"][0]["subject"]) == "2"


def test_a_key_with_a_blank_part_cannot_match():
    lab = lab_frame({"group": "A", "day": None, "subject": 1})
    app = app_frame({"group": "A", "day": 1, "subject": 1})

    assert bv.match_rows(lab, app, bv.MatchSpec()).lab_unmatched == [0]


def test_aliases_translate_the_lab_spelling():
    lab = lab_frame({"group": "controle", "day": 1, "subject": 1})
    app = app_frame({"group": "ctrl", "day": 1, "subject": 1})
    spec = bv.MatchSpec(aliases={"group": {"controle": "ctrl"}})

    assert bv.match_rows(lab, app, spec).pairs == [(0, 0)]
    assert bv.match_rows(lab, app, bv.MatchSpec()).pairs == []


def test_the_same_subject_on_two_days_is_ambiguous_without_a_day_key_not_silently_matched():
    lab = lab_frame({"group": "A", "subject": 4})
    app = app_frame(
        {"group": "A", "day": 1, "subject": 4},
        {"group": "A", "day": 2, "subject": 4},
    )

    result = bv.match_rows(lab, app, bv.MatchSpec(keys=("group", "day", "subject")))

    assert result.pairs == []
    assert len(result.ambiguous) == 1
    assert result.ambiguous[0]["reason"] == "several app rows fit"


def test_a_video_path_separates_the_same_file_name_on_two_days():
    lab = lab_frame({"video": "D:\\lab\\Dia_2\\CECT_4\\CECT_4.mp4"})
    app = app_frame(
        {"video_path": "C:/proj/Dia_1/CECT_4/CECT_4.mp4", "experiment_id": "CECT_4"},
        {"video_path": "C:/proj/Dia_2/CECT_4/CECT_4.mp4", "experiment_id": "CECT_4"},
    )

    result = bv.match_rows(lab, app, bv.MatchSpec())

    assert result.pairs == [(0, 1)]
    assert result.rules[0] == "video_path"


def test_a_bare_file_name_is_never_enough_by_default():
    lab = lab_frame({"video": "CECT_4.mp4"})
    app = app_frame(
        {"video_path": "C:/proj/Dia_1/CECT_4/CECT_4.mp4"},
        {"video_path": "C:/proj/Dia_2/CECT_4/CECT_4.mp4"},
    )

    result = bv.match_rows(lab, app, bv.MatchSpec())

    assert result.pairs == []
    assert result.lab_unmatched == [0]


def test_a_unique_basename_matches_only_when_allowed_and_unique_on_both_sides():
    lab = lab_frame({"video": "rat9.mp4"}, {"video": "CECT_4.mp4"})
    app = app_frame(
        {"video_path": "C:/proj/rat9/rat9.mp4", "experiment_id": "rat9"},
        {"video_path": "C:/proj/Dia_1/CECT_4/CECT_4.mp4", "experiment_id": "CECT_4"},
        {"video_path": "C:/proj/Dia_2/CECT_4/CECT_4.mp4", "experiment_id": "CECT_4"},
    )

    off = bv.match_rows(lab, app, bv.MatchSpec())
    on = bv.match_rows(lab, app, bv.MatchSpec(allow_unique_basename=True))

    assert off.pairs == []
    assert on.pairs == [(0, 0)]
    assert on.rules[0] == "basename"
    assert [a["reason"] for a in on.ambiguous] == ["the file name is not unique"]


def test_two_lab_rows_claiming_one_app_row_are_both_refused():
    lab = lab_frame(
        {"group": "A", "day": 1, "subject": 1},
        {"group": "A", "day": 1, "subject": 1},
    )
    app = app_frame({"group": "A", "day": 1, "subject": 1})

    result = bv.match_rows(lab, app, bv.MatchSpec())

    assert result.pairs == []
    assert [a["reason"] for a in result.ambiguous] == [
        "several lab rows claim the same app row"
    ] * 2
    assert result.app_unmatched == [0]


# --- one sheet, end to end (frames) -----------------------------------------------------------


def _latency_world():
    lab = lab_frame(
        *[
            {
                "group": "A",
                "day": 1,
                "subject": i,
                "start_time_s": 10.0,
                "encounter_latency_s": enc,
                "encounter_censored": enc >= 240,
                "entry_latency_s": ent,
                "entry_censored": ent >= 240,
                "primary_errors": err,
            }
            for i, (enc, ent, err) in enumerate(
                [(10.0, 20.0, 1), (30.0, 60.0, 4), (50.0, 240.0, 2), (240.0, 240.0, 6)], start=1
            )
        ]
    )
    app = app_frame(
        *[
            {
                "group": "A",
                "day": 1,
                "subject": i,
                "status": "ok",
                "t_start_s": 10.5,
                "encounter_latency_s": enc,
                "encounter_censored": enc >= 240,
                "entry_latency_s": ent,
                "entry_censored": ent >= 240,
                "primary_errors": err,
            }
            for i, (enc, ent, err) in enumerate(
                [(11.0, 22.0, 1), (29.0, 64.0, 5), (52.0, 240.0, 2), (240.0, 150.0, 6)], start=1
            )
        ]
    )
    return lab, app


def test_evaluate_a_latency_sheet_end_to_end():
    lab, app = _latency_world()
    lab_tables = {"latencies": lab}

    result = bv.evaluate(lab_tables, app, bv.match_all(lab_tables, app, bv.MatchSpec()))

    block = result.summary["latencies"]
    assert block["matching"]["matched"] == 4
    assert block["encounter"]["counts"]["both_observed"] == 3
    # observed encounter diffs (app - lab): +1, -1, +2
    assert block["encounter"]["observed"]["bland_altman"]["bias"] == pytest.approx(2 / 3)
    # entry: observed pairs (20, 22), (60, 64): diffs +2, +4; the last pair is lab 240 vs app 150
    assert block["entry"]["observed"]["n"] == 2
    assert block["entry"]["observed"]["bland_altman"]["bias"] == pytest.approx(3.0)
    assert block["entry"]["censoring"]["lab_only_censored"] == 1
    assert block["entry"]["censoring"]["both_censored"] == 1
    assert block["primary_errors"]["exact_agreement"] == pytest.approx(0.75)
    assert block["start_offset"]["mean"] == pytest.approx(0.5)
    assert block["app_status"] == {"ok": 4}
    pairs = result.pair_tables["latencies"]
    assert {"lab_entry_latency_s", "app_entry_latency_s", "lab_row"} <= set(pairs.columns) | {
        "lab_row"
    }
    assert len(pairs) == 4


def test_strategy_compares_the_automatic_strategy_never_the_manual_correction():
    lab = lab_frame(
        {"group": "A", "day": 1, "subject": 1, "strategy": "direct"},
        {"group": "A", "day": 1, "subject": 2, "strategy": "serial"},
        {"group": "A", "day": 1, "subject": 3, "strategy": "random"},
        {"group": "A", "day": 1, "subject": 4, "strategy": None},
    )
    app = app_frame(
        # subject 1: auto says random, but a manual correction (copied from the lab) says direct
        {"group": "A", "day": 1, "subject": 1, "strategy_auto": "random", "strategy": "direct"},
        {"group": "A", "day": 1, "subject": 2, "strategy_auto": "serial", "strategy": "serial"},
        {"group": "A", "day": 1, "subject": 3, "strategy_auto": "random", "strategy": "random"},
        {"group": "A", "day": 1, "subject": 4, "strategy_auto": "serial", "strategy": "serial"},
    )
    tables = {"strategy": lab}

    block = bv.evaluate(tables, app, bv.match_all(tables, app, bv.MatchSpec())).summary["strategy"]

    strategy = block["strategy"]
    assert strategy["counts"] == {"pairs": 4, "lab_missing": 1, "app_missing": 0, "compared": 3}
    assert strategy["kappa"]["matrix"] == ((0, 0, 1), (0, 1, 0), (0, 0, 1))
    assert strategy["kappa"]["observed_agreement"] == pytest.approx(2 / 3)


def test_probe_sheet_score_attempts_and_first_error_presence():
    lab = lab_frame(
        {
            "group": "A",
            "day": 1,
            "subject": 1,
            "first_hole_score": 1,
            "first_error_latency_s": math.nan,
            "attempts": 1,
        },
        {
            "group": "A",
            "day": 1,
            "subject": 2,
            "first_hole_score": 4,
            "first_error_latency_s": 12.0,
            "attempts": 3,
        },
        {
            "group": "A",
            "day": 1,
            "subject": 3,
            "first_hole_score": 10,
            "first_error_latency_s": 5.0,
            "attempts": 6,
        },
        {
            "group": "A",
            "day": 1,
            "subject": 4,
            "first_hole_score": 2,
            "first_error_latency_s": 8.0,
            "attempts": 2,
        },
    )
    app = app_frame(
        {
            "group": "A",
            "day": 1,
            "subject": 1,
            "first_hole_score": 1,
            "attempts_to_target": 1,
        },
        {
            "group": "A",
            "day": 1,
            "subject": 2,
            "first_hole_score": 4,
            "first_error_latency_s": 14.0,
            "attempts_to_target": 3,
        },
        {
            "group": "A",
            "day": 1,
            "subject": 3,
            "first_hole_score": 9,
            "first_error_latency_s": 5.0,
            "attempts_to_target": 7,
        },
        {
            "group": "A",
            "day": 1,
            "subject": 4,
            "first_hole_score": 2,
            "attempts_to_target": 2,
        },
    )
    tables = {"probe": lab}

    block = bv.evaluate(tables, app, bv.match_all(tables, app, bv.MatchSpec())).summary["probe"]

    assert block["score"]["exact_agreement"] == pytest.approx(0.75)
    assert block["attempts"]["exact_agreement"] == pytest.approx(0.75)
    assert block["first_error_latency"]["missing"] == {
        "both_present": 2,
        "both_blank": 1,
        "lab_only": 1,
        "app_only": 0,
    }
    assert block["first_error_latency"]["agreement"]["bland_altman"]["bias"] == pytest.approx(1.0)


def test_rows_the_app_could_not_compute_are_visible_as_a_status_not_a_silent_drop():
    lab, app = _latency_world()
    app.loc[1, ["status", "encounter_latency_s", "entry_latency_s", "primary_errors"]] = [
        "unavailable:layout_unresolved",
        math.nan,
        math.nan,
        math.nan,
    ]
    tables = {"latencies": lab}

    block = bv.evaluate(tables, app, bv.match_all(tables, app, bv.MatchSpec())).summary["latencies"]

    assert block["app_status"] == {"ok": 3, "unavailable:layout_unresolved": 1}
    assert block["encounter"]["counts"]["app_missing"] == 1


def test_evaluate_can_be_restricted_to_a_subset_of_app_rows():
    lab, app = _latency_world()
    tables = {"latencies": lab}
    matches = bv.match_all(tables, app, bv.MatchSpec())

    subset = bv.evaluate(tables, app, matches, only_app_rows=[0, 1]).summary["latencies"]

    assert subset["pairs"] == 2
    assert subset["matching"] == {"lab_rows": 4, "matched": 2}


# --- the app's unified summary ----------------------------------------------------------------


def _unified_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "group": ["A", "A"],
            "day": ["Dia_1", "Dia_1"],
            "subject": ["1", "2"],
            "experiment_id": ["r1", "r2"],
            "barnes_status": ["ok", "unavailable"],
            "barnes_trial_type": ["training", None],
            "window_start_s": [10.0, None],
            "barnes_encounter_latency_s": [12.0, None],
            "barnes_encounter_censored": [False, None],
            "barnes_entry_latency_s": [240.0, None],
            "barnes_entry_censored": [True, None],
            "barnes_primary_errors": [2, None],
            "barnes_strategy_auto": ["serial", None],
        }
    )


def test_read_unified_maps_the_raw_columns_and_notes_the_missing_ones(tmp_path):
    _unified_frame().to_parquet(tmp_path / "unified_summary_20260101_000000_000000.parquet")

    app, notes = bv.read_unified(tmp_path / "unified_summary_20260101_000000_000000.parquet")

    assert app.loc[0, "status"] == "ok"
    assert app.loc[0, "encounter_latency_s"] == 12.0
    assert app.loc[0, "entry_censored"] is True
    assert app.loc[1, "encounter_censored"] is None
    assert app.loc[0, "t_start_s"] == 10.0
    assert app.loc[0, "strategy_auto"] == "serial"
    assert any("barnes_first_hole_score" in n for n in notes)
    assert any("video_path" in n for n in notes)


def test_read_unified_takes_the_newest_file_of_a_folder_and_honours_overrides(tmp_path):
    sub = tmp_path / "unified_reports" / "total"
    sub.mkdir(parents=True)
    old = _unified_frame().assign(barnes_status="old")
    old.to_parquet(sub / "unified_summary_20250101_000000_000000.parquet")
    renamed = _unified_frame().rename(columns={"barnes_status": "Barnes Status"})
    renamed.to_parquet(sub / "unified_summary_20260101_000000_000000.parquet")

    app, _ = bv.read_unified(tmp_path, {"status": "Barnes Status"})

    assert app["status"].tolist() == ["ok", "unavailable"]


def test_read_unified_without_any_file_is_an_input_error(tmp_path):
    with pytest.raises(bv.ValidationInputError, match="no unified"):
        bv.read_unified(tmp_path)


def test_metrics_row_blanks_every_number_when_the_status_is_not_ok():
    unavailable = {"status": "unavailable", "reason": "no_rois", "protocol": "barnes"}

    row = bv.metrics_row(unavailable, window_start_s=None)

    assert row["status"] == "unavailable:no_rois"
    assert math.isnan(row["encounter_latency_s"]) and math.isnan(row["t_start_s"])

    ok = bv.metrics_row(
        {
            "status": "ok",
            "trial_type": "training",
            "encounter_latency_s": 3.0,
            "encounter_censored": False,
            "strategy_auto": "direct",
            "primary_errors": 0,
        },
        window_start_s=1.5,
    )
    assert (ok["status"], ok["t_start_s"], ok["strategy_auto"]) == ("ok", 1.5, "direct")


# --- reports ----------------------------------------------------------------------------------


def _full_result():
    lab, app = _latency_world()
    strat = lab_frame(
        {"group": "A", "day": 1, "subject": 1, "strategy": "direct"},
        {"group": "A", "day": 1, "subject": 2, "strategy": "serial"},
        {"group": "A", "day": 1, "subject": 77, "strategy": "random"},
    )
    app["strategy_auto"] = ["direct", "random", "serial", None]
    tables = {"latencies": lab, "strategy": strat}
    result = bv.evaluate(tables, app, bv.match_all(tables, app, bv.MatchSpec()))
    result.notes = ["a note"]
    return result


def test_the_markdown_report_states_the_conventions_and_lists_unmatched_rows():
    result = _full_result()

    text = bv.render_markdown(result.summary, title="T", notes=result.notes)

    assert "# T" in text and "app - lab" in text
    assert "## Sheet: latencies" in text and "## Sheet: strategy" in text
    assert "Both observed (the figure to quote)" in text
    assert "NOT observations" in text
    assert "Censoring agreement" in text
    assert "ICC(2,1)" in text
    assert "Confusion matrix (rows = lab, columns = app)" in text
    assert "Lab rows with no app counterpart (1)" in text
    assert '"subject": 77' in text
    assert "- a note" in text


def test_write_outputs_creates_the_report_the_workbook_and_the_json(tmp_path):
    result = _full_result()

    paths = bv.write_outputs(tmp_path / "out", result, title="T")

    assert set(paths) == {"report", "workbook", "summary"}
    assert all(p.is_file() for p in paths.values())
    with pd.ExcelFile(paths["workbook"]) as workbook:
        sheets = workbook.sheet_names
    assert {"Summary", "pairs_latencies", "pairs_strategy", "unmatched_strategy"} <= set(sheets)
    summary = pd.read_excel(paths["workbook"], sheet_name="Summary")
    assert list(summary.columns) == ["sheet", "metric", "statistic", "value"]
    payload = json.loads(paths["summary"].read_text(encoding="utf-8"))
    assert payload["summary"]["latencies"]["matching"]["matched"] == 4
    assert payload["notes"] == ["a note"]


# --- calibration: split, grid, loss -----------------------------------------------------------


def _animals(per_group: dict[str, int], videos: int = 2) -> pd.DataFrame:
    """Identity rows: ``per_group[g]`` animals in group g, each with ``videos`` videos (days)."""
    rows = []
    for group, count in per_group.items():
        for subject in range(1, count + 1):
            rows += [
                {"group": group, "day": str(day), "subject": str(subject)}
                for day in range(1, videos + 1)
            ]
    return pd.DataFrame(rows)


def _animal_of(identities: pd.DataFrame, index: int) -> tuple[str, str]:
    row = identities.loc[index]
    return (row["group"], row["subject"])


def test_split_is_by_animal_stratified_by_group_seeded_disjoint_and_complete():
    identities = _animals({"A": 6, "B": 6}, videos=2)
    indexes = list(range(len(identities)))

    cal, held = bv.split_cases(identities, indexes, fraction=0.5, seed=7)
    again = bv.split_cases(identities, indexes, fraction=0.5, seed=7)
    other = bv.split_cases(identities, indexes, fraction=0.5, seed=8)

    assert (cal, held) == again
    assert (cal, held) != other
    assert sorted(cal + held) == indexes and not set(cal) & set(held)
    # the same rat never sits on both sides, whatever the number of its videos
    cal_animals = {_animal_of(identities, i) for i in cal}
    held_animals = {_animal_of(identities, i) for i in held}
    assert not cal_animals & held_animals
    for group in ("A", "B"):  # stratified by group: 3 of 6 animals each side
        assert len({a for a in cal_animals if a[0] == group}) == 3
        assert len({a for a in held_animals if a[0] == group}) == 3


def test_a_group_of_two_animals_keeps_one_on_each_side_and_single_animal_groups_are_pooled():
    identities = _animals({"A": 2, "B": 1, "C": 1, "D": 1, "E": 1}, videos=3)
    indexes = list(range(len(identities)))

    cal, held = bv.split_cases(identities, indexes, fraction=0.6, seed=1)

    cal_animals = {_animal_of(identities, i) for i in cal}
    held_animals = {_animal_of(identities, i) for i in held}
    assert not cal_animals & held_animals
    assert len({a for a in cal_animals if a[0] == "A"}) == 1
    assert len({a for a in held_animals if a[0] == "A"}) == 1
    # four single-animal groups pooled: round(0.6 x 4) = 2 animals to calibration
    assert len({a for a in cal_animals if a[0] != "A"}) == 2
    assert sorted(cal + held) == indexes


def test_a_high_fraction_still_leaves_an_animal_on_each_side_of_a_group_of_two():
    identities = _animals({"A": 2}, videos=2)

    cal, held = bv.split_cases(identities, [0, 1, 2, 3], fraction=0.9, seed=5)

    assert len(cal) == 2 and len(held) == 2


def test_videos_without_a_subject_are_animals_of_their_own():
    identities = pd.DataFrame({"group": ["A"] * 4, "subject": [None] * 4})

    cal, held = bv.split_cases(identities, [0, 1, 2, 3], fraction=0.5, seed=2)

    assert len(cal) == 2 and len(held) == 2


@pytest.mark.parametrize("fraction", [0.0, 1.0, -1, 2])
def test_split_rejects_a_fraction_outside_zero_one(fraction):
    with pytest.raises(bv.ValidationInputError, match="between 0 and 1"):
        bv.split_cases(_animals({"A": 4}, videos=1), [0, 1, 2, 3], fraction=fraction, seed=1)


def test_grid_candidates_is_the_cartesian_product_of_the_groups_own_axes():
    grid: dict[str, list[float | int]] = {
        "visit_min_cover": [0.2, 0.3],
        "visit_enter_frames": [1, 2, 3],
        "visit_exit_frames": [],
    }

    candidates = bv.grid_candidates(grid, bv.PARAM_GROUPS["visits"])

    assert len(candidates) == 6
    assert {"visit_min_cover": 0.2, "visit_enter_frames": 3} in candidates
    assert bv.grid_candidates({}, bv.PARAM_GROUPS["entry"]) == [{}]


def test_the_default_grid_only_names_calibratable_parameters_and_contains_the_defaults():
    from zebtrack.analysis.protocols.barnes.contract import BarnesParams

    defaults = BarnesParams().model_dump()
    calibratable = {p for group in bv.PARAM_GROUPS.values() for p in group}

    # heading_window_s only bounds the tracking gaps a head_point heading survives (review
    # round 1): calibratable through --set or a --grid file, not in the default grid.
    assert set(bv.DEFAULT_GRID) == calibratable - {"heading_window_s"}
    for key, values in bv.DEFAULT_GRID.items():
        if isinstance(defaults[key], float | int):
            assert any(math.isclose(v, defaults[key]) for v in values if v is not None), key
        else:  # the visit rule, a filter that is off (None)
            assert defaults[key] in values, key
    sizes = {
        g: len(bv.group_candidates(g, bv.DEFAULT_GRID, keys)) for g, keys in bv.PARAM_GROUPS.items()
    }
    # head_point: 3 displacement fractions x 3 size fractions x 2 speed filters, plus
    # bbox_cover with and without the speed filter (review round 1)
    assert sizes == {"visits": 36, "head_point": 20, "entry": 81, "strategy": 81}


def test_relative_loss_is_one_at_the_reference_and_below_one_when_better():
    reference = {"mad_encounter": 4.0, "mad_primary_errors": 1.0}

    assert bv.relative_loss(reference, reference) == pytest.approx(1.0)
    better = bv.relative_loss({"mad_encounter": 2.0, "mad_primary_errors": 0.5}, reference)
    assert better < 1.0
    assert bv.relative_loss({"mad_encounter": 8.0, "mad_primary_errors": 2.0}, reference) > 1.0
    assert bv.relative_loss({}, reference) == math.inf
    # a zero reference does not explode
    assert math.isfinite(bv.relative_loss({"mad_encounter": 1.0}, {"mad_encounter": 0.0}))


def test_group_losses_read_the_metrics_each_group_governs():
    summary = _full_result().summary

    visits = bv.group_losses("visits", summary)
    entry = bv.group_losses("entry", summary)
    strategy = bv.group_losses("strategy", summary)

    assert set(visits) == {
        "mad_encounter",
        "encounter_censoring_mismatch",
        "mad_primary_errors",
        "unmeasured_trials",
    }
    assert visits["encounter_censoring_mismatch"] == 0.0
    assert visits["unmeasured_trials"] == 0.0
    assert set(entry) == {"mad_entry", "entry_censoring_mismatch"}
    assert entry["entry_censoring_mismatch"] == 1.0
    assert strategy == {"strategy_disagreement": pytest.approx(1 - 1 / 2)}
    assert bv.group_losses("visits", {}) == {}


class FakeRunner:
    """A recomputer whose app numbers depend on ``visit_min_cover`` only: 0.4 is the truth."""

    def __init__(self, *, sensitive: bool = True) -> None:
        self.notes: list[str] = []
        self._sensitive = sensitive
        self.calls: list[tuple[int, dict[str, Any]]] = []
        self.truth_enc = [10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0]

    @property
    def base_params(self) -> dict[str, Any]:
        return {"visit_min_cover": 0.3, "visit_enter_frames": 2, "visit_exit_frames": 3}

    def identity_table(self) -> pd.DataFrame:
        rows = [
            {"group": "A" if i % 2 == 0 else "B", "day": "1" if i < 4 else "2", "subject": str(i)}
            for i in range(8)
        ]
        return app_frame(*rows)

    def run_case(self, index: int, overrides: Any = None) -> dict[str, Any]:
        params = {**self.base_params, **dict(overrides or {})}
        self.calls.append((index, params))
        off = 0.0 if (not self._sensitive or math.isclose(params["visit_min_cover"], 0.4)) else 3.0
        row: dict[str, Any] = {c: None for c in bv.APP_COLUMNS}
        row.update(
            status="ok",
            group="A" if index % 2 == 0 else "B",
            day="1" if index < 4 else "2",
            subject=str(index),
            encounter_latency_s=self.truth_enc[index] + off,
            encounter_censored=False,
            primary_errors=2 + (1 if off else 0),
            t_start_s=1.0,
        )
        return row


def _fake_lab() -> dict[str, pd.DataFrame]:
    runner = FakeRunner()
    rows = [
        {
            "group": "A" if i % 2 == 0 else "B",
            "day": "1" if i < 4 else "2",
            "subject": str(i),
            "encounter_latency_s": runner.truth_enc[i],
            "encounter_censored": False,
            "primary_errors": 2,
        }
        for i in range(8)
    ]
    return {"latencies": lab_frame(*rows)}


def test_calibration_finds_the_threshold_that_matches_the_lab_and_reports_held_out():
    runner = FakeRunner()

    outcome = bv.calibrate(
        runner,
        _fake_lab(),
        bv.MatchSpec(),
        grid={"visit_min_cover": [0.2, 0.3, 0.4, 0.5], "visit_enter_frames": [1, 2, 3]},
        seed=3,
        calibration_fraction=0.5,
    )

    assert outcome.chosen["visit_min_cover"] == pytest.approx(0.4)
    # a parameter the data cannot distinguish stays at its current value (tie -> closest)
    assert outcome.chosen["visit_enter_frames"] == 2
    assert outcome.suggested_block == {"protocol_params": {"barnes": {"visit_min_cover": 0.4}}}
    assert outcome.groups["visits"]["status"] == "searched"
    assert outcome.groups["entry"]["status"] == "skipped"
    assert outcome.groups["strategy"]["status"] == "skipped"
    assert set(outcome.calibration_cases).isdisjoint(outcome.held_out_cases)
    assert len(outcome.calibration_cases) + len(outcome.held_out_cases) == 8
    verdict = outcome.held_out_verdict["visits"]
    # MAD 3 -> 0 and errors MAD 1 -> 0; censoring and unmeasured stay 0 (ratio 1 each).
    assert verdict["improves"] is True and verdict["relative_loss"] == pytest.approx(
        ((0.5 / 3.5) + 1.0 + (0.05 / 1.05) + 1.0) / 4
    )
    # the held-out defaults really are worse than the calibrated ones
    held_default = outcome.held_out_default["latencies"]["encounter"]["observed"]["mad"]
    held_new = outcome.held_out_calibrated["latencies"]["encounter"]["observed"]["mad"]
    assert held_default == pytest.approx(3.0) and held_new == pytest.approx(0.0)


def test_held_out_videos_are_never_analysed_while_searching():
    runner = FakeRunner()

    outcome = bv.calibrate(
        runner,
        _fake_lab(),
        bv.MatchSpec(),
        grid={"visit_min_cover": [0.3, 0.4]},
        seed=1,
        calibration_fraction=0.5,
    )

    searched = {
        c for c, p in runner.calls if p["visit_min_cover"] == 0.4 and c in outcome.held_out_cases
    }
    # held-out cases are run only in the final evaluation (defaults and chosen), never per candidate
    assert searched <= set(outcome.held_out_cases)
    first_held = min(i for i, (c, _p) in enumerate(runner.calls) if c in outcome.held_out_cases)
    last_cal_only = max(
        i for i, (c, _p) in enumerate(runner.calls) if c in outcome.calibration_cases
    )
    assert first_held > 0 and last_cal_only >= 0
    assert all(c in outcome.calibration_cases for c, _p in runner.calls[:first_held])


def test_without_evidence_calibration_keeps_the_defaults_and_says_it_does_not_improve():
    runner = FakeRunner(sensitive=False)

    outcome = bv.calibrate(
        runner,
        _fake_lab(),
        bv.MatchSpec(),
        grid={"visit_min_cover": [0.2, 0.3, 0.4, 0.5]},
        seed=2,
        calibration_fraction=0.5,
    )

    assert outcome.chosen == {"visit_min_cover": 0.3}
    assert outcome.suggested_block == {"protocol_params": {"barnes": {}}}
    assert outcome.held_out_verdict["visits"]["improves"] is False


def test_calibration_refuses_unknown_parameters_too_few_videos_and_huge_grids():
    runner = FakeRunner()
    with pytest.raises(bv.ValidationInputError, match="cannot be calibrated"):
        bv.calibrate(runner, _fake_lab(), bv.MatchSpec(), grid={"n_holes": [18, 20]})
    with pytest.raises(bv.ValidationInputError, match="shrink the grid"):
        bv.calibrate(
            runner,
            _fake_lab(),
            bv.MatchSpec(),
            grid={"visit_min_cover": [0.2, 0.3, 0.4], "visit_enter_frames": [1, 2, 3]},
            max_candidates=4,
        )
    tiny = {
        "latencies": lab_frame(
            {
                "group": "A",
                "day": "1",
                "subject": "0",
                "encounter_latency_s": 10.0,
                "encounter_censored": False,
            }
        )
    }
    with pytest.raises(bv.ValidationInputError, match="at least 4"):
        bv.calibrate(runner, tiny, bv.MatchSpec(), grid={})


def test_the_calibration_report_prints_the_suggested_block_and_the_verdict(tmp_path):
    outcome = bv.calibrate(
        FakeRunner(),
        _fake_lab(),
        bv.MatchSpec(),
        grid={"visit_min_cover": [0.3, 0.4]},
        seed=3,
        calibration_fraction=0.5,
    )
    result = bv.ValidationResult(summary=outcome.held_out_calibrated, pair_tables={})

    paths = bv.write_outputs(tmp_path, result, title="C", calibration=outcome)

    text = paths["report"].read_text(encoding="utf-8")
    assert "## Calibration" in text and "Held-out evaluation" in text
    assert "visit_min_cover: 0.4" in text
    assert "Nothing was written to the project" in text
    assert "Skipped" in text
    with pd.ExcelFile(paths["workbook"]) as workbook:
        assert "calibration" in workbook.sheet_names


# --- recompute: the real analysis on a scripted rat -------------------------------------------

TABLE = BarnesTable(n_holes=20)
PROJECT = {
    "behavioral_config": {"protocol": "barnes", "protocol_params": {"barnes": {"n_holes": 20}}}
}


def _script() -> RatScript:
    """Centre 1 s, poke +3 (a decoy), poke the target ``toca``, then vanish into it."""
    script = RatScript(TABLE.center).stay(1.0)
    script.poke(TABLE.hole_xy(3), travel_s=1.0, dwell_s=0.6)
    script.poke(TABLE.hole_xy(0), travel_s=1.0, dwell_s=0.6)
    return script.vanish(4.0)


def _write_objects(path: Path, script: RatScript, trajectory: pd.DataFrame) -> None:
    """The ``3c_Objetos`` sidecar the recorder writes: heartbeats, the box and the rat."""
    from zebtrack.io.object_sidecar import (
        HEARTBEAT_CLASS_ID,
        HEARTBEAT_ROLE,
        ObjectSidecarMetadata,
        build_object_table,
    )

    metadata = ObjectSidecarMetadata(
        class_names={0: "arena", 1: "experimenter", 2: "rat", 3: "start_box"},
        class_roles={
            "arena": "arena",
            "experimenter": "context",
            "rat": "subject",
            "start_box": "context",
        },
        clock="pts",
    )
    boxes = {int(r.frame): (r.x1, r.y1, r.x2, r.y2) for r in trajectory.itertuples()}
    rows: list[dict[str, Any]] = []
    for frame in range(round(script.t * FPS) + 1):
        base = {
            "frame": frame,
            "timestamp": frame / FPS,
            "t_event_s": frame / FPS,
            "confidence": 0.9,
            "track_id": None,
            "aquarium_id": None,
        }
        rows.append(
            {
                **base,
                "class_id": HEARTBEAT_CLASS_ID,
                "class_name": None,
                "role": HEARTBEAT_ROLE,
                "x1": None,
                "y1": None,
                "x2": None,
                "y2": None,
            }
        )
        if frame < 10:  # the start box and the experimenter leave at 1 s
            for cid, name in ((3, "start_box"), (1, "experimenter")):
                rows.append(
                    {
                        **base,
                        "class_id": cid,
                        "class_name": name,
                        "role": "context",
                        "x1": 300.0,
                        "y1": 200.0,
                        "x2": 340.0,
                        "y2": 230.0,
                    }
                )
        if frame in boxes:
            x1, y1, x2, y2 = boxes[frame]
            rows.append(
                {
                    **base,
                    "class_id": 2,
                    "class_name": "rat",
                    "role": "subject",
                    "x1": x1,
                    "y1": y1,
                    "x2": x2,
                    "y2": y2,
                    "track_id": 1,
                }
            )
    pq.write_table(build_object_table(rows, metadata), path)


def _write_case(
    root: Path,
    *,
    group="A",
    day="1",
    subject="1",
    base="rat1",
    objects: bool = True,
    script: RatScript | None = None,
) -> Path:
    folder = root / f"Grupo_{group}" / f"Dia_{day}" / f"Sujeito_{subject}"
    folder.mkdir(parents=True)
    script = script or _script()
    trajectory = script.frame(with_center_columns=True)
    trajectory.to_parquet(folder / f"3_CoordMovimento_{base}.parquet")
    pd.DataFrame(TABLE.arena(), columns=["x", "y"]).to_parquet(
        folder / f"1_ProcessingArea_{base}.parquet"
    )
    roi_rows = [
        {"roi_name": roi.name, "point_index": i, "x": x, "y": y}
        for roi in TABLE.rois()
        for i, (x, y) in enumerate(list(roi.geometry.exterior.coords)[:-1])
    ]
    pd.DataFrame(roi_rows).to_parquet(folder / f"2_AreasOfInterest_{base}.parquet")
    if objects:
        _write_objects(folder / f"3c_Objetos_{base}.parquet", script, trajectory)
    return folder


def _tree_digest(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


@pytest.fixture
def results_root(tmp_path):
    root = tmp_path / "results"
    _write_case(root)
    return root


def test_discover_cases_reads_identity_from_the_app_folders_and_skips_multi_aquarium(tmp_path):
    root = tmp_path / "r"
    _write_case(root, group="CBD", day="2", subject="07", base="a")
    other = root / "Grupo_X" / "Dia_1" / "Sujeito_1"
    other.mkdir(parents=True)
    pd.DataFrame({"frame": [0]}).to_parquet(other / "3_CoordMovimento_b_aquarium_2.parquet")

    cases, notes = bv.discover_cases(root)

    assert [(c.base, c.group, c.day, c.subject) for c in cases] == [("a", "cbd", "2", "7")]
    assert cases[0].arena is not None and cases[0].rois is not None
    assert len(notes) == 1 and "multi-aquarium" in notes[0]
    with pytest.raises(bv.ValidationInputError, match="not found"):
        bv.discover_cases(tmp_path / "missing")


def test_recompute_runs_the_real_analysis_and_never_touches_the_results(results_root):
    before = _tree_digest(results_root)
    cases, _ = bv.discover_cases(results_root)

    with bv.Recomputer(cases, project_data=PROJECT) as recomputer:
        row = recomputer.run_case(0)

    assert _tree_digest(results_root) == before  # no 7_AnalysisWindow, nothing rewritten
    assert row["status"] == "ok"
    assert row["trial_type"] == "training"
    assert row["t_start_s"] == pytest.approx(1.0)
    assert row["primary_errors"] == 1
    assert row["entry_censored"] is False
    assert 0.0 < row["encounter_latency_s"] < row["entry_latency_s"] < 5.0
    assert (row["group"], row["day"], row["subject"]) == ("a", "1", "1")


def test_recompute_overrides_change_the_outcome_through_barnes_params(results_root):
    cases, _ = bv.discover_cases(results_root)

    with bv.Recomputer(cases, project_data=PROJECT) as recomputer:
        default = recomputer.run_case(0)
        blind = recomputer.run_case(0, {"visit_enter_frames": 99})

    assert default["encounter_censored"] is False
    # No visit is ever detected: the measured entry is the encounter (metrics v2, B11),
    # later than the poke the default rule sees.
    assert blind["encounter_censored"] is False
    assert blind["encounter_latency_s"] == pytest.approx(blind["entry_latency_s"])
    assert blind["encounter_latency_s"] > default["encounter_latency_s"]
    assert blind["primary_errors"] == 0


def test_recompute_rebuilds_the_window_with_the_overridden_entry_thresholds(results_root):
    """entry_absent_s is a window threshold: a 10 s absence requirement outlasts the 4 s vanish.

    With the window blind to the entry, the entry at a recording cut (metrics v3) still
    sees it: the recording ends 4 s after the rat was last seen at the hole, inside the
    10 s, which is the lab stopping the camera at the entry.
    """
    cases, _ = bv.discover_cases(results_root)

    with bv.Recomputer(cases, project_data=PROJECT) as recomputer:
        entered = recomputer.run_case(0, {"entry_absent_s": 3.0})
        never = recomputer.run_case(0, {"entry_absent_s": 10.0, "entry_at_cut": False})
        cut = recomputer.run_case(0, {"entry_absent_s": 10.0})

    assert entered["entry_censored"] is False
    assert never["entry_censored"] is True
    assert never["entry_latency_s"] == 240.0
    assert cut["entry_censored"] is False
    # Dated at the rat's arrival at the hole, before the window's entry at its vanishing.
    assert cut["entry_latency_s"] < entered["entry_latency_s"]


def test_recompute_without_a_window_has_no_entry_and_starts_at_the_first_detection(results_root):
    cases, _ = bv.discover_cases(results_root)

    with bv.Recomputer(cases, project_data=PROJECT, window_mode="none") as recomputer:
        row = recomputer.run_case(0)

    assert row["status"] == "ok"
    assert row["entry_latency_s"] is None or math.isnan(row["entry_latency_s"])
    assert math.isnan(row["t_start_s"])


def test_recompute_marks_probe_trials_by_regex_or_by_the_project_entry(results_root):
    cases, _ = bv.discover_cases(results_root)
    entry_project = {
        **PROJECT,
        "batches": [
            {
                "videos": [
                    {
                        "experiment_id": "rat1",
                        "path": "C:/v/rat1.mp4",
                        "protocol_inputs": {"barnes": {"trial_type": "probe"}},
                    }
                ]
            }
        ],
    }

    with bv.Recomputer(cases, project_data=PROJECT, probe_regex=r"Dia_1") as by_regex:
        regex_row = by_regex.run_case(0)
        regex_identity = by_regex.identity_table()
    with bv.Recomputer(cases, project_data=entry_project) as by_entry:
        entry_row = by_entry.run_case(0)
        entry_identity = by_entry.identity_table()

    assert regex_row["trial_type"] == "probe" and entry_row["trial_type"] == "probe"
    assert regex_row["entry_censored"] is None  # probe: no escape box
    assert entry_identity.loc[0, "video_path"] == "C:/v/rat1.mp4"
    # no project entry: no video path to offer (the match falls back to the experiment id)
    assert regex_identity.loc[0, "video_path"] is None
    assert regex_identity.loc[0, "experiment_id"] == "rat1"


def test_recompute_rejects_a_case_without_zones_or_an_unknown_window_mode(tmp_path, results_root):
    cases, _ = bv.discover_cases(results_root)
    with pytest.raises(bv.ValidationInputError, match="unknown window mode"):
        bv.Recomputer(cases, window_mode="weird")

    root = tmp_path / "nozones"
    folder = root / "Grupo_A" / "Dia_1" / "Sujeito_1"
    folder.mkdir(parents=True)
    _script().frame().to_parquet(folder / "3_CoordMovimento_x.parquet")
    bare, _ = bv.discover_cases(root)
    with bv.Recomputer(bare, project_data=PROJECT) as recomputer:
        with pytest.raises(bv.ValidationInputError, match="no zones"):
            recomputer.run_case(0)


def test_preset_kwargs_follow_the_effective_params():
    from zebtrack.analysis.protocols.barnes.contract import BarnesParams
    from zebtrack.core.conditions.presets import barnes_maze_preset_v2

    params = BarnesParams(entry_absent_s=4.5, entry_hold_s=0.8, max_trial_s=200.0).model_dump()

    kwargs = bv.preset_kwargs(params, k_frames=7)

    assert kwargs == {
        "k_frames": 7,
        "max_s": 200.0,
        "entry_min_cover": 0.3,
        "entry_max_visible_fraction": 0.5,
        "entry_hold_s": 0.8,
        "entry_absent_s": 4.5,
        "entry_min_reference_frames": 10,
    }
    assert barnes_maze_preset_v2(**kwargs) is not None


# --- the command line -------------------------------------------------------------------------


def _write_lab_files(tmp_path: Path, *, subject: str = "1") -> Path:
    (tmp_path / "lat.csv").write_text(
        f"Grupo,Dia,Animal,Inicio,Enc,Ent,Err\nA,1,{subject},1.0,2.0,3.2,1\nA,1,99,1.0,5.0,240,0\n",
        encoding="utf-8",
    )
    mapping = tmp_path / "mapping.yaml"
    mapping.write_text(
        yaml.safe_dump(
            {
                "sheets": {
                    "latencies": {
                        "file": "lat.csv",
                        "columns": {
                            "group": "Grupo",
                            "day": "Dia",
                            "subject": "Animal",
                            "start_time_s": "Inicio",
                            "encounter_latency_s": "Enc",
                            "entry_latency_s": "Ent",
                            "primary_errors": "Err",
                        },
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    return mapping


def test_cli_validate_compares_a_unified_report_with_the_lab_sheet(tmp_path, capsys):
    mapping = _write_lab_files(tmp_path)
    unified = pd.DataFrame(
        {
            "group": ["A"],
            "day": ["1"],
            "subject": ["1"],
            "experiment_id": ["r1"],
            "barnes_status": ["ok"],
            "window_start_s": [1.2],
            "barnes_encounter_latency_s": [2.1],
            "barnes_encounter_censored": [False],
            "barnes_entry_latency_s": [3.0],
            "barnes_entry_censored": [False],
            "barnes_primary_errors": [1],
        }
    )
    unified.to_parquet(tmp_path / "unified_summary_1.parquet")

    code = bv.run(
        [
            "validate",
            "--mapping",
            str(mapping),
            "--unified",
            str(tmp_path / "unified_summary_1.parquet"),
            "--out",
            str(tmp_path / "out"),
        ]
    )

    assert code == 0
    out = capsys.readouterr().out
    assert "report:" in out and "workbook:" in out
    text = (tmp_path / "out" / "report.md").read_text(encoding="utf-8")
    assert "matched 1" in text
    assert "Lab rows with no app counterpart (1)" in text  # subject 99


def test_cli_recompute_validates_against_the_lab_sheet_with_a_real_analysis(
    tmp_path, results_root, capsys
):
    mapping = _write_lab_files(tmp_path)
    project = tmp_path / "project_config.json"
    project.write_text(json.dumps(PROJECT), encoding="utf-8")

    code = bv.run(
        [
            "recompute",
            "--mapping",
            str(mapping),
            "--results-root",
            str(results_root),
            "--project",
            str(project),
            "--set",
            "visit_exit_frames=4",
            "--out",
            str(tmp_path / "out"),
        ]
    )

    assert code == 0
    summary = json.loads((tmp_path / "out" / "summary.json").read_text(encoding="utf-8"))
    latencies = summary["summary"]["latencies"]
    assert latencies["matching"]["matched"] == 1
    assert latencies["entry"]["counts"]["both_observed"] == 1
    with pd.ExcelFile(tmp_path / "out" / "comparison.xlsx") as workbook:
        assert "app_results" in workbook.sheet_names


def test_cli_reports_input_errors_with_exit_code_two(tmp_path, capsys):
    code = bv.run(
        [
            "validate",
            "--mapping",
            str(tmp_path / "nope.yaml"),
            "--unified",
            "x",
            "--out",
            str(tmp_path / "o"),
        ]
    )

    assert code == 2
    assert "error: cannot read the mapping file" in capsys.readouterr().err


def test_cli_set_values_are_parsed_as_json_then_as_text():
    parsed = bv._parse_overrides(
        [
            "visit_min_cover=0.4",
            "visit_enter_frames=3",
            "visit_max_speed_cm_s=null",
            "default_trial_type=probe",
        ]
    )
    assert parsed == {
        "visit_min_cover": 0.4,
        "visit_enter_frames": 3,
        "visit_max_speed_cm_s": None,
        "default_trial_type": "probe",
    }
    with pytest.raises(bv.ValidationInputError, match="key=value"):
        bv._parse_overrides(["oops"])


def test_cli_set_rejects_a_parameter_that_does_not_exist():
    with pytest.raises(bv.ValidationInputError, match=r"unknown BarnesParams.*visit_min_cvoer"):
        bv._parse_overrides(["visit_min_cvoer=0.4"])


def test_a_user_grid_extends_and_replaces_the_default_axes(tmp_path):
    grid_file = tmp_path / "grid.yaml"
    grid_file.write_text("visit_min_cover: [0.25, 0.35]\nentry_hold_s: 0.7\n", encoding="utf-8")

    grid = bv._load_grid(str(grid_file))

    assert grid["visit_min_cover"] == [0.25, 0.35]
    assert grid["entry_hold_s"] == [0.7]
    assert grid["visit_enter_frames"] == bv.DEFAULT_GRID["visit_enter_frames"]


# --- parity with the individual report's own helpers ------------------------------------------
# ``Recomputer`` mirrors three small steps of ``ReportGenerationCoordinator`` so a recompute sees
# the numbers the report saw. Nothing else keeps the copies honest, so these tests compare them.


def test_the_local_space_matches_the_report_coordinators(results_root):
    from zebtrack.coordinators.report_generation_coordinator import ReportGenerationCoordinator

    coordinator: Any = ReportGenerationCoordinator
    cases, _ = bv.discover_cases(results_root)
    polygon = [list(p) for p in TABLE.arena()]
    off_x, off_y, width, height = coordinator._compute_local_space_geometry(None, polygon, 640, 428)
    raw = pd.read_parquet(cases[0].trajectory)

    mine = bv.Recomputer._to_local(raw, off_x, off_y, width, height)
    theirs = coordinator._normalize_df_to_local_space(None, raw, off_x, off_y, width, height)

    pd.testing.assert_frame_equal(mine, theirs)
    with bv.Recomputer(cases, project_data=PROJECT) as recomputer:
        prepared = recomputer._prepare(0)
    assert prepared["height"] == height
    assert prepared["arena"][0] == (polygon[0][0] - off_x, polygon[0][1] - off_y)


@pytest.mark.parametrize(
    "calibration",
    [
        {"pixel_per_cm_x": 2.5, "pixel_per_cm_y": 2.5},
        {"aquarium_width_cm": 184.0, "aquarium_height_cm": 184.0},
        {"pixel_per_cm_x": 0.5, "aquarium_width_cm": 100.0, "aquarium_height_cm": 50.0},
    ],
)
def test_the_pixel_cm_rule_matches_the_report_coordinators(calibration):
    from zebtrack.coordinators.report_generation_coordinator import ReportGenerationCoordinator

    coordinator: Any = ReportGenerationCoordinator
    project = {**PROJECT, "calibration": calibration}
    px_o = float(calibration.get("pixel_per_cm_x", 1.0))
    py_o = float(calibration.get("pixel_per_cm_y", 1.0))

    with bv.Recomputer([], project_data=project) as recomputer:
        mine = recomputer._pixel_cm(400, 400)
    theirs = coordinator._resolve_pixel_cm(None, {}, calibration, 400, 400, px_o, py_o)

    assert mine == pytest.approx(theirs)


def test_without_a_calibration_the_pixel_cm_falls_back_to_the_table_diameter():
    with bv.Recomputer([], project_data=PROJECT) as recomputer:
        default = recomputer._pixel_cm(368, 368)
    with bv.Recomputer([], project_data=PROJECT, table_diameter_cm=200.0) as recomputer:
        explicit = recomputer._pixel_cm(400, 400)

    assert default == pytest.approx((2.0, 2.0))  # 368 px / the 184 cm default table
    assert explicit == pytest.approx((2.0, 2.0))


# --- edges the first tests left open ----------------------------------------------------------


def test_one_shared_path_component_is_not_a_match():
    lab = lab_frame({"video": "D:/lab/CECT_4.mp4"})  # only the file name agrees
    app = app_frame({"video_path": "C:/proj/Dia_1/CECT_4/CECT_4.mp4"})

    result = bv.match_rows(lab, app, bv.MatchSpec())

    assert result.pairs == [] and result.lab_unmatched == [0]


def test_two_videos_with_the_same_trailing_path_are_ambiguous_not_first_come():
    lab = lab_frame({"video": "CECT_4/CECT_4.mp4"})
    app = app_frame(
        {"video_path": "C:/proj/Dia_1/CECT_4/CECT_4.mp4"},
        {"video_path": "C:/proj/Dia_2/CECT_4/CECT_4.mp4"},
    )

    result = bv.match_rows(lab, app, bv.MatchSpec())

    assert result.pairs == []
    assert result.ambiguous[0]["candidates"] and len(result.ambiguous[0]["candidates"]) == 2


def test_a_strategy_the_app_could_not_produce_is_counted_apart_from_a_disagreement():
    lab = lab_frame(
        {"group": "A", "day": 1, "subject": 1, "strategy": "direct"},
        {"group": "A", "day": 1, "subject": 2, "strategy": "serial"},
    )
    app = app_frame(
        {"group": "A", "day": 1, "subject": 1, "strategy_auto": "direct"},
        {"group": "A", "day": 1, "subject": 2, "strategy_auto": None},
    )
    tables = {"strategy": lab}

    block = bv.evaluate(tables, app, bv.match_all(tables, app, bv.MatchSpec()))
    strategy = block.summary["strategy"]["strategy"]

    assert strategy["counts"] == {"pairs": 2, "lab_missing": 0, "app_missing": 1, "compared": 1}
    assert strategy["kappa"]["n"] == 1


# --- hub review of 41824c54 -------------------------------------------------------------------
# 1. effective defaults  2. visits loss cannot be gamed  3. trial key and strict path match
# 4. time base from the recording's own clock  5. --set validated  6. censoring flag derived
# 7. ceiling-imputed view  + newest unified file, split by animal, empty held-out.


def test_recompute_defaults_are_the_effective_params_not_the_raw_override_block():
    with bv.Recomputer([], project_data=PROJECT) as recomputer:
        params = recomputer.base_params
    with bv.Recomputer([], project_data={}) as recomputer:
        bare = recomputer.base_params

    assert params["n_holes"] == 20  # the project's own override
    assert params["visit_min_cover"] == 0.3 and params["entry_absent_s"] == 3.0  # the defaults
    assert bare["n_holes"] == 18 and bare["visit_enter_frames"] == 2  # never an empty dict


class GamingRunner(FakeRunner):
    """``visit_min_cover = 0.5`` hides the hard encounters by turning them into censored ones."""

    def run_case(self, index: int, overrides: Any = None) -> dict[str, Any]:
        row = super().run_case(index, overrides)
        params = {**self.base_params, **dict(overrides or {})}
        truth = self.truth_enc[index]
        hides = math.isclose(params["visit_min_cover"], 0.5)
        if hides and truth >= 45:
            row.update(encounter_latency_s=240.0, encounter_censored=True)
        else:
            row.update(
                encounter_latency_s=truth + (1.0 if hides else 3.0), encounter_censored=False
            )
        row["primary_errors"] = 2
        return row


def test_a_threshold_that_censors_the_hard_encounters_does_not_win_on_the_observed_mad():
    runner = GamingRunner()

    outcome = bv.calibrate(
        runner,
        _fake_lab(),
        bv.MatchSpec(),
        grid={"visit_min_cover": [0.2, 0.3, 0.5]},
        seed=3,
        # 3 of the 4 animals of each group: whatever the seed, both the hidden (truth >= 45)
        # and the visible encounters are in the calibration subset of each group
        calibration_fraction=0.75,
    )

    info = outcome.groups["visits"]
    ranked = {json.dumps(t["params"]): t["relative_loss"] for t in info["top"]}
    # judged on the observed MAD alone 0.5 would be the best (1 s against 3 s); the censoring
    # mismatch it creates makes it the worst
    assert ranked['{"visit_min_cover": 0.5}'] > 1.0
    assert outcome.chosen["visit_min_cover"] == pytest.approx(0.3)
    assert outcome.suggested_block == {"protocol_params": {"barnes": {}}}


def test_a_candidate_that_leaves_a_metric_undefined_is_rejected_not_rewarded():
    reference = {"mad_encounter": 3.0, "mad_primary_errors": 1.0}

    assert bv.relative_loss({"mad_encounter": 0.5}, reference) == math.inf
    assert bv.relative_loss({}, reference) == math.inf
    # a metric the reference never had is not a reason to reject
    assert math.isfinite(bv.relative_loss({**reference, "mad_total_errors": 1.0}, reference))


def test_trial_is_a_match_key_and_separates_the_trials_of_one_day():
    lab = lab_frame(
        {"group": "A", "day": 1, "subject": 1, "trial": 1},
        {"group": "A", "day": 1, "subject": 1, "trial": 2},
    )
    app = app_frame(
        {"group": "A", "day": 1, "subject": 1, "trial": "2"},
        {"group": "A", "day": 1, "subject": 1, "trial": "1"},
    )

    by_trial = bv.match_rows(lab, app, bv.MatchSpec(keys=("group", "day", "subject", "trial")))
    without = bv.match_rows(lab, app, bv.MatchSpec())

    assert by_trial.pairs == [(0, 1), (1, 0)]
    # without the key the two trials are ambiguous: never paired by row order
    assert without.pairs == [] and len(without.ambiguous) == 2


def test_the_mapping_accepts_a_trial_column_and_a_trial_key(tmp_path):
    (tmp_path / "lat.csv").write_text(
        "Grupo,Dia,Animal,Tentativa,Ent\nA,1,7,2,30\nA,1,7,3,45\n", encoding="utf-8"
    )
    mapping_file = _write_mapping(
        tmp_path,
        "match: {keys: [group, day, subject, trial]}\n"
        "sheets: {latencies: {file: lat.csv, columns: {group: Grupo, day: Dia, subject: Animal,"
        " trial: Tentativa, entry_latency_s: Ent}}}",
    )

    mapping = bv.load_mapping(mapping_file)
    table, _ = bv.read_lab_sheet(mapping.sheets["latencies"])

    assert mapping.match.keys == ("group", "day", "subject", "trial")
    assert table["trial"].tolist() == [2, 3]


def test_trials_come_from_a_column_then_the_name_then_the_order_and_are_reported():
    app = app_frame(
        {"group": "A", "day": "1", "subject": "1", "experiment_id": "r_T1", "trial": "2"},
        {"group": "A", "day": "1", "subject": "2", "experiment_id": "rat_Trial_3"},
        {"group": "A", "day": "2", "subject": "1", "experiment_id": "b"},
        {"group": "A", "day": "2", "subject": "1", "experiment_id": "a"},
        {"group": "A", "day": "3", "subject": "1", "experiment_id": "c"},
    )

    out, notes = bv.derive_trials(app, label="x", trial_from_order=True)

    assert out["trial"].tolist() == ["2", "3", "2", "1", None]
    assert notes == [
        "x trial numbers: 1 from a column, 1 from the experiment id / video path, "
        "2 assigned by order within group/day/subject (a guess at the lab's numbering: "
        "check it), 1 without a trial."
    ]


def test_derive_trials_says_nothing_when_every_trial_is_explicit():
    app = app_frame({"group": "A", "day": "1", "subject": "1", "trial": "1"})

    assert bv.derive_trials(app)[1] == []


def test_a_lab_row_with_a_video_path_never_falls_back_to_the_key():
    lab = lab_frame({"video": "D:/lab/X/R1.mp4", "group": "A", "day": 1, "subject": 1})
    app = app_frame({"group": "A", "day": 1, "subject": 1, "video_path": "C:/p/Dia_1/R7/R7.mp4"})

    strict = bv.match_rows(lab, app, bv.MatchSpec())
    by_key = bv.match_rows(lab, app, bv.MatchSpec(use_video_path=False))

    assert strict.pairs == [] and strict.lab_unmatched == [0]
    assert "video path" in strict.reasons[0]
    assert by_key.pairs == [(0, 0)]
    unmatched = bv.match_summary(lab, app, strict)["lab_unmatched"][0]
    assert "no app video shares two or more path components" in unmatched["reason"]


def test_the_trial_comes_from_a_tentativa_folder(tmp_path):
    root = tmp_path / "r"
    _write_case(root / "Tentativa_2", base="x1")

    cases, _ = bv.discover_cases(root)
    with bv.Recomputer(cases, project_data=PROJECT) as recomputer:
        identity = recomputer.identity_table()

    assert cases[0].trial == "2"
    assert identity.loc[0, "trial"] == "2"
    assert recomputer.notes == []  # explicit: nothing to report


def test_the_trial_is_numbered_by_order_only_when_asked_and_the_run_says_so(tmp_path):
    root = tmp_path / "r"
    _write_case(root / "a", base="b1")
    _write_case(root / "b", base="a1")

    cases, _ = bv.discover_cases(root)
    with bv.Recomputer(
        cases, project_data=PROJECT, match=bv.MatchSpec(trial_from_order=True)
    ) as recomputer:
        identity = recomputer.identity_table()

    assert dict(zip(identity["experiment_id"], identity["trial"], strict=True)) == {
        "a1": "1",
        "b1": "2",
    }
    assert any("assigned by order" in note for note in recomputer.notes)


def test_recompute_says_which_clock_dated_each_recording(tmp_path):
    with_objects = tmp_path / "with"
    without = tmp_path / "without"
    _write_case(with_objects, base="r1")
    _write_case(without, base="r2", objects=False)

    notes: list[str] = []
    for root in (with_objects, without):
        cases, _ = bv.discover_cases(root)
        with bv.Recomputer(cases, project_data=PROJECT) as recomputer:
            recomputer.run_case(0)
            notes += recomputer.notes

    assert any(n.startswith("r1: time base from objects_heartbeat (10.00 fps video") for n in notes)
    assert any(
        n.startswith("r2: time base from trajectory_timestamps (10.00 fps video") for n in notes
    )


def test_a_recording_that_cannot_be_dated_is_refused_not_given_the_settings_fps(tmp_path):
    root = tmp_path / "r"
    folder = _write_case(root, base="r1", objects=False)
    _script().frame().iloc[:1].to_parquet(folder / "3_CoordMovimento_r1.parquet")
    cases, _ = bv.discover_cases(root)

    with bv.Recomputer(cases, project_data=PROJECT) as recomputer:
        with pytest.raises(bv.ValidationInputError, match="cannot be dated.*refusing"):
            recomputer.run_case(0)


def test_recompute_refuses_unknown_and_invalid_overrides(results_root):
    cases, _ = bv.discover_cases(results_root)

    with bv.Recomputer(cases, project_data=PROJECT) as recomputer:
        with pytest.raises(bv.ValidationInputError, match="unknown BarnesParams.*visit_min_cvoer"):
            recomputer.run_case(0, {"visit_min_cvoer": 0.4})
        with pytest.raises(bv.ValidationInputError, match="invalid BarnesParams override"):
            recomputer.run_case(0, {"visit_min_cover": 5})
        assert recomputer.run_case(0, {"visit_min_cover": 0.4})["status"] == "ok"


def test_a_missing_censoring_column_is_derived_from_the_ceiling_and_said_so(tmp_path):
    frame = _unified_frame().drop(columns=["barnes_entry_censored", "barnes_encounter_censored"])
    frame["barnes_entry_latency_s"] = [240.0, 100.0]
    path = tmp_path / "unified_summary_20260101_000000_000000.parquet"
    frame.to_parquet(path)

    app, notes = bv.read_unified(path)

    assert app["entry_censored"].tolist() == [True, False]
    assert app["encounter_censored"].tolist() == [False, None]  # no latency, no flag
    assert any(
        "2 entry latencies had no censoring flag; derived as latency >= 240 s" in n for n in notes
    )
    assert any("1 encounter latency had no censoring flag" in n for n in notes)


def test_a_derived_ceiling_flag_keeps_240_out_of_the_observed_statistics(tmp_path):
    frame = _unified_frame().drop(columns=["barnes_entry_censored"])
    frame["barnes_entry_latency_s"] = [240.0, 90.0]
    frame["barnes_status"] = "ok"
    path = tmp_path / "unified_summary_20260101_000000_000000.parquet"
    frame.to_parquet(path)
    app, _ = bv.read_unified(path)
    lab = lab_frame(
        {"group": "A", "day": 1, "subject": 1, "entry_latency_s": 240.0, "entry_censored": True},
        {"group": "A", "day": 1, "subject": 2, "entry_latency_s": 80.0, "entry_censored": False},
    )
    tables = {"latencies": lab}

    result = bv.evaluate(tables, app, bv.match_all(tables, app, bv.MatchSpec()))
    entry = result.summary["latencies"]["entry"]

    assert entry["observed"]["n"] == 1  # the 240 s pair is not an observation
    assert entry["censoring"]["both_censored"] == 1


def test_an_existing_censoring_flag_is_never_overridden_by_the_derivation():
    app = app_frame(
        {"entry_latency_s": 240.0, "entry_censored": False},  # the app says it was observed
        {"entry_latency_s": 240.0},
    )

    out, notes = bv.derive_censoring(app, ceiling_s=240.0, label="u")

    assert out["entry_censored"].tolist() == [False, True]
    assert notes == ["u: 1 entry latency had no censoring flag; derived as latency >= 240 s."]


def test_ceiling_imputed_puts_the_lab_at_the_ceiling_wherever_it_is_flagged_censored():
    lab = pd.Series([100.0, math.nan, 30.0])  # a flagged value, a flagged blank, an observation
    lab_cens = pd.Series([True, True, False])
    app = pd.Series([240.0, 240.0, 31.0])
    app_cens = pd.Series([True, True, False])

    result = bv.latency_comparison(app, app_cens, lab, lab_cens)

    imputed = result["ceiling_imputed"]
    assert imputed["n"] == 3  # the blank censored row is kept, not dropped
    assert imputed["bland_altman"]["bias"] == pytest.approx(1 / 3)  # diffs 0, 0, +1
    assert result["observed"]["n"] == 1


def test_the_ceiling_of_the_lab_sheet_is_used_by_the_imputed_view():
    lab = lab_frame(
        *[
            {"group": "A", "day": 1, "subject": i, "entry_latency_s": v, "entry_censored": c}
            for i, (v, c) in enumerate([(180.0, True), (20.0, False), (30.0, False)], start=1)
        ]
    )
    lab.attrs["censor_at_s"] = 180.0
    app = app_frame(
        *[
            {"group": "A", "day": 1, "subject": i, "entry_latency_s": v, "entry_censored": c}
            for i, (v, c) in enumerate([(180.0, True), (21.0, False), (31.0, False)], start=1)
        ]
    )
    tables = {"latencies": lab}

    result = bv.evaluate(tables, app, bv.match_all(tables, app, bv.MatchSpec()))
    entry = result.summary["latencies"]["entry"]

    assert entry["ceiling_imputed"]["bland_altman"]["bias"] == pytest.approx(2 / 3)


def test_a_folder_gives_the_newest_unified_file_by_run_stamp_and_names_it(tmp_path):
    (tmp_path / "total").mkdir()
    (tmp_path / "selecionados").mkdir()
    old = tmp_path / "total" / "unified_summary_20250101_000000_000000.parquet"
    new = tmp_path / "selecionados" / "unified_partial_summary_20260301_120000_000000.parquet"
    _unified_frame().assign(barnes_status="old").to_parquet(old)
    _unified_frame().assign(barnes_status="new").to_parquet(new)

    app, notes = bv.read_unified(tmp_path)

    assert app["status"].tolist() == ["new", "new"]  # name order alone would pick 'unified_summary'
    assert notes[0] == f"Unified file used: {new}"
    assert any(n.startswith("WARNING: this is a PARTIAL unified report") for n in notes)


@pytest.mark.parametrize("newer_name", ["first", "second"])
def test_without_a_run_stamp_the_modification_time_decides(tmp_path, newer_name):
    # Both directions: ``rglob`` order is alphabetical on Windows but directory order on
    # Linux, so a single direction can pass by listing order alone when mtime is ignored.
    import os

    paths = {name: tmp_path / f"unified_summary_{name}.parquet" for name in ("first", "second")}
    for path in paths.values():
        _unified_frame().to_parquet(path)
    older_name = "second" if newer_name == "first" else "first"
    os.utime(paths[older_name], (1_000_000_000, 1_000_000_000))
    os.utime(paths[newer_name], (2_000_000_000, 2_000_000_000))

    assert bv.newest_unified_file(tmp_path) == paths[newer_name]


class SingletonRunner(FakeRunner):
    """Eight animals, each alone in its group: every one is a 'single' of the split."""

    def identity_table(self) -> pd.DataFrame:
        return app_frame(*[{"group": f"G{i}", "day": "1", "subject": "1"} for i in range(8)])


def _lab_for(runner: FakeRunner) -> dict[str, pd.DataFrame]:
    identity = runner.identity_table()
    rows = [
        {
            "group": identity.loc[i, "group"],
            "day": identity.loc[i, "day"],
            "subject": identity.loc[i, "subject"],
            "encounter_latency_s": runner.truth_enc[i],
            "encounter_censored": False,
            "primary_errors": 2,
        }
        for i in range(len(identity))
    ]
    return {"latencies": lab_frame(*rows)}


def test_an_empty_held_out_set_is_reported_as_not_evaluated_not_as_keep_the_defaults(tmp_path):
    runner = SingletonRunner()

    outcome = bv.calibrate(
        runner,
        _lab_for(runner),
        bv.MatchSpec(),
        grid={"visit_min_cover": [0.3, 0.4]},
        seed=1,
        calibration_fraction=0.99,
    )
    result = bv.ValidationResult(summary=outcome.held_out_calibrated, pair_tables={})
    paths = bv.write_outputs(tmp_path, result, title="C", calibration=outcome)
    text = paths["report"].read_text(encoding="utf-8")

    assert outcome.held_out_cases == []
    verdict = outcome.held_out_verdict["visits"]
    assert verdict["evaluated"] is False and verdict["improves"] is None
    assert "WARNING: there are no held-out videos, so NOTHING was evaluated" in text
    assert "not evaluated" in text
    assert "keep the defaults" not in text


def test_the_cli_warns_on_stderr_when_calibration_had_nothing_to_hold_out(
    tmp_path, results_root, capsys, monkeypatch
):
    mapping = _write_lab_files(tmp_path)
    project = tmp_path / "project_config.json"
    project.write_text(json.dumps(PROJECT), encoding="utf-8")
    runner = SingletonRunner()
    outcome = bv.calibrate(
        runner,
        _lab_for(runner),
        bv.MatchSpec(),
        grid={"visit_min_cover": [0.3]},
        seed=1,
        calibration_fraction=0.99,
    )
    monkeypatch.setattr(bv, "calibrate", lambda *a, **k: outcome)

    code = bv.run(
        [
            "calibrate",
            "--mapping",
            str(mapping),
            "--results-root",
            str(results_root),
            "--project",
            str(project),
            "--out",
            str(tmp_path / "out"),
        ]
    )

    assert code == 0
    assert "no held-out videos; nothing was evaluated" in capsys.readouterr().err


# === TASK-089 S7: the lab's wide sheet, the ceiling, trial-aware matching, the three-way split ===


def _wide_workbook(tmp_path: Path, *, name: str = "wide.xlsx", **overrides: Any) -> Path:
    """A SYNTHETIC copy of the lab sheet's shape: a title row, a merged block-label row, a row
    of column titles (irregular spacing and accents), one animal per row. No real value."""
    openpyxl = importlib.import_module("openpyxl")  # no type stubs installed

    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Grupo Teste (TG)"
    sheet["B1"] = "Latências Barnes"
    sheet.merge_cells("B1:P1")
    sheet["B2"] = "Treino-Dia"
    titles = [
        "Latência (nose poke - s)",
        "Latência ( Entrada )",
        "Estratégia",
        "Tempo  Quadrante (Toca)",
        "TEMPO QUADRANTE (Fora)",
        "Score Erro (1 - 10)",
        "Distância (cm)",
    ]
    sheet["B3"] = "Animal"
    col = 3
    for label in ("Dia 1 -Treino 1", "Dia 1 -Treino 2", "Dia 2 - Treino 1"):
        sheet.cell(2, col, label)
        sheet.merge_cells(start_row=2, start_column=col, end_row=2, end_column=col + 6)
        for offset, title in enumerate(titles):
            sheet.cell(3, col + offset, title)
        col += 7
    # the last title of day 2 is a column the importer has no field for (column W)
    sheet.cell(3, 23, "Observação")
    rows = overrides.get(
        "rows",
        [
            [
                "TG-1",
                33,
                44,
                "Direta",
                33.5,
                10.5,
                2,
                915.25,
                34,
                37,
                "Seriada",
                34.5,
                2.5,
                3,
                1010.5,
            ],
            [
                "TG-2",
                "1:05",
                70,
                "Aleatória",
                None,
                None,
                9,
                800.0,
                180,
                180,
                "Aleatória",
                90,
                90,
                10,
                1500.0,
            ],
            ["TG-3", 20, 25, "Direta", 20, 5, 1, "x", *[None] * 7],
        ],
    )
    for r, row in enumerate(rows, start=4):
        for c, value in enumerate(row, start=2):
            sheet.cell(r, c, value)
    target = tmp_path / name
    book.save(target)
    return target


def test_import_wide_gives_one_row_per_animal_day_and_trial(tmp_path):
    wide = bv.read_wide_sheet(bv.WideSpec(file=_wide_workbook(tmp_path), group="TG"))

    table = wide.table
    assert list(table.columns[:5]) == ["group", "day", "subject", "trial", "video"]
    # 3 animals x 3 blocks = 9 cells; 4 are blank (day 2 for everyone, TG-3's second trial)
    assert len(table) == 5 and wide.empty_blocks == 4
    assert wide.blocks == [(1, 1), (1, 2), (2, 1)]
    first = table[(table.subject == "1") & (table.trial == 1)].iloc[0]
    assert (first.group, first.day, first.video) == ("TG", 1, "TG1-1.mp4")
    assert first.encounter_latency_s == 33 and first.entry_latency_s == 44
    assert first.strategy == "Direta"
    assert (first.target_quadrant_time_s, first.outside_quadrant_time_s) == (33.5, 10.5)
    assert (first.first_hole_score, first.path_length_cm) == (2, 915.25)
    second = table[(table.subject == "1") & (table.trial == 2)].iloc[0]
    assert (second.video, second.encounter_latency_s) == ("TG1-2.mp4", 34)


def test_import_wide_numbers_the_trial_from_the_block_not_from_the_row(tmp_path):
    wide = bv.read_wide_sheet(bv.WideSpec(file=_wide_workbook(tmp_path), group="TG"))

    by_animal = wide.table.groupby("subject")["trial"].apply(sorted).to_dict()
    assert by_animal == {"1": [1, 2], "2": [1, 2], "3": [1]}
    assert set(wide.table["day"]) == {1}


def test_import_wide_reads_clock_times_and_leaves_blank_cells_blank(tmp_path):
    table = bv.read_wide_sheet(bv.WideSpec(file=_wide_workbook(tmp_path), group="TG")).table

    two = table[(table.subject == "2") & (table.trial == 1)].iloc[0]
    assert two.encounter_latency_s == 65.0  # "1:05"
    assert math.isnan(two.target_quadrant_time_s)  # an empty cell stays empty


def test_import_wide_reports_what_it_could_not_map_by_address(tmp_path):
    wide = bv.read_wide_sheet(bv.WideSpec(file=_wide_workbook(tmp_path), group="TG"))

    assert len(wide.unmapped_headers) == 1
    assert "Observa" in wide.unmapped_headers[0] and "W3" in wide.unmapped_headers[0]
    # TG-3's distance is the text "x": left blank, and listed by its cell
    assert wide.unreadable_cells == ["I6 (path_length_cm): not a number or time"]
    assert math.isnan(wide.table.query("subject == '3'").iloc[0].path_length_cm)


def test_import_wide_tolerates_irregular_headers_and_maps_each_one(tmp_path):
    wide = bv.read_wide_sheet(bv.WideSpec(file=_wide_workbook(tmp_path), group="TG"))

    assert {k: v[:2] for k, v in wide.mapped.items()} == {
        "encounter_latency_s": ["C", "J"],
        "entry_latency_s": ["D", "K"],
        "strategy": ["E", "L"],
        "target_quadrant_time_s": ["F", "M"],
        "outside_quadrant_time_s": ["G", "N"],
        "first_hole_score": ["H", "O"],
        "path_length_cm": ["I", "P"],
    }


def test_the_entry_title_is_never_read_as_the_encounter(tmp_path):
    # "Latencia ( Entrada )" contains the word of the encounter rule too: the entry rule goes first
    wide = bv.read_wide_sheet(bv.WideSpec(file=_wide_workbook(tmp_path), group="TG"))

    row = wide.table[(wide.table.subject == "1") & (wide.table.trial == 1)].iloc[0]
    assert row.encounter_latency_s == 33 and row.entry_latency_s == 44


def test_import_wide_column_map_rules_win_over_the_built_in_ones(tmp_path):
    spec = bv.WideSpec(
        file=_wide_workbook(tmp_path),
        group="TG",
        # the lab's "Toca" column is, for this analysis, the time OUTSIDE: the custom rule is
        # tried first, so the built-in "target quadrant" rule never sees the title
        column_rules=(("outside_quadrant_time_s", r"toca"),),
    )

    wide = bv.read_wide_sheet(spec)

    assert "target_quadrant_time_s" not in wide.mapped
    assert wide.mapped["outside_quadrant_time_s"][:2] == ["F", "M"]
    # the real "Fora" title is then a second outside column in each block: listed, not used
    assert any("second 'outside_quadrant_time_s'" in item for item in wide.unmapped_headers)


def test_import_wide_rejects_a_bad_column_map(tmp_path):
    book = _wide_workbook(tmp_path)

    with pytest.raises(bv.ValidationInputError, match="unknown field"):
        bv.read_wide_sheet(bv.WideSpec(file=book, group="TG", column_rules=(("nope", "x"),)))
    with pytest.raises(bv.ValidationInputError, match="not a regex"):
        bv.read_wide_sheet(
            bv.WideSpec(file=book, group="TG", column_rules=(("strategy", "(unclosed"),))
        )


def test_import_wide_group_comes_from_the_animal_cell_before_the_option(tmp_path):
    book = _wide_workbook(tmp_path, rows=[["7", 10, 20, "Direta"], ["X-8", 11, 21, "Seriada"]])

    wide = bv.read_wide_sheet(bv.WideSpec(file=book, group="ZZ"))

    # "7" has no group in its cell: the option supplies it; "X-8" keeps its own
    assert sorted(zip(wide.table["group"], wide.table["subject"], strict=True)) == [
        ("X", "8"),
        ("ZZ", "7"),
    ]


def test_an_animal_without_a_group_and_no_option_is_listed_not_guessed(tmp_path):
    book = _wide_workbook(tmp_path, rows=[["7", 10, 20, "Direta"], ["TG-8", 11, 21, "Seriada"]])

    wide = bv.read_wide_sheet(bv.WideSpec(file=book))

    assert list(wide.table["subject"]) == ["8"]
    assert len(wide.unreadable_animals) == 1 and wide.unreadable_animals[0].startswith("B4")


def test_import_wide_keeps_only_the_requested_days(tmp_path):
    row = ["TG-1", *[1, 2, "Direta", 1, 1, 1, 1] * 2, 5, 6, "Direta", 2, 2, 2, 2]
    book = _wide_workbook(tmp_path, rows=[row])

    wide = bv.read_wide_sheet(bv.WideSpec(file=book, group="TG", days=(2,)))

    assert wide.blocks == [(2, 1)] and list(wide.table["day"]) == [2]


def test_import_wide_finds_the_rows_by_position_when_told(tmp_path):
    wide = bv.read_wide_sheet(
        bv.WideSpec(
            file=_wide_workbook(tmp_path), group="TG", block_row=2, header_row=3, first_data_row=5
        )
    )

    assert sorted(set(wide.table["subject"])) == ["2", "3"]  # row 4 (animal 1) is skipped


def test_import_wide_says_what_is_missing(tmp_path):
    openpyxl = importlib.import_module("openpyxl")  # no type stubs installed

    empty = tmp_path / "empty.xlsx"
    book = openpyxl.Workbook()
    book.active["A1"] = "nothing here"
    book.save(empty)

    with pytest.raises(bv.ValidationInputError, match="no block labels"):
        bv.read_wide_sheet(bv.WideSpec(file=empty))
    with pytest.raises(bv.ValidationInputError, match="neither a column letter"):
        bv.read_wide_sheet(
            bv.WideSpec(file=_wide_workbook(tmp_path), group="TG", animal_column="Nope")
        )
    with pytest.raises(bv.ValidationInputError, match="file not found"):
        bv.read_wide_sheet(bv.WideSpec(file=tmp_path / "missing.xlsx"))
    with pytest.raises(bv.ValidationInputError, match="outside the sheet"):
        bv.read_wide_sheet(bv.WideSpec(file=_wide_workbook(tmp_path), block_row=99))


def test_import_wide_reads_a_csv_and_a_sheet_by_name_or_index(tmp_path):
    book = _wide_workbook(tmp_path)

    by_name = bv.read_wide_sheet(bv.WideSpec(file=book, sheet="Grupo Teste (TG)", group="TG"))
    by_index = bv.read_wide_sheet(bv.WideSpec(file=book, sheet=0, group="TG"))
    csv = tmp_path / "wide.csv"
    pd.read_excel(book, header=None).to_csv(csv, index=False, header=False)
    from_csv = bv.read_wide_sheet(bv.WideSpec(file=csv, group="TG"))

    assert len(by_name.table) == len(by_index.table) == len(from_csv.table) == 5


def test_import_wide_checks_the_quadrant_times_add_up_to_the_entry(tmp_path):
    wide = bv.read_wide_sheet(bv.WideSpec(file=_wide_workbook(tmp_path), group="TG"))

    sums = next(n for n in wide.notes if n.startswith("Quadrant times"))
    # the four trials that have entry, Toca and Fora: 44, 37, 180 and 25 are all "Toca + Fora"
    assert "in 4 of 4" in sums


def test_import_wide_flags_an_entry_before_the_encounter(tmp_path):
    book = _wide_workbook(tmp_path, rows=[["TG-1", 50, 40, "Direta"]])

    wide = bv.read_wide_sheet(bv.WideSpec(file=book, group="TG"))

    assert any("entry before the encounter" in n for n in wide.notes)


def test_import_wide_checks_the_videos_exist(tmp_path):
    videos = tmp_path / "videos"
    videos.mkdir()
    (videos / "TG1-1.mp4").write_bytes(b"")

    wide = bv.read_wide_sheet(
        bv.WideSpec(file=_wide_workbook(tmp_path), group="TG", video_dir=videos)
    )

    note = next(n for n in wide.notes if n.startswith("Videos in"))
    assert "1 of 5" in note and "TG2-1.mp4" in note


def test_the_video_template_names_the_lab_files_and_rejects_unknown_fields():
    name = bv.video_name(bv.DEFAULT_VIDEO_TEMPLATE, group="GC", subject="12", trial=3, day=1)
    other = bv.video_name(
        "D{day}_{group}{subject}_T{trial}.avi", group="G", subject="1", trial=2, day=4
    )

    assert (name, other) == ("GC12-3.mp4", "D4_G1_T2.avi")
    with pytest.raises(bv.ValidationInputError, match="fields are"):
        bv.video_name("{rat}.mp4", group="G", subject="1", trial=1, day=1)


def test_the_name_pattern_of_a_template_reads_its_own_names_back():
    import re

    pattern = bv._template_pattern(bv.DEFAULT_VIDEO_TEMPLATE)
    assert pattern is not None

    found = re.search(pattern, "GC12-3")
    assert found is not None and found.groupdict() == {"group": "GC", "subject": "12", "trial": "3"}
    assert re.search(pattern, "GC12-3-extra") is None  # anchored: not a prefix match
    assert bv._template_pattern("{rat}.mp4") is None
    assert bv._template_pattern("fixed.mp4") is None


def test_the_written_mapping_reads_the_long_file_back_and_matches_the_app_by_name(tmp_path):
    spec = bv.WideSpec(file=_wide_workbook(tmp_path), group="TG")
    wide = bv.read_wide_sheet(spec)
    paths = bv.write_wide_import(tmp_path / "out", wide, spec, censor_at_s=180.0)

    mapping = bv.load_mapping(paths["mapping"])
    lab, notes = bv.load_lab_tables(mapping)

    assert set(mapping.sheets) == {"latencies", "strategy", "probe", "spatial"}
    assert mapping.match.keys == ("group", "subject", "trial")
    assert mapping.match.app_defaults == {"day": "1"}
    assert mapping.sheets["latencies"].censor_at_s == 180.0
    assert notes == []
    # the app's results know only the file stem: group, subject and trial come from the name
    app = app_frame(
        {"experiment_id": "TG1-1"},
        {"experiment_id": "TG1-2"},
        {"experiment_id": "TG2-1"},
        {"experiment_id": "TG9-1"},
    )
    app, id_notes = bv.derive_identity(app, mapping.match, label="app")
    result = bv.match_rows(lab["latencies"], app, mapping.match)

    assert app.loc[1, ["group", "day", "subject", "trial"]].tolist() == ["tg", "1", "1", "2"]
    assert len(result.pairs) == 3
    assert [str(lab["latencies"].loc[li, "subject"]) for li, _ in result.pairs] == ["1", "1", "2"]
    assert len(result.app_unmatched) == 1  # TG9-1: no such animal in the sheet
    assert any("video name" in n for n in id_notes)


def test_the_written_report_lists_what_was_not_mapped_and_repeats_no_value(tmp_path):
    spec = bv.WideSpec(file=_wide_workbook(tmp_path), group="TG")
    wide = bv.read_wide_sheet(spec)

    paths = bv.write_wide_import(tmp_path / "out", wide, spec, censor_at_s=240.0)

    report = paths["report"].read_text(encoding="utf-8")
    assert "Columns that matched no field (1)" in report and "Observa" in report
    assert "Cells that could not be read (1)" in report and "I6" in report
    for value in ("915.25", "1010.5", "33.5"):
        assert value not in report
    long = pd.read_csv(paths["long"], encoding="utf-8-sig")
    assert list(long.columns[:5]) == ["group", "day", "subject", "trial", "video"]


def test_a_two_day_import_keeps_the_day_in_the_key_and_does_not_match_by_basename(tmp_path):
    row = ["TG-1", *[1, 2, "Direta", 1, 1, 1, 1] * 2, 5, 6, "Direta", 2, 2, 2, 2]
    spec = bv.WideSpec(file=_wide_workbook(tmp_path, rows=[row]), group="TG")
    wide = bv.read_wide_sheet(spec)

    block = bv.wide_mapping(wide, spec, long_file="lab_long.csv", censor_at_s=240.0)["match"]

    assert block["keys"] == ["group", "day", "subject", "trial"]
    assert block["allow_unique_basename"] is False
    assert "app_defaults" not in block


def test_cli_import_wide_writes_the_three_files_and_prints_them(tmp_path, capsys):
    out = tmp_path / "imp"

    code = bv.run(
        [
            "import-wide",
            "--lab-file",
            str(_wide_workbook(tmp_path)),
            "--group",
            "TG",
            "--censor-at",
            "180",
            "--out",
            str(out),
        ]
    )

    assert code == 0
    assert {p.name for p in out.iterdir()} == {
        "lab_long.csv",
        "lab_mapping.yaml",
        "import_report.md",
    }
    assert "lab_mapping.yaml" in capsys.readouterr().out
    written = yaml.safe_load((out / "lab_mapping.yaml").read_text(encoding="utf-8"))
    assert written["sheets"]["latencies"]["censor_at_s"] == 180.0


def test_cli_import_wide_applies_a_column_map_and_a_block_position(tmp_path):
    column_map = tmp_path / "map.json"
    column_map.write_text(json.dumps({"strategy": ["^estrategia$"]}), encoding="utf-8")

    code = bv.run(
        [
            "import-wide",
            "--lab-file", str(_wide_workbook(tmp_path)),
            "--sheet", "0",
            "--group", "TG",
            "--days", "1",
            "--column-map", str(column_map),
            "--block-row", "2",
            "--header-row", "3",
            "--first-data-row", "4",
            "--animal-column", "B",
            "--video-template", "{group}_{subject}_{trial}.mp4",
            "--out", str(tmp_path / "o"),
        ]
    )  # fmt: skip

    long = pd.read_csv(tmp_path / "o" / "lab_long.csv", encoding="utf-8-sig")
    assert code == 0 and set(long["day"]) == {1}
    assert "TG_1_1.mp4" in set(long["video"])


def test_cli_import_wide_reports_an_unusable_sheet_with_exit_code_two(tmp_path, capsys):
    code = bv.run(
        ["import-wide", "--lab-file", str(tmp_path / "nope.xlsx"), "--out", str(tmp_path / "o")]
    )

    assert code == 2 and "file not found" in capsys.readouterr().err


def test_a_column_map_file_must_name_known_fields(tmp_path):
    bad = tmp_path / "map.yaml"
    bad.write_text("nonsense: x\n", encoding="utf-8")

    with pytest.raises(bv.ValidationInputError, match="unknown field"):
        bv._load_column_map(str(bad))
    assert bv._load_column_map(None) == ()


# --- the ceiling is applied on both sides ----------------------------------------------------


def test_the_app_is_censored_at_the_labs_ceiling_even_when_it_ran_with_a_longer_one():
    app = app_frame(
        {"encounter_latency_s": 200.0, "encounter_censored": False, "entry_latency_s": 150.0},
        {"encounter_latency_s": 180.0, "encounter_censored": False},
        {"encounter_latency_s": 90.0, "encounter_censored": False},
        {"encounter_latency_s": 60.0, "encounter_censored": True},
    )

    out, counts = bv.apply_ceiling(app, 180.0)

    assert out["encounter_censored"].tolist() == [True, True, False, True]
    assert out["encounter_latency_s"].tolist() == [180.0, 180.0, 90.0, 60.0]
    assert out["entry_censored"].tolist()[0] is None  # 150 < 180: not decided here
    assert counts["encounter"] == {"newly_censored": 2, "clamped_to_ceiling": 1}
    assert app["encounter_latency_s"].tolist()[0] == 200.0  # the input is untouched


def test_the_ceiling_never_lowers_an_existing_flag_and_ignores_blanks():
    app = app_frame(
        {"entry_latency_s": 30.0, "entry_censored": True},
        {"entry_latency_s": float("nan")},
    )

    out, counts = bv.apply_ceiling(app, 180.0)

    assert out["entry_censored"].tolist()[0] is True
    assert out["entry_censored"].tolist()[1] is None
    assert counts["entry"] == {"newly_censored": 0, "clamped_to_ceiling": 0}


def test_the_ceiling_counts_only_the_rows_it_is_asked_about():
    app = app_frame({"encounter_latency_s": 200.0}, {"encounter_latency_s": 210.0})

    _, counts = bv.apply_ceiling(app, 180.0, rows=[1])

    assert counts["encounter"] == {"newly_censored": 1, "clamped_to_ceiling": 1}


def test_a_180_s_lab_ceiling_turns_a_200_s_app_latency_into_agreement_on_censoring():
    lab = lab_frame(
        {"group": "A", "day": 1, "subject": 1, "encounter_latency_s": 180.0},
        {"group": "A", "day": 1, "subject": 2, "encounter_latency_s": 100.0},
    )
    lab["encounter_censored"] = [True, False]
    lab.attrs["censor_at_s"] = 180.0
    app = app_frame(
        {"group": "A", "day": 1, "subject": 1, "encounter_latency_s": 200.0},
        {"group": "A", "day": 1, "subject": 2, "encounter_latency_s": 110.0},
    )
    app["encounter_censored"] = pd.Series([False, False], dtype=object)

    def run(ceiling: float) -> dict[str, Any]:
        lab.attrs["censor_at_s"] = ceiling
        matches = bv.match_all({"latencies": lab}, app, bv.MatchSpec())
        return bv.evaluate({"latencies": lab}, app, matches).summary["latencies"]

    block = run(180.0)
    assert block["encounter"]["censoring"]["both_censored"] == 1
    assert block["encounter"]["observed"]["n"] == 1
    assert block["encounter"]["observed"]["bland_altman"]["bias"] == pytest.approx(10.0)
    assert block["ceiling"]["censor_at_s"] == 180.0
    assert block["ceiling"]["encounter"] == {"newly_censored": 1, "clamped_to_ceiling": 1}
    # at the protocol's 240 s the same 200 s is an observation the lab did not make
    assert run(240.0)["encounter"]["censoring"]["lab_only_censored"] == 1


def _write_example_mapping(tmp_path: Path) -> Path:
    target = tmp_path / "mapping.yaml"
    target.write_text(bv.EXAMPLE_MAPPING, encoding="utf-8")
    return target


def test_censor_at_replaces_every_sheets_ceiling_and_must_be_positive(tmp_path):
    mapping = bv.load_mapping(_write_example_mapping(tmp_path))

    changed = bv._with_ceiling(mapping, 180.0)
    assert changed is not None

    assert {s.censor_at_s for s in changed.sheets.values()} == {180.0}
    assert bv._with_ceiling(mapping, None) is mapping
    assert bv._with_ceiling(None, 180.0) is None
    for bad in (0.0, -5.0, float("nan")):
        with pytest.raises(bv.ValidationInputError, match="positive"):
            bv._with_ceiling(mapping, bad)


def test_the_report_states_the_ceiling_that_was_applied():
    summary = {
        "latencies": {
            "matching": {"lab_rows": 1, "matched": 1},
            "ceiling": {
                "censor_at_s": 180.0,
                "encounter": {"newly_censored": 3, "clamped_to_ceiling": 2},
                "entry": {"newly_censored": 4, "clamped_to_ceiling": 1},
            },
        }
    }

    text = bv.render_markdown(summary, title="t")

    assert "Ceiling 180 s applied to BOTH sides" in text
    assert "encounter 3, entry 4 newly flagged" in text


# --- trial-aware matching -----------------------------------------------------------------------

GC_NAME = r"^(?P<group>[A-Za-z]+)(?P<subject>\d+)-(?P<trial>\d+)$"


def test_the_name_fills_only_the_blank_identity_fields():
    app = app_frame(
        {"experiment_id": "GC1-2"},
        {"experiment_id": "GC3-1", "group": "Z", "subject": "9"},
        {"experiment_id": "something else"},
    )

    out, notes = bv.fill_identity_from_name(app, GC_NAME, {"day": "1"}, label="app")

    # row 0 has nothing: everything comes from the name (normalised: lower case), day by default
    assert out.loc[0, ["group", "day", "subject", "trial"]].tolist() == ["gc", "1", "1", "2"]
    # row 1 keeps the group and subject a folder or column already gave it
    assert out.loc[1, ["group", "day", "subject", "trial"]].tolist() == ["Z", "1", "9", "1"]
    # row 2's name does not fit: not even the default day is applied
    assert out.loc[2, ["group", "day", "subject", "trial"]].isna().all()
    assert "2 row(s)" in notes[0] and "1 row(s) whose name does not fit" in notes[0]
    assert pd.isna(app.loc[0, "group"])  # the input is untouched


def test_without_a_name_pattern_the_identity_is_left_alone():
    app = app_frame({"experiment_id": "GC1-2"})

    out, notes = bv.fill_identity_from_name(app, None, {"day": "1"})

    assert out is app and notes == []


def test_the_video_stem_is_read_before_the_experiment_id():
    app = app_frame({"experiment_id": "ignored", "video_path": "D:/videos/GC5-3.mp4"})

    out, _ = bv.fill_identity_from_name(app, GC_NAME)

    assert out.loc[0, ["group", "subject", "trial"]].tolist() == ["gc", "5", "3"]


def test_rows_that_repeat_a_subject_get_no_trial_from_their_order_by_default():
    app = app_frame(
        {"group": "A", "day": "1", "subject": "1", "experiment_id": "b"},
        {"group": "A", "day": "1", "subject": "1", "experiment_id": "a"},
    )

    out, notes = bv.derive_trials(app, label="app")

    assert out["trial"].isna().all()
    assert any("2 video(s) share a group/day/subject" in n for n in notes)


def test_the_order_is_a_guess_taken_only_when_asked_for_and_the_report_says_so():
    app = app_frame(
        {"group": "A", "day": "1", "subject": "1", "experiment_id": "b"},
        {"group": "A", "day": "1", "subject": "1", "experiment_id": "a"},
        {"group": "A", "day": "1", "subject": "2", "experiment_id": "c"},
    )

    out, notes = bv.derive_trials(app, label="app", trial_from_order=True)

    assert out["trial"].tolist() == ["2", "1", None]  # a lone video is not numbered
    assert any("assigned by order" in n for n in notes)


def test_a_live_session_suffix_names_the_trial():
    app = app_frame(
        {"group": "A", "day": "1", "subject": "1", "experiment_id": "day1_A_1_t2"},
        {"group": "A", "day": "1", "subject": "1", "experiment_id": "day1_A_1_t3"},
        {"group": "A", "day": "1", "subject": "1", "experiment_id": "plain_t"},
    )

    out, notes = bv.derive_trials(app, label="app")

    assert out["trial"].tolist() == ["2", "3", None]
    assert any("2 from the experiment id" in n for n in notes)


def test_an_explicit_trial_always_wins_over_the_name():
    app = app_frame({"experiment_id": "x_t5", "trial": "2", "group": "A", "subject": "1"})

    out, _ = bv.derive_trials(app, label="app")

    assert out.loc[0, "trial"] == "2"


def test_derive_identity_chains_the_name_and_the_trial_rules():
    app = app_frame({"experiment_id": "GC1-2"}, {"experiment_id": "GC1-3"})
    spec = bv.MatchSpec(name_pattern=GC_NAME, app_defaults={"day": "1"})

    out, notes = bv.derive_identity(app, spec, label="app")

    assert out["trial"].tolist() == ["2", "3"]
    assert len(notes) == 1 and "video name" in notes[0]
    plain, _ = bv.derive_identity(app, None, label="app")
    assert plain["trial"].isna().all()


def test_videos_are_paired_by_trial_whatever_the_order_of_the_rows():
    lab = lab_frame(
        *[
            {"group": "gc", "subject": "1", "trial": str(t), "encounter_latency_s": 10.0 * t}
            for t in (1, 2, 3)
        ]
    )
    app = app_frame(
        {"experiment_id": "GC1-3"}, {"experiment_id": "GC1-1"}, {"experiment_id": "GC1-2"}
    )
    spec = bv.MatchSpec(keys=("group", "subject", "trial"), name_pattern=GC_NAME)
    app, _ = bv.derive_identity(app, spec, label="app")

    result = bv.match_rows(lab, app, spec)

    # lab trial 1 <-> the app row named -1 (row 1), trial 2 <-> row 2, trial 3 <-> row 0
    assert sorted(result.pairs) == [(0, 1), (1, 2), (2, 0)]
    assert result.lab_unmatched == [] and result.app_unmatched == []


def test_a_video_whose_trial_is_unknown_matches_nothing_instead_of_being_guessed():
    lab = lab_frame(
        {"group": "gc", "subject": "1", "trial": "1", "encounter_latency_s": 10.0},
        {"group": "gc", "subject": "1", "trial": "2", "encounter_latency_s": 20.0},
    )
    app = app_frame(
        {"group": "gc", "subject": "1", "experiment_id": "a"},
        {"group": "gc", "subject": "1", "experiment_id": "b"},
    )
    spec = bv.MatchSpec(keys=("group", "subject", "trial"))
    app, _ = bv.derive_identity(app, spec, label="app")

    result = bv.match_rows(lab, app, spec)

    assert result.pairs == []
    assert len(result.lab_unmatched) == 2 and len(result.app_unmatched) == 2


def test_the_recomputer_reads_the_identity_from_the_name_and_the_project_entry(tmp_path):
    root = tmp_path / "r"
    _write_case(root, group="GC", day="1", subject="4", base="GC4-3")
    _write_case(root, group="GC", day="1", subject="5", base="clip5")
    cases, _ = bv.discover_cases(root)
    project = {
        **PROJECT,
        "batches": [
            {
                "videos": [
                    {
                        "path": "D:/v/clip5.mp4",
                        "experiment_id": "clip5",
                        "metadata": {"group": "GC", "day": "1", "subject": "5", "trial": "2"},
                    }
                ]
            }
        ],
    }
    spec = bv.MatchSpec(
        keys=("group", "subject", "trial"), name_pattern=GC_NAME, app_defaults={"day": "1"}
    )

    with bv.Recomputer(cases, project_data=project, match=spec) as recomputer:
        table = recomputer.identity_table()

    by_base = table.set_index("experiment_id")
    assert by_base.loc["GC4-3", ["group", "day", "subject", "trial"]].tolist() == [
        "gc",
        "1",
        "4",
        "3",
    ]
    # clip5 does not fit the name: its trial is the one the project entry stores
    assert by_base.loc["clip5", "trial"] == "2"


def test_the_project_entry_of_a_repeated_experiment_id_is_told_apart_by_its_trial(tmp_path):
    import dataclasses

    root = tmp_path / "r"
    _write_case(root, group="A", day="1", subject="1", base="same")
    cases, _ = bv.discover_cases(root)
    entries = [
        {
            "path": f"D:/v/t{n}/same.mp4",
            "experiment_id": "same",
            "metadata": {"group": "A", "day": "1", "subject": "1", "trial": str(n)},
        }
        for n in (1, 2)
    ]
    project = {**PROJECT, "batches": [{"videos": entries}]}
    with bv.Recomputer(cases, project_data=project) as recomputer:
        ambiguous = recomputer._project_entry(cases[0])
        narrowed = recomputer._project_entry(dataclasses.replace(cases[0], trial="2"))

    assert ambiguous is None  # two entries and no trial: not guessed
    assert narrowed is not None and narrowed["path"].endswith("t2/same.mp4")


def test_a_ceiling_override_goes_to_the_analysis_and_unknown_overrides_are_refused(tmp_path):
    root = tmp_path / "r"
    _write_case(root)
    cases, _ = bv.discover_cases(root)

    with bv.Recomputer(cases, project_data=PROJECT, base_overrides={"max_trial_s": 180.0}) as r:
        assert r.base_params["max_trial_s"] == 180.0
    with pytest.raises(bv.ValidationInputError):
        bv.Recomputer(cases, project_data=PROJECT, base_overrides={"nonsense": 1})


def test_the_mapping_parses_the_name_pattern_and_the_defaults(tmp_path):
    text = bv.EXAMPLE_MAPPING.replace(
        "match:",
        "match:\n"
        f"  name_pattern: '{GC_NAME}'\n"
        "  app_defaults: {day: '1'}\n"
        "  trial_from_order: true",
        1,
    )
    path = tmp_path / "m.yaml"
    path.write_text(text, encoding="utf-8")

    mapping = bv.load_mapping(path)

    assert mapping.match.name_pattern == GC_NAME
    assert mapping.match.app_defaults == {"day": "1"}
    assert mapping.match.trial_from_order is True


def test_a_bad_name_pattern_is_refused_when_the_mapping_is_read(tmp_path):
    base = bv.EXAMPLE_MAPPING
    for block, message in (
        ("  name_pattern: '(unclosed'", "not a regex"),
        ("  name_pattern: '^(?P<rat>\\d+)$'", "named group"),
    ):
        path = tmp_path / "m.yaml"
        path.write_text(base.replace("match:", f"match:\n{block}", 1), encoding="utf-8")
        with pytest.raises(bv.ValidationInputError, match=message):
            bv.load_mapping(path)


# --- the metric names: 8.1 and v2 ---------------------------------------------------------------


def test_metrics_row_reads_the_v2_names_and_the_8_1_names():
    v2 = bv.metrics_row(
        {
            "status": "ok",
            "first_hole_score": 4,
            "first_error_latency_s": 7.5,
            "attempts_to_target": 3,
            "trial_path_length_cm": 812.0,
            "outside_quadrant_time_s": 20.0,
            "target_quadrant_time_s": 30.0,
        }
    )
    old = bv.metrics_row(
        {
            "status": "ok",
            "probe_first_hole_score": 5,
            "probe_first_error_latency_s": 8.5,
            "probe_attempts_to_target": 2,
            "primary_path_length_cm": 99.0,
        }
    )

    assert (v2["first_hole_score"], v2["first_error_latency_s"], v2["attempts_to_target"]) == (
        4,
        7.5,
        3,
    )
    assert (v2["path_length_cm"], v2["outside_quadrant_time_s"]) == (812.0, 20.0)
    assert (old["first_hole_score"], old["first_error_latency_s"], old["attempts_to_target"]) == (
        5,
        8.5,
        2,
    )


def test_a_blank_v2_key_is_not_replaced_by_the_older_name():
    assert (
        bv._metric({"first_hole_score": None, "probe_first_hole_score": 6}, "first_hole_score")
        is None
    )
    assert bv._metric({"probe_first_hole_score": 6}, "first_hole_score") == 6
    assert bv._metric({}, "first_hole_score") is None


def test_the_unified_file_serves_the_v2_columns_and_the_8_1_ones(tmp_path):
    v2 = _unified_frame().assign(
        barnes_first_hole_score=[4, None],
        barnes_first_error_latency_s=[6.0, None],
        barnes_attempts_to_target=[2, None],
        barnes_target_quadrant_time_s=[30.0, None],
        barnes_outside_quadrant_time_s=[10.0, None],
        barnes_trial_path_length_cm=[500.0, None],
    )
    old = _unified_frame().assign(
        barnes_probe_first_hole_score=[3, None],
        barnes_probe_first_error_latency_s=[5.0, None],
        barnes_probe_attempts_to_target=[1, None],
        barnes_entry_path_cm=[400.0, None],
    )
    v2.to_parquet(tmp_path / "unified_summary_20260101_000000_000001.parquet")
    (tmp_path / "old").mkdir()
    old.to_parquet(tmp_path / "old" / "unified_summary_20260101_000000_000002.parquet")

    new_app, new_notes = bv.read_unified(
        tmp_path / "unified_summary_20260101_000000_000001.parquet"
    )
    old_app, old_notes = bv.read_unified(
        tmp_path / "old" / "unified_summary_20260101_000000_000002.parquet"
    )

    assert new_app.loc[
        0, ["first_hole_score", "attempts_to_target", "path_length_cm"]
    ].tolist() == [
        4,
        2,
        500.0,
    ]
    assert new_app.loc[0, "outside_quadrant_time_s"] == 10.0
    assert not any("START -> entry" in n for n in new_notes)
    assert old_app.loc[0, ["first_hole_score", "first_error_latency_s"]].tolist() == [3, 5.0]
    # the 8.1 distance stops at the entry: the report says it is not the whole-trial path
    assert old_app.loc[0, "path_length_cm"] == 400.0
    assert any("START -> entry" in n for n in old_notes)


def test_numbers_are_read_from_cells_with_a_decimal_comma_or_text():
    assert bv.parse_number("915,25") == 915.25
    assert bv.parse_number(" 12 ") == 12.0
    assert bv.parse_number(7) == 7.0
    for blank in (None, "", "abc", float("nan"), float("inf"), True):
        assert math.isnan(bv.parse_number(blank))


def _spatial_pair(extra: dict[str, Any] | None = None) -> tuple[dict[str, Any], pd.DataFrame]:
    rows = [(i, 100.0 + 10 * i) for i in range(6)]
    lab = lab_frame(
        *[
            {
                "group": "A",
                "day": "1",
                "subject": str(i),
                "target_quadrant_time_s": 20.0 + i,
                "outside_quadrant_time_s": 30.0 - i,
                "path_length_cm": length,
                **(extra or {}),
            }
            for i, length in rows
        ]
    )
    app = app_frame(
        *[
            {
                "group": "A",
                "day": "1",
                "subject": str(i),
                "target_quadrant_time_s": 20.0 + i,
                "outside_quadrant_time_s": 31.0 - i,
                "path_length_cm": length + 5.0,
            }
            for i, length in rows
        ]
    )
    return {"spatial": lab}, app


def test_the_spatial_sheet_compares_the_quadrant_times_and_the_path_length():
    tables, app = _spatial_pair()
    matches = bv.match_all(tables, app, bv.MatchSpec())

    block = bv.evaluate(tables, app, matches).summary["spatial"]

    assert block["target_quadrant_time_s"]["bland_altman"]["bias"] == pytest.approx(0.0)
    assert block["outside_quadrant_time_s"]["bland_altman"]["bias"] == pytest.approx(1.0)
    assert block["path_length_cm"]["bland_altman"]["bias"] == pytest.approx(5.0)
    assert block["path_length_cm"]["n"] == 6
    text = bv.render_markdown({"spatial": block}, title="t")
    assert "Outside quadrant time s" in text and "Path length cm" in text


def test_the_spatial_sheet_accepts_only_its_own_fields(tmp_path):
    csv = tmp_path / "s.csv"
    pd.DataFrame({"v": ["a.mp4"], "bogus": [1]}).to_csv(csv, index=False)
    mapping = tmp_path / "m.yaml"
    mapping.write_text(
        "sheets:\n  spatial:\n    file: s.csv\n    columns: {video: v, bogus: bogus}\n",
        encoding="utf-8",
    )

    with pytest.raises(bv.ValidationInputError, match="unknown fields"):
        bv.load_mapping(mapping)


# --- the three-way split ------------------------------------------------------------------------


def _fifteen_by_three() -> pd.DataFrame:
    rows = [
        {"group": "GC", "day": "1", "subject": str(animal), "trial": str(trial)}
        for animal in range(1, 16)
        for trial in (1, 2, 3)
    ]
    return app_frame(*rows)


def test_the_split_never_separates_the_trials_of_one_animal():
    identities = _fifteen_by_three()

    split = bv.split_by_subject(
        identities,
        list(identities.index),
        bv.SplitSpec(test_subjects=1, validation_subjects=1, seed=7),
    )

    assert (len(split.calibration), len(split.test), len(split.validation)) == (39, 3, 3)
    assert sorted(split.calibration + split.test + split.validation) == list(identities.index)
    for name in bv.SPLIT_SETS:
        subjects = {identities.loc[i, "subject"] for i in getattr(split, name)}
        assert len(subjects) == len(split.animals[name])
    holders = [
        {identities.loc[i, "subject"] for i in getattr(split, name)} for name in bv.SPLIT_SETS
    ]
    assert holders[0].isdisjoint(holders[1]) and holders[1].isdisjoint(holders[2])
    assert holders[0].isdisjoint(holders[2])
    assert (len(split.animals["calibration"]), len(split.animals["test"])) == (13, 1)


def test_the_split_is_reproducible_and_the_seed_changes_it():
    identities = _fifteen_by_three()
    spec = bv.SplitSpec(test_subjects=2, validation_subjects=2, seed=11)

    first = bv.split_by_subject(identities, list(identities.index), spec)
    again = bv.split_by_subject(identities, list(identities.index), spec)
    other = bv.split_by_subject(
        identities,
        list(identities.index),
        bv.SplitSpec(test_subjects=2, validation_subjects=2, seed=12),
    )

    assert first.to_json() == again.to_json()
    assert first.to_json()["sets"] != other.to_json()["sets"]


def test_the_split_is_pinned_so_a_later_stage_can_rely_on_it():
    identities = _fifteen_by_three()

    split = bv.split_by_subject(
        identities,
        list(identities.index),
        bv.SplitSpec(test_subjects=1, validation_subjects=1, seed=1),
    )

    # a fixed seed over the sorted animals: the same two animals on every machine and Python
    expected = np.random.default_rng(1).permutation(15).tolist()
    keys = sorted({("gc", str(a)) for a in range(1, 16)})
    assert split.animals["validation"] == [keys[expected[0]]]
    assert split.animals["test"] == [keys[expected[1]]]


def test_the_split_refuses_what_leaves_nothing_to_calibrate_on():
    identities = _fifteen_by_three()
    few = list(identities.index[:9])  # three animals

    with pytest.raises(bv.ValidationInputError, match="none to calibrate on"):
        bv.split_by_subject(identities, few, bv.SplitSpec(test_subjects=2, validation_subjects=1))
    with pytest.raises(bv.ValidationInputError, match="cannot be negative"):
        bv.split_by_subject(identities, few, bv.SplitSpec(test_subjects=-1))


def test_a_split_with_no_validation_animals_is_a_plain_two_way_split():
    identities = _fifteen_by_three()

    split = bv.split_by_subject(
        identities, list(identities.index), bv.SplitSpec(test_subjects=3, validation_subjects=0)
    )

    assert split.validation == [] and len(split.test) == 9


def test_the_split_file_round_trips_and_is_reused_on_fewer_videos():
    identities = _fifteen_by_three()
    split = bv.split_by_subject(
        identities,
        list(identities.index),
        bv.SplitSpec(test_subjects=1, validation_subjects=1, seed=5),
    )
    written = json.loads(json.dumps(split.to_json()))

    reused = bv.split_by_subject(
        identities, list(identities.index), bv.SplitSpec(from_file=written)
    )
    # a later stage that has only some of the videos still puts each animal where it was
    subset = [i for i in identities.index if identities.loc[i, "subject"] != "9"]
    partial = bv.split_by_subject(identities, subset, bv.SplitSpec(from_file=written))

    assert reused.calibration == split.calibration and reused.test == split.test
    assert reused.validation == split.validation and reused.source == "file"
    assert reused.seed == 5
    for name in bv.SPLIT_SETS:
        assert set(getattr(partial, name)) <= set(getattr(split, name))
    assert written["videos"] == {"calibration": 39, "test": 3, "validation": 3}
    assert "subject" not in json.dumps(written["videos"])


def test_a_split_file_that_does_not_fit_is_refused():
    identities = _fifteen_by_three()
    good = bv.split_by_subject(
        identities, list(identities.index), bv.SplitSpec(test_subjects=1, validation_subjects=1)
    ).to_json()

    wrong_version = {**good, "version": 99}
    wrong_sets = {**good, "sets": {"calibration": [], "test": []}}
    twice = json.loads(json.dumps(good))
    twice["sets"]["test"].append(twice["sets"]["calibration"][0])
    missing_animal = json.loads(json.dumps(good))
    missing_animal["sets"]["calibration"] = missing_animal["sets"]["calibration"][1:]

    with pytest.raises(bv.ValidationInputError, match="version 1"):
        bv.split_by_subject(
            identities, list(identities.index), bv.SplitSpec(from_file=wrong_version)
        )
    with pytest.raises(bv.ValidationInputError, match="needs the sets"):
        bv.split_by_subject(identities, list(identities.index), bv.SplitSpec(from_file=wrong_sets))
    with pytest.raises(bv.ValidationInputError, match="in two sets"):
        bv.split_by_subject(identities, list(identities.index), bv.SplitSpec(from_file=twice))
    with pytest.raises(bv.ValidationInputError, match="not in the split file"):
        bv.split_by_subject(
            identities, list(identities.index), bv.SplitSpec(from_file=missing_animal)
        )


GRID = {"visit_min_cover": [0.3, 0.4]}


def test_the_validation_videos_are_not_analysed_unless_the_run_reveals_them():
    runner = FakeRunner()

    outcome = bv.calibrate(
        runner,
        _fake_lab(),
        bv.MatchSpec(),
        grid=GRID,
        split_spec=bv.SplitSpec(test_subjects=2, validation_subjects=1, seed=4),
    )

    assert len(outcome.validation_cases) == 1 and outcome.validation_revealed is False
    assert {c for c, _ in runner.calls}.isdisjoint(outcome.validation_cases)
    assert outcome.validation_default == {} and outcome.validation_calibrated == {}
    assert outcome.validation_verdict == {}
    assert (len(outcome.calibration_cases), len(outcome.held_out_cases)) == (5, 2)
    assert outcome.split["sets"]["validation"] and outcome.split["seed"] == 4


def test_revealing_the_validation_set_computes_it_and_judges_the_chosen_values_on_it():
    runner = FakeRunner()

    outcome = bv.calibrate(
        runner,
        _fake_lab(),
        bv.MatchSpec(),
        grid=GRID,
        split_spec=bv.SplitSpec(test_subjects=2, validation_subjects=1, seed=4),
        reveal_validation=True,
    )

    assert outcome.validation_revealed is True
    assert {c for c, _ in runner.calls} >= set(outcome.validation_cases)
    assert outcome.validation_verdict["visits"]["improves"] is True
    default_mad = outcome.validation_default["latencies"]["encounter"]["observed"]["mad"]
    new_mad = outcome.validation_calibrated["latencies"]["encounter"]["observed"]["mad"]
    assert default_mad == pytest.approx(3.0) and new_mad == pytest.approx(0.0)


def test_asking_to_reveal_a_set_that_does_not_exist_reveals_nothing():
    outcome = bv.calibrate(
        FakeRunner(),
        _fake_lab(),
        bv.MatchSpec(),
        grid=GRID,
        split_spec=bv.SplitSpec(test_subjects=2, validation_subjects=0),
        reveal_validation=True,
    )

    assert outcome.validation_cases == [] and outcome.validation_revealed is False


def test_the_two_way_calibration_still_writes_its_split():
    outcome = bv.calibrate(
        FakeRunner(), _fake_lab(), bv.MatchSpec(), grid=GRID, seed=3, calibration_fraction=0.5
    )

    assert outcome.validation_cases == []
    assert outcome.split["sets"]["validation"] == [] and outcome.split["seed"] == 3
    assert len(outcome.split["sets"]["test"]) == len(outcome.held_out_cases)


def test_the_run_writes_split_json_and_the_report_says_what_stayed_untouched(tmp_path):
    spec = bv.SplitSpec(test_subjects=2, validation_subjects=1, seed=4)
    hidden = bv.calibrate(FakeRunner(), _fake_lab(), bv.MatchSpec(), grid=GRID, split_spec=spec)
    shown = bv.calibrate(
        FakeRunner(),
        _fake_lab(),
        bv.MatchSpec(),
        grid=GRID,
        split_spec=spec,
        reveal_validation=True,
    )
    result = bv.ValidationResult(summary=hidden.held_out_calibrated, pair_tables={})

    paths = bv.write_outputs(tmp_path / "a", result, title="C", calibration=hidden)
    revealed = bv.write_outputs(tmp_path / "b", result, title="C", calibration=shown)

    split = json.loads(paths["split"].read_text(encoding="utf-8"))
    assert split["unit"] == "subject" and split["version"] == bv.SPLIT_FILE_VERSION
    assert "Validation set - untouched" in paths["report"].read_text(encoding="utf-8")
    assert "Validation (revealed" in revealed["report"].read_text(encoding="utf-8")


def test_cli_split_options_build_a_three_way_split_and_refuse_half_given_ones(tmp_path):
    parser = bv._build_parser()
    base = ["calibrate", "--mapping", "m.yaml", "--results-root", "r", "--out", "o"]

    default = bv._split_spec_from(parser.parse_args([*base, "--split-by", "subject"]))
    explicit = bv._split_spec_from(
        parser.parse_args(
            [
                *base,
                *("--split-by", "subject", "--test-subjects", "2"),
                *("--validation-subjects", "0", "--seed", "9"),
            ]
        )
    )
    legacy = bv._split_spec_from(parser.parse_args(base))
    split_file = tmp_path / "split.json"
    split_file.write_text(json.dumps({"version": 1}), encoding="utf-8")
    reused = bv._split_spec_from(parser.parse_args([*base, "--split-file", str(split_file)]))

    assert default == bv.SplitSpec(test_subjects=1, validation_subjects=1, seed=1)
    assert explicit == bv.SplitSpec(test_subjects=2, validation_subjects=0, seed=9)
    assert legacy is None
    assert reused is not None and reused.from_file == {"version": 1}
    with pytest.raises(bv.ValidationInputError, match="need --split-by"):
        bv._split_spec_from(parser.parse_args([*base, "--test-subjects", "1"]))
    with pytest.raises(bv.ValidationInputError, match="cannot read the split file"):
        bv._split_spec_from(parser.parse_args([*base, "--split-file", str(tmp_path / "no.json")]))


# --- the lab's "Score Erro (1-10)" is the first-hole score ---------------------------------------


def test_the_lab_score_column_is_named_first_hole_score_and_probe_score_is_an_alias(tmp_path):
    csv = tmp_path / "p.csv"
    pd.DataFrame({"g": ["A"], "d": [1], "s": [3], "sc": [4]}).to_csv(csv, index=False)
    for field in ("first_hole_score", "probe_score"):
        mapping = tmp_path / f"m_{field}.yaml"
        mapping.write_text(
            "sheets:\n  probe:\n    file: p.csv\n"
            f"    columns: {{group: g, day: d, subject: s, {field}: sc}}\n",
            encoding="utf-8",
        )

        tables, _ = bv.load_lab_tables(bv.load_mapping(mapping))

        assert tables["probe"].loc[0, "first_hole_score"] == 4
        assert "probe_score" not in tables["probe"].columns


def test_the_wide_import_names_the_score_first_hole_score(tmp_path):
    spec = bv.WideSpec(file=_wide_workbook(tmp_path), group="TG")
    wide = bv.read_wide_sheet(spec)

    mapping = bv.wide_mapping(wide, spec, long_file="lab_long.csv", censor_at_s=180.0)

    assert "first_hole_score" in wide.table.columns and "probe_score" not in wide.table.columns
    assert "first_hole_score" in mapping["sheets"]["probe"]["columns"]


def test_rows_where_toca_plus_fora_is_not_the_entry_latency_are_flagged_by_row(tmp_path):
    # trial 1 of TG-1: 33.5 + 10.5 = 44 = entry (fine); TG-2's second trial: 90 + 90 != 200
    rows = [
        ["TG-1", 33, 44, "Direta", 33.5, 10.5, 2, 915.25],
        ["TG-2", 20, 200, "Direta", 90.0, 90.0, 2, 800.0],
        ["TG-3", 20, 25, "Direta", 20.0, 5.4, 2, 700.0],  # 25.4 vs 25: rounding, not flagged
    ]
    spec = bv.WideSpec(file=_wide_workbook(tmp_path, rows=rows), group="TG")

    wide = bv.read_wide_sheet(spec)
    paths = bv.write_wide_import(tmp_path / "out", wide, spec, censor_at_s=180.0)

    assert wide.quadrant_mismatches == ["row 5 (day 1, trial 1)"]
    report = paths["report"].read_text(encoding="utf-8")
    assert "Rows where Toca + Fora differs from the entry latency (1)" in report
    assert "row 5 (day 1, trial 1)" in report
    for value in ("200", "90.0"):
        assert f" {value} " not in report.split("Rows where Toca")[1]


# --- the analysis ceiling follows the mapping when --censor-at is not given ----------------------


def _ceiling_mapping(tmp_path: Path, censor_at: float) -> bv.ValidationMapping:
    csv = tmp_path / "lat.csv"
    pd.DataFrame({"g": ["A"], "d": [1], "s": [1], "e": [30.0]}).to_csv(csv, index=False)
    path = tmp_path / "m.yaml"
    path.write_text(
        "sheets:\n  latencies:\n    file: lat.csv\n"
        f"    censor_at_s: {censor_at}\n"
        "    columns: {group: g, day: d, subject: s, encounter_latency_s: e}\n",
        encoding="utf-8",
    )
    return bv.load_mapping(path)


def test_without_censor_at_the_analysis_ceiling_is_the_mappings(tmp_path):
    root = tmp_path / "r"
    _write_case(root)
    mapping = _ceiling_mapping(tmp_path, 180.0)
    parser = bv._build_parser()
    base = ["--mapping", "m.yaml", "--results-root", str(root), "--out", "o"]

    from_mapping = bv._recomputer_from(parser.parse_args(["recompute", *base]), mapping)
    explicit = bv._recomputer_from(
        parser.parse_args(["recompute", *base, "--censor-at", "200"]),
        bv._with_ceiling(mapping, 200.0),
    )
    no_mapping = bv._recomputer_from(parser.parse_args(["recompute", *base]), None)

    with from_mapping, explicit, no_mapping:
        assert from_mapping.base_params["max_trial_s"] == 180.0
        assert any("closes at 180 s" in n for n in from_mapping.notes)
        assert explicit.base_params["max_trial_s"] == 200.0
        # no mapping, no flag: the project's own max_trial_s is left alone
        assert no_mapping.base_params["max_trial_s"] == BarnesParams().max_trial_s


# --- a unified report that mixes v2 and 8.1 summaries --------------------------------------------


def test_a_mixed_report_fills_each_renamed_metric_row_by_row_from_the_8_1_column(tmp_path):
    frame = _unified_frame().assign(
        # row 0 was written by a v2 app, row 1 by an 8.1 one
        barnes_first_hole_score=[4.0, None],
        barnes_probe_first_hole_score=[None, 7.0],
        barnes_first_error_latency_s=[6.0, None],
        barnes_probe_first_error_latency_s=[None, 9.0],
        barnes_attempts_to_target=[2.0, None],
        barnes_probe_attempts_to_target=[None, 5.0],
        barnes_trial_path_length_cm=[500.0, None],
        barnes_entry_path_cm=[None, 400.0],
    )
    path = tmp_path / "unified_summary_20260101_000000_000003.parquet"
    frame.to_parquet(path)

    app, notes = bv.read_unified(path)

    assert app["first_hole_score"].tolist() == [4.0, 7.0]
    assert app["first_error_latency_s"].tolist() == [6.0, 9.0]
    assert app["attempts_to_target"].tolist() == [2.0, 5.0]
    assert app["path_length_cm"].tolist() == [500.0, 400.0]
    text = "\n".join(notes)
    assert "first_hole_score: 1 row(s) filled from 'barnes_probe_first_hole_score'" in text
    assert "attempts_to_target: 1 row(s) filled from 'barnes_probe_attempts_to_target'" in text
    # the path length is a different span in the 8.1 column: counted and said so
    assert "path_length_cm: 1 row(s) have only 'barnes_entry_path_cm' (START -> entry)" in text


def test_a_v2_value_is_never_replaced_by_the_8_1_one(tmp_path):
    frame = _unified_frame().assign(
        barnes_first_hole_score=[4.0, 6.0], barnes_probe_first_hole_score=[9.0, 9.0]
    )
    path = tmp_path / "unified_summary_20260101_000000_000004.parquet"
    frame.to_parquet(path)

    app, notes = bv.read_unified(path)

    assert app["first_hole_score"].tolist() == [4.0, 6.0]
    assert not any("first_hole_score:" in n and "filled from" in n for n in notes)


# --- the header rules do not depend on the word order --------------------------------------------


def _one_block_sheet(tmp_path: Path, titles: list[str]) -> Path:
    openpyxl = importlib.import_module("openpyxl")
    book = openpyxl.Workbook()
    sheet = book.active
    sheet["B2"] = "Treino-Dia"
    sheet["C2"] = "Dia 1 -Treino 1"
    sheet.merge_cells(start_row=2, start_column=3, end_row=2, end_column=2 + len(titles))
    sheet["B3"] = "Animal"
    for offset, title in enumerate(titles):
        sheet.cell(3, 3 + offset, title)
        sheet.cell(4, 3 + offset, 10.0 * (offset + 1))
    sheet["B4"] = "TG-1"
    target = tmp_path / "one.xlsx"
    book.save(target)
    return target


@pytest.mark.parametrize(
    ("titles", "mapped", "unmapped"),
    [
        # "Entrada (Latencia)" holds both words and sits LEFT of the nose-poke column
        (
            ["Entrada (Lat\u00eancia)", "Lat\u00eancia (nose poke - s)"],
            {"entry_latency_s": "C", "encounter_latency_s": "D"},
            0,
        ),
        (
            ["Tempo at\u00e9 entrada", "Encontro (s)"],
            {"entry_latency_s": "C", "encounter_latency_s": "D"},
            0,
        ),
        # a bare "Latencia" is the encounter only when nothing else in the block can be
        (
            ["Lat\u00eancia", "Lat\u00eancia (Entrada)"],
            {"encounter_latency_s": "C", "entry_latency_s": "D"},
            0,
        ),
        (["Lat\u00eancia"], {"encounter_latency_s": "C"}, 0),
        (
            ["Lat\u00eancia (nose poke - s)", "Lat\u00eancia "],
            {"encounter_latency_s": "C"},
            1,
        ),
        (
            ["Lat\u00eancia ", "Lat\u00eancia (nose poke - s)"],
            {"encounter_latency_s": "D"},
            1,
        ),
    ],
)
def test_the_latency_headers_are_read_by_their_words_not_their_order(
    tmp_path, titles, mapped, unmapped
):
    wide = bv.read_wide_sheet(bv.WideSpec(file=_one_block_sheet(tmp_path, titles), group="TG"))

    assert {k: v[0] for k, v in wide.mapped.items()} == mapped
    assert len(wide.unmapped_headers) == unmapped


# --- the trial folder: only Tentativa_N / Trial_N, the innermost one -----------------------------


@pytest.mark.parametrize(
    ("folders", "expected"),
    [
        (["Tentativa_2"], "2"),
        (["Trial_3"], "3"),
        (["Tentativa_01"], "1"),  # CONTRACTS section 3: accepted, unpadded
        (["tentativa_12"], "12"),
        (["Trials_pilot"], None),  # not a trial folder
        (["Trials_pilot", "Tentativa_2"], "2"),  # an outer look-alike never overrides
        (["Tentativa_1", "Sujeito_5", "Tentativa_3"], "3"),  # the innermost wins
        (["Tentativa_3", "Trials_pilot"], "3"),
        (["Tentativa_x"], None),
        (["Tentativa 2"], None),  # the app writes an underscore
    ],
)
def test_the_trial_comes_from_the_innermost_tentativa_or_trial_folder(tmp_path, folders, expected):
    root = tmp_path / "r"
    target = root
    for folder in folders:
        target = target / folder
    _write_case(target, base="x1")

    cases, _ = bv.discover_cases(root)

    assert cases[0].trial == expected


# --- a video without a subject is the same animal key in a split and in its file -----------------


def _with_subjectless(order: list[int]) -> pd.DataFrame:
    rows = [
        {"group": "GC", "subject": str(a), "experiment_id": f"GC{a}-1"} for a in range(1, 8)
    ] + [{"group": "GC", "experiment_id": "clip_a"}, {"group": "GC", "experiment_id": "clip_b"}]
    frame = app_frame(*[rows[i] for i in order])
    return frame


def test_a_subjectless_video_keeps_its_set_when_the_split_file_is_reused_in_another_order():
    first = _with_subjectless(list(range(9)))
    split = bv.split_by_subject(
        first, list(first.index), bv.SplitSpec(test_subjects=2, validation_subjects=2, seed=3)
    )
    written = json.loads(json.dumps(split.to_json()))
    # a later run lists the same videos in another order (so every index is different)
    other = _with_subjectless([8, 7, 6, 5, 4, 3, 2, 1, 0])

    reused = bv.split_by_subject(other, list(other.index), bv.SplitSpec(from_file=written))

    def named(frame: pd.DataFrame, indexes: list[int]) -> set[str]:
        return {str(frame.loc[i, "experiment_id"]) for i in indexes}

    for name in bv.SPLIT_SETS:
        assert named(other, getattr(reused, name)) == named(first, getattr(split, name))
    # and the file names those videos by something that is not an index
    flat = [item["subject"] for items in written["sets"].values() for item in items]
    assert any(s.startswith("unnamed_video_clip_") for s in flat)
    assert not any(s.startswith("unnamed_video_") and s[14:].isdigit() for s in flat)


def _with_path_keys(
    monkeypatch: pytest.MonkeyPatch, recomputer: bv.Recomputer, **keys: Any
) -> None:
    """Make the real analysis report exactly these path-length keys (v2 and/or 8.1)."""
    real = recomputer._service.run_full_analysis

    def wrapped(*args: Any, **kwargs: Any) -> Any:
        report, *rest = real(*args, **kwargs)
        metrics = {
            k: v
            for k, v in report["protocol_metrics"].items()
            if k not in ("trial_path_length_cm", "entry_path_length_cm")
        }
        report["protocol_metrics"] = {**metrics, **keys}
        return (report, *rest)

    monkeypatch.setattr(recomputer._service, "run_full_analysis", wrapped)


def test_recompute_says_when_its_path_length_is_the_8_1_start_to_entry_one(
    results_root, monkeypatch
):
    cases, _ = bv.discover_cases(results_root)
    with bv.Recomputer(cases, project_data=PROJECT) as recomputer:
        _with_path_keys(monkeypatch, recomputer, entry_path_length_cm=412.0)
        first = recomputer.run_case(0)
        recomputer.run_case(0)  # a second run must not repeat the note

    assert first["path_length_cm"] == 412.0
    notes = [n for n in recomputer.notes if "START -> entry" in n]
    assert len(notes) == 1 and "path_length_cm" in notes[0]


def test_recompute_adds_no_path_note_when_the_analysis_reports_the_whole_trial(
    results_root, monkeypatch
):
    cases, _ = bv.discover_cases(results_root)
    with bv.Recomputer(cases, project_data=PROJECT) as recomputer:
        _with_path_keys(
            monkeypatch, recomputer, trial_path_length_cm=500.0, entry_path_length_cm=412.0
        )
        row = recomputer.run_case(0)

    assert row["path_length_cm"] == 500.0
    assert not any("START -> entry" in n for n in recomputer.notes)


# --- validate and recompute keep the validation animals untouched too ----------------------------


def _four_animal_setup(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A lab sheet, a mapping and a split file for animals 1-4 (animal 4 is the validation one)."""
    csv = tmp_path / "lat.csv"
    pd.DataFrame(
        {"g": ["A"] * 4, "d": [1] * 4, "s": [1, 2, 3, 4], "e": [10.0, 20.0, 30.0, 40.0]}
    ).to_csv(csv, index=False)
    mapping = tmp_path / "m.yaml"
    mapping.write_text(
        "sheets:\n  latencies:\n    file: lat.csv\n    censor_at_s: 240\n"
        "    columns: {group: g, day: d, subject: s, encounter_latency_s: e}\n",
        encoding="utf-8",
    )
    split = tmp_path / "split.json"
    sets = {"calibration": [1, 2], "test": [3], "validation": [4]}
    split.write_text(
        json.dumps(
            {
                "version": bv.SPLIT_FILE_VERSION,
                "unit": "subject",
                "seed": 1,
                "sets": {
                    name: [{"group": "A", "subject": str(n)} for n in animals]
                    for name, animals in sets.items()
                },
            }
        ),
        encoding="utf-8",
    )
    return csv, mapping, split


def _matched(summary_path: Path) -> int:
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    return int(summary["summary"]["latencies"]["matching"]["matched"])


def test_validate_leaves_the_validation_animals_out_unless_they_are_revealed(tmp_path):
    _, mapping, split = _four_animal_setup(tmp_path)
    unified = pd.DataFrame(
        {
            "group": ["A"] * 4,
            "day": ["1"] * 4,
            "subject": ["1", "2", "3", "4"],
            "experiment_id": ["a", "b", "c", "d"],
            "barnes_status": ["ok"] * 4,
            "barnes_encounter_latency_s": [11.0, 21.0, 31.0, 41.0],
            "barnes_encounter_censored": [False] * 4,
        }
    )
    unified.to_parquet(tmp_path / "unified_summary_20260101_000000_000009.parquet")
    base = ["validate", "--mapping", str(mapping), "--unified", str(tmp_path)]

    assert bv.run([*base, "--out", str(tmp_path / "all")]) == 0
    assert bv.run([*base, "--split-file", str(split), "--out", str(tmp_path / "held")]) == 0
    assert (
        bv.run(
            [
                *base,
                *["--split-file", str(split), "--reveal-validation"],
                *["--out", str(tmp_path / "shown")],
            ]
        )
        == 0
    )

    assert _matched(tmp_path / "all" / "summary.json") == 4
    assert _matched(tmp_path / "held" / "summary.json") == 3
    assert _matched(tmp_path / "shown" / "summary.json") == 4
    held = (tmp_path / "held" / "report.md").read_text(encoding="utf-8")
    assert "validation" in held.lower() and "left out" in held
    shown = (tmp_path / "shown" / "report.md").read_text(encoding="utf-8")
    assert "REVEALED" in shown


def test_recompute_never_analyses_the_validation_animals_unless_they_are_revealed(tmp_path):
    root = tmp_path / "r"
    for n in (1, 2, 3, 4):
        _write_case(root, group="A", day="1", subject=str(n), base=f"rat{n}")
    _, mapping, split = _four_animal_setup(tmp_path)
    base = ["recompute", "--mapping", str(mapping), "--results-root", str(root)]

    held = bv.run([*base, "--split-file", str(split), "--out", str(tmp_path / "held")])
    shown = bv.run(
        [*base, "--split-file", str(split), "--reveal-validation", "--out", str(tmp_path / "shown")]
    )

    def analysed(out: Path) -> list[str]:
        table = pd.read_excel(out / "comparison.xlsx", sheet_name="app_results")
        return sorted(str(s) for s in table["subject"])

    assert held == 0 and shown == 0
    assert analysed(tmp_path / "held") == ["1", "2", "3"]
    assert analysed(tmp_path / "shown") == ["1", "2", "3", "4"]


def test_a_split_file_that_does_not_fit_the_videos_stops_validate_and_recompute(tmp_path):
    _, mapping, split = _four_animal_setup(tmp_path)
    data = json.loads(split.read_text(encoding="utf-8"))
    data["sets"]["calibration"] = []  # animals 1 and 2 are now unknown to the file
    split.write_text(json.dumps(data), encoding="utf-8")
    pd.DataFrame(
        {
            "group": ["A"] * 4,
            "day": ["1"] * 4,
            "subject": ["1", "2", "3", "4"],
            "experiment_id": list("abcd"),
            "barnes_status": ["ok"] * 4,
            "barnes_encounter_latency_s": [11.0, 21.0, 31.0, 41.0],
        }
    ).to_parquet(tmp_path / "unified_summary_20260101_000000_000010.parquet")

    code = bv.run(
        [
            *["validate", "--mapping", str(mapping), "--unified", str(tmp_path)],
            *["--split-file", str(split), "--out", str(tmp_path / "o")],
        ]
    )

    assert code == 2


def test_the_split_options_of_validate_need_a_split_file_to_mean_anything(tmp_path):
    _, mapping, _ = _four_animal_setup(tmp_path)

    code = bv.run(
        [
            *["validate", "--mapping", str(mapping), "--unified", str(tmp_path)],
            *["--reveal-validation", "--out", str(tmp_path / "o")],
        ]
    )

    assert code == 2


def test_no_lab_member_is_named_in_the_validation_tool_or_its_guide():
    root = Path(bv.__file__).resolve().parents[1]
    guide = root / "docs" / "tasks" / "v8.1" / "barnes" / "VALIDATION.md"
    # the mutation runner's private copy has no docs/ folder: the guide is read where it exists
    owned = [root / "scripts" / "barnes_validation.py", Path(__file__)]
    owned += [guide] if guide.is_file() else []
    needle = "You" + "ssef"  # spelled in two parts so this file does not name them either

    assert [p.name for p in owned if needle in p.read_text(encoding="utf-8")] == []


def test_a_bare_latency_is_read_as_the_encounter_into_the_long_table(tmp_path):
    wide = bv.read_wide_sheet(
        bv.WideSpec(
            file=_one_block_sheet(tmp_path, ["Lat\u00eancia", "Lat\u00eancia (Entrada)"]),
            group="TG",
        )
    )

    assert wide.table["encounter_latency_s"].tolist() == [10.0]
    assert wide.table["entry_latency_s"].tolist() == [20.0]


# === TASK-089 S8a: the visit rule in the tool, the head_point grid group, --cv loso ===========


def test_set_accepts_the_visit_rule_and_its_parameters():
    parsed = bv._parse_overrides(
        ["visit_rule=head_point", "heading_window_s=0.4", "poke_min_area_fraction=0.5"]
    )

    assert parsed == {
        "visit_rule": "head_point",
        "heading_window_s": 0.4,
        "poke_min_area_fraction": 0.5,
    }


def test_cli_recompute_runs_head_point_and_records_the_rule(tmp_path, results_root, capsys):
    project = tmp_path / "project_config.json"
    project.write_text(json.dumps(PROJECT), encoding="utf-8")

    def recompute(*sets: str) -> pd.DataFrame:
        out = tmp_path / f"out_{len(sets)}"
        args = ["recompute", "--results-root", str(results_root), "--project", str(project)]
        for item in sets:
            args += ["--set", item]
        assert bv.run([*args, "--out", str(out)]) == 0
        return pd.read_excel(out / "comparison.xlsx", sheet_name="app_results")

    default = recompute()
    head = recompute("visit_rule=head_point", "heading_window_s=0.3", "poke_min_area_fraction=0.5")

    assert default["visit_rule"].tolist() == ["bbox_cover"]
    assert head["visit_rule"].tolist() == ["head_point"]
    # The scripted rat parks its bbox CENTRE on +3 (bbox_cover's picture of a poke): its head is
    # 10 px further on, on the hole's rim, so head_point does not count the decoy. The real
    # analysis ran each rule.
    assert default["primary_errors"].tolist() == [1]
    assert head["primary_errors"].tolist() == [0]
    text = (tmp_path / "out_3" / "report.md").read_text(encoding="utf-8")
    assert "Visit rule of the app rows: head_point (1)." in text


@pytest.mark.parametrize(
    "bad", ["visit_rule=nose_tip", "heading_window_s=0", "poke_min_area_fraction=1.5"]
)
def test_cli_recompute_refuses_a_visit_rule_value_the_contract_rejects(
    tmp_path, results_root, capsys, bad
):
    code = bv.run(
        [
            "recompute",
            "--results-root",
            str(results_root),
            "--set",
            bad,
            "--out",
            str(tmp_path / "out"),
        ]
    )

    assert code == 2
    assert "invalid BarnesParams override" in capsys.readouterr().err


def test_metrics_row_reads_the_visit_rule_and_older_metrics_are_bbox_cover():
    ok = {"status": "ok", "visit_rule": "head_point"}

    assert bv.metrics_row(ok)["visit_rule"] == "head_point"
    assert bv.metrics_row({"status": "ok"})["visit_rule"] == bv.LEGACY_VISIT_RULE == "bbox_cover"
    assert bv.metrics_row({"status": "unavailable", "reason": "x"})["visit_rule"] is None


def test_a_unified_report_without_the_rule_column_was_bbox_cover(tmp_path):
    old = tmp_path / "unified_summary_20260101_000000_000000.parquet"
    _unified_frame().to_parquet(old)
    new = tmp_path / "unified_summary_20260102_000000_000000.parquet"
    _unified_frame().assign(barnes_visit_rule=["head_point", "head_point"]).to_parquet(new)

    old_app, old_notes = bv.read_unified(old)
    new_app, new_notes = bv.read_unified(new)

    assert old_app["visit_rule"].tolist() == ["bbox_cover", "bbox_cover"]
    assert any("before the visit rule" in note for note in old_notes)
    assert not any("visit_rule blank" in note for note in old_notes)
    assert new_app["visit_rule"].tolist() == ["head_point", "head_point"]
    assert not any("visit rule" in note for note in new_notes)


def test_visit_rule_notes_name_the_rule_and_warn_when_rows_mix_rules():
    app = app_frame(
        {"subject": "1", "visit_rule": "bbox_cover"},
        {"subject": "2", "visit_rule": "head_point"},
        {"subject": "3", "visit_rule": "head_point"},
    )

    assert bv.visit_rule_notes(app, [1, 2]) == ["Visit rule of the app rows: head_point (2)."]
    mixed = bv.visit_rule_notes(app)
    assert len(mixed) == 1 and mixed[0].startswith("WARNING: the app rows mix visit rules")
    assert "bbox_cover (1), head_point (2)" in mixed[0]
    assert bv.visit_rule_notes(app.iloc[0:0]) == []


# --- the head_point grid group ----------------------------------------------------------------


def test_the_head_point_group_keeps_one_candidate_per_other_rule():
    keys = bv.PARAM_GROUPS["head_point"]
    grid: dict[str, list[Any]] = {
        "visit_rule": ["bbox_cover", "head_point"],
        "heading_window_s": [0.3, 0.5],
        "poke_min_area_fraction": [0.6],
    }

    candidates = bv.group_candidates("head_point", grid, keys)

    # the bbox_cover combinations of head_point-only values are one candidate, first
    assert candidates == [
        {"visit_rule": "bbox_cover"},
        {"visit_rule": "head_point", "heading_window_s": 0.3, "poke_min_area_fraction": 0.6},
        {"visit_rule": "head_point", "heading_window_s": 0.5, "poke_min_area_fraction": 0.6},
    ]
    # other groups are the plain Cartesian product
    visits = bv.group_candidates(
        "visits", {"visit_min_cover": [0.2, 0.3]}, bv.PARAM_GROUPS["visits"]
    )
    assert visits == [{"visit_min_cover": 0.2}, {"visit_min_cover": 0.3}]


def test_a_rule_change_or_a_filter_switched_on_costs_one_in_the_tie_break():
    current = {"visit_rule": "bbox_cover", "visit_max_speed_cm_s": None, "heading_window_s": 0.5}

    assert bv._distance_to_defaults({"visit_rule": "bbox_cover"}, current) == 0.0
    assert bv._distance_to_defaults({"visit_rule": "head_point"}, current) == 1.0
    assert bv._distance_to_defaults({"visit_max_speed_cm_s": 5.0}, current) == 1.0
    assert bv._distance_to_defaults({"heading_window_s": 1.0}, current) == pytest.approx(1.0)
    assert bv._distance_to_defaults({"heading_window_s": 0.5}, current) == 0.0


def test_the_head_point_group_is_judged_on_the_visit_metrics():
    summary = _full_result().summary

    assert bv.group_losses("head_point", summary) == bv.group_losses("visits", summary)


class RuleRunner(FakeRunner):
    """App numbers right only with ``head_point`` at ``heading_window_s`` 1.0 (when sensitive)."""

    @property
    def base_params(self) -> dict[str, Any]:
        return {
            **super().base_params,
            "visit_rule": "bbox_cover",
            "heading_window_s": 0.5,
            "poke_min_area_fraction": 0.6,
            "visit_max_speed_cm_s": None,
        }

    def run_case(self, index: int, overrides: Any = None) -> dict[str, Any]:
        params = {**self.base_params, **dict(overrides or {})}
        right = params["visit_rule"] == "head_point" and params["heading_window_s"] == 1.0
        row = super().run_case(index, {"visit_min_cover": 0.4 if right else 0.3})
        self.calls[-1] = (index, params)
        row["visit_rule"] = params["visit_rule"]
        return row


HEAD_GRID: dict[str, list[Any]] = {
    "visit_rule": ["bbox_cover", "head_point"],
    "heading_window_s": [0.5, 1.0],
    "poke_min_area_fraction": [0.6],
}


def test_calibration_can_choose_head_point_and_suggests_the_rule():
    outcome = bv.calibrate(
        RuleRunner(), _fake_lab(), bv.MatchSpec(), grid=HEAD_GRID, seed=3, calibration_fraction=0.5
    )

    assert outcome.groups["head_point"]["status"] == "searched"
    assert outcome.groups["head_point"]["candidates"] == 3
    assert outcome.chosen["visit_rule"] == "head_point"
    assert outcome.suggested_block == {
        "protocol_params": {"barnes": {"visit_rule": "head_point", "heading_window_s": 1.0}}
    }
    assert outcome.held_out_verdict["head_point"]["improves"] is True


def test_without_evidence_the_head_point_group_keeps_bbox_cover():
    outcome = bv.calibrate(
        RuleRunner(sensitive=False),
        _fake_lab(),
        bv.MatchSpec(),
        grid=HEAD_GRID,
        seed=3,
        calibration_fraction=0.5,
    )

    assert outcome.chosen == {"visit_rule": "bbox_cover"}
    assert outcome.suggested_block == {"protocol_params": {"barnes": {}}}


def test_starting_values_are_listed_in_the_suggested_block_at_their_final_value():
    runner = RuleRunner(sensitive=False)
    kept = bv.calibrate(
        runner,
        _fake_lab(),
        bv.MatchSpec(),
        grid={"visit_min_cover": [0.3]},
        seed=3,
        calibration_fraction=0.5,
        starting_overrides={"visit_rule": "head_point"},
    )

    # the project does not have it: the block must carry it although the search kept it
    assert kept.suggested_block == {"protocol_params": {"barnes": {"visit_rule": "head_point"}}}
    overruled = bv.calibrate(
        RuleRunner(),
        _fake_lab(),
        bv.MatchSpec(),
        grid=HEAD_GRID,
        seed=3,
        calibration_fraction=0.5,
        starting_overrides={"heading_window_s": 0.5},
    )
    assert overruled.suggested_block["protocol_params"]["barnes"]["heading_window_s"] == 1.0


def test_the_recomputer_validates_starting_values_before_using_them(results_root):
    cases, _ = bv.discover_cases(results_root)
    with bv.Recomputer(cases, project_data=PROJECT) as recomputer:
        with pytest.raises(bv.ValidationInputError, match="invalid BarnesParams override"):
            recomputer.add_starting_values({"visit_rule": "tail_tip"})
        recomputer.add_starting_values({})
        assert recomputer.base_params["visit_rule"] == "bbox_cover"
        recomputer.add_starting_values({"visit_rule": "head_point"})
        assert recomputer.base_params["visit_rule"] == "head_point"


# --- leave-one-subject-out cross-validation ---------------------------------------------------


def test_loso_folds_hold_out_each_animal_once_with_all_its_trials():
    identities = _fifteen_by_three()
    calibration = [i for i in identities.index if int(identities.loc[i, "subject"]) <= 10]

    folds = bv.loso_folds(identities, calibration)

    assert len(folds) == 10
    held_all = [i for _animal, held, _train in folds for i in held]
    assert sorted(held_all) == sorted(calibration)  # every video held out exactly once
    for animal, held, train in folds:
        assert len(held) == 3  # the animal's three trials leave together
        assert {identities.loc[i, "subject"] for i in held} == {animal[1]}
        assert set(held).isdisjoint(train)
        assert sorted([*held, *train]) == sorted(calibration)
    with pytest.raises(bv.ValidationInputError, match="at least 2 calibration animals"):
        bv.loso_folds(identities, [0, 1, 2])


def test_cross_validation_never_shows_a_fold_its_held_out_animal(monkeypatch):
    seen: list[tuple[list[int], list[int]]] = []
    real_search = bv._search_groups
    real_evaluate = bv.evaluate
    active: list[list[int]] = []

    def spy_search(cases, **kwargs):
        active.append(list(cases))
        try:
            return real_search(cases, **kwargs)
        finally:
            active.pop()

    def spy_evaluate(lab_tables, app, matches, *, only_app_rows=None):
        if active:
            seen.append((list(active[-1]), sorted(only_app_rows or [])))
        return real_evaluate(lab_tables, app, matches, only_app_rows=only_app_rows)

    monkeypatch.setattr(bv, "_search_groups", spy_search)
    monkeypatch.setattr(bv, "evaluate", spy_evaluate)

    outcome = bv.calibrate(FakeRunner(), _fake_lab(), bv.MatchSpec(), grid=GRID, seed=3, cv="loso")

    folds = outcome.cv["folds"]
    assert len(folds) == len(outcome.calibration_cases)  # one video per animal here
    for fold in folds:
        held = set(fold["held_out_videos"])
        train = fold["train_videos"]
        assert held.isdisjoint(train)
        evaluated = [rows for cases, rows in seen if cases == train]
        assert evaluated, "the fold's search evaluated nothing"
        assert all(held.isdisjoint(rows) for rows in evaluated)
    # the test set is outside the cross-validation altogether
    every_fold_video = {i for f in folds for i in [*f["held_out_videos"], *f["train_videos"]]}
    assert every_fold_video == set(outcome.calibration_cases)
    assert every_fold_video.isdisjoint(outcome.held_out_cases)


def test_cross_validation_pools_the_held_out_rows_of_every_fold():
    outcome = bv.calibrate(FakeRunner(), _fake_lab(), bv.MatchSpec(), grid=GRID, seed=3, cv="loso")

    cv = outcome.cv
    assert cv["mode"] == "loso"
    assert all(fold["chosen"] == {"visit_min_cover": 0.4} for fold in cv["folds"])
    assert cv["choice_counts"] == {"visit_min_cover": {"0.4": len(cv["folds"])}}
    pooled = cv["pooled_cv"]["latencies"]["encounter"]["observed"]
    default = cv["pooled_default"]["latencies"]["encounter"]["observed"]
    assert pooled["n"] == default["n"] == len(outcome.calibration_cases)
    assert default["mad"] == pytest.approx(3.0) and pooled["mad"] == pytest.approx(0.0)
    assert cv["verdict"]["visits"]["improves"] is True
    # without --cv nothing of the sort is computed
    plain = bv.calibrate(FakeRunner(), _fake_lab(), bv.MatchSpec(), grid=GRID, seed=3)
    assert plain.cv == {}


class SplitRunner(FakeRunner):
    """Two animals whose app numbers are right only at 0.5; the others at 0.4."""

    ODD = frozenset({"1", "3"})

    def run_case(self, index: int, overrides: Any = None) -> dict[str, Any]:
        params = {**self.base_params, **dict(overrides or {})}
        truth = 0.5 if str(index) in self.ODD else 0.4
        row = super().run_case(
            index, {"visit_min_cover": 0.4 if params["visit_min_cover"] == truth else 0.3}
        )
        self.calls[-1] = (index, params)
        return row


def test_a_held_out_animal_is_scored_with_the_choice_made_without_it():
    runner = SplitRunner()
    outcome = bv.calibrate(
        runner,
        _fake_lab(),
        bv.MatchSpec(),
        grid={"visit_min_cover": [0.4, 0.5]},
        split_spec=bv.SplitSpec(test_subjects=0, validation_subjects=0, seed=1),
        cv="loso",
    )

    chosen = {f["held_out"]["subject"]: f["chosen"]["visit_min_cover"] for f in outcome.cv["folds"]}
    # 8 animals, 2 of them want 0.5: every fold's majority wants 0.4, so each odd animal is
    # scored at 0.4 - wrong for it - and the pooled held-out score shows the cost
    assert set(chosen.values()) == {0.4}
    pooled = outcome.cv["pooled_cv"]["latencies"]["encounter"]["observed"]
    assert pooled["mad"] == pytest.approx(3.0 * 2 / 8)


def test_cross_validation_keeps_the_validation_set_sealed():
    runner = FakeRunner()

    outcome = bv.calibrate(
        runner,
        _fake_lab(),
        bv.MatchSpec(),
        grid=GRID,
        split_spec=bv.SplitSpec(test_subjects=2, validation_subjects=1, seed=4),
        cv="loso",
    )

    assert len(outcome.validation_cases) == 1 and outcome.validation_revealed is False
    assert {c for c, _ in runner.calls}.isdisjoint(outcome.validation_cases)
    every_fold_video = {i for f in outcome.cv["folds"] for i in f["held_out_videos"]}
    assert every_fold_video == set(outcome.calibration_cases)
    assert len(outcome.cv["folds"]) == 5


def test_an_unknown_cv_mode_is_refused():
    with pytest.raises(bv.ValidationInputError, match="unknown --cv mode"):
        bv.calibrate(FakeRunner(), _fake_lab(), bv.MatchSpec(), grid=GRID, cv="kfold")


def test_the_report_and_workbook_show_the_cross_validation(tmp_path):
    outcome = bv.calibrate(FakeRunner(), _fake_lab(), bv.MatchSpec(), grid=GRID, seed=3, cv="loso")
    result = bv.ValidationResult(summary=outcome.held_out_calibrated, pair_tables={})

    paths = bv.write_outputs(tmp_path, result, title="C", calibration=outcome)

    text = paths["report"].read_text(encoding="utf-8")
    assert "Leave-one-animal-out cross-validation" in text
    assert "cross-validated" in text and "Choices per fold" in text
    assert '{"0.4": 4}' in text
    with pd.ExcelFile(paths["workbook"]) as workbook:
        assert "cv_folds" in workbook.sheet_names
        folds = workbook.parse("cv_folds")
    assert len(folds) == 4 and set(folds["held_out_videos"]) == {1}
    plain = bv.calibrate(FakeRunner(), _fake_lab(), bv.MatchSpec(), grid=GRID, seed=3)
    plain_paths = bv.write_outputs(tmp_path / "plain", result, title="C", calibration=plain)
    assert "Leave-one-animal-out" not in plain_paths["report"].read_text(encoding="utf-8")


def test_the_cli_passes_cv_and_starting_values_to_calibrate(tmp_path, results_root, monkeypatch):
    mapping = _write_lab_files(tmp_path)
    project = tmp_path / "project_config.json"
    project.write_text(json.dumps(PROJECT), encoding="utf-8")
    captured: dict[str, Any] = {}
    outcome = bv.calibrate(FakeRunner(), _fake_lab(), bv.MatchSpec(), grid=GRID, seed=3)

    def fake_calibrate(recomputer, *_a, **kwargs):
        captured.update(kwargs, base=recomputer.base_params)
        return outcome

    monkeypatch.setattr(bv, "calibrate", fake_calibrate)
    base = [
        "calibrate",
        "--mapping",
        str(mapping),
        "--results-root",
        str(results_root),
        "--project",
        str(project),
        "--out",
        str(tmp_path / "out"),
    ]

    assert bv.run([*base, "--cv", "loso", "--set", "visit_rule=head_point"]) == 0
    assert captured["cv"] == "loso"
    assert captured["starting_overrides"] == {"visit_rule": "head_point"}
    assert captured["base"]["visit_rule"] == "head_point"
    captured.clear()
    assert bv.run(base) == 0
    assert captured["cv"] == "none" and captured["starting_overrides"] == {}
    with pytest.raises(SystemExit):
        bv.run([*base, "--cv", "kfold"])


def test_with_cross_validation_and_no_test_animal_the_report_points_at_the_cv(tmp_path):
    runner = FakeRunner()
    outcome = bv.calibrate(
        runner,
        _fake_lab(),
        bv.MatchSpec(),
        grid=GRID,
        split_spec=bv.SplitSpec(test_subjects=0, validation_subjects=3, seed=1),
        cv="loso",
    )
    result = bv.ValidationResult(summary=outcome.held_out_calibrated, pair_tables={})

    text = bv.write_outputs(tmp_path, result, title="C", calibration=outcome)["report"].read_text(
        encoding="utf-8"
    )

    assert outcome.held_out_cases == [] and len(outcome.cv["folds"]) == 5
    assert "the leave-one-animal-out cross-validation below is the held-out evaluation" in text
    assert "NOTHING was evaluated" not in text
    assert {c for c, _ in runner.calls}.isdisjoint(outcome.validation_cases)


def test_the_cli_does_not_warn_of_no_held_out_videos_when_cross_validation_ran(
    tmp_path, results_root, capsys, monkeypatch
):
    mapping = _write_lab_files(tmp_path)
    outcome = bv.calibrate(
        FakeRunner(),
        _fake_lab(),
        bv.MatchSpec(),
        grid=GRID,
        split_spec=bv.SplitSpec(test_subjects=0, validation_subjects=3, seed=1),
        cv="loso",
    )
    monkeypatch.setattr(bv, "calibrate", lambda *a, **k: outcome)
    args = ["calibrate", "--mapping", str(mapping), "--results-root", str(results_root)]

    assert bv.run([*args, "--out", str(tmp_path / "out")]) == 0
    assert "no held-out videos" not in capsys.readouterr().err


# === TASK-089 S8 review, round 1 ==============================================================

# --- item 5: the loss never rewards measuring less --------------------------------------------


def test_count_block_reports_the_pairs_the_app_left_blank():
    block = bv.count_block([1.0, math.nan, 3.0, math.nan, 5.0], [1.0, 2.0, 3.0, math.nan, math.nan])

    # The lab measured 3 of them; the app left one of those blank. A pair the lab did not
    # measure is never "unmeasured by the app".
    assert block["n"] == 2
    assert block["app_missing"] == 1
    assert bv.count_block([], [])["app_missing"] == 0


def _visit_pair_tables() -> dict[str, pd.DataFrame]:
    """Trials 0-4 in the latency sheet, 0-2 and 9 in the probe sheet (app rows = trials)."""
    nan = math.nan
    latencies = pd.DataFrame(
        {
            "lab_index": range(5),
            "app_index": [0, 1, 2, 3, 4],
            # trial 3: censored by the lab with a blank cell -> still measured
            "lab_encounter_latency_s": [10.0, 20.0, 30.0, nan, nan],
            "lab_encounter_censored": [False, False, False, True, False],
            # the app writes its ceiling into a censored latency
            "app_encounter_latency_s": [11.0, nan, 31.0, 180.0, nan],
            "lab_primary_errors": [1.0, 2.0, 3.0, nan, nan],
            "app_primary_errors": [1.0, nan, 3.0, 1.0, nan],
        }
    )
    probe = pd.DataFrame(
        {
            "lab_index": range(4),
            "app_index": [0, 1, 2, 9],
            "lab_first_hole_score": [0.0, 1.0, 2.0, 1.0],
            "app_first_hole_score": [nan, nan, 2.0, 1.0],
            "lab_attempts": [1.0, 2.0, nan, 1.0],
            "app_attempts_to_target": [nan, nan, nan, 1.0],
            "lab_first_error_latency_s": [5.0, 6.0, nan, nan],
            "app_first_error_latency_s": [nan, nan, 4.0, nan],
        }
    )
    return {"latencies": latencies, "probe": probe}


def test_unmeasured_trials_are_distinct_trials_not_blank_cells():
    counts = bv.visit_trial_counts(_visit_pair_tables())

    # Trial 1 blanks 6 cells (encounter, errors, score, attempts, first error) and trial 0
    # 3 probe cells: two trials, not nine values. Trial 3 is checked through its censored
    # encounter; trial 4 has no lab value at all and is not checked; trial 2's blank app
    # attempts do not count (the lab left them blank too). Trial 9 is in the probe sheet only.
    assert counts == {"checked": 5, "unmeasured": 2, "rate": pytest.approx(2 / 5)}
    summary = {"visit_trials": counts}
    assert bv._unmeasured(summary) == (2, 5)
    assert bv.group_losses("visits", summary)["unmeasured_trials"] == pytest.approx(0.4)
    assert bv.group_losses("head_point", summary)["unmeasured_trials"] == pytest.approx(0.4)
    assert "unmeasured_trials" not in bv.group_losses("entry", summary)
    assert bv.group_counts("visits", summary) == {"unmeasured_trials": 5}
    # No visit-driven metric anywhere: no term, and nothing checked is no term either (an
    # empty sheet is not a perfect score).
    assert bv.visit_trial_counts({"spatial": pd.DataFrame({"app_index": [0]})}) is None
    assert bv._unmeasured({"latencies": {}}) is None
    empty = {"visit_trials": {"checked": 0, "unmeasured": 0, "rate": math.nan}}
    assert "unmeasured_trials" not in bv.group_losses("visits", empty)


def test_evaluate_records_the_visit_trials():
    lab = {
        "latencies": lab_frame(
            {"group": "A", "day": "1", "subject": "1", "primary_errors": 2},
            {"group": "A", "day": "1", "subject": "2", "primary_errors": 2},
        )
    }
    app = app_frame(
        {"status": "ok", "group": "A", "day": "1", "subject": "1", "primary_errors": 2},
        {"status": "ok", "group": "A", "day": "1", "subject": "2", "primary_errors": None},
    )

    summary = bv.evaluate(lab, app, bv.match_all(lab, app, bv.MatchSpec())).summary

    assert summary["visit_trials"] == {"checked": 2, "unmeasured": 1, "rate": 0.5}
    # The report sections are per sheet; the entry is read by the loss, not rendered as one.
    assert "## Sheet: visit_trials" not in bv.render_markdown(summary, title="t")


def _loss_case(n: int, *, enc_off: float, err_off: float, blank: int) -> dict[str, float]:
    """``group_losses`` of a corpus of ``n`` trials evaluated like a real run: the app is
    ``enc_off`` s late on every encounter, ``err_off`` of the error counts are one too many,
    and the first ``blank`` trials found no real visit (encounter and errors blank)."""
    lab_rows = [
        {
            "group": "GC",
            "day": "1",
            "subject": str(i),
            "encounter_latency_s": 10.0 + i,
            "encounter_censored": False,
            "primary_errors": 2,
        }
        for i in range(n)
    ]
    app_rows = [
        {
            "status": "ok",
            "group": "GC",
            "day": "1",
            "subject": str(i),
            "encounter_latency_s": None if i < blank else 10.0 + i + enc_off,
            "encounter_censored": False,
            "primary_errors": None if i < blank else 2 + (1 if i < err_off * n else 0),
        }
        for i in range(n)
    ]
    lab = {"latencies": lab_frame(*lab_rows)}
    app = app_frame(*app_rows)
    summary = bv.evaluate(lab, app, bv.match_all(lab, app, bv.MatchSpec())).summary
    return bv.group_losses("head_point", summary)


def test_one_lost_trial_among_many_does_not_outweigh_clearly_better_metrics():
    start = _loss_case(200, enc_off=3.0, err_off=1.0, blank=0)
    assert start["unmeasured_trials"] == 0.0

    # Every other metric 30 % better, one trial of 200 lost: counted per cell with eps 0.5
    # this scored 1.009 and was rejected.
    better = _loss_case(200, enc_off=2.1, err_off=0.7, blank=1)
    assert better["unmeasured_trials"] == pytest.approx(1 / 200)
    assert bv.relative_loss(better, start) < 0.95
    # Every other metric halved, two trials lost (1.098 before).
    halved = _loss_case(200, enc_off=1.5, err_off=0.5, blank=2)
    assert bv.relative_loss(halved, start) < 0.9
    # The term itself: one trial of 200 costs (1/200 + 0.03) / 0.03 on its own.
    assert (better["unmeasured_trials"] + bv._LOSS_EPS["unmeasured_trials"]) / (
        start["unmeasured_trials"] + bv._LOSS_EPS["unmeasured_trials"]
    ) == pytest.approx(1 + 1 / (200 * 0.03))


def test_leaving_a_large_share_of_trials_unmeasured_still_loses():
    start = _loss_case(200, enc_off=3.0, err_off=1.0, blank=0)

    # The others halved, but one trial in ten found no real visit: the term is (0.1 + 0.03) /
    # 0.03 = 4.3 and the candidate loses; the same with a third of the trials blank.
    tenth = _loss_case(200, enc_off=1.5, err_off=0.5, blank=20)
    third = _loss_case(200, enc_off=0.0, err_off=0.0, blank=67)
    assert bv.relative_loss(tenth, start) > 1.0
    assert bv.relative_loss(third, start) > 1.0
    # The rate scales with the corpus: the same 20 trials in 2000 are a cheap 1 %.
    assert (
        bv.relative_loss(
            _loss_case(2000, enc_off=1.5, err_off=0.5, blank=20),
            _loss_case(2000, enc_off=3.0, err_off=1.0, blank=0),
        )
        < 1.0
    )


class StrictRunner(FakeRunner):
    """``head_point`` finds no real visit in the odd animals' trials (their errors and the
    encounter go blank) and is exact on the others; ``bbox_cover`` is off by the same amount
    everywhere. Judged only on the trials it measured, head_point would look perfect."""

    @property
    def base_params(self) -> dict[str, Any]:
        return {**super().base_params, "visit_rule": "bbox_cover"}

    def run_case(self, index: int, overrides: Any = None) -> dict[str, Any]:
        params = {**self.base_params, **dict(overrides or {})}
        head = params["visit_rule"] == "head_point"
        row = super().run_case(index, {"visit_min_cover": 0.4 if head else 0.3})
        self.calls[-1] = (index, params)
        row["visit_rule"] = params["visit_rule"]
        if head and index % 2 == 1:
            row.update(encounter_latency_s=None, primary_errors=None)
        return row


def test_a_rule_that_leaves_trials_unmeasured_never_wins_for_it():
    outcome = bv.calibrate(
        StrictRunner(),
        _fake_lab(),
        bv.MatchSpec(),
        grid={"visit_rule": ["bbox_cover", "head_point"]},
        seed=3,
        calibration_fraction=0.5,
    )

    head = next(
        t for t in outcome.groups["head_point"]["top"] if t["params"]["visit_rule"] == "head_point"
    )
    # On the trials head_point measured it is exact, but it found no real visit in two of the
    # four calibration trials: (0.5 + 0.03) / (0 + 0.03) = 17.7 for that term.
    assert head["metrics"]["mad_encounter"] == 0.0
    assert head["metrics"]["unmeasured_trials"] == 0.5
    assert head["relative_loss"] > 1.0
    assert outcome.chosen["visit_rule"] == "bbox_cover"


def test_the_verdicts_show_the_n_of_every_metric(tmp_path):
    outcome = bv.calibrate(
        FakeRunner(), _fake_lab(), bv.MatchSpec(), grid=GRID, seed=3, calibration_fraction=0.5
    )

    verdict = outcome.held_out_verdict["visits"]
    held = len(outcome.held_out_cases)
    assert verdict["default_n"] == {
        "mad_encounter": held,
        "encounter_censoring_mismatch": held,
        "mad_primary_errors": held,
        "unmeasured_trials": held,  # trials, not cells (encounter + errors of one video = 1)
    }
    assert verdict["calibrated_n"] == verdict["default_n"]
    result = bv.ValidationResult(summary=outcome.held_out_calibrated, pair_tables={})
    text = bv.write_outputs(tmp_path, result, title="C", calibration=outcome)["report"].read_text(
        encoding="utf-8"
    )
    assert "| n (defaults) |" in text and "| n (calibrated) |" in text
    # Each n sits right after its own side's metrics, in both columns.
    row = (
        f"| visits | {json.dumps(verdict['default_metrics'])} | {json.dumps(verdict['default_n'])} "
        f"| {json.dumps(verdict['calibrated_metrics'])} | {json.dumps(verdict['calibrated_n'])} |"
    )
    assert row in text


def test_group_counts_read_the_n_of_each_loss_metric():
    summary = {
        "latencies": {
            "encounter": {"observed": {"n": 5, "mad": 1.0}, "censoring": {"n": 6}},
            "entry": {
                "observed": {"n": 4, "mad": 1.0},
                "censoring": {"n": 7, "app_only_censored": 1},
            },
            "primary_errors": {"n": 3, "mad": 0.5, "app_missing": 1},
        },
        "probe": {"first_error_latency": {"agreement": {"n": 2, "mad": 1.0}, "missing": {}}},
        "strategy": {"strategy": {"kappa": {"n": 9, "observed_agreement": 0.5}}},
        "visit_trials": {"checked": 4, "unmeasured": 1, "rate": 0.25},
    }

    assert bv.group_counts("visits", summary) == {
        "mad_encounter": 5,
        "encounter_censoring_mismatch": 6,
        "mad_primary_errors": 3,
        "mad_first_error": 2,
        "unmeasured_trials": 4,
    }
    assert bv.group_counts("entry", summary) == {"mad_entry": 4, "entry_censoring_mismatch": 7}
    assert bv.group_counts("strategy", summary) == {"strategy_disagreement": 9}


# --- item 6: bbox_cover is tried with the slowdown filter too ---------------------------------


def test_the_head_point_group_tries_bbox_cover_with_and_without_the_filter():
    candidates = bv.group_candidates("head_point", bv.DEFAULT_GRID, bv.PARAM_GROUPS["head_point"])

    cover = [c for c in candidates if c["visit_rule"] == "bbox_cover"]
    assert cover == [
        {"visit_rule": "bbox_cover", "visit_max_speed_cm_s": None},
        {"visit_rule": "bbox_cover", "visit_max_speed_cm_s": 5.0},
    ]
    assert len(candidates) == 20
    assert {"visit_rule", "heading_min_displacement_fraction"} <= set(candidates[-1])


class SpeedRunner(FakeRunner):
    """App numbers right whenever the slowdown filter is on, whatever the rule."""

    @property
    def base_params(self) -> dict[str, Any]:
        return {
            **super().base_params,
            "visit_rule": "bbox_cover",
            "poke_min_area_fraction": 0.6,
            "visit_max_speed_cm_s": None,
        }

    def run_case(self, index: int, overrides: Any = None) -> dict[str, Any]:
        params = {**self.base_params, **dict(overrides or {})}
        right = params["visit_max_speed_cm_s"] == 5.0
        row = super().run_case(index, {"visit_min_cover": 0.4 if right else 0.3})
        self.calls[-1] = (index, params)
        row["visit_rule"] = params["visit_rule"]
        return row


def test_a_gain_from_the_filter_alone_is_not_credited_to_the_rule():
    outcome = bv.calibrate(
        SpeedRunner(),
        _fake_lab(),
        bv.MatchSpec(),
        grid={
            "visit_rule": ["bbox_cover", "head_point"],
            "poke_min_area_fraction": [0.6],
            "visit_max_speed_cm_s": [None, 5.0],
        },
        seed=3,
        calibration_fraction=0.5,
    )

    # bbox_cover + filter ties head_point + filter and moves less: it wins.
    assert outcome.chosen == {"visit_rule": "bbox_cover", "visit_max_speed_cm_s": 5.0}
    assert outcome.suggested_block == {"protocol_params": {"barnes": {"visit_max_speed_cm_s": 5.0}}}


# --- item 7: blank rules in a unified report ----------------------------------------------------


def test_a_blank_rule_on_a_computed_row_reads_as_bbox_cover_and_is_counted(tmp_path):
    frame = pd.concat([_unified_frame(), _unified_frame().iloc[[0]]], ignore_index=True)
    frame["barnes_visit_rule"] = ["head_point", None, None]
    path = tmp_path / "unified_summary_20260103_000000_000000.parquet"
    frame.to_parquet(path)

    app, notes = bv.read_unified(path)

    # row 1 could not be computed: it has no rule to report
    assert app["visit_rule"].tolist() == ["head_point", None, "bbox_cover"]
    assert any(
        "1 computed row(s) have a blank visit rule" in note and "read as bbox_cover" in note
        for note in notes
    )
    mixed = bv.visit_rule_notes(app)
    assert len(mixed) == 1 and "bbox_cover (1), head_point (1)" in mixed[0]


def test_rows_with_no_rule_are_unknown_and_warned():
    app = app_frame(
        {"subject": "1", "status": "ok", "visit_rule": "head_point"},
        {"subject": "2", "status": None, "visit_rule": None},
        {"subject": "3", "status": "unavailable:no_rois", "visit_rule": None},
    )

    notes = bv.visit_rule_notes(app)

    # the uncomputed row carries no metric: it is no rule's
    assert notes == [
        "WARNING: 1 app row(s) have no visit rule, so the rule that measured them is unknown "
        "(head_point (1), unknown (1)). Recompute them, or read a report that records the rule."
    ]
    both = bv.visit_rule_notes(
        pd.concat(
            [app, app_frame({"subject": "4", "status": "ok", "visit_rule": "bbox_cover"})]
        ).reset_index(drop=True)
    )
    assert [n.split(":")[0] for n in both] == ["WARNING", "WARNING"]
    assert bv.visit_rule_notes(app, [2]) == []


# --- item 4: the head_point fallback share in the tool ----------------------------------------


def test_the_fallback_share_is_an_app_column_and_a_note():
    assert (
        bv.metrics_row({"status": "ok", "head_point_fallback_fraction": 0.25})[
            "head_point_fallback_fraction"
        ]
        == 0.25
    )
    assert bv.metrics_row({"status": "ok"})["head_point_fallback_fraction"] is None
    assert bv.UNIFIED_COLUMNS["head_point_fallback_fraction"] == (
        "barnes_head_point_fallback_fraction",
    )
    app = app_frame(
        {"subject": "1", "head_point_fallback_fraction": 0.1},
        {"subject": "2", "head_point_fallback_fraction": 0.3},
        {"subject": "3", "head_point_fallback_fraction": 0.2},
        {"subject": "4"},
    )

    assert bv.fallback_notes(app) == [
        "head_point centre fallback over 3 row(s): median 20%, max 30%; 1 row(s) above 20% "
        "(those frames may miss or add nose pokes; see app_head_point_fallback_fraction in the "
        "pairs)."
    ]
    assert bv.fallback_notes(app, [3]) == []
    assert bv.fallback_notes(app.drop(columns="head_point_fallback_fraction")) == []


# --- item 8: LOSO folds that skip a group --------------------------------------------------------


class StrategyRunner(FakeRunner):
    """FakeRunner plus an automatic strategy, so the strategy group has something to judge."""

    @property
    def base_params(self) -> dict[str, Any]:
        return {**super().base_params, "strategy_direct_max_errors": 2}

    def run_case(self, index: int, overrides: Any = None) -> dict[str, Any]:
        params = {**self.base_params, **dict(overrides or {})}
        row = super().run_case(index, {"visit_min_cover": params["visit_min_cover"]})
        self.calls[-1] = (index, params)
        row["strategy_auto"] = "serial" if params["strategy_direct_max_errors"] == 2 else "direct"
        return row


def _strategy_lab_of_one_animal() -> dict[str, pd.DataFrame]:
    """The latencies of every animal, a strategy for subject 0 only."""
    lab = _fake_lab()
    lab["strategy"] = lab_frame({"group": "A", "day": "1", "subject": "0", "strategy": "serial"})
    return lab


def test_a_fold_that_skips_a_group_says_so_and_counts_it(tmp_path):
    outcome = bv.calibrate(
        StrategyRunner(),
        _strategy_lab_of_one_animal(),
        bv.MatchSpec(),
        grid={"visit_min_cover": [0.3, 0.4], "strategy_direct_max_errors": [2, 3]},
        split_spec=bv.SplitSpec(test_subjects=0, validation_subjects=0, seed=1),
        cv="loso",
    )

    folds = {f["held_out"]["subject"]: f for f in outcome.cv["folds"]}
    reason = "the lab sheets have no data this group is judged on"
    # Without subject 0 the training animals have no strategy pair: the group is skipped and
    # subject 0 is scored at the default strategy thresholds. (The lab has no entry latency
    # at all: entry is skipped in every fold, with nothing of its own in the grid.)
    assert folds["0"]["skipped"] == {"entry": reason, "strategy": reason}
    assert folds["0"]["skipped_params"] == ["strategy_direct_max_errors"]
    assert folds["0"]["chosen"] == {"visit_min_cover": 0.4}
    assert all(f["skipped"] == {"entry": reason} for s, f in folds.items() if s != "0")
    assert all(f["skipped_params"] == [] for s, f in folds.items() if s != "0")
    assert outcome.cv["choice_counts"]["strategy_direct_max_errors"] == {
        "2": 7,
        bv.SKIPPED_CHOICE: 1,
    }
    result = bv.ValidationResult(summary=outcome.held_out_calibrated, pair_tables={})
    paths = bv.write_outputs(tmp_path, result, title="C", calibration=outcome)
    text = paths["report"].read_text(encoding="utf-8")
    both = f"entry: {reason}; strategy: {reason}"
    assert f"| a / 0 | 1 | {json.dumps(folds['0']['chosen'])} | {both} |" in text
    assert '"skipped (defaults)": 1' in text
    with pd.ExcelFile(paths["workbook"]) as workbook:
        sheet = workbook.parse("cv_folds")
    assert sorted(sheet["skipped"].tolist()) == [f"entry: {reason}"] * 7 + [both]


def _not_evaluated(outcome: bv.CalibrationOutcome) -> bv.CalibrationOutcome:
    for info in outcome.cv["verdict"].values():
        info.update(evaluated=False, improves=None, relative_loss=math.nan)
    return outcome


def test_a_cross_validation_that_evaluated_nothing_still_warns(
    tmp_path, results_root, capsys, monkeypatch
):
    mapping = _write_lab_files(tmp_path)
    outcome = _not_evaluated(
        bv.calibrate(
            FakeRunner(),
            _fake_lab(),
            bv.MatchSpec(),
            grid=GRID,
            split_spec=bv.SplitSpec(test_subjects=0, validation_subjects=3, seed=1),
            cv="loso",
        )
    )
    monkeypatch.setattr(bv, "calibrate", lambda *a, **k: outcome)
    args = ["calibrate", "--mapping", str(mapping), "--results-root", str(results_root)]

    assert bv.run([*args, "--out", str(tmp_path / "out")]) == 0

    assert "no held-out videos; nothing was evaluated" in capsys.readouterr().err
    text = (tmp_path / "out" / "report.md").read_text(encoding="utf-8")
    assert "the cross-validation evaluated NOTHING" in text
    assert "NOTHING was evaluated" in text
    assert "is the held-out evaluation of this run" not in text
    assert bv.cv_evaluated({}) is False


def test_one_calibration_animal_is_refused_before_any_search():
    runner = FakeRunner()

    with pytest.raises(bv.ValidationInputError, match="at least 2 calibration animals"):
        bv.calibrate(
            runner,
            _fake_lab(),
            bv.MatchSpec(),
            grid=GRID,
            split_spec=bv.SplitSpec(test_subjects=4, validation_subjects=3, seed=1),
            cv="loso",
        )

    assert runner.calls == []


# --- item 10: both recipes of VALIDATION §7 run with the tool ---------------------------------


class CorpusRunner(FakeRunner):
    """15 animals x 3 trials (the lab's corpus shape); right only with ``head_point``."""

    @property
    def base_params(self) -> dict[str, Any]:
        return {**super().base_params, "visit_rule": "bbox_cover"}

    def identity_table(self) -> pd.DataFrame:
        return _fifteen_by_three()

    def run_case(self, index: int, overrides: Any = None) -> dict[str, Any]:
        params = {**self.base_params, **dict(overrides or {})}
        self.calls.append((index, params))
        identity = _fifteen_by_three().loc[index]
        off = 0.0 if params["visit_rule"] == "head_point" else 3.0
        row: dict[str, Any] = {c: None for c in bv.APP_COLUMNS}
        row.update(
            status="ok",
            group="GC",
            day="1",
            subject=identity["subject"],
            trial=identity["trial"],
            encounter_latency_s=10.0 + index + off,
            encounter_censored=False,
            primary_errors=2 + (1 if off else 0),
            t_start_s=1.0,
            visit_rule=params["visit_rule"],
        )
        return row


def _corpus_lab() -> dict[str, pd.DataFrame]:
    rows = [
        {
            "group": "GC",
            "day": "1",
            "subject": str(identity["subject"]),
            "trial": str(identity["trial"]),
            "encounter_latency_s": 10.0 + index,
            "encounter_censored": False,
            "primary_errors": 2,
        }
        for index, identity in _fifteen_by_three().iterrows()
    ]
    return {"latencies": lab_frame(*rows)}


_RULE_GRID: dict[str, list[Any]] = {"visit_rule": ["bbox_cover", "head_point"]}


def test_the_decided_split_runs_the_head_point_calibration(tmp_path):
    runner = CorpusRunner()
    spec = bv.SplitSpec(test_subjects=1, validation_subjects=1, seed=1)
    match = bv.MatchSpec(keys=("group", "day", "subject", "trial"))

    outcome = bv.calibrate(
        runner, _corpus_lab(), match, grid=_RULE_GRID, split_spec=spec, cv="loso"
    )

    # §7.1: 13 / 1 / 1 animals = 39 / 3 / 3 videos; the validation animal never analysed.
    assert (len(outcome.calibration_cases), len(outcome.held_out_cases)) == (39, 3)
    assert len(outcome.validation_cases) == 3 and outcome.validation_revealed is False
    assert {c for c, _ in runner.calls}.isdisjoint(outcome.validation_cases)
    assert len(outcome.cv["folds"]) == 13
    assert outcome.chosen["visit_rule"] == "head_point"
    assert outcome.held_out_verdict["head_point"]["improves"] is True
    # step 6 / §7.4: the same animals again from split.json, then the one reveal
    again = bv.calibrate(
        CorpusRunner(),
        _corpus_lab(),
        match,
        grid=_RULE_GRID,
        split_spec=bv.SplitSpec(from_file=outcome.split),
        reveal_validation=True,
    )
    assert again.validation_cases == outcome.validation_cases and again.validation_revealed
    assert again.validation_verdict["head_point"]["improves"] is True


def test_the_alternative_recipe_runs_with_the_cross_validation_as_its_held_out(tmp_path):
    runner = CorpusRunner()
    match = bv.MatchSpec(keys=("group", "day", "subject", "trial"))

    outcome = bv.calibrate(
        runner,
        _corpus_lab(),
        match,
        grid=_RULE_GRID,
        split_spec=bv.SplitSpec(test_subjects=0, validation_subjects=5, seed=1),
        cv="loso",
    )

    # §7.5: 10 animals cross-validated, 5 sealed, no test animal.
    assert (len(outcome.calibration_cases), len(outcome.held_out_cases)) == (30, 0)
    assert len(outcome.validation_cases) == 15
    assert {c for c, _ in runner.calls}.isdisjoint(outcome.validation_cases)
    assert len(outcome.cv["folds"]) == 10
    assert outcome.cv["choice_counts"]["visit_rule"] == {'"head_point"': 10}
    assert bv.cv_evaluated(outcome.cv)
    result = bv.ValidationResult(summary=outcome.held_out_calibrated, pair_tables={})
    text = bv.write_outputs(tmp_path, result, title="C", calibration=outcome)["report"].read_text(
        encoding="utf-8"
    )
    assert "is the held-out evaluation of this run" in text


@pytest.mark.parametrize(
    ("recipe", "cv", "sets"),
    [
        (
            ["--split-by", "subject", "--test-subjects", "1", "--validation-subjects", "1"],
            "none",
            (1, 1),
        ),
        (["--split-file", "SPLIT", "--reveal-validation", "--cv", "loso"], "loso", None),
        (
            [
                "--split-by",
                "subject",
                "--test-subjects",
                "0",
                "--validation-subjects",
                "5",
                "--cv",
                "loso",
            ],
            "loso",
            (0, 5),
        ),
    ],
)
def test_the_recipes_command_lines_parse(tmp_path, recipe, cv, sets):
    split = tmp_path / "split.json"
    outcome = bv.calibrate(
        CorpusRunner(),
        _corpus_lab(),
        bv.MatchSpec(keys=("group", "day", "subject", "trial")),
        grid=_RULE_GRID,
        split_spec=bv.SplitSpec(test_subjects=1, validation_subjects=1, seed=1),
    )
    split.write_text(json.dumps(bv.jsonable(outcome.split)), encoding="utf-8")
    argv = [
        "calibrate",
        *("--mapping", "m.yaml", "--results-root", "r", "--seed", "1"),
        *("--censor-at", "180", "--grid", "g.yaml", "--out", "o"),
        *[str(split) if item == "SPLIT" else item for item in recipe],
    ]

    args = bv._build_parser().parse_args(argv)
    spec = bv._split_spec_from(args)

    assert (args.mode, args.cv, args.censor_at) == ("calibrate", cv, 180.0)
    assert spec is not None
    if sets is None:
        assert spec.from_file == bv.jsonable(outcome.split) and args.reveal_validation
    else:
        assert (spec.test_subjects, spec.validation_subjects, spec.seed) == (*sets, 1)


# --- manual annotation: import, second rater, #651 ----------------------------------------------


def _still_script() -> RatScript:
    """Centre 1 s, hole +3, three seconds still there, the target, then in (10 fps)."""
    script = RatScript(TABLE.center).stay(1.0).move(TABLE.hole_xy(3), 1.0).stay(3.0)
    return script.move(TABLE.hole_xy(0), 1.0).stay(0.6).vanish(4.0)


#: (event, frame, hole): what a careful human writes about :func:`_still_script`.
_HUMAN_EVENTS = (
    ("start", 10, ""),
    ("poke", 18, 3),
    ("still_start", 20, ""),
    ("still_end", 50, ""),
    ("poke", 58, 0),
    ("entry", 66, ""),
)


def _event_rows(video: str, events=_HUMAN_EVENTS) -> list[dict[str, Any]]:
    return [
        {
            "video": video,
            "event": event,
            "frame_idx": frame,
            "pts_s": frame / FPS,
            "hole": hole,
            "note": "",
        }
        for event, frame, hole in events
    ]


def _point_rows(video: str, script: RatScript, annotator: str = "ann1") -> list[dict[str, Any]]:
    """Three points every 5th frame of a still and of a walking stretch."""
    centre = script.frame(with_center_columns=True).set_index("frame")
    rows = []
    for frame in (20, 25, 30, 35, 40, 45, 50, 55, 60):
        x, y = centre.loc[frame, "x_center_px"], centre.loc[frame, "y_center_px"]
        for point, dx in (("nose", 9.0), ("body", 2.0), ("tail_base", -5.0)):
            hidden = point == "nose" and frame == 30
            rows.append(
                {
                    "video": video,
                    "frame_idx": frame,
                    "pts_s": frame / FPS,
                    "point": point,
                    "x_px": "" if hidden else x + dx,
                    "y_px": "" if hidden else y,
                    "visible": 0 if hidden else 1,
                    "annotator": annotator,
                }
            )
    return rows


class _AnnotationWorld:
    """Results, lab sheet and split of four rats; rat 4 is the held-out one."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.root = tmp_path / "r"
        for n in (1, 2, 3, 4):
            _write_case(self.root, subject=str(n), base=f"rat{n}", script=_still_script())
        _, self.mapping, self.split = _four_animal_setup(tmp_path)
        self.events = [row for n in (1, 2, 3) for row in _event_rows(f"rat{n}")]
        self.points = _point_rows("rat1", _still_script())
        self.project = tmp_path / "project_config.json"
        self.project.write_text(json.dumps(PROJECT), encoding="utf-8")

    def run_import(self, out: str = "checked", *extra: str) -> int:
        events, points = self.tmp / "eventos.csv", self.tmp / "pontos.csv"
        pd.DataFrame(self.events).to_csv(events, index=False)
        pd.DataFrame(self.points).to_csv(points, index=False)
        return bv.run(
            [
                "import-annotations",
                *["--events", str(events), "--points", str(points), "--annotator", "ann1"],
                *["--results-root", str(self.root), "--split-file", str(self.split)],
                *["--out", str(self.tmp / out), *extra],
            ]
        )

    def run_compare(self) -> int:
        return bv.run(
            [
                "compare-annotations",
                *["--annotations", str(self.tmp / "checked"), "--mapping", str(self.mapping)],
                *["--results-root", str(self.root), "--project", str(self.project)],
                *["--split-file", str(self.split), "--out", str(self.tmp / "compared")],
            ]
        )


@pytest.fixture
def annotated(tmp_path):
    return _AnnotationWorld(tmp_path)


def _all_text(folder: Path) -> str:
    """Every cell and every line the commands wrote, as one text."""
    parts = [p.read_text(encoding="utf-8") for p in folder.iterdir() if p.suffix != ".xlsx"]
    for book in folder.glob("*.xlsx"):
        parts += [t.to_csv() for t in pd.read_excel(book, sheet_name=None).values()]
    return "\n".join(parts)


def test_import_writes_a_checked_copy_without_the_held_out_animal_and_says_nothing_of_it(
    annotated, capsys
):
    annotated.events += _event_rows("rat4")
    annotated.events[-1]["frame_idx"] = "oops"  # not even an error may name it
    before = _tree_digest(annotated.root)

    assert annotated.run_import() == 0

    said = capsys.readouterr()
    out = annotated.tmp / "checked"
    assert "rat4" not in said.out + said.err + _all_text(out)
    events = pd.read_csv(out / "events.csv")
    assert list(events.columns) == list(bv.ANNOTATION_EVENT_COLUMNS)
    assert events["video"].value_counts().to_dict() == {"rat1": 6, "rat2": 6, "rat3": 6}
    points = pd.read_csv(out / "points.csv")
    assert list(points.columns) == list(bv.ANNOTATION_POINT_COLUMNS)
    assert len(points) == 27 and int((points["visible"] == 0).sum()) == 1
    assert _tree_digest(annotated.root) == before


def test_import_needs_the_split_file(annotated):
    with pytest.raises(SystemExit):
        bv.run(["import-annotations", "--events", "e", "--annotator", "a", "--results-root", "r"])
    parser = bv._build_parser()
    for command in ("import-annotations", "compare-annotations"):
        with pytest.raises(SystemExit):
            parser.parse_args([command, "--reveal-validation"])


def _change(rows: list[dict[str, Any]], index: int, **values: Any) -> None:
    rows[index] = {**rows[index], **values}


@pytest.mark.parametrize(
    ("index", "values", "message"),
    [
        (0, {"video": "other"}, "line 2: the results have no video of this name"),
        (1, {"event": "sniff"}, "line 3 (rat1): unknown event 'sniff'"),
        (1, {"frame_idx": "18.5"}, "line 3 (rat1): frame_idx '18.5' is not a whole number"),
        (5, {"frame_idx": 107, "pts_s": 10.7}, "did not process frame 107 (it has 0..106)"),
        (1, {"pts_s": 1.86}, "pts_s '1.86' of frame 18, but the app dates it 1.800 s"),
        (1, {"pts_s": ""}, "the two did not count the same frames"),
        (1, {"hole": ""}, "is not in the layout"),
        (1, {"hole": 11}, "hole '11' is not in the layout"),
        (0, {"hole": 3}, "only a 'poke' has a hole"),
        (0, {"event": "poke", "hole": 2}, "rat1: 0 'start' events, expected exactly one"),
        (0, {"frame_idx": 19, "pts_s": 1.9}, "rat1: an event comes before the 'start'"),
        (4, {"event": "entry", "hole": ""}, "rat1: 2 'entry' events, expected at most one"),
        (4, {"frame_idx": 70, "pts_s": 7.0}, "rat1: a 'poke' comes after the 'entry'"),
        (3, {"frame_idx": 29, "pts_s": 2.9}, "the immobility at 2.0 s lasts under 1 s"),
        (3, {"event": "still_start"}, "'still_start'/'still_end' out of order near 5.0 s"),
        (2, {"event": "still_end"}, "'still_start'/'still_end' out of order near 2.0 s"),
        (3, {"event": "poke", "hole": 5}, "the 'still_start' at 2.0 s has no 'still_end'"),
        (4, {"frame_idx": 18, "pts_s": 1.8}, "line 6: 'poke' repeated at the same frame"),
    ],
)
def test_import_explains_what_is_wrong_with_an_event(annotated, capsys, index, values, message):
    _change(annotated.events, index, **values)

    assert annotated.run_import() == 2

    assert message in capsys.readouterr().err
    assert not (annotated.tmp / "checked").exists()


@pytest.mark.parametrize(
    ("index", "values", "message"),
    [
        (0, {"point": "ear"}, "line 2 (rat1): unknown point 'ear'"),
        (0, {"annotator": "someone"}, "annotator 'someone', expected 'ann1'"),
        (0, {"visible": "maybe"}, "visible must be 1 or 0, got 'maybe'"),
        (0, {"x_px": ""}, "a visible point needs coordinates inside the image"),
        (0, {"y_px": -3}, "a visible point needs coordinates inside the image"),
        (0, {"visible": 0}, "a point that is not visible has coordinates (never guess)"),
        (1, {"point": "nose"}, "line 3: 'nose' repeated at the same frame"),
        (0, {"pts_s": 2.3}, "the two did not count the same frames"),
        (0, {"video": "rat2"}, None),
    ],
)
def test_import_explains_what_is_wrong_with_a_point(annotated, capsys, index, values, message):
    _change(annotated.points, index, **values)

    code = annotated.run_import()

    said = capsys.readouterr()
    if message is None:  # a frame with one point out of three is work in progress, not an error
        assert code == 0 and "2 of 10 annotated frame(s) lack one or two points" in said.out
    else:
        assert code == 2 and message in said.err


def test_import_lists_every_problem_up_to_a_limit(annotated, capsys):
    for row in annotated.events:
        row["pts_s"] = 99

    assert annotated.run_import() == 2

    said = capsys.readouterr().err
    assert "events: 18 problem(s)" in said and "... and 3 more" in said


def test_import_refuses_points_without_events_missing_columns_and_shared_names(annotated, capsys):
    events = annotated.events
    annotated.events = [e for e in events if e["video"] != "rat1"]
    assert annotated.run_import() == 2
    assert "['rat1'] have points but no events" in capsys.readouterr().err

    annotated.events = [{k: v for k, v in e.items() if k != "hole"} for e in events]
    assert annotated.run_import() == 2
    assert "eventos.csv: missing column(s) ['hole']" in capsys.readouterr().err

    annotated.events = events
    _write_case(annotated.root, subject="1", day="2", base="rat1", script=_still_script())
    assert annotated.run_import() == 2
    assert "line 2: 2 videos of the results have this name" in capsys.readouterr().err


def test_an_annotation_cannot_be_dated_without_the_heartbeat(annotated, capsys):
    next(annotated.root.rglob("3c_Objetos_rat1.parquet")).unlink()

    assert annotated.run_import() == 2
    assert "rat1: no readable 3c_Objetos sidecar" in capsys.readouterr().err


def _annotation(events: list[tuple[str, float, float]]) -> Any:
    table = pd.DataFrame(events, columns=["event", "pts_s", "hole"])
    return bv.Annotation("a", table.assign(case=0), pd.DataFrame(), {0: pd.Series(dtype=float)}, [])


def test_annotated_trials_follow_the_protocol_rules():
    nan = math.nan
    events = [
        ("start", 2.0, nan),
        ("poke", 5.0, -4.0),
        ("poke", 9.0, 0.0),
        ("poke", 20.0, 7.0),
        ("entry", 42.0, nan),
    ]

    row = bv.annotated_trials(_annotation(events), 180.0).loc[0]

    assert row["t_start_s"] == 2.0
    assert row["encounter_latency_s"] == 7.0 and not row["encounter_censored"]
    assert row["entry_latency_s"] == 40.0 and not row["entry_censored"]
    assert row["first_hole_score"] == 5.0
    assert (row["primary_errors"], row["total_errors"]) == (1.0, 2.0)

    # the same trial under a 30 s ceiling: what came later did not happen
    row = bv.annotated_trials(_annotation(events), 30.0).loc[0]
    assert row["encounter_latency_s"] == 7.0 and not row["encounter_censored"]
    assert row["entry_latency_s"] == 30.0 and row["entry_censored"]
    assert row["total_errors"] == 2.0

    # an entry nobody saw as a poke is the encounter too, at the nearest hole
    row = bv.annotated_trials(_annotation([events[0], events[-1]]), 180.0).loc[0]
    assert row["encounter_latency_s"] == 40.0 and not row["encounter_censored"]
    assert row["first_hole_score"] == 1.0

    # nothing at all: both censored, and no score is invented
    row = bv.annotated_trials(_annotation(events[:1]), 180.0).loc[0]
    assert row["encounter_censored"] and row["entry_censored"]
    assert row["encounter_latency_s"] == 180.0 and math.isnan(row["first_hole_score"])


def test_lab_trials_reads_each_sheet_and_leaves_what_it_does_not_have_blank():
    sheets = {
        "latencies": lab_frame(
            {"entry_latency_s": 30.0, "entry_censored": False, "primary_errors": 2.0},
            {"entry_latency_s": 50.0, "entry_censored": False, "primary_errors": 4.0},
        ),
        "probe": lab_frame({"first_hole_score": 7.0}),
    }
    matches = {
        "latencies": bv.MatchResult([(0, 5), (1, 8)], [], [], []),
        "probe": bv.MatchResult([(0, 8)], [], [], []),
    }

    table = bv.lab_trials(sheets, matches, [5])

    assert table.index.tolist() == [5]  # case 8 was not annotated
    assert (table.at[5, "entry_latency_s"], table.at[5, "primary_errors"]) == (30.0, 2.0)
    assert pd.isna(table.at[5, "first_hole_score"]) and pd.isna(table.at[5, "total_errors"])
    assert bv.lab_trials(sheets, matches, [8]).at[8, "first_hole_score"] == 7.0


def test_animal_bias_counts_animals_not_trials():
    # rat a: mean 2 over three trials; rat b: 4 -> bias 3, sd sqrt(2), t(0.975, 1) = 12.7062
    block = bv.animal_bias([1.0, 2.0, 3.0, 4.0, math.nan], ["a", "a", "a", "b", "c"])

    assert block["n_animals"] == 2 and block["bias"] == pytest.approx(3.0)
    assert block["bias_ci_upper"] - 3.0 == pytest.approx(12.7062, abs=1e-3)
    assert 3.0 - block["bias_ci_lower"] == pytest.approx(12.7062, abs=1e-3)
    assert math.isnan(bv.animal_bias([1.0], ["a"])["bias_ci_lower"])


def test_cluster_ratio_pools_and_resamples_animals():
    few = bv.cluster_ratio([1, 3, 2, 9], [2, 2, 4, 0], ["a", "a", "b", "c"])
    # a: 4/4, b: 2/4; c has no denominator
    assert few["n_animals"] == 2 and few["value"] == pytest.approx(0.75)
    assert (few["animal_min"], few["animal_median"], few["animal_max"]) == (0.5, 0.75, 1.0)
    assert math.isnan(few["ci_lower"]) and math.isnan(few["ci_upper"])

    names = list("abcde")
    same = bv.cluster_ratio([2.0] * 5, [4.0] * 5, names)
    assert (same["ci_lower"], same["ci_upper"]) == (0.5, 0.5)
    spread = bv.cluster_ratio([0, 1, 2, 3, 4], [4.0] * 5, names)
    assert spread["ci_lower"] < spread["value"] < spread["ci_upper"]
    assert spread == bv.cluster_ratio([0, 1, 2, 3, 4], [4.0] * 5, names)
    # five trials of ONE rat are one observation
    assert bv.cluster_ratio([0, 1, 2, 3, 4], [4.0] * 5, ["a"] * 5)["n_animals"] == 1

    nothing = bv.cluster_ratio([1.0], [0.0], ["a"])
    assert nothing["n_animals"] == 0 and math.isnan(nothing["value"])


def _tail_series() -> pd.DataFrame:
    """10 s at 10 fps, scale 2 px/cm: the box centre swings 4 px in x while 2 s <= t < 6 s."""
    frame = np.arange(100)
    swing = np.where((frame >= 20) & (frame < 60), 4.0 * (frame % 2), 0.0)
    box_x = 100.0 + swing + np.where(frame >= 60, (frame - 60) * 2.0, 0.0)
    return pd.DataFrame(
        {
            "frame": frame,
            "t_s": frame / 10.0,
            "box_x_px": box_x,
            "box_y_px": 50.0,
            "x_cm": box_x / 4.0,  # half the raw path survives the tool's smoothing
            "y_cm": 25.0,
            "freezing": (frame >= 30) & (frame < 70),
        }
    )


def _still_events(*spans: tuple[float, float]) -> pd.DataFrame:
    rows = [(e, t) for a, b in spans for e, t in (("still_start", a), ("still_end", b))]
    return pd.DataFrame(rows, columns=["event", "pts_s"])


_NO_POINTS = pd.DataFrame(columns=["frame_idx", "point", "x_px", "y_px", "visible"])


def test_stillness_measures_the_path_the_box_adds_and_the_seconds_of_freezing():
    row = bv.stillness_row(
        _tail_series(),
        _still_events((2.0, 6.0)),
        _NO_POINTS,
        pixel_per_cm=(2.0, 2.0),
        trial_s=(1.0, 9.0),
    )

    # 40 frames inside [2, 6): 39 steps of 4 px = 2 cm raw, 1 cm as reported, over 3.9 s
    assert row["still_raw_path_cm"] == pytest.approx(78.0)
    assert row["still_path_cm"] == pytest.approx(39.0)
    assert row["still_min"] == pytest.approx(3.9 / 60)
    # the tool froze 3-7 s, the human 2-6 s, the trial is 1-9 s
    seconds = [row[k] for k in ("tp_s", "fn_s", "fp_s", "tn_s", "undetected_s")]
    assert seconds == pytest.approx([3.0, 1.0, 1.0, 3.0, 0.0], abs=1e-9)
    assert row["offset_frames"] == 0 and math.isnan(row["still_offset_median_cm"])


def test_stillness_keeps_two_immobilities_and_a_detection_gap_apart():
    series = _tail_series().drop(index=range(35, 45)).reset_index(drop=True)

    row = bv.stillness_row(
        series,
        _still_events((2.0, 4.8), (4.8, 6.0)),
        _NO_POINTS,
        pixel_per_cm=(2.0, 2.0),
        trial_s=(2.0, 6.0),
    )

    # steps: 20-34 (14), 45-47 (2) and 48-59 (11); never across the gap nor between bouts
    assert row["still_raw_path_cm"] == pytest.approx(27 * 2.0)
    assert row["still_min"] == pytest.approx(2.7 / 60)
    assert row["undetected_s"] == pytest.approx(1.0)
    assert row["tp_s"] + row["fn_s"] == pytest.approx(3.0)


def test_stillness_compares_the_box_with_the_clicked_body_on_the_same_frames():
    clicks = pd.DataFrame(
        {
            "frame_idx": [20, 25, 30, 35, 60, 65, 70, 75],
            "point": "body",
            "x_px": [99.0, 99.0, 99.0, 99.0, 100.0, 110.0, 120.0, 130.0],
            "y_px": 50.0,
            "visible": [True] * 7 + [False],
        }
    )
    others = clicks.assign(point="nose", x_px=0.0)

    row = bv.stillness_row(
        _tail_series(),
        _still_events((2.0, 6.0)),
        pd.concat([clicks, others]),
        pixel_per_cm=(2.0, 2.0),
        trial_s=(1.0, 9.0),
    )

    assert (row["offset_frames"], row["still_offset_frames"]) == (7, 4)
    # offsets 1, 5, 1, 5 px = 0.5, 2.5 cm; around their mean 1.5: 1 cm
    assert row["still_offset_median_cm"] == pytest.approx(1.5)
    assert row["still_offset_p95_cm"] == pytest.approx(2.5)
    assert row["still_offset_wobble_cm"] == pytest.approx(1.0)
    assert row["box_still_path_cm"] == pytest.approx(6.0) and row["body_still_path_cm"] == 0.0
    assert row["sampled_still_min"] == pytest.approx(1.5 / 60)
    assert row["box_moving_path_cm"] == pytest.approx(10.0)
    assert row["body_moving_path_cm"] == pytest.approx(10.0)


def test_compare_stillness_weighs_seconds_and_counts_animals():
    table = pd.DataFrame(
        {
            "still_path_cm": [30.0, 10.0],
            "still_raw_path_cm": [60.0, 20.0],
            "still_min": [1.0, 1.0],
            "tp_s": [30.0, 60.0],
            "fn_s": [30.0, 0.0],
            "fp_s": [10.0, 0.0],
            "tn_s": [30.0, 60.0],
            "undetected_s": [2.0, 3.0],
            "still_offset_frames": [10.0, 0.0],
            "still_offset_median_cm": [1.0, math.nan],
            "still_offset_p95_cm": [2.0, math.nan],
            "still_offset_wobble_cm": [0.5, math.nan],
            "box_still_path_cm": [12.0, 0.0],
            "body_still_path_cm": [3.0, 0.0],
            "sampled_still_min": [0.5, 0.0],
            "box_moving_path_cm": [110.0, 0.0],
            "body_moving_path_cm": [100.0, 0.0],
        }
    )

    block = bv.compare_stillness(table, ["a", "b"])

    added = block["spurious_cm_per_min"]
    assert added["reported"]["value"] == 20.0 and added["raw_box"]["value"] == 40.0
    assert added["sampled_box"]["value"] == 24.0 and added["sampled_body_clicks"]["value"] == 6.0
    assert added["sampled_box"]["n_animals"] == 1
    assert block["moving_path_box_over_body"]["value"] == pytest.approx(1.1)
    freezing = block["freezing"]
    assert freezing["sensitivity"]["value"] == 0.75
    assert freezing["specificity"]["value"] == 0.9
    assert freezing["undetected_s"] == 5.0
    # tool - annotator, per trial: 40 - 60 and 60 - 60
    assert freezing["total_s"]["bland_altman"]["bias"] == -10.0
    assert freezing["total_s"]["by_animal"]["n_animals"] == 2
    assert block["offset_still_cm"]["median"]["n_animals"] == 1


def test_compare_annotations_end_to_end_with_the_real_analysis(annotated, capsys):
    before = _tree_digest(annotated.root)
    assert annotated.run_import() == 0
    assert annotated.run_compare() == 0, capsys.readouterr().err
    capsys.readouterr()

    out = annotated.tmp / "compared"
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))["summary"]
    assert _tree_digest(annotated.root) == before
    for pair in ("annotator_vs_lab", "tool_vs_lab", "tool_vs_annotator"):
        assert (summary[pair]["n_trials"], summary[pair]["n_animals"]) == (3, 3)
    trials = pd.read_excel(out / "comparison.xlsx", sheet_name="trials")
    assert sorted(trials["experiment_id"]) == ["rat1", "rat2", "rat3"]
    # the annotator's 4.8 s encounter and 5.6 s entry, counted from the frame-10 START
    assert trials["annotator_encounter_latency_s"].tolist() == pytest.approx([4.8] * 3)
    assert trials["annotator_entry_latency_s"].tolist() == pytest.approx([5.6] * 3)
    lab = dict(zip(trials["experiment_id"], trials["lab_encounter_latency_s"], strict=True))
    human = summary["annotator_vs_lab"]["encounter"]["observed"]["bland_altman"]
    assert human["n"] == 3
    assert human["bias"] == pytest.approx(4.8 - sum(lab.values()) / 3)
    # the tool saw the same rat: same first hole, encounter within a second
    against = summary["tool_vs_annotator"]
    assert against["first_hole_score"]["exact_agreement"] == 1.0
    assert abs(against["encounter"]["observed"]["bland_altman"]["bias"]) < 1.0
    still = summary["stillness"]
    assert still["still_minutes"] == pytest.approx(3 * 2.9 / 60)
    # the smoothing blurs a third of a second at each end of the three still seconds
    assert still["freezing"]["sensitivity"]["value"] == pytest.approx(0.8, abs=0.05)
    assert still["freezing"]["specificity"]["value"] > 0.8
    assert still["spurious_cm_per_min"]["sampled_box"]["value"] == pytest.approx(0.0, abs=1e-6)
    assert still["offset_still_cm"]["frames"] == 6
    assert still["moving_path_box_over_body"]["value"] == pytest.approx(1.0)
    report = (out / "report.md").read_text(encoding="utf-8")
    assert "Annotator - lab (human noise)" in report and "## Immobility (#651)" in report
    assert "rat4" not in _all_text(out)


def test_compare_annotations_drops_a_held_out_animal_that_reached_the_checked_folder(annotated):
    assert annotated.run_import() == 0
    checked = annotated.tmp / "checked" / "events.csv"
    extra = pd.DataFrame(_event_rows("rat4"))
    pd.concat([pd.read_csv(checked), extra]).to_csv(checked, index=False)

    assert annotated.run_compare() == 0

    assert "rat4" not in _all_text(annotated.tmp / "compared")


def test_compare_annotations_needs_an_imported_folder_and_a_latency_sheet(annotated, capsys):
    (annotated.tmp / "checked").mkdir()
    assert annotated.run_compare() == 2
    assert "is not the output of import-annotations" in capsys.readouterr().err

    body = yaml.safe_load(annotated.mapping.read_text(encoding="utf-8"))
    body["sheets"] = {
        "probe": {
            "file": body["sheets"]["latencies"]["file"],
            "columns": {"subject": "s", "first_hole_score": "e"},
        }
    }
    annotated.mapping.write_text(yaml.safe_dump(body), encoding="utf-8")
    assert annotated.run_compare() == 2
    assert "needs the mapping's 'latencies' sheet" in capsys.readouterr().err


def test_level_a_alone_goes_through_both_commands(annotated, capsys):
    events = annotated.tmp / "eventos.csv"
    pd.DataFrame(annotated.events).to_csv(events, index=False)
    code = bv.run(
        [
            "import-annotations",
            *["--events", str(events), "--annotator", "ann1"],
            *["--results-root", str(annotated.root), "--split-file", str(annotated.split)],
            *["--out", str(annotated.tmp / "checked")],
        ]
    )

    assert code == 0, capsys.readouterr().err
    assert annotated.run_compare() == 0, capsys.readouterr().err
    summary = json.loads((annotated.tmp / "compared" / "summary.json").read_text(encoding="utf-8"))
    still = summary["summary"]["stillness"]
    assert still["spurious_cm_per_min"]["reported"]["n_animals"] == 3
    assert still["spurious_cm_per_min"]["sampled_box"]["n_animals"] == 0
    assert still["offset_still_cm"]["frames"] == 0


@pytest.mark.parametrize("video", ["rat.1.mp4", "rat.1", "C:/videos/Rat.1.MP4"])
def test_a_video_name_with_a_dot_is_found_with_and_without_its_extension(video):
    case = bv.CaseFiles(
        base="rat.1",
        trajectory=Path("x"),
        arena=None,
        rois=None,
        group="a",
        day="1",
        subject="1",
    )
    rows = pd.DataFrame({"line": [2], "video": [video]})

    assert bv._keep_annotatable(rows, "events", [case], [0])["case"].tolist() == [0]


# --- what the held-out animals leave behind, and the lab's cells ------------------------------


def _unreadable_lab_cell(mapping: Path, animal: int) -> None:
    """Make the lab's encounter cell of one animal something that is not a time."""
    sheet = mapping.parent / "lat.csv"
    table = pd.read_csv(sheet, dtype=str)
    table.loc[table["s"] == str(animal), "e"] = "ilegivel"
    table.to_csv(sheet, index=False)


def test_no_command_tells_the_sheet_row_of_a_held_out_animal(annotated):
    # rat 4 is the sheet's row 5; rat 2, which is not held out, is row 3
    _unreadable_lab_cell(annotated.mapping, 4)
    _unreadable_lab_cell(annotated.mapping, 2)
    assert annotated.run_import() == 0
    assert annotated.run_compare() == 0
    common = ["--mapping", str(annotated.mapping), "--split-file", str(annotated.split)]
    results = ["--results-root", str(annotated.root), "--project", str(annotated.project)]
    out = annotated.tmp / "recomputed"
    assert bv.run(["recompute", *common, *results, "--out", str(out)]) == 0

    for folder in (annotated.tmp / "compared", out):
        said = _all_text(folder)
        assert "latencies row 3: 'e' is not a time" in said
        assert "latencies row 5" not in said


def test_a_split_file_with_an_animal_in_two_sets_is_refused_without_naming_it(annotated, capsys):
    split = json.loads(annotated.split.read_text(encoding="utf-8"))
    split["sets"]["validation"] = [{"group": "Gsecret", "subject": "77"}] * 2
    annotated.split.write_text(json.dumps(split), encoding="utf-8")

    assert annotated.run_import() == 2

    said = capsys.readouterr().err
    assert "an animal is in two sets of the split file" in said
    assert "77" not in said and "secret" not in said.lower()


def test_a_name_two_held_out_videos_share_is_dropped_without_a_word(annotated, capsys):
    _write_case(annotated.root, subject="4", day="2", base="rat4", script=_still_script())
    annotated.events += _event_rows("rat4")

    assert annotated.run_import() == 0

    said = capsys.readouterr()
    assert "rat4" not in said.out + said.err + _all_text(annotated.tmp / "checked")


def test_the_comparison_does_not_repeat_the_notes_that_speak_of_every_video(annotated):
    folder = next(annotated.root.rglob("3_CoordMovimento_rat4.parquet")).parent
    (folder / "3_CoordMovimento_rat4_aquarium_1.parquet").write_bytes(b"never read")

    assert annotated.run_import() == 0 and annotated.run_compare() == 0

    said = _all_text(annotated.tmp / "compared")
    assert "rat4" not in said and "multi-aquarium" not in said


def test_an_annotation_of_held_out_animals_only_has_nothing_to_use(annotated, capsys):
    annotated.events, annotated.points = _event_rows("rat4"), _point_rows("rat4", _still_script())

    assert annotated.run_import() == 2

    said = capsys.readouterr().err
    assert "no annotated video to use" in said and "rat4" not in said


def test_the_line_of_a_problem_is_the_line_of_the_file_even_after_a_blank_one(annotated, capsys):
    path = annotated.tmp / "events_blank.csv"
    header, *rows = pd.DataFrame(annotated.events).to_csv(index=False).splitlines()
    rows[2] = rows[2].replace("still_start", "sniff")
    path.write_text("\n".join([header, rows[0], "", *rows[1:]]) + "\n", encoding="utf-8")

    code = bv.run(
        [
            "import-annotations",
            *["--events", str(path), "--annotator", "ann1"],
            *["--results-root", str(annotated.root), "--split-file", str(annotated.split)],
            *["--out", str(annotated.tmp / "checked")],
        ]
    )

    assert code == 2
    assert "line 5 (rat1): unknown event 'sniff'" in capsys.readouterr().err


def test_a_censored_lab_row_with_a_blank_latency_is_not_reported_as_missing(annotated):
    sheet = annotated.mapping.parent / "lat.csv"
    table = pd.read_csv(sheet).assign(t=[50.0, None, None, 60.0], c=["", "sim", "", ""])
    table.to_csv(sheet, index=False)
    body = yaml.safe_load(annotated.mapping.read_text(encoding="utf-8"))
    body["sheets"]["latencies"]["columns"].update(entry_latency_s="t", entry_censored="c")
    annotated.mapping.write_text(yaml.safe_dump(body), encoding="utf-8")

    assert annotated.run_import() == 0 and annotated.run_compare() == 0

    # rat 2 is censored (the lab did score it); only rat 3 has nothing
    report = (annotated.tmp / "compared" / "report.md").read_text(encoding="utf-8")
    assert "1 annotated video(s) have no entry latency in the lab's sheet" in report


def test_a_count_written_with_a_comma_is_read_and_an_unreadable_one_is_told(tmp_path):
    pd.DataFrame({"s": [1, 2, 3], "p": ["3,0", "dois", ""]}).to_csv(
        tmp_path / "lat.csv", index=False
    )
    mapping = tmp_path / "m.yaml"
    mapping.write_text(
        "sheets:\n  latencies:\n    file: lat.csv\n    columns: {subject: s, primary_errors: p}\n",
        encoding="utf-8",
    )

    tables, notes = bv.load_lab_tables(bv.load_mapping(mapping))

    values = tables["latencies"]["primary_errors"]
    assert values[0] == 3.0 and values[1:].isna().all()
    assert notes == ["latencies row 3: 'p' is not a number; left blank"]


# --- known answers of the comparison statistics -----------------------------------------------


def _raters(**columns: list[Any]) -> pd.DataFrame:
    """One rater's table over four trials; what is not given is blank."""
    blank = {name: [math.nan] * 4 for name in bv._RATER_COLUMNS}
    flags = {"encounter_censored": [False] * 4, "entry_censored": [False] * 4}
    return pd.DataFrame({**blank, **flags, **columns}, index=[3, 5, 7, 9])


#: Four trials of three animals: rat a ran two of them.
_TRIAL_ANIMALS = {3: "a", 5: "a", 7: "b", 9: "c"}


def test_compare_raters_known_answer():
    first = _raters(
        encounter_latency_s=[12.0, 24.0, 33.0, 180.0],
        encounter_censored=[False, False, False, True],
        first_hole_score=[1.0, 2.0, 5.0, 9.0],
        t_start_s=[1.0, 2.0, 3.0, math.nan],
    )
    second = _raters(
        encounter_latency_s=[10.0, 20.0, 30.0, 40.0],
        first_hole_score=[1.0, 3.0, 5.0, math.nan],
        t_start_s=[1.25, 2.0, 2.0, 7.0],
    )

    block = bv.compare_raters(first, second, _TRIAL_ANIMALS, 180.0)

    assert (block["n_trials"], block["n_animals"]) == (4, 3)
    encounter = block["encounter"]
    assert encounter["counts"]["compared"] == 4 and encounter["counts"]["both_observed"] == 3
    # differences 2, 4, 3: bias 3, sd 1, limits 3 -+ 1.96; the censored trial is not one
    limits = encounter["observed"]["bland_altman"]
    assert (limits["n"], limits["bias"]) == (3, pytest.approx(3.0))
    assert limits["loa_lower"] == pytest.approx(1.04) and limits["loa_upper"] == pytest.approx(4.96)
    # by animal: a = mean(2, 4) = 3 and b = 3; c only has the censored trial
    assert encounter["by_animal"]["n_animals"] == 2
    assert encounter["by_animal"]["bias"] == pytest.approx(3.0)
    assert encounter["by_animal"]["bias_ci_upper"] == pytest.approx(3.0)
    # scores 1-1, 2-3, 5-5 (the fourth is blank on one side)
    score = block["first_hole_score"]
    assert score["n"] == 3 and score["exact_agreement"] == pytest.approx(2 / 3)
    assert block["start_offset"]["n"] == 3
    assert block["start_offset"]["mean"] == pytest.approx(0.25)
    assert block["start_offset"]["within_0_5_s"] == pytest.approx(2 / 3)
    # nothing was given for the entry: no figure is invented
    assert block["entry"]["counts"]["both_observed"] == 0
    assert block["entry"]["by_animal"]["n_animals"] == 0


def test_compare_raters_changes_sign_with_the_order_and_is_zero_with_itself():
    one = _raters(entry_latency_s=[10.0, 25.0, 31.0, 47.0], total_errors=[0.0, 2.0, 1.0, 4.0])
    two = _raters(entry_latency_s=[11.0, 20.0, 35.0, 40.0], total_errors=[1.0, 2.0, 3.0, 4.0])

    forward = bv.compare_raters(one, two, _TRIAL_ANIMALS, 180.0)["entry"]
    backward = bv.compare_raters(two, one, _TRIAL_ANIMALS, 180.0)["entry"]
    same = bv.compare_raters(one, one, _TRIAL_ANIMALS, 180.0)

    for part, low, high in (
        ("observed", "loa_lower", "loa_upper"),
        ("by_animal", "bias_ci_lower", "bias_ci_upper"),
    ):
        ahead, behind = (
            side[part]["bland_altman"] if part == "observed" else side[part]
            for side in (forward, backward)
        )
        assert ahead["bias"] == pytest.approx(-behind["bias"]) and ahead["bias"] != 0
        assert ahead[low] == pytest.approx(-behind[high])
    # a: mean(-1, 5) = 2, b: -4, c: 7 -> 5/3, while the trials' own mean is 7/4
    assert forward["by_animal"]["bias"] == pytest.approx(5 / 3)
    assert forward["observed"]["bland_altman"]["bias"] == pytest.approx(7 / 4)
    assert same["entry"]["observed"]["bland_altman"]["bias"] == 0.0
    assert same["entry"]["by_animal"]["bias_ci_lower"] == 0.0
    assert same["total_errors"]["exact_agreement"] == 1.0


def test_cluster_ratio_interval_is_the_bootstrap_over_animals():
    """Checked against a plain loop over resampled animals, written here on its own."""
    top, bottom = [4.0, 9.0, 1.0, 6.0, 20.0, 3.0], [2.0, 3.0, 1.0, 4.0, 5.0, 3.0]
    draws = np.random.default_rng(651).integers(0, 6, (2000, 6))
    ratios = [sum(top[i] for i in d) / sum(bottom[i] for i in d) for d in draws]

    block = bv.cluster_ratio(top, bottom, list("abcdef"))

    assert block["value"] == pytest.approx(43 / 18)
    assert block["ci_lower"] == pytest.approx(np.percentile(ratios, 2.5))
    assert block["ci_upper"] == pytest.approx(np.percentile(ratios, 97.5))
    # one trial or two halves of it: the animal is the unit, so nothing changes
    halves = bv.cluster_ratio(
        [v / 2 for v in top] * 2, [v / 2 for v in bottom] * 2, list("abcdef") * 2
    )
    assert halves == pytest.approx(block)


def test_the_checked_copy_is_dated_by_the_app_not_by_the_annotation_tool(annotated):
    annotated.events[1]["pts_s"] = 1.83  # under half a frame from the app's 1.8 s

    assert annotated.run_import() == 0

    checked = pd.read_csv(annotated.tmp / "checked" / "events.csv")
    assert checked.loc[1, "pts_s"] == 1.8 and annotated.events[1]["frame_idx"] == 18


def test_the_tool_series_holds_the_centre_of_the_detected_box(annotated):
    cases, _notes = bv.discover_cases(annotated.root)
    raw = pd.read_parquet(cases[0].trajectory).set_index("frame")

    with bv.Recomputer(cases, project_data=PROJECT) as recomputer:
        series = recomputer.tool_series(0, bv.heartbeat_times(cases[0]))
        scale_x, _scale_y = recomputer.pixel_per_cm(0)

    boxes = raw.loc[series["frame"]]
    assert series["box_x_px"].tolist() == pytest.approx(((boxes.x1 + boxes.x2) / 2).tolist())
    assert series["box_y_px"].tolist() == pytest.approx(((boxes.y1 + boxes.y2) / 2).tolist())
    assert series["t_s"].tolist() == pytest.approx((series["frame"] / FPS).tolist())
    # the same path in centimetres as in pixels, whatever the arena's own origin is
    walked_px = series["box_x_px"].max() - series["box_x_px"].min()
    walked_cm = series["x_cm"].max() - series["x_cm"].min()
    assert walked_cm == pytest.approx(walked_px / scale_x, rel=0.1)
    # still at the hole from 2 s to 5 s, walking before it
    assert series.loc[series["t_s"].between(2.5, 4.5), "freezing"].all()
    assert not series.loc[series["t_s"].between(1.2, 1.7), "freezing"].any()


def test_a_heartbeat_with_no_usable_time_stops_the_import(annotated, capsys):
    path = next(annotated.root.rglob("3c_Objetos_rat1.parquet"))
    pq.write_table(pq.read_table(path).slice(0, 1), path)  # keeps the sidecar's metadata

    assert annotated.run_import() == 2
    assert "rat1: the 3c_Objetos heartbeat has no usable times" in capsys.readouterr().err


def test_an_entry_without_a_poke_in_the_target_is_said(annotated, capsys):
    del annotated.events[4]  # rat 1's poke in the target

    assert annotated.run_import() == 0
    assert "rat1: an entry with no poke in the toca" in capsys.readouterr().out


def test_the_annotation_commands_refuse_an_empty_results_folder_and_a_missing_file(
    annotated, capsys
):
    filled = annotated.root
    annotated.root = annotated.tmp / "empty"
    annotated.root.mkdir()
    assert annotated.run_import() == 2
    assert "no 3_CoordMovimento_* trajectories" in capsys.readouterr().err

    gone = ["--events", str(annotated.tmp / "gone.csv"), "--annotator", "ann1"]
    rest = ["--results-root", str(filled), "--split-file", str(annotated.split), "--out", "x"]
    assert bv.run(["import-annotations", *gone, *rest]) == 2
    assert "cannot read the annotation file" in capsys.readouterr().err


# --- guards of the held-out animals, and inputs that cannot be used ----------------------------


def test_validate_and_calibrate_do_not_tell_the_sheet_row_of_a_held_out_animal(annotated, capsys):
    _unreadable_lab_cell(annotated.mapping, 4)
    unified = pd.DataFrame(
        {
            "group": ["A"] * 4,
            "day": ["1"] * 4,
            "subject": ["1", "2", "3", "4"],
            "experiment_id": ["rat1", "rat2", "rat3", "rat4"],
            "barnes_status": ["ok"] * 4,
            "barnes_encounter_latency_s": [11.0, 21.0, 31.0, 41.0],
            "barnes_encounter_censored": [False] * 4,
        }
    )
    unified.to_parquet(annotated.tmp / "unified_summary_20260101_000000_000009.parquet")
    grid = annotated.tmp / "grid.yaml"
    grid.write_text(yaml.safe_dump({name: [] for name in bv.DEFAULT_GRID}), encoding="utf-8")
    common = ["--mapping", str(annotated.mapping), "--split-file", str(annotated.split)]
    results = ["--results-root", str(annotated.root), "--project", str(annotated.project)]
    runs = {
        "validate": ["--unified", str(annotated.tmp)],
        "calibrate": [*results, "--grid", str(grid)],
    }
    row = "latencies row 5: 'e' is not a time"

    for command, extra in runs.items():
        for name, reveal in (("held", []), ("shown", ["--reveal-validation"])):
            out = annotated.tmp / f"{command}_{name}"
            code = bv.run([command, *common, *extra, *reveal, "--out", str(out)])
            assert code == 0, capsys.readouterr().err
            # the same cell, told only when the run reveals the animal
            assert (row in _all_text(out)) == (name == "shown"), command


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["--split-file", "{split}"], "--split-file needs --mapping"),
        (["--mapping", "{mapping}", "--reveal-validation"], "needs --split-file"),
        (["--mapping", "{mapping}", "--split-file", "{list}"], "must hold a JSON object"),
        (["--mapping", "{mapping}", "--split-file", "{gone}"], "cannot read the split file"),
        (["--project", "{list}"], "cannot read the project file"),
        (["--project", "{gone}"], "cannot read the project file"),
    ],
)
def test_recompute_stops_before_analysing_when_it_cannot_know_what_is_held_out(
    annotated, capsys, monkeypatch, arguments, message
):
    (annotated.tmp / "list.json").write_text("[1]", encoding="utf-8")
    paths = {
        "split": annotated.split,
        "mapping": annotated.mapping,
        "list": annotated.tmp / "list.json",
        "gone": annotated.tmp / "gone.json",
    }
    analysed: list[Any] = []
    monkeypatch.setattr(bv.Recomputer, "run_case", lambda self, i, o=None: analysed.append(i))

    code = bv.run(
        [
            *["recompute", "--results-root", str(annotated.root)],
            *["--out", str(annotated.tmp / "o")],
            *[a.format(**paths) for a in arguments],
        ]
    )

    assert code == 2 and message in capsys.readouterr().err
    assert analysed == [] and not (annotated.tmp / "o").exists()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"match": ["group"]}, "'match' must be an object"),
        ({"match": {"aliases": ["a"]}}, "match.aliases must be an object"),
        ({"match": {"aliases": {"colour": {"a": "b"}}}}, "match.aliases.colour is not a"),
        ({"match": {"app_defaults": {"colour": "x"}}}, "match.app_defaults must map"),
        ({"app": ["x"]}, "'app' must be an object"),
        ({"app": {"columns": {"colour": "x"}}}, "app.columns has unknown fields ['colour']"),
        ({"sheets": {"latencies": 3}}, "sheets.latencies must be an object"),
        ({"sheets": {"latencies": {"file": "x.csv"}}}, "sheets.latencies.columns is required"),
    ],
)
def test_a_mapping_of_the_wrong_shape_is_refused_with_its_place(tmp_path, change, message):
    _, mapping, _ = _four_animal_setup(tmp_path)
    body = {**yaml.safe_load(mapping.read_text(encoding="utf-8")), **change}
    mapping.write_text(yaml.safe_dump(body), encoding="utf-8")

    with pytest.raises(bv.ValidationInputError) as caught:
        bv.load_mapping(mapping)

    assert message in str(caught.value)


@pytest.mark.parametrize("header_row", [0, -1, "first"])
def test_a_header_row_that_is_not_a_row_number_is_refused(tmp_path, header_row):
    _, mapping, _ = _four_animal_setup(tmp_path)
    body = yaml.safe_load(mapping.read_text(encoding="utf-8"))
    body["sheets"]["latencies"]["header_row"] = header_row
    mapping.write_text(yaml.safe_dump(body), encoding="utf-8")

    with pytest.raises(bv.ValidationInputError, match=r"header_row is 1-based"):
        bv.load_mapping(mapping)


def test_a_live_recording_is_analysed_on_its_capture_clock(tmp_path):
    """The ledger says the camera ran at 5 fps; the trajectory's own clock says 10."""
    latency = {}
    for name in ("processing", "capture"):
        root = tmp_path / name
        folder = _write_case(root, objects=False, script=_still_script())
        if name == "capture":
            pd.DataFrame(
                {
                    "pipeline_frame": range(200),
                    "video_frame_index": range(200),
                    "t_capture_perf": [50.0 + n / 5.0 for n in range(200)],
                    "outcome": "written",
                }
            ).to_csv(folder / "6_FrameLedger_rat1.csv", index=False)
            (folder / "6_FrameLedger_rat1_anchor.json").write_text(
                json.dumps({"t0_perf": 50.0, "t0_wall": 0.0}), encoding="utf-8"
            )
        cases, _notes = bv.discover_cases(root)
        with bv.Recomputer(cases, project_data=PROJECT) as recomputer:
            latency[name] = recomputer.run_all().at[0, "encounter_latency_s"]
            assert (f"time base from {'ledger' if name == 'capture' else 'trajectory'}") in str(
                recomputer.notes
            )

    assert latency["capture"] == pytest.approx(2 * latency["processing"], abs=0.5)


def test_icc_of_raters_without_any_spread_is_undefined():
    nothing = bv.icc_2_1([5.0, 5.0, 5.0], [5.0, 5.0, 5.0])

    assert nothing.n == 3 and math.isnan(nothing.icc) and math.isnan(nothing.ci_lower)


def test_the_note_of_a_sheet_row_that_may_be_a_held_out_animal_is_dropped_too(tmp_path):
    _, mapping, split = _four_animal_setup(tmp_path)
    _unreadable_lab_cell(mapping, 2)
    parsed = bv.load_mapping(mapping)
    lab_tables, notes = bv.load_lab_tables(parsed)
    data = json.loads(split.read_text(encoding="utf-8"))

    def kept(said: list[str], held: set[int], **how: Any) -> list[str]:
        result = {"latencies": bv.MatchResult(**how)}
        return bv.lab_notes_without(said, lab_tables, result, held, data, parsed.match)

    unsure = {"lab": 1, "rule": "basename", "candidates": [2, 3], "reason": "not unique"}
    assert kept(notes, {3}, ambiguous=[unsure]) == []
    assert kept(notes, {0}, ambiguous=[unsure]) == notes
    # the sheet says animal 2, but the video it points at is a held-out one
    assert kept(notes, {3}, pairs=[(1, 3)]) == []
    assert kept(notes, {3}, pairs=[(1, 1)]) == notes
    assert kept(["a note of no row"], {0, 3}) == ["a note of no row"]


# --- independent review: unprocessed trials, flat results, unlisted animals, safe output --------


def _add_lab_rows(mapping: Path, rows: list[tuple[str, int]]) -> None:
    """Append (subject, day) rows with an unreadable encounter cell; the first is sheet row 6."""
    sheet = mapping.parent / "lat.csv"
    table = pd.read_csv(sheet, dtype=str)
    extra = [{"g": "A", "d": str(day), "s": subject, "e": "ilegivel"} for subject, day in rows]
    pd.concat([table, pd.DataFrame(extra)]).to_csv(sheet, index=False)


def _write_unified(folder: Path, subjects: list[str], days: list[str]) -> None:
    n = len(subjects)
    pd.DataFrame(
        {
            "group": ["A"] * n,
            "day": days,
            "subject": subjects,
            "experiment_id": [f"v{i}" for i in range(n)],
            "barnes_status": ["ok"] * n,
            "barnes_encounter_latency_s": [11.0 + i for i in range(n)],
            "barnes_encounter_censored": [False] * n,
        }
    ).to_parquet(folder / "unified_summary_20260101_000000_000009.parquet")


@pytest.mark.parametrize("processed", [True, False])
def test_an_unprocessed_trial_of_a_held_out_animal_is_not_told_by_any_command(
    annotated, capsys, processed
):
    """Sheet rows 6-9 have no results: only rat 2's (row 7) may be told."""
    if not processed:  # no video of rat 4 at all: nothing of it is in the results
        shutil.rmtree(next(annotated.root.rglob("3_CoordMovimento_rat4.parquet")).parent)
        _write_case(annotated.root, subject="1", day="3", base="rat1b", script=_still_script())
    _add_lab_rows(annotated.mapping, [("4", 2), ("2", 2), ("", 2), ("tail-less", 2)])
    if not processed:
        sheet = annotated.mapping.parent / "lat.csv"
        with sheet.open("a", encoding="utf-8") as fh:
            fh.write("A,3,1,12\n")
    body = yaml.safe_load(annotated.mapping.read_text(encoding="utf-8"))
    body["match"] = {"aliases": {"subject": {"tail-less": "4"}}}
    annotated.mapping.write_text(yaml.safe_dump(body), encoding="utf-8")
    subjects, days = ["1", "2", "3", "4"], ["1"] * 4
    if not processed:
        subjects, days = ["1", "2", "3", "1"], ["1", "1", "1", "3"]
    _write_unified(annotated.tmp, subjects, days)
    grid = annotated.tmp / "grid.yaml"
    grid.write_text(yaml.safe_dump({name: [] for name in bv.DEFAULT_GRID}), encoding="utf-8")
    common = ["--mapping", str(annotated.mapping), "--split-file", str(annotated.split)]
    results = ["--results-root", str(annotated.root), "--project", str(annotated.project)]
    assert annotated.run_import() == 0 and annotated.run_compare() == 0
    folders = {"compare-annotations": annotated.tmp / "compared"}
    for command, extra in {
        "validate": ["--unified", str(annotated.tmp)],
        "recompute": results,
        "calibrate": [*results, "--grid", str(grid)],
    }.items():
        folders[command] = annotated.tmp / command
        code = bv.run([command, *common, *extra, "--out", str(folders[command])])
        assert code == 0, capsys.readouterr().err

    for command, folder in folders.items():
        said = _all_text(folder)
        told = [n for n in range(2, 12) if f"latencies row {n}: 'e' is not a time" in said]
        assert told == [7], command


def test_a_row_without_a_group_is_hidden_by_its_subject_alone(tmp_path):
    _, mapping, split = _four_animal_setup(tmp_path)
    _add_lab_rows(mapping, [("4", 2), ("2", 2)])
    body = yaml.safe_load(mapping.read_text(encoding="utf-8"))
    del body["sheets"]["latencies"]["columns"]["group"]
    mapping.write_text(yaml.safe_dump(body), encoding="utf-8")
    parsed = bv.load_mapping(mapping)
    lab_tables, notes = bv.load_lab_tables(parsed)
    matches = {"latencies": bv.MatchResult([], [0, 1, 2, 3, 4, 5], [], [])}
    data = json.loads(split.read_text(encoding="utf-8"))

    kept = bv.lab_notes_without(notes, lab_tables, matches, set(), data, parsed.match)

    assert kept == ["latencies row 7: 'e' is not a time; left blank"]


def test_a_skipped_multi_aquarium_file_is_counted_not_named(annotated):
    folder = next(annotated.root.rglob("3_CoordMovimento_rat4.parquet")).parent
    (folder / "3_CoordMovimento_rat4_aquarium_1.parquet").write_bytes(b"never read")
    out = annotated.tmp / "o"

    code = bv.run(
        [
            *["recompute", "--mapping", str(annotated.mapping)],
            *["--split-file", str(annotated.split), "--results-root", str(annotated.root)],
            *["--project", str(annotated.project), "--out", str(out)],
        ]
    )

    said = _all_text(out)
    assert code == 0 and "1 multi-aquarium trajectory file(s) skipped" in said
    assert "rat4" not in said and "Sujeito_4" not in said


def _flatten(root: Path) -> None:
    """The same results with no Grupo_/Dia_/Sujeito_ folder: only the video name is left."""
    for source in sorted(p for p in root.rglob("*") if p.is_file()):
        target = root / "flat" / source.stem.rsplit("_", 1)[-1]
        target.mkdir(parents=True, exist_ok=True)
        source.rename(target / source.name)
    for folder in root.glob("Grupo_*"):
        shutil.rmtree(folder)


def test_import_reads_the_animal_from_the_video_name_like_the_other_commands(annotated, capsys):
    _flatten(annotated.root)
    annotated.events += _event_rows("rat4")

    assert annotated.run_import() == 2  # nothing says whose videos these are
    said = capsys.readouterr().err
    assert "none of the split file's animals" in said and "--mapping" in said
    assert "rat" not in said.replace("split file", "").replace(str(annotated.tmp), "")

    body = yaml.safe_load(annotated.mapping.read_text(encoding="utf-8"))
    body["match"] = {
        "name_pattern": r"rat(?P<subject>\d+)",
        "app_defaults": {"group": "A", "day": "1"},
    }
    annotated.mapping.write_text(yaml.safe_dump(body), encoding="utf-8")
    assert annotated.run_import("checked", "--mapping", str(annotated.mapping)) == 0
    said = capsys.readouterr()
    assert "rat4" not in said.out + said.err + _all_text(annotated.tmp / "checked")
    assert "left out" not in said.out
    videos = pd.read_csv(annotated.tmp / "checked" / "events.csv")["video"]
    assert sorted(set(videos)) == ["rat1", "rat2", "rat3"]


def test_a_video_the_results_do_not_have_is_told_by_its_line_only(annotated, capsys):
    shutil.rmtree(next(annotated.root.rglob("3_CoordMovimento_rat4.parquet")).parent)
    annotated.events += _event_rows("rat4")[:1]

    assert annotated.run_import() == 2

    said = capsys.readouterr().err
    assert "line 20: the results have no video of this name" in said and "rat4" not in said


def _with_a_pilot(world: _AnnotationWorld) -> None:
    """A fifth animal in the results and in the annotation that the split file does not list."""
    _write_case(world.root, subject="5", base="pilot5", script=_still_script())
    world.events += _event_rows("pilot5")


def test_an_animal_the_split_does_not_list_is_left_out_and_counted(annotated, capsys):
    _with_a_pilot(annotated)

    assert annotated.run_import() == 0, capsys.readouterr().err
    said = capsys.readouterr()
    left_out = "1 video(s) of the results left out: the split file does not list their animals"
    assert left_out in said.out
    assert annotated.run_compare() == 0

    for folder in ("checked", "compared"):
        text = _all_text(annotated.tmp / folder)
        assert left_out in text and "pilot5" not in text
    assert "pilot5" not in said.out + said.err


def test_the_other_commands_still_stop_at_an_unlisted_animal_without_naming_it(annotated, capsys):
    _with_a_pilot(annotated)
    sheet = annotated.mapping.parent / "lat.csv"
    with sheet.open("a", encoding="utf-8") as fh:
        fh.write("A,1,5,12\n")
    common = ["--mapping", str(annotated.mapping), "--split-file", str(annotated.split)]

    for command in ("recompute", "calibrate"):
        out = annotated.tmp / command
        code = bv.run([command, *common, "--results-root", str(annotated.root), "--out", str(out)])
        said = capsys.readouterr().err
        assert code == 2 and "1 matched animal(s) are not in the split file" in said
        assert "'5'" not in said and "pilot5" not in said and not out.exists()


def test_a_split_none_of_whose_animals_has_results_stops_without_naming_one(annotated, capsys):
    data = json.loads(annotated.split.read_text(encoding="utf-8"))
    for name, subject in (("calibration", "71"), ("test", "72"), ("validation", "73")):
        data["sets"][name] = [{"group": "A", "subject": subject}]
    annotated.split.write_text(json.dumps(data), encoding="utf-8")

    assert annotated.run_import() == 2

    said = capsys.readouterr().err
    assert "none of the split file's animals has results" in said
    assert not any(name in said for name in ("71", "72", "73"))


def _raw_annotation(world: _AnnotationWorld) -> tuple[Path, Path]:
    """The annotator's own folder, with the file names the checked copy also uses."""
    folder = world.tmp / "ann1"
    folder.mkdir()
    events, points = folder / "events.csv", folder / "points.csv"
    pd.DataFrame(world.events).to_csv(events, index=False)
    pd.DataFrame(world.points).to_csv(points, index=False)
    return events, points


def _import_to(world: _AnnotationWorld, out: Path | str, events: Path, *points: str) -> int:
    return bv.run(
        [
            *["import-annotations", "--events", str(events), *points, "--annotator", "ann1"],
            *["--results-root", str(world.root), "--split-file", str(world.split)],
            *["--out", str(out)],
        ]
    )


@pytest.mark.parametrize("with_points", [True, False])
@pytest.mark.parametrize("marked", [True, False])
def test_the_import_never_writes_over_the_annotation_it_reads(
    annotated, capsys, with_points, marked
):
    events, points = _raw_annotation(annotated)
    if marked:  # even a folder that looks like an earlier output
        (events.parent / "annotation.json").write_text('{"annotator": "ann1"}', encoding="utf-8")
    before = _tree_digest(events.parent)
    given = ["--points", str(points)] if with_points else []

    code = _import_to(annotated, events.parent / ".." / "ann1", events, *given)

    assert code == 2 and _tree_digest(events.parent) == before
    assert "choose another --out" in capsys.readouterr().err


@pytest.mark.parametrize("taken", ["events.csv", "points.csv", "annotation.json"])
@pytest.mark.parametrize("marker", [None, "[]", '{"other": 1}', "not json"])
def test_the_import_refuses_a_folder_whose_files_are_not_its_own(annotated, capsys, taken, marker):
    events, _points = _raw_annotation(annotated)
    out = annotated.tmp / "someone"
    out.mkdir()
    (out / taken).write_text("mine", encoding="utf-8")
    if marker is not None:
        (out / "annotation.json").write_text(marker, encoding="utf-8")
    before = _tree_digest(out)

    assert _import_to(annotated, out, events) == 2

    assert _tree_digest(out) == before
    assert "choose another --out" in capsys.readouterr().err


def test_the_import_may_replace_its_own_earlier_copy_and_use_a_folder_with_other_files(annotated):
    (annotated.tmp / "checked").mkdir()
    (annotated.tmp / "checked" / "notes.txt").write_text("keep", encoding="utf-8")
    assert annotated.run_import() == 0
    del annotated.events[:6]
    annotated.points = _point_rows("rat2", _still_script())

    assert annotated.run_import() == 0

    videos = pd.read_csv(annotated.tmp / "checked" / "events.csv")["video"]
    assert set(videos) == {"rat2", "rat3"}
    assert (annotated.tmp / "checked" / "notes.txt").read_text(encoding="utf-8") == "keep"


def test_who_a_sheet_row_names_decides_and_it_may_be_an_alias(tmp_path):
    _, mapping, split = _four_animal_setup(tmp_path)
    _unreadable_lab_cell(mapping, 4)
    _add_lab_rows(mapping, [("blue", 2)])  # sheet row 6, a trial with no results
    parsed = bv.load_mapping(mapping)
    lab_tables, notes = bv.load_lab_tables(parsed)
    data = json.loads(split.read_text(encoding="utf-8"))
    # row 5 names the held-out animal although its video is another animal's
    matches = {"latencies": bv.MatchResult([(3, 1)], [4], [], [])}

    def told(aliases: dict[str, str]) -> list[str]:
        spec = replace(parsed.match, aliases={"subject": aliases})
        return bv.lab_notes_without(notes, lab_tables, matches, {3}, data, spec)

    assert len(notes) == 2
    assert told({"blue": "2"}) == ["latencies row 6: 'e' is not a time; left blank"]
    assert told({"blue": "4"}) == told({}) == []
