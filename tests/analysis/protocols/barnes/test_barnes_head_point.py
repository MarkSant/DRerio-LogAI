"""``analysis/protocols/barnes/head_point.py`` — the ``head_point`` nose poke (TASK-089 S8).

Synthetic trials on the 20-hole table of ``barnes_builders`` (holes of radius 10 px on
a 150 px ring). Hole ``+5`` sits at (470, 214), straight right of the table centre;
``+4`` and ``+6`` are 46 px above and below it. Every bbox here is drawn by hand, so
the tail (a bbox stretched BEHIND the motion) can be put exactly where #651 says it
goes: over a hole the head never reaches.
"""

from __future__ import annotations

import ast
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from tests.analysis.protocols.barnes.barnes_builders import (
    FPS,
    BarnesTable,
    make_context,
    window,
)

from zebtrack.analysis.protocols.barnes.contract import BarnesParams
from zebtrack.analysis.protocols.barnes.head_point import (
    HEADING_MIN_DISPLACEMENT_FRACTION,
    head_point_frames,
    headings,
)
from zebtrack.analysis.protocols.barnes.layout import resolve_layout
from zebtrack.analysis.protocols.barnes.metrics import compute_barnes_metrics
from zebtrack.analysis.protocols.barnes.visits import (
    HoleVisit,
    SubjectSamples,
    detect_hole_visits,
    subject_samples,
)

TABLE = BarnesTable(n_holes=20)
LAYOUT = resolve_layout(TABLE.rois(), TABLE.arena(), 20).layout
assert LAYOUT is not None
HOLE_5 = TABLE.hole_xy(5)
assert HOLE_5 == pytest.approx((470.0, 214.0))

#: (centre x, centre y, reach left, reach right, reach up, reach down) per frame: the
#: bbox is ``[cx - left, cx + right] x [cy - up, cy + down]``.
Frame = tuple[float, float, float, float, float, float]


def trajectory(frames: list[Frame], *, first_frame: int = 0) -> pd.DataFrame:
    rows = np.array(frames, dtype=float)
    numbers = np.arange(first_frame, first_frame + len(rows))
    return pd.DataFrame(
        {
            "timestamp": numbers / FPS,
            "frame": numbers,
            "track_id": 1.0,
            "x1": rows[:, 0] - rows[:, 2],
            "y1": rows[:, 1] - rows[:, 4],
            "x2": rows[:, 0] + rows[:, 3],
            "y2": rows[:, 1] + rows[:, 5],
            "confidence": 0.9,
        }
    )


def samples_of(frames: list[Frame], *, gap: float = math.inf) -> SubjectSamples:
    return subject_samples(trajectory(frames), pixelcm_x=1.0, pixelcm_y=1.0, gap_threshold_s=gap)


def detect(frames: list[Frame], **params) -> list[HoleVisit]:
    assert LAYOUT is not None
    found = detect_hole_visits(samples_of(frames), LAYOUT.holes, BarnesParams(n_holes=20, **params))
    return found.visits


def walk(
    start: tuple[float, float],
    end: tuple[float, float],
    seconds: float,
    extents: tuple[float, float, float, float],
) -> list[Frame]:
    """Frames from ``start`` to ``end`` (both included) at 10 fps, one bbox shape."""
    steps = max(round(seconds * FPS), 1)
    return [
        (
            start[0] + (end[0] - start[0]) * k / steps,
            start[1] + (end[1] - start[1]) * k / steps,
            *extents,
        )
        for k in range(steps + 1)
    ]


def stay(at: tuple[float, float], seconds: float, extents: tuple[float, float, float, float]):
    return [(at[0], at[1], *extents) for _ in range(round(seconds * FPS))]


# --- the tail (#651) ---------------------------------------------------------

#: A rat walking DOWN the screen 35 px inside the ring: body 20 px wide, the head at
#: the bottom, and the tail trailing 55 px behind (up) and swung 40 px to the right,
#: towards the rim. The bbox sweeps holes +3 .. +6; the head (the middle of the
#: bottom edge, x = 450, y = 170 .. 280) never comes within 10 px of any hole: the
#: closest are +4 and +6, 12.7 px away (x = 462.7).
TAIL_EXTENTS = (10.0, 40.0, 55.0, 10.0)


def tail_walk() -> list[Frame]:
    return walk((435.0, 160.0), (435.0, 270.0), 3.0, TAIL_EXTENTS)


