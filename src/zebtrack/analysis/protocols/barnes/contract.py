"""The Barnes-maze contract every Barnes front codes against (ADR-014, #633).

Pure data and pure functions: names, tokens, parameters, the layout schema and the
metrics schema. No geometry fitting, no metric computation and no UI live here —
those belong to the fronts listed in ``docs/tasks/v8.1/barnes/PLAN.md``. Anything
two fronts must agree on is defined HERE, once.

Conventions that hold everywhere below:

* **Offsets are relative to the escape hole (the target).** ``0`` is the target;
  ``+k`` is ``k`` holes CLOCKWISE as seen on screen (image coordinates, y pointing
  down, so the angle ``atan2(y - cy, x - cx)`` grows clockwise); ``-k`` is ``k``
  holes counter-clockwise. With an even ``n_holes`` the opposite hole is
  ``+n_holes // 2`` (never negative). Relative offsets keep columns comparable
  across days when the target moves (working-memory protocol).
* **Distance** of a hole is ``abs(offset)``: ``0`` .. ``n_holes // 2``.
* **ROI names are the contract**, not ``ZoneData.metadata``: the metadata is lost by
  the ``2_AreasOfInterest`` parquet, ROI templates and ``apply_template``, while the
  names survive everywhere. The layout can always be rebuilt from names + polygons.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final, Literal

import structlog
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from zebtrack.core.conditions.presets import BARNES_BURROW_ROI
from zebtrack.i18n import _

__all__ = [
    "ASSISTANT_ID",
    "EXCEL_VISITS_SHEET",
    "EXCEL_VISIT_COLUMNS",
    "HOLE_ROI_PREFIX",
    "LAYOUT_METADATA_KEY",
    "LAYOUT_SCHEMA_VERSION",
    "LEGACY_TIDY_COLUMNS",
    "METRICS_KEYS",
    "METRICS_VERSION",
    "OPPOSITE_HOLE_ROI",
    "QUADRANT_ROI",
    "STOP_REASON_BURROW_ENTRY",
    "STOP_REASON_END_OF_STREAM",
    "TARGET_ROI",
    "VISIT_FIELDS",
    "VISIT_RULES",
    "BarnesEllipse",
    "BarnesHole",
    "BarnesLayout",
    "BarnesParams",
    "BarnesRoiKind",
    "BarnesRoiName",
    "BarnesVideoInputs",
    "EncounterSource",
    "EntrySource",
    "SearchStrategy",
    "StartSource",
    "StrategySource",
    "TrialType",
    "VisitRule",
    "barnes_tidy_columns",
    "circular_offset",
    "error_score",
    "expected_roi_names",
    "hole_roi_name",
    "infer_n_holes",
    "max_offset",
    "parse_barnes_params",
    "parse_barnes_roi_name",
    "parse_barnes_video_inputs",
    "tidy_column_source",
    "window_ceiling_s",
]

logger = structlog.get_logger()

# ---------------------------------------------------------------------------
# Names and tokens (persistence contracts: never translated)
# ---------------------------------------------------------------------------

#: The escape hole. Same token the analysis-window preset matches (``RoiEdge`` /
#: ``BurrowEntry``), so a layout drawn by the assistant fires the preset.
TARGET_ROI: Final = BARNES_BURROW_ROI
#: The target quadrant: a sector from the table centre covering the target and
#: ``quadrant_half_holes`` holes on each side.
QUADRANT_ROI: Final = "quadrante_alvo"
#: The hole opposite the target (only when ``n_holes`` is even).
OPPOSITE_HOLE_ROI: Final = "buraco_oposto"
#: Prefix of every decoy hole except the opposite one: ``buraco_+01``, ``buraco_-09``.
HOLE_ROI_PREFIX: Final = "buraco_"

#: ``ZoneData.metadata`` key of the cached :class:`BarnesLayout`.
LAYOUT_METADATA_KEY: Final = "barnes_layout"
LAYOUT_SCHEMA_VERSION: Final = 1

#: ``report["protocol_metrics"]["version"]`` of the Barnes metrics.
#: 2 (TASK-089): the first-hole metrics in every trial under names without
#: ``probe_``, "direct" at <= 2 errors, the encounter filled from the entry, and the
#: trial span (start to entry, or to the ceiling) for path and quadrant times.
#: 3: a recording that stopped before the ceiling with the rat still at the escape
#: hole is an entry (``entry_source="recording_cut"``, ``BarnesParams.entry_at_cut``),
#: no longer a trial censored at the ceiling.
METRICS_VERSION: Final = 3

#: STOP reason of the analysis window when the rat entered the escape hole
#: (``BurrowEntry`` trigger, preset v2). Added to ``WindowReason`` by ``barnes-entry``.
STOP_REASON_BURROW_ENTRY: Final = "burrow_entry"

#: STOP reason of the analysis window when the recording ended before any other STOP.
STOP_REASON_END_OF_STREAM: Final = "end_of_stream"

#: ``ProtocolSpec.zone_assistant`` of the Barnes layout assistant.
ASSISTANT_ID: Final = "barnes_layout"

#: Sheet of the individual ``.xlsx`` with one row per hole visit.
EXCEL_VISITS_SHEET: Final = "barnes_visits"

_HOLE_NAME_RE = re.compile(r"^buraco_([+-])(\d{2})$")

#: Range of ``BarnesParams.n_holes``.
_MIN_HOLES: Final = 3
_MAX_HOLES: Final = 99


#: Rules that decide whether a frame pokes a hole (``BarnesParams.visit_rule``).
#: Persistence tokens: never translated.
VisitRule = Literal["bbox_cover", "head_point"]
VISIT_RULES: Final[tuple[str, ...]] = ("bbox_cover", "head_point")


class TrialType(StrEnum):
    """Kind of trial a video records. Persisted per video."""

    TRAINING = "training"
    PROBE = "probe"


class SearchStrategy(StrEnum):
    """Search strategy of one trial (lab protocol: direct / serial / random)."""

    DIRECT = "direct"
    SERIAL = "serial"
    RANDOM = "random"


class StrategySource(StrEnum):
    """Where ``strategy`` came from."""

    AUTO = "auto"
    MANUAL = "manual"


class StartSource(StrEnum):
    """Where ``t_start_s`` (the trial's t0) came from."""

    #: START of the analysis window.
    WINDOW = "window"
    #: No window START: the first timestamp of the trajectory (warned).
    RECORDING = "recording"


class EncounterSource(StrEnum):
    """Where ``encounter_latency_s`` came from."""

    #: The first detected visit (nose poke) to the escape hole.
    VISIT = "visit"
    #: No visit to the escape hole was detected before the burrow entry: the entry
    #: itself is the encounter (the rat cannot enter without finding the hole).
    ENTRY = "entry"
    #: Neither happened before the end of the trial: censored at ``max_trial_s``.
    CENSORED = "censored"


class EntrySource(StrEnum):
    """Where ``entry_latency_s`` came from."""

    #: The window's STOP with reason ``burrow_entry``.
    WINDOW = "window"
    #: The recording stopped before the ceiling with the rat still at the escape hole
    #: (``BarnesParams.entry_at_cut``): the lab stops the recording when the rat goes
    #: in, often before the window could confirm it. Dated at the rat's arrival at the
    #: hole, warned (metrics v3).
    RECORDING_CUT = "recording_cut"
    #: The trial ended without an entry (ceiling or end of recording): censored.
    CENSORED = "censored"
    #: No window able to detect an entry (no window, or a v1 preset): ``None``.
    UNAVAILABLE = "unavailable"
    #: Probe trial: there is no escape box, entry is not measured.
    NOT_APPLICABLE = "not_applicable"


# ---------------------------------------------------------------------------
# Offsets and ROI names
# ---------------------------------------------------------------------------


def max_offset(n_holes: int) -> int:
    """Largest distance a hole can have from the target: ``n_holes // 2``."""
    if n_holes < 3:
        raise ValueError(f"n_holes must be at least 3, got {n_holes!r}")
    return n_holes // 2


def circular_offset(abs_index: int, target_abs_index: int, n_holes: int) -> int:
    """Signed offset of ``abs_index`` from the target, in ``(-n/2, n/2]``.

    ``abs_index`` counts clockwise on screen. With an even ``n_holes`` the opposite
    hole is ``+n_holes // 2``.
    """
    half = max_offset(n_holes)
    delta = (abs_index - target_abs_index) % n_holes
    if delta > half:
        delta -= n_holes
    return delta


def hole_roi_name(offset: int, n_holes: int) -> str:
    """ROI name of the hole at ``offset`` from the target.

    ``0`` → ``toca``; the opposite hole (even ``n_holes``) → ``buraco_oposto``;
    others → ``buraco_+01`` .. ``buraco_-09`` (sign always written, two digits).

    Raises:
        ValueError: ``offset`` is outside ``[-n_holes // 2, n_holes // 2]``, or is
            ``-n_holes // 2`` for an even ``n_holes`` (the opposite is ``+``).
    """
    half = max_offset(n_holes)
    if not -half <= offset <= half:
        raise ValueError(f"offset {offset!r} outside ±{half} for {n_holes} holes")
    if offset == 0:
        return TARGET_ROI
    if n_holes % 2 == 0 and abs(offset) == half:
        if offset < 0:
            raise ValueError(f"the opposite hole is +{half}, not {offset}")
        return OPPOSITE_HOLE_ROI
    return f"{HOLE_ROI_PREFIX}{offset:+03d}"


def expected_roi_names(n_holes: int) -> tuple[str, ...]:
    """Every Barnes ROI name, in the stored order the assistant writes.

    Order: ``quadrante_alvo``; ``toca``; ``buraco_+01`` .. ``buraco_+k``;
    ``buraco_-01`` .. ``buraco_-k``; ``buraco_oposto`` (even ``n_holes``). The
    quadrant comes first so that, where it overlaps a hole, the hole wins
    ``ROIAnalyzer``'s single ``stable_roi`` column (the last ROI in order wins).
    """
    half = max_offset(n_holes)
    side = half - 1 if n_holes % 2 == 0 else half
    names = [QUADRANT_ROI, TARGET_ROI]
    names.extend(hole_roi_name(k, n_holes) for k in range(1, side + 1))
    names.extend(hole_roi_name(-k, n_holes) for k in range(1, side + 1))
    if n_holes % 2 == 0:
        names.append(OPPOSITE_HOLE_ROI)
    return tuple(names)


class BarnesRoiKind(StrEnum):
    """What a Barnes ROI name denotes."""

    QUADRANT = "quadrant"
    HOLE = "hole"


@dataclass(frozen=True, slots=True)
class BarnesRoiName:
    """A parsed Barnes ROI name. ``offset`` is ``None`` for the quadrant."""

    kind: BarnesRoiKind
    offset: int | None


def parse_barnes_roi_name(name: str, n_holes: int) -> BarnesRoiName | None:
    """Parse a ROI name against the contract; ``None`` when it is not a Barnes ROI.

    Exact and case-sensitive: the names are generated, never typed. A hole name
    whose offset does not fit ``n_holes`` is not a Barnes ROI of this layout.
    """
    if name == QUADRANT_ROI:
        return BarnesRoiName(BarnesRoiKind.QUADRANT, None)
    if name == TARGET_ROI:
        return BarnesRoiName(BarnesRoiKind.HOLE, 0)
    half = max_offset(n_holes)
    if name == OPPOSITE_HOLE_ROI:
        if n_holes % 2 == 0:
            return BarnesRoiName(BarnesRoiKind.HOLE, half)
        return None
    match = _HOLE_NAME_RE.match(name)
    if match is None:
        return None
    offset = int(match.group(2)) * (1 if match.group(1) == "+" else -1)
    if offset == 0 or abs(offset) > half or (n_holes % 2 == 0 and abs(offset) == half):
        return None
    return BarnesRoiName(BarnesRoiKind.HOLE, offset)


def infer_n_holes(roi_names: Iterable[str]) -> int | None:
    """The hole count a set of ROI names describes; ``None`` when it describes none.

    ``k`` is the largest ``|offset|`` of the ``buraco_±NN`` names present; the count
    is ``2k + 2`` when ``buraco_oposto`` is present (even table) and ``2k + 1``
    without it (odd table). ``toca``, ``quadrante_alvo`` and any other name do not
    count. ``None`` without a ``buraco_±NN`` name, or when the count falls outside
    the ``n_holes`` range (3..99). Whether every hole of that count is present is the
    layout rebuild's question, not this one.
    """
    names = set(roi_names)
    offsets = [
        int(match.group(2))
        for match in (_HOLE_NAME_RE.match(name) for name in names)
        if match is not None
    ]
    # Without a buraco_+-NN name k is 0 and the count (1 or 2) fails the range check.
    k = max(offsets, default=0)
    n_holes = 2 * k + 2 if OPPOSITE_HOLE_ROI in names else 2 * k + 1
    if not _MIN_HOLES <= n_holes <= _MAX_HOLES:
        return None
    return n_holes


def error_score(offset: int, cap: int) -> int:
    """Error score of the first hole visited: ``min(abs(offset) + 1, cap)``.

    The lab's "Score Erro (1 - 10)", scored in EVERY trial (metrics v2): target = 1,
    +1 per hole away. On the lab's current 18-hole table the opposite hole
    (distance 9) scores exactly 10, the protocol's "opposite = 10". On a 20-hole
    table it would be 11, so ``cap = 10`` (the default) keeps the protocol's scale.
    """
    if cap < 1:
        raise ValueError(f"cap must be at least 1, got {cap!r}")
    return min(abs(offset) + 1, cap)


# ---------------------------------------------------------------------------
# Parameters (behavioral_config["protocol_params"]["barnes"])
# ---------------------------------------------------------------------------


class BarnesParams(BaseModel):
    """Every Barnes threshold. Defaults are the lab protocol / plan values.

    Read from ``ExperimentProfile.protocol_params`` with :func:`parse_barnes_params`;
    never construct it from raw project data with ``BarnesParams(**raw)``.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    # -- table and layout --------------------------------------------------
    #: Holes around the rim of the PROJECT's table (the lab's current table: 18;
    #: the 2020 protocol photos show 20). Fixes the tidy columns. The metrics use the
    #: count the ROI names describe (:func:`infer_n_holes`) and warn when it differs.
    n_holes: int = Field(default=18, ge=_MIN_HOLES, le=_MAX_HOLES)
    #: Table diameter, for px/cm (the lab's table: 184 cm).
    table_diameter_cm: float = Field(default=184.0, gt=0.0)
    #: Holes on EACH side of the target inside ``quadrante_alvo`` (2 → 5 holes).
    quadrant_half_holes: int = Field(default=2, ge=0)
    #: Hole ROI radius / detected hole radius. The assistant caps the resulting
    #: radius below half the hole spacing so hole ROIs never overlap.
    hole_roi_dilation: float = Field(default=1.25, ge=1.0, le=3.0)
    #: Radius of the "centre" disk (search strategy) / radius of the hole ring.
    center_radius_ratio: float = Field(default=0.5, gt=0.0, lt=1.0)

    # -- trial ---------------------------------------------------------------
    #: Protocol ceiling: an entry that never happens is censored at this latency,
    #: and the trial span ends here without an entry. User-editable; the analysis
    #: window's ceiling follows it (``spec.barnes_window_with_ceiling``).
    # Finite only: a hand-edited inf or "inf" would censor at infinity (round 2 of the
    # S6 review); it falls back to the default with the usual parse warning.
    max_trial_s: float = Field(default=240.0, gt=0.0, allow_inf_nan=False)
    #: Trial type of a video that does not declare its own.
    default_trial_type: TrialType = TrialType.TRAINING
    #: Error score ceiling (see :func:`error_score`). The name predates metrics v2,
    #: when only probes were scored; it is a persisted key, so it stays.
    probe_score_cap: int = Field(default=10, ge=1)

    # -- hole visits (nose pokes) ------------------------------------------
    #: Fraction of the hole DISK covered by the subject bbox for a visit.
    visit_min_cover: float = Field(default=0.3, gt=0.0, le=1.0)
    #: Consecutive covered frames that open a visit (back-dated).
    visit_enter_frames: int = Field(default=2, ge=1)
    #: Consecutive uncovered frames that close a visit (back-dated).
    visit_exit_frames: int = Field(default=3, ge=1)
    #: Optional slowdown filter: a visit also needs the subject below this speed
    #: (cm/s) on at least one covered frame. ``None`` disables it. Both rules use it.
    visit_max_speed_cm_s: float | None = Field(default=None, gt=0.0)
    #: How a frame "covers" a hole (TASK-089 S8, #651). ``bbox_cover``: the subject
    #: bbox covers ``visit_min_cover`` of the hole disk (the body or the tail passing
    #: beside a hole counts). ``head_point``: the head point (the bbox's front edge
    #: along the heading) is inside the hole disk and the subject is not shrunk below
    #: ``poke_min_area_fraction`` of its median size. Offline only: the live analysis
    #: window never evaluates visits. The default stays ``bbox_cover`` until the
    #: calibration against the lab's sheet says otherwise.
    visit_rule: VisitRule = "bbox_cover"
    #: ``head_point``: a tracking gap (missed processed frames) longer than this (s)
    #: drops the held heading and its anchor; the rat may have turned while unseen.
    heading_window_s: float = Field(default=0.5, gt=0.0, allow_inf_nan=False)
    #: ``head_point``: the centre must travel this fraction of the bbox's shorter side
    #: from where the heading was last set (the anchor) for the heading to change;
    #: closer than that the rat is still and the heading is held.
    heading_min_displacement_fraction: float = Field(
        default=0.25, gt=0.0, le=1.0, allow_inf_nan=False
    )
    #: ``head_point``: a frame whose bbox area is below this fraction of the trial's
    #: median area is an entry (the rat going down a hole), not a poke.
    poke_min_area_fraction: float = Field(default=0.6, gt=0.0, le=1.0, allow_inf_nan=False)

    # -- burrow entry (four paws in): BurrowEntry trigger of preset v2 -------
    # Defaults calibrated against the lab's manual scoring (TASK-089 S8b,
    # VALIDATION.md §7.6): 0.5 / 0.35 / 0.5 s missed the entry in 21 of 29 trials.
    # They only reach a window when it is BUILT (new project, template, the
    # editor's "Barnes maze preset"); a stored window keeps its own values.
    #: Fraction of the subject BBOX inside the target ROI.
    entry_min_cover: float = Field(default=0.3, gt=0.0, le=1.0)
    #: Visible size: subject bbox area / running median of its area since START.
    entry_max_visible_fraction: float = Field(default=0.5, gt=0.0, lt=1.0)
    #: How long "over the target and small" must hold.
    entry_hold_s: float = Field(default=0.3, gt=0.0)
    #: How long the subject must be absent, last seen in the target, to count.
    entry_absent_s: float = Field(default=3.0, gt=0.0)
    #: Detected frames since START before the running median is trusted.
    entry_min_reference_frames: int = Field(default=10, ge=1)
    #: A recording that stopped before the ceiling with the rat still at the escape
    #: hole is an entry (``EntrySource.RECORDING_CUT``, metrics v3): the lab stops the
    #: recording when the rat goes in, often before the window's entry rule could
    #: confirm it (the rat is still seen, half over the hole). Offline only, warned.
    #: ``False`` keeps such a trial censored at the ceiling (metrics v2).
    entry_at_cut: bool = True
    #: ``entry_at_cut``: how close to the ``toca`` centre the rat's centre must be at
    #: its last detection, in HOLE radii (the median equal-area radius of the hole
    #: ROIs, so an oversized hand-drawn ``toca`` does not stretch it). On the 42
    #: non-validation S8b videos, 2.0 holds the 4 cut trials (1.26-1.69) and none of
    #: the 12 that ran to the ceiling (2.59 and beyond; VALIDATION.md §7.7).
    entry_cut_max_distance: float = Field(default=2.0, gt=0.0, allow_inf_nan=False)

    # -- search strategy -----------------------------------------------------
    #: Direct: at most this many errors before the target, no centre crossing.
    #: 2 = at most 3 holes counting the target (user decision, TASK-089).
    strategy_direct_max_errors: int = Field(default=2, ge=0)
    #: Serial: at least this fraction of hole-to-hole transitions are adjacent.
    strategy_serial_min_adjacent_fraction: float = Field(default=2.0 / 3.0, gt=0.0, le=1.0)
    #: Serial: at most this many centre crossings.
    strategy_serial_max_center_crossings: int = Field(default=1, ge=0)
    #: A transition is "adjacent" when ``abs(Δoffset) <= this``.
    strategy_adjacent_max_step: int = Field(default=2, ge=1)

    @model_validator(mode="after")
    def _quadrant_fits(self) -> BarnesParams:
        if 2 * self.quadrant_half_holes + 1 > self.n_holes:
            raise ValueError(
                f"quadrant_half_holes={self.quadrant_half_holes} does not fit {self.n_holes} holes"
            )
        return self


def _invalid_fields(error: ValidationError, raw: Mapping[str, Any]) -> set[str]:
    names: set[str] = set()
    for item in error.errors():
        loc = item.get("loc") or ()
        if loc and isinstance(loc[0], str) and loc[0] in raw:
            names.add(loc[0])
    return names


def parse_barnes_params(raw: Mapping[str, Any] | None) -> tuple[BarnesParams, tuple[str, ...]]:
    """Validate the Barnes params; a bad field falls back to its default, with a warning.

    Never raises. A cross-field failure that dropping the offending fields cannot
    fix (``quadrant_half_holes`` against ``n_holes``) drops both and keeps the
    defaults. Unknown keys are ignored (a newer version's parameter).

    Returns:
        ``(params, warnings)`` — warnings are translated and user-facing.
    """
    data: dict[str, Any] = dict(raw) if isinstance(raw, Mapping) else {}
    warnings: list[str] = []
    for _attempt in range(len(BarnesParams.model_fields) + 1):
        try:
            return BarnesParams.model_validate(data), tuple(warnings)
        except ValidationError as exc:
            bad = _invalid_fields(exc, data)
            if not bad:
                # A model-level rule: drop the fields it is about.
                bad = {"quadrant_half_holes", "n_holes"} & set(data)
            if not bad:
                break
            for name in sorted(bad):
                logger.warning("barnes.params.invalid", field=name, value=repr(data[name]))
                warnings.append(
                    _("Invalid Barnes parameter {name}={value}; its default is used.").format(
                        name=name, value=repr(data[name])
                    )
                )
                del data[name]
    return BarnesParams(), tuple(warnings)


def window_ceiling_s(spec: Any) -> float | None:
    """The ceiling an analysis window (``WindowSpec`` JSON) puts on its STOP, in s.

    A ``delay`` after ``start`` that is the STOP itself or a direct child of a
    top-level ``first_of``: whatever else the stop waits for, it fires by then (the
    earliest one when there are several). ``None`` when the window has no such line
    (no window, or an edited one). One reader for the metrics (the effective
    ceiling), the wizard (does the window follow the trial ceiling?) and the live
    dialog (warn before Start).
    """
    if not isinstance(spec, Mapping):
        return None
    stop = spec.get("stop")
    nodes: list[Any] = [stop]
    if isinstance(stop, Mapping) and stop.get("kind") == "first_of":
        children = stop.get("children")
        nodes = list(children) if isinstance(children, list | tuple) else []
    ceilings = [
        float(node["seconds"])
        for node in nodes
        if isinstance(node, Mapping)
        and node.get("kind") == "delay"
        and node.get("after") == "start"
        and isinstance(node.get("seconds"), int | float)
        and not isinstance(node.get("seconds"), bool)
    ]
    return min(ceilings) if ceilings else None


# ---------------------------------------------------------------------------
# Per-video inputs (video_entry["protocol_inputs"]["barnes"])
# ---------------------------------------------------------------------------


class BarnesVideoInputs(BaseModel):
    """What the researcher declared for ONE video.

    Persisted as ``video_entry["protocol_inputs"]["barnes"] = {"trial_type": ...,
    "strategy_override": ...}`` through ``set_protocol_input``. ``None`` means
    "not declared": the trial type falls back to ``BarnesParams.default_trial_type``
    and the strategy is the automatic one.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    trial_type: TrialType | None = None
    strategy_override: SearchStrategy | None = None


def parse_barnes_video_inputs(
    raw: Mapping[str, Any] | None,
) -> tuple[BarnesVideoInputs, tuple[str, ...]]:
    """Validate one video's inputs; a bad field is dropped with a warning. Never raises."""
    data: dict[str, Any] = dict(raw) if isinstance(raw, Mapping) else {}
    warnings: list[str] = []
    for name in ("trial_type", "strategy_override"):
        if name not in data or data[name] is None:
            continue
        try:
            BarnesVideoInputs.model_validate({name: data[name]})
        except ValidationError:
            logger.warning("barnes.video_inputs.invalid", field=name, value=repr(data[name]))
            warnings.append(
                _("Invalid Barnes value {name}={value} for this video; it is ignored.").format(
                    name=name, value=repr(data[name])
                )
            )
            del data[name]
    return BarnesVideoInputs.model_validate(data), tuple(warnings)


# ---------------------------------------------------------------------------
# Layout (ZoneData.metadata["barnes_layout"]) — a cache; names are the contract
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BarnesEllipse:
    """An ellipse in the pixel space of the frame it was drawn on.

    ``angle_deg`` follows OpenCV's ``cv2.fitEllipse`` / ``cv2.ellipse`` convention
    (rotation of the first semi-axis, degrees, image coordinates).
    """

    center_px: tuple[float, float]
    semi_axes_px: tuple[float, float]
    angle_deg: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "center_px": [self.center_px[0], self.center_px[1]],
            "semi_axes_px": [self.semi_axes_px[0], self.semi_axes_px[1]],
            "angle_deg": self.angle_deg,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> BarnesEllipse:
        cx, cy = (float(v) for v in raw["center_px"])
        a, b = (float(v) for v in raw["semi_axes_px"])
        angle = float(raw["angle_deg"])
        if not all(math.isfinite(v) for v in (cx, cy, a, b, angle)) or a <= 0 or b <= 0:
            raise ValueError("ellipse values must be finite with positive semi-axes")
        return cls(center_px=(cx, cy), semi_axes_px=(a, b), angle_deg=angle)


@dataclass(frozen=True, slots=True)
class BarnesHole:
    """One hole of the layout.

    Attributes:
        offset: Signed offset from the target (module conventions).
        abs_index: Position around the ring, ``0..n_holes-1``, clockwise on screen.
            Index 0 is the assistant's choice (any fixed origin); only differences
            matter.
        center_px: Hole centre.
        radius_px: Hole radius BEFORE ``hole_roi_dilation`` (detected, or predicted).
        snapped: ``True`` when ``center_px`` came from a detected dark blob.
        residual_px: Distance prediction → snapped centre (``None`` if not snapped).
    """

    offset: int
    abs_index: int
    center_px: tuple[float, float]
    radius_px: float
    snapped: bool = False
    residual_px: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "offset": self.offset,
            "abs_index": self.abs_index,
            "center_px": [self.center_px[0], self.center_px[1]],
            "radius_px": self.radius_px,
            "snapped": self.snapped,
            "residual_px": self.residual_px,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> BarnesHole:
        cx, cy = (float(v) for v in raw["center_px"])
        radius = float(raw["radius_px"])
        residual = raw.get("residual_px")
        if not all(math.isfinite(v) for v in (cx, cy, radius)) or radius <= 0:
            raise ValueError("hole values must be finite with a positive radius")
        return cls(
            offset=int(raw["offset"]),
            abs_index=int(raw["abs_index"]),
            center_px=(cx, cy),
            radius_px=radius,
            snapped=bool(raw.get("snapped", False)),
            residual_px=None if residual is None else float(residual),
        )


LayoutSource = Literal["auto", "click", "snapped", "reconstructed"]
_LAYOUT_SOURCES: tuple[str, ...] = ("auto", "click", "snapped", "reconstructed")


@dataclass(frozen=True, slots=True)
class BarnesLayout:
    """A Barnes table as drawn on one video.

    Attributes:
        n_holes: Holes around the rim.
        target_abs_index: ``abs_index`` of the escape hole.
        table: Outline of the table (the arena polygon is this ellipse, densified).
        ring: Ellipse through the hole centres.
        holes: Every hole, sorted by ``abs_index``; offsets match ``target_abs_index``.
        source: ``auto`` (no click), ``click`` (target clicked, no snapping),
            ``snapped`` (holes snapped to dark blobs), ``reconstructed`` (rebuilt
            from ROI names and polygons by the metrics front).
        schema: Layout schema version (:data:`LAYOUT_SCHEMA_VERSION`).
    """

    n_holes: int
    target_abs_index: int
    table: BarnesEllipse
    ring: BarnesEllipse
    holes: tuple[BarnesHole, ...]
    source: LayoutSource = "click"
    schema: int = LAYOUT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema != LAYOUT_SCHEMA_VERSION:
            raise ValueError(f"unsupported layout schema {self.schema!r}")
        if self.source not in _LAYOUT_SOURCES:
            raise ValueError(f"unknown layout source {self.source!r}")
        if len(self.holes) != self.n_holes:
            raise ValueError(f"{len(self.holes)} holes for n_holes={self.n_holes}")
        if not 0 <= self.target_abs_index < self.n_holes:
            raise ValueError(f"target_abs_index {self.target_abs_index!r} out of range")
        indices = [hole.abs_index for hole in self.holes]
        if indices != list(range(self.n_holes)):
            raise ValueError("holes must be sorted by abs_index 0..n_holes-1")
        for hole in self.holes:
            expected = circular_offset(hole.abs_index, self.target_abs_index, self.n_holes)
            if hole.offset != expected:
                raise ValueError(
                    f"hole {hole.abs_index} has offset {hole.offset}, expected {expected}"
                )

    @property
    def target(self) -> BarnesHole:
        return self.holes[self.target_abs_index]

    def to_metadata(self) -> dict[str, Any]:
        """JSON form stored under ``ZoneData.metadata["barnes_layout"]``."""
        return {
            "schema": self.schema,
            "n_holes": self.n_holes,
            "target_abs_index": self.target_abs_index,
            "source": self.source,
            "table": self.table.to_dict(),
            "ring": self.ring.to_dict(),
            "holes": [hole.to_dict() for hole in self.holes],
        }

    @classmethod
    def from_metadata(cls, raw: Any) -> BarnesLayout | None:
        """Rebuild from the metadata form; ``None`` (logged) when absent or invalid.

        Never raises: a stale or hand-edited cache is ignored and the caller
        rebuilds the layout from the ROI names.
        """
        if raw is None:
            return None
        if not isinstance(raw, Mapping):
            logger.warning("barnes.layout.metadata_invalid", value_type=type(raw).__name__)
            return None
        try:
            return cls(
                n_holes=int(raw["n_holes"]),
                target_abs_index=int(raw["target_abs_index"]),
                table=BarnesEllipse.from_dict(raw["table"]),
                ring=BarnesEllipse.from_dict(raw["ring"]),
                holes=tuple(BarnesHole.from_dict(item) for item in raw["holes"]),
                source=raw.get("source", "click"),
                schema=int(raw.get("schema", LAYOUT_SCHEMA_VERSION)),
            )
        except (KeyError, TypeError, ValueError) as exc:
            logger.warning("barnes.layout.metadata_invalid", error=str(exc))
            return None


# ---------------------------------------------------------------------------
# Metrics schema (report["protocol_metrics"] when protocol == "barnes")
# ---------------------------------------------------------------------------

#: Keys of ``report["protocol_metrics"]`` with ``status == "ok"``, in order.
#: Units: seconds relative to ``t_start_s`` unless stated; distances in cm.
METRICS_KEYS: Final[tuple[str, ...]] = (
    "status",  # "ok"
    "protocol",  # "barnes"
    "version",  # METRICS_VERSION
    "reason",  # None when ok
    "trial_type",  # TrialType token
    "n_holes",  # int
    "t_start_s",  # float, absolute on the trajectory's timestamp clock
    "start_source",  # StartSource token
    "encounter_latency_s",  # float | None; = the effective ceiling when censored;
    #                         <= entry_latency_s; None when the target visit was
    #                         already under way at START (not measured)
    "encounter_censored",  # bool
    "encounter_source",  # EncounterSource token
    "entry_latency_s",  # float | None; = max_trial_s when censored; None for probe/unavailable
    "entry_censored",  # bool | None (None for probe/unavailable)
    "entry_source",  # EntrySource token
    "trial_span_s",  # float: START -> entry, else START -> min(ceiling, end of
    #                  recording); never past the window STOP (warned when it cuts it)
    "primary_errors",  # int: decoy-hole visits before the encounter
    "total_errors",  # int: decoy-hole visits until entry (training) or trial end (probe)
    "perseverative_errors",  # int: decoy visits to a hole already visited (subset of total)
    "primary_path_length_cm",  # float | None: path START -> encounter
    "entry_path_length_cm",  # float | None: path START -> entry (None when censored)
    "trial_path_length_cm",  # float | None: path over the trial span (None: no calibration)
    "target_quadrant_time_s",  # float | None: time in quadrante_alvo over the trial span
    "target_quadrant_time_pct",  # float | None: 0-100 of the trial span
    "outside_quadrant_time_s",  # float | None: trial span - target_quadrant_time_s
    "trial_span_undetected_s",  # float: seconds of the span with no detection (gaps
    #                             longer than the gap threshold; counted as outside)
    "visits_by_distance",  # dict[int, int]: distance 0..n/2 -> visits (every distance present)
    "visit_sequence",  # list[dict] with VISIT_FIELDS
    "strategy",  # SearchStrategy token | None (effective: manual if overridden)
    "strategy_source",  # StrategySource token | None
    "strategy_auto",  # SearchStrategy token | None (always the automatic result)
    "strategy_features",  # dict: errors_before_target, center_crossings,
    #                       adjacent_transition_fraction (float|None), n_transitions
    # Every trial (v2; probe only and ``probe_``-prefixed in v1). ``None`` without a
    # first hole, and ``None`` when the only "visit" is the target at an encounter
    # taken from the entry (no hole visit was detected: not measured, warned). With
    # detected visits, an encounter taken from the entry counts as a target visit.
    "first_hole_offset",  # int | None
    "first_hole_score",  # int | None: error_score(), the lab's "Score Erro (1 - 10)"
    "first_error_latency_s",  # float | None (None when the first hole is the target,
    #                           or when its visit was already under way at START)
    "attempts_to_target",  # int | None: holes up to and incl. the 1st target hole
    # TASK-089 S8: which rule decided the visits (BarnesParams.visit_rule token), so a
    # validation run can tell the rules apart. Metrics, strategy and reports never
    # depend on it.
    "visit_rule",  # VisitRule token
    # TASK-089 S8 review: share of the trial span's samples the head_point rule judged
    # by the bbox centre (no heading yet, or after a long tracking gap). Those frames
    # may miss or add pokes. None under bbox_cover or with no sample in the span.
    "head_point_fallback_fraction",  # float | None, 0-1
)

#: Fields of each ``visit_sequence`` entry (also the ``barnes_visits`` sheet).
VISIT_FIELDS: Final[tuple[str, ...]] = (
    "order",  # int, 1-based
    "roi",  # ROI name (toca / buraco_+01 / ...)
    "offset",  # int
    "distance",  # int abs(offset)
    "t_enter_s",  # float, relative to t_start_s
    "t_exit_s",  # float | None (None when still inside at the trial end)
    "dwell_s",  # float | None
    "is_target",  # bool
    "is_perseverative",  # bool (decoy hole visited before in this trial)
    "before_encounter",  # bool (started before the first target visit)
)

#: Columns of the ``barnes_visits`` sheet: the experiment id, then VISIT_FIELDS.
EXCEL_VISIT_COLUMNS: Final[tuple[str, ...]] = ("experiment_id", *VISIT_FIELDS)

#: Scalar tidy columns and the ``protocol_metrics`` key each one reads, in order.
_SCALAR_TIDY_COLUMNS: tuple[tuple[str, str], ...] = (
    ("barnes_status", "status"),
    ("barnes_metrics_version", "version"),
    ("barnes_trial_type", "trial_type"),
    ("barnes_encounter_latency_s", "encounter_latency_s"),
    ("barnes_encounter_censored", "encounter_censored"),
    ("barnes_encounter_source", "encounter_source"),
    ("barnes_entry_latency_s", "entry_latency_s"),
    ("barnes_entry_censored", "entry_censored"),
    ("barnes_entry_source", "entry_source"),
    ("barnes_trial_span_s", "trial_span_s"),
    ("barnes_primary_errors", "primary_errors"),
    ("barnes_total_errors", "total_errors"),
    ("barnes_perseverative_errors", "perseverative_errors"),
    ("barnes_primary_path_cm", "primary_path_length_cm"),
    ("barnes_entry_path_cm", "entry_path_length_cm"),
    ("barnes_trial_path_length_cm", "trial_path_length_cm"),
    ("barnes_target_quadrant_time_s", "target_quadrant_time_s"),
    ("barnes_target_quadrant_pct", "target_quadrant_time_pct"),
    ("barnes_outside_quadrant_time_s", "outside_quadrant_time_s"),
    ("barnes_trial_span_undetected_s", "trial_span_undetected_s"),
    ("barnes_strategy", "strategy"),
    ("barnes_strategy_source", "strategy_source"),
    ("barnes_strategy_auto", "strategy_auto"),
    ("barnes_center_crossings", "strategy_features.center_crossings"),
    ("barnes_adjacent_fraction", "strategy_features.adjacent_transition_fraction"),
    ("barnes_first_hole_offset", "first_hole_offset"),
    ("barnes_first_hole_score", "first_hole_score"),
    ("barnes_first_error_latency_s", "first_error_latency_s"),
    ("barnes_attempts_to_target", "attempts_to_target"),
    ("barnes_visit_rule", "visit_rule"),
    ("barnes_head_point_fallback_fraction", "head_point_fallback_fraction"),
)

#: Tidy columns of metrics v1 (DRerio 8.1) and their v2 name. An 8.1 summary next
#: to a v2 one in a unified or partial report is read through this map; the v1
#: values were measured in probes only, so a report that mixes the versions says so.
LEGACY_TIDY_COLUMNS: Final[Mapping[str, str]] = {
    "barnes_probe_first_hole_offset": "barnes_first_hole_offset",
    "barnes_probe_first_hole_score": "barnes_first_hole_score",
    "barnes_probe_first_error_latency_s": "barnes_first_error_latency_s",
    "barnes_probe_attempts_to_target": "barnes_attempts_to_target",
}


def barnes_tidy_columns(n_holes: int) -> tuple[str, ...]:
    """Ordered tidy columns of a Barnes project (appended after ``window_*``).

    The scalar columns, then one ``barnes_visits_dNN`` column per hole distance
    (``d00`` = target … ``d09`` = opposite for 18 holes). Constant within a
    project (``n_holes`` is a project parameter), so the unified report never sees
    a schema mismatch between two Barnes videos.
    """
    distances = range(max_offset(n_holes) + 1)
    return (
        *(column for column, _source in _SCALAR_TIDY_COLUMNS),
        *(f"barnes_visits_d{d:02d}" for d in distances),
    )


def tidy_column_source(column: str) -> str:
    """The ``protocol_metrics`` path a tidy column reads.

    Dotted paths go into nested dicts (``strategy_features.center_crossings``);
    ``barnes_visits_dNN`` reads ``visits_by_distance.<NN as int>``.

    Raises:
        KeyError: ``column`` is not a Barnes tidy column.
    """
    for name, source in _SCALAR_TIDY_COLUMNS:
        if name == column:
            return source
    match = re.fullmatch(r"barnes_visits_d(\d{2})", column)
    if match is not None:
        return f"visits_by_distance.{int(match.group(1))}"
    raise KeyError(column)
