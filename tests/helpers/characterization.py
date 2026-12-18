"""Snapshots of what a flow writes, and the golden files they are compared with.

The characterisation net (TASK-089, ``docs/tasks/v8.2/trials/PLAN.md`` Part I §2)
pins TODAY's output of every flow before the Trial dimension is added, so that a
project which declares no trials can be proven to come out identical. This module
turns a results tree into a plain, JSON-able snapshot and compares it with a
committed golden under ``tests/fixtures/characterization/``.

What a snapshot holds
---------------------
* the folder tree, relative to the scenario root (POSIX paths);
* the columns, row count and (optionally) the values of a parquet / csv;
* the sheet names, header rows and (optionally) every row of an ``.xlsx``;
* the heading list of a ``.docx`` (style + text);
* a project entry / ``project_config.json`` with its volatile fields masked.

Volatile, and therefore normalised
----------------------------------
* the scenario root, wherever it appears in a string (``<ROOT>``), with ``\\``
  turned into ``/``;
* wall-clock stamps: ``20261214_101530`` (+ ``_123456`` micro) -> ``<TS>``,
  ISO date-times -> ``<DATETIME>``;
* a video entry's ``sha256``, once checked against the file at its ``path``
  (:data:`VIDEO_HASH_MARK`): the encoded bytes differ between platforms;
* floats, rounded to :data:`FLOAT_DIGITS` decimals before they are stored and
  compared with a tolerance (:data:`REL_TOL` / :data:`ABS_TOL`): the last bits
  of a float64 are not a behavioural contract.

Regenerating a golden is deliberate, never automatic
----------------------------------------------------
Set ``ZEBTRACK_UPDATE_CHARACTERIZATION=1`` and run the module::

    ZEBTRACK_UPDATE_CHARACTERIZATION=1 pytest tests/integration/test_characterization_outputs.py -n0

The goldens are rewritten from the current code and the test passes; review the
``git diff`` of ``tests/fixtures/characterization/`` before committing it. Without
the variable a missing golden FAILS (it never silently writes one), so a
renamed scenario cannot turn the net off.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import pandas as pd

__all__ = [
    "GOLDEN_DIR",
    "UPDATE_ENV",
    "assert_matches_golden",
    "diff_snapshots",
    "normalize_value",
    "snapshot_docx",
    "snapshot_entry",
    "snapshot_frame",
    "snapshot_outputs",
    "snapshot_project_config",
    "snapshot_table_file",
    "snapshot_tree",
    "snapshot_xlsx",
]

#: Environment variable that rewrites the goldens instead of comparing.
UPDATE_ENV = "ZEBTRACK_UPDATE_CHARACTERIZATION"
#: Where the goldens live (one JSON per scenario).
GOLDEN_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "characterization"

FLOAT_DIGITS = 6
REL_TOL = 1e-6
ABS_TOL = 1e-6

_TS_RE = re.compile(r"\d{8}_\d{6}(?:_\d{6})?")
_ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[+-]\d{2}:?\d{2}|Z)?")

#: Keys whose value is masked (presence kept, value replaced) in entries/configs.
VOLATILE_KEYS = frozenset(
    {
        "_integrity_hash",
        "created_at",
        "file_hash",
        "last_modified",
        "last_processed",
        "mtime",
        "modified",
        "processed_at",
        "processing_time_s",
        "timestamp",
        "updated_at",
    }
)


def _root_variants(root: Path) -> list[str]:
    raw = str(root)
    variants = {raw, raw.replace("\\", "/"), root.as_posix(), os.path.normcase(raw)}
    try:
        resolved = root.resolve()
        variants |= {str(resolved), resolved.as_posix(), os.path.normcase(str(resolved))}
    except OSError:
        pass
    return sorted((v for v in variants if v), key=len, reverse=True)


def normalize_string(text: str, root: Path | None) -> str:
    """Mask the scenario root and wall-clock stamps in ``text``."""
    out = text
    if root is not None:
        for variant in _root_variants(root):
            pattern = re.compile(re.escape(variant), re.IGNORECASE)
            out = pattern.sub("<ROOT>", out)
            out = pattern.sub("<ROOT>", out.replace("\\", "/"))
        if "<ROOT>" in out:
            out = out.replace("\\", "/")
    out = _ISO_RE.sub("<DATETIME>", out)
    return _TS_RE.sub("<TS>", out)


def normalize_value(value: Any, root: Path | None = None) -> Any:
    """A JSON-able, diff-friendly version of ``value`` (recursive)."""
    if isinstance(value, Mapping):
        return {str(k): normalize_value(v, root) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        items = [normalize_value(v, root) for v in value]
        if isinstance(value, set | frozenset):
            items.sort(key=lambda item: json.dumps(item, sort_keys=True, default=str))
        return items
    if hasattr(value, "item") and not isinstance(value, str | bytes):
        try:
            return normalize_value(value.item(), root)
        except (TypeError, ValueError):
            pass
    if isinstance(value, pd.Timestamp):
        return "<DATETIME>"
    if isinstance(value, pd.Timedelta):
        return round(value.total_seconds(), FLOAT_DIGITS)
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "inf" if value > 0 else "-inf"
        return round(value, FLOAT_DIGITS)
    if isinstance(value, Path):
        return normalize_string(str(value), root)
    if isinstance(value, str):
        return normalize_string(value, root)
    return normalize_string(str(value), root)


# ---------------------------------------------------------------------------
# Snapshots
# ---------------------------------------------------------------------------


def snapshot_tree(root: Path, *, exclude: Iterable[str] = ()) -> list[str]:
    """Every file and folder under ``root``, relative, POSIX, stamps masked, sorted.

    Folders end with ``/``. ``exclude`` lists top-level names to leave out (the
    input videos of a scenario, for instance).
    """
    skipped = set(exclude)
    entries: set[str] = set()
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if rel.parts and rel.parts[0] in skipped:
            continue
        name = normalize_string(rel.as_posix(), None)
        entries.add(f"{name}/" if path.is_dir() else name)
    return sorted(entries)


def snapshot_frame(
    df: pd.DataFrame,
    root: Path | None = None,
    *,
    values: bool | Iterable[str] = True,
) -> dict[str, Any]:
    """Columns, row count and values of ``df``.

    ``values``: ``True`` for every column, ``False`` for none, or the names of the
    columns whose values are deterministic enough to pin (the live flows, whose
    timestamps are a processing clock, pin only their identity columns).
    """
    snap: dict[str, Any] = {
        "columns": [str(c) for c in df.columns],
        "rows": len(df),
    }
    if values is False:
        return snap
    chosen = list(df.columns) if values is True else [c for c in df.columns if c in set(values)]
    snap["values"] = {
        str(col): [normalize_value(v, root) for v in df[col].tolist()] for col in chosen
    }
    return snap


def snapshot_table_file(
    path: Path, root: Path | None = None, *, values: bool | Iterable[str] = True
) -> dict[str, Any]:
    """:func:`snapshot_frame` of a ``.parquet`` or ``.csv`` file."""
    if path.suffix == ".parquet":
        df = pd.read_parquet(path)
    elif path.suffix == ".csv":
        df = pd.read_csv(path)
    else:
        raise ValueError(f"not a table file: {path}")
    return snapshot_frame(df, root, values=values)


def snapshot_xlsx(
    path: Path, root: Path | None = None, *, values: bool | Iterable[str] = True
) -> dict[str, Any]:
    """Sheet names, header row and (optionally) every row of each sheet.

    ``values`` may name the sheets whose rows are pinned (``True`` = all).
    """
    # openpyxl, not pandas: it reports empty cells as None and keeps the merged
    # header cells of "Descriptive Stats" as written. The package ships no stubs.
    from openpyxl import load_workbook  # type: ignore[import-untyped]

    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheets: dict[str, Any] = {}
        for sheet in workbook.worksheets:
            rows = [list(r) for r in sheet.iter_rows(values_only=True)]
            entry: dict[str, Any] = {
                "header": normalize_value(rows[0] if rows else [], root),
                "rows": len(rows),
            }
            pinned = values is True or (values is not False and sheet.title in set(values))
            if pinned:
                entry["values"] = normalize_value(rows, root)
            sheets[sheet.title] = entry
        return {"sheet_names": list(sheets), "sheets": sheets}
    finally:
        workbook.close()


def snapshot_docx(path: Path, root: Path | None = None) -> list[list[str]]:
    """``[style, text]`` of every Title / Heading paragraph, in document order."""
    from docx import Document

    headings: list[list[str]] = []
    for paragraph in Document(str(path)).paragraphs:
        style = paragraph.style.name if paragraph.style is not None else ""
        if style == "Title" or style.startswith("Heading"):
            headings.append([style, normalize_string(paragraph.text.strip(), root)])
    return headings


#: What a video entry's ``sha256`` becomes in a snapshot when it IS the hash of the
#: file at the entry's ``path``. The scenarios write their videos with OpenCV, whose
#: encoder output differs byte for byte between platforms (the Windows goldens did
#: not match Linux CI), so the hash value itself is not a behavioural contract. That
#: the entry stores the hash of ITS OWN file is: a wrong hash stays raw and fails.
VIDEO_HASH_MARK = "<sha256 of path>"


def _file_sha256(path: Path) -> str | None:
    try:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 16), b""):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def _mask_video_hash(entry: Mapping[str, Any]) -> Any:
    """``VIDEO_HASH_MARK`` when ``entry["sha256"]`` is the hash of ``entry["path"]``."""
    value = entry.get("sha256")
    path = entry.get("path")
    if isinstance(value, str) and isinstance(path, str) and path:
        if _file_sha256(Path(path)) == value:
            return VIDEO_HASH_MARK
    return value


def snapshot_entry(entry: Mapping[str, Any], root: Path | None) -> dict[str, Any]:
    """A project entry / config with volatile keys masked and paths relativised.

    A video entry's ``sha256`` is checked against the bytes of its ``path`` and then
    masked (:data:`VIDEO_HASH_MARK`); see the constant for why.
    """

    def _walk(value: Any) -> Any:
        if isinstance(value, Mapping):
            return {
                str(k): (
                    "<volatile>"
                    if str(k) in VOLATILE_KEYS
                    else _mask_video_hash(value)
                    if str(k) == "sha256" and "path" in value
                    else _walk(v)
                )
                for k, v in value.items()
            }
        if isinstance(value, list | tuple):
            return [_walk(v) for v in value]
        return normalize_value(value, root)

    return _walk(entry)


def _json_shape(value: Any) -> Any:
    """The key structure of a JSON value, without its leaves (live artefacts)."""
    if isinstance(value, Mapping):
        return {str(k): _json_shape(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_shape(v) for v in value[:1]]
    return type(value).__name__


#: Per-frame artefacts: their columns and row counts are pinned, never their values
#: (the trajectory schema and values have goldens of their own).
_FRAME_LEVEL_PREFIXES = (
    "3_CoordMovimento_",
    "3b_Mascaras_",
    "3c_Objetos_",
    "5_ClosedLoop_",
    "6_FrameLedger_",
)

#: Tables whose every value already sits in the unified workbook's ``Data`` sheet:
#: the per-video ``<id>_summary.parquet`` it is built from and its ``.csv`` /
#: ``.parquet`` twins. When values are pinned, these keep only their shape, so a
#: changed metric shows up once (in the workbook) instead of three times.
_SUMMARY_COPY_RE = re.compile(
    r"(?:_summary\.parquet|^unified(?:_partial)?_summary_.*\.(?:csv|parquet))$"
)


def snapshot_project_config(config: Mapping[str, Any], root: Path | None) -> dict[str, Any]:
    """What of ``project_config.json`` the net pins.

    The top-level key list, the wizard metadata keys and every video entry
    (volatile keys masked). The settings copied into the config are left out on
    purpose: a change to a ``config.yaml`` default is not a layout regression.
    """
    wizard = config.get("_wizard_metadata")
    return {
        "keys": sorted(str(k) for k in config),
        "project_type": config.get("project_type"),
        "wizard_metadata_keys": sorted(wizard) if isinstance(wizard, Mapping) else None,
        "videos": [snapshot_entry(v, root) for v in config.get("videos") or []],
    }


def snapshot_outputs(
    root: Path,
    *,
    values: bool | Iterable[str] = True,
    exclude: Iterable[str] = (),
) -> dict[str, Any]:
    """The tree under ``root`` and a snapshot of every report-like file in it.

    ``values`` as in :func:`snapshot_frame` for tables; workbooks and JSON files
    keep their values only when it is ``True`` (otherwise headers / key shape).
    Videos and images appear in the tree only.
    """
    excluded = set(exclude)
    keep_all = values is True
    files: dict[str, Any] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if not path.is_file() or (rel.parts and rel.parts[0] in excluded):
            continue
        key = normalize_string(rel.as_posix(), None)
        suffix = path.suffix.lower()
        shape_only = path.name.startswith(_FRAME_LEVEL_PREFIXES) or (
            keep_all and _SUMMARY_COPY_RE.search(path.name) is not None
        )
        if suffix in (".parquet", ".csv"):
            files[key] = snapshot_table_file(path, root, values=False if shape_only else values)
        elif suffix == ".xlsx":
            files[key] = snapshot_xlsx(path, root, values=keep_all)
        elif suffix == ".docx":
            files[key] = snapshot_docx(path, root)
        elif suffix == ".json":
            data = json.loads(path.read_text(encoding="utf-8"))
            if path.name == "project_config.json":
                files[key] = snapshot_project_config(data, root)
            elif keep_all:
                files[key] = snapshot_entry(data, root)
            else:
                files[key] = _json_shape(data)
    return {"tree": snapshot_tree(root, exclude=excluded), "files": files}


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------


def _close(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a == b
    if isinstance(a, int | float) and isinstance(b, int | float):
        return math.isclose(float(a), float(b), rel_tol=REL_TOL, abs_tol=ABS_TOL)
    return bool(a == b)


def _sheet_cell_label(sheet: Mapping[str, Any], row: int, col: int) -> str:
    """``[row][col] 'header'`` for a workbook cell, naming its column."""
    header = sheet.get("header") or []
    name = header[col] if col < len(header) else None
    return f"[{row}][{col}] {name!r}" if name is not None else f"[{row}][{col}]"


def _diff_sheet_values(
    expected: Mapping[str, Any], actual: Mapping[str, Any], path: str
) -> list[str]:
    """Cell-by-cell differences of two pinned sheets, labelled by column header."""
    e_rows, a_rows = expected["values"], actual["values"]
    if len(e_rows) != len(a_rows):
        return [f"{path}.values: {len(a_rows)} rows != expected {len(e_rows)}"]
    out: list[str] = []
    for r, (e_row, a_row) in enumerate(zip(e_rows, a_rows, strict=True)):
        if not (isinstance(e_row, list) and isinstance(a_row, list)) or len(e_row) != len(a_row):
            out.extend(diff_snapshots(e_row, a_row, f"{path}.values[{r}]"))
            continue
        for c, (e, a) in enumerate(zip(e_row, a_row, strict=True)):
            if not _close(e, a):
                label = _sheet_cell_label(expected, r, c)
                out.append(f"{path}.values{label}: expected {_short(e)}, got {_short(a)}")
    return out


def diff_snapshots(expected: Any, actual: Any, path: str = "$") -> list[str]:
    """Human-readable differences between two snapshots (empty = equal).

    A workbook sheet (``header`` + ``values``) whose header did not change is
    compared cell by cell, each difference naming its column.
    """
    if isinstance(expected, dict) and isinstance(actual, dict):
        out: list[str] = []
        sheet_like = (
            "header" in expected
            and "values" in expected
            and "values" in actual
            and expected.get("header") == actual.get("header")
            and isinstance(expected["values"], list)
            and isinstance(actual["values"], list)
        )
        for key in sorted(set(expected) | set(actual)):
            where = f"{path}.{key}"
            if key not in actual:
                out.append(f"{where}: missing (expected {_short(expected[key])})")
            elif key not in expected:
                out.append(f"{where}: unexpected {_short(actual[key])}")
            elif key == "values" and sheet_like:
                out.extend(_diff_sheet_values(expected, actual, path))
            else:
                out.extend(diff_snapshots(expected[key], actual[key], where))
        return out
    if isinstance(expected, list) and isinstance(actual, list):
        if len(expected) != len(actual):
            return [
                f"{path}: length {len(actual)} != expected {len(expected)}; "
                f"expected {_short(expected)}, got {_short(actual)}"
            ]
        out = []
        for index, (e, a) in enumerate(zip(expected, actual, strict=True)):
            out.extend(diff_snapshots(e, a, f"{path}[{index}]"))
        return out
    if _close(expected, actual):
        return []
    return [f"{path}: expected {_short(expected)}, got {_short(actual)}"]


def _short(value: Any, limit: int = 160) -> str:
    text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def assert_matches_golden(name: str, snapshot: Any) -> None:
    """Compare ``snapshot`` with ``tests/fixtures/characterization/<name>.json``.

    With ``ZEBTRACK_UPDATE_CHARACTERIZATION=1`` the golden is (re)written instead.
    """
    golden = GOLDEN_DIR / f"{name}.json"
    # Round-trip through JSON so the comparison sees exactly what is stored.
    actual = json.loads(json.dumps(snapshot, ensure_ascii=False, sort_keys=True))
    if os.environ.get(UPDATE_ENV) == "1":
        golden.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(actual, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
        golden.write_bytes(text.encode("utf-8"))
        return
    if not golden.is_file():
        raise AssertionError(
            f"No golden {golden.name}. Generate it on purpose with {UPDATE_ENV}=1 "
            "and review the diff before committing."
        )
    expected = json.loads(golden.read_text(encoding="utf-8"))
    problems = diff_snapshots(expected, actual)
    if problems:
        shown = "\n  ".join(problems[:40])
        more = "" if len(problems) <= 40 else f"\n  ... and {len(problems) - 40} more"
        raise AssertionError(
            f"Output differs from the characterisation golden {golden.name} "
            f"({len(problems)} difference(s)):\n  {shown}{more}\n"
            f"If the change is deliberate, regenerate with {UPDATE_ENV}=1 and "
            "justify the golden diff in the commit."
        )