def test_bbox_cover_counts_the_tail_and_head_point_does_not():
    by_cover = detect(tail_walk())
    by_head = detect(tail_walk(), visit_rule="head_point")

    assert [v.roi for v in by_cover] == ["buraco_+03", "buraco_+04", "buraco_+05", "buraco_+06"]
    assert by_head == []


def test_the_head_is_the_front_edge_and_the_tail_trails_behind():
    frames = head_point_frames(samples_of(tail_walk()), BarnesParams(n_holes=20))

    # 3.7 px per frame against a 12.5 px threshold (a quarter of the 50 px short
    # side): no heading until the 0.5 s window holds 14.7 px; the bbox centre
    # (x = 450, 22.5 px above the bbox's middle row) stands in meanwhile.
    centres = np.array([f[1] for f in tail_walk()]) - 22.5
    assert frames.has_heading.tolist() == [False] * 4 + [True] * 27
    assert frames.hy[:4] == pytest.approx(centres[:4])
    # Then straight down: the head is the bottom edge, in the middle of the bbox's
    # width (the tail made the bbox wider on the right), never the tail's corner.
    assert frames.hx == pytest.approx([450.0] * 31)
    bottoms = (np.array([f[1] for f in tail_walk()]) + TAIL_EXTENTS[3])[4:]
    assert frames.hy[4:] == pytest.approx(bottoms)


# --- a real poke ---------------------------------------------------------------

#: A rat going RIGHT with its tail behind it (left): head 10 px ahead of the centre.
RIGHT_EXTENTS = (40.0, 10.0, 10.0, 10.0)


def poke_hole_5(pause_s: float) -> list[Frame]:
    """From the centre to the head 2 px inside hole +5, pause, then back."""
    frames = walk(TABLE.center, (462.0, 214.0), 2.0, RIGHT_EXTENTS)
    frames += stay((462.0, 214.0), pause_s, RIGHT_EXTENTS)
    return frames + walk((462.0, 214.0), TABLE.center, 2.0, (10.0, 40.0, 10.0, 10.0))[1:]


def test_a_head_poke_with_a_pause_is_one_visit():
    visits = detect(poke_hole_5(0.6), visit_rule="head_point", visit_max_speed_cm_s=5.0)

    assert [(v.roi, v.offset) for v in visits] == [("buraco_+05", 5)]
    # The head (cx + 10) enters the disk (x >= 460) at cx >= 450: frame 18 of the
    # 0-based walk (cx = 320 + 7.1 * 18 = 447.8 is still out; 19 -> 454.9 is in).
    assert visits[0].t_enter_s == pytest.approx(1.9)
    assert visits[0].t_exit_s is not None


def test_a_head_crossing_without_a_pause_is_dropped_by_the_slowdown_filter():
    # 10.6 px per frame: the head is inside the disk on two frames, never still.
    run_through = walk(TABLE.center, (490.0, 214.0), 1.6, RIGHT_EXTENTS)

    assert [v.roi for v in detect(run_through, visit_rule="head_point")] == ["buraco_+05"]
    assert detect(run_through, visit_rule="head_point", visit_max_speed_cm_s=5.0) == []


# --- size: an entry is not a poke ---------------------------------------------


def dive_into_hole_5(small: float) -> list[Frame]:
    """Walk at full size (20x20), reach hole +5 in ONE big step, then shrink into it."""
    frames = walk(TABLE.center, (425.0, 214.0), 2.0, (10.0, 10.0, 10.0, 10.0))
    frames += walk((445.0, 214.0), (465.0, 214.0), 0.1, (10.0, 10.0, 10.0, 10.0))
    return frames + stay((465.0, 214.0), 1.0, (small, small, small, small))


def test_a_shrunken_subject_in_a_hole_is_an_entry_not_a_poke():
    # Shrunk to 12x12 = 36 % of the 20x20 median: below 0.6, the frames do not poke;
    # the single full-size frame with the head inside cannot open a visit alone.
    assert detect(dive_into_hole_5(6.0), visit_rule="head_point") == []
    # A looser size gate turns the same frames into a poke.
    loose = detect(dive_into_hole_5(6.0), visit_rule="head_point", poke_min_area_fraction=0.3)
    assert [v.roi for v in loose] == ["buraco_+05"]
    # bbox_cover has no size gate at all: the small box still covers the disk.
    assert [v.roi for v in detect(dive_into_hole_5(6.0))] == ["buraco_+05"]


def test_the_median_area_is_the_trials_when_a_span_is_given():
    # 10 big frames before the trial, 10 small ones inside it.
    frames = stay(TABLE.center, 1.0, (20.0, 20.0, 20.0, 20.0))
    frames += stay(TABLE.center, 1.0, (10.0, 10.0, 10.0, 10.0))
    samples = samples_of(frames)
    params = BarnesParams(n_holes=20)

    whole = head_point_frames(samples, params).area_ok
    trial = head_point_frames(samples, params, area_span=(1.0, 2.0)).area_ok
    empty_span = head_point_frames(samples, params, area_span=(50.0, 60.0)).area_ok

    # Median of the whole recording is between the sizes (1600 vs 400 -> 1000): the
    # small half fails; the trial's own median is the small size: every frame passes.
    assert whole.tolist() == [True] * 10 + [False] * 10
    assert trial.tolist() == [True] * 20
    assert empty_span.tolist() == whole.tolist()


def big_before_start() -> list[Frame]:
    """10 s of a big box before START (rat and start box as one), then a 20x20 rat pokes +5."""
    frames = stay(TABLE.center, 10.0, (20.0, 20.0, 20.0, 20.0))
    frames += walk(TABLE.center, (455.0, 214.0), 2.0, (10.0, 10.0, 10.0, 10.0))
    return frames + stay((455.0, 214.0), 1.0, (10.0, 10.0, 10.0, 10.0))


def test_the_size_gate_uses_the_trials_median_not_the_recordings():
    assert LAYOUT is not None
    frames = big_before_start()
    samples = samples_of(frames)
    params = BarnesParams(n_holes=20, visit_rule="head_point")
    end = float(samples.t_s[-1])

    in_trial = detect_hole_visits(samples, LAYOUT.holes, params, area_span=(10.0, end)).visits
    whole = detect_hole_visits(samples, LAYOUT.holes, params).visits

    # 100 big frames dominate the whole recording's median (1600 px²): the 400 px² rat
    # never passes 0.6 of it. Over the trial the rat IS the median: the poke counts.
    assert [v.roi for v in in_trial] == ["buraco_+05"]
    assert whole == []


def test_the_metrics_take_the_size_from_the_trial_span():
    df = trajectory(big_before_start())
    end = float(df["timestamp"].iloc[-1])
    context = make_context(
        df,
        TABLE.rois(),
        table=TABLE,
        window=window(10.0, end, reason="end_of_stream"),
        params={"visit_rule": "head_point", "max_trial_s": 60.0},
    )

    result = compute_barnes_metrics(context)

    assert [visit["roi"] for visit in result["visit_sequence"]] == ["buraco_+05"]
    assert result["total_errors"] == 1


# --- heading held through a pause; fallbacks ----------------------------------


def test_a_paused_rat_keeps_its_heading():
    frames = walk(TABLE.center, (440.0, 214.0), 1.5, RIGHT_EXTENTS)
    jitter = [(440.0 + dx, 214.0 + dy, *RIGHT_EXTENTS) for dx, dy in [(1, -1), (-1, 1)] * 10]
    samples = samples_of(frames + jitter)

    ux, uy = headings(samples, 0.5)

    # The window still reaches back into the approach for half a second, so the
    # heading stays +x (give or take the jitter); after that the jitter (1-2 px, below
    # a quarter of the 20 px short side) never moves it: it is HELD, value for value.
    assert ux[1:] == pytest.approx([1.0] * (len(samples) - 1), abs=0.02)
    assert np.abs(uy[1:]).max() < 0.15
    held = len(frames) + 5
    assert ux[held:].tolist() == [ux[held]] * (len(samples) - held)
    assert uy[held:].tolist() == [uy[held]] * (len(samples) - held)
    assert 2 * math.sqrt(2) < HEADING_MIN_DISPLACEMENT_FRACTION * 20


def test_a_turn_while_moving_updates_the_heading():
    frames = walk(TABLE.center, (400.0, 214.0), 1.0, RIGHT_EXTENTS)
    frames += walk((400.0, 214.0), (400.0, 300.0), 1.0, RIGHT_EXTENTS)[1:]
    ux, uy = headings(samples_of(frames), 0.3)

    assert (ux[5], uy[5]) == pytest.approx((1.0, 0.0))
    assert (ux[-1], uy[-1]) == pytest.approx((0.0, 1.0))


def test_a_rat_that_never_moved_falls_back_to_the_bbox_centre():
    frames = stay(HOLE_5, 1.0, (10.0, 10.0, 10.0, 10.0))
    samples = samples_of(frames)

    points = head_point_frames(samples, BarnesParams(n_holes=20))

    assert not points.has_heading.any()
    assert points.hx == pytest.approx([470.0] * 10)
    assert points.hy == pytest.approx([214.0] * 10)
    # The centre sits on the hole: the fallback still finds the poke, never crashes.
    assert [v.roi for v in detect(frames, visit_rule="head_point")] == ["buraco_+05"]


def test_a_tracking_gap_longer_than_the_window_drops_the_held_heading():
    before = trajectory(walk(TABLE.center, (400.0, 214.0), 1.0, RIGHT_EXTENTS))
    after = trajectory(stay((400.0, 214.0), 0.3, RIGHT_EXTENTS), first_frame=30)
    samples = subject_samples(
        pd.concat([before, after], ignore_index=True),
        pixelcm_x=1.0,
        pixelcm_y=1.0,
        gap_threshold_s=math.inf,
    )

    ux, _uy = headings(samples, 0.5)

    assert samples.missing_before.tolist()[11] > 0
    assert ux[10] == pytest.approx(1.0)
    assert np.isnan(ux[11:]).all()  # 2 s unseen: it may have turned


def test_sparse_samples_take_the_previous_consecutive_frame():
    # One detection per second (analysis interval of 10 frames): no sample falls
    # within a 0.5 s window, so each heading comes from the previous processed frame.
    frames = trajectory(walk(TABLE.center, (420.0, 214.0), 1.0, RIGHT_EXTENTS))
    sparse = frames.iloc[::5].assign(frame=lambda df: df["frame"] // 5)
    samples = subject_samples(sparse, pixelcm_x=1.0, pixelcm_y=1.0, gap_threshold_s=math.inf)

    ux, _uy = headings(samples, 0.2)

    assert samples.missing_before.tolist() == [0, 0, 0]
    assert ux.tolist()[1:] == pytest.approx([1.0, 1.0])
    assert np.isnan(ux[0])


def test_no_sample_means_no_geometry():
    empty = subject_samples(pd.DataFrame(), pixelcm_x=1.0, pixelcm_y=1.0, gap_threshold_s=1.0)

    points = head_point_frames(empty, BarnesParams(n_holes=20))

    assert (len(points.hx), len(points.area_ok)) == (0, 0)
    assert headings(empty, 0.5)[0].size == 0


# --- the metrics never know which rule ran ------------------------------------


def tail_trial() -> pd.DataFrame:
    """The tail walk, then the head straight into the target (hole 0 at the top)."""
    frames = tail_walk()
    frames += walk((435.0, 270.0), TABLE.center, 1.5, (10.0, 10.0, 10.0, 10.0))[1:]
    target = TABLE.hole_xy(0)
    frames += walk(TABLE.center, (target[0], target[1] + 12.0), 1.5, (10.0, 10.0, 10.0, 10.0))[1:]
    frames += stay((target[0], target[1] + 12.0), 1.0, (10.0, 10.0, 10.0, 10.0))
    return trajectory(frames)


@pytest.mark.parametrize(
    ("rule", "errors", "first_hole"),
    [("bbox_cover", 4, 3), ("head_point", 0, 0)],
)
def test_the_rule_changes_the_visits_and_is_recorded(rule, errors, first_hole):
    df = tail_trial()
    context = make_context(
        df,
        TABLE.rois(),
        table=TABLE,
        window=window(0.0, float(df["timestamp"].iloc[-1]), reason="end_of_stream"),
        params={"visit_rule": rule, "max_trial_s": 60.0},
    )

    result = compute_barnes_metrics(context)

    assert result["status"] == "ok"
    assert result["visit_rule"] == rule
    assert result["primary_errors"] == errors
    assert result["first_hole_offset"] == first_hole
    assert result["encounter_censored"] is False


# --- offline only -------------------------------------------------------------


def test_head_point_is_offline_only():
    """Only the Barnes metrics import the visit rules; the live window never does."""
    src = Path(__file__).resolve().parents[4] / "src" / "zebtrack"
    barnes = src / "analysis" / "protocols" / "barnes"
    importers = []
    for path in src.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            if any(n.endswith(("barnes.head_point", "barnes.visits")) for n in names):
                importers.append(path.relative_to(src).as_posix())
    assert sorted(set(importers)) == [
        "analysis/protocols/barnes/head_point.py",  # its type hints only
        "analysis/protocols/barnes/metrics.py",
        "analysis/protocols/barnes/visits.py",
    ]
    assert barnes.is_dir()
