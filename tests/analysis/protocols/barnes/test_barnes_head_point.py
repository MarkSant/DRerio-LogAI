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
    FALLBACK_WARN_FRACTION,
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

    ux, uy = headings(samples, 0.5, 0.25)

    # The window still reaches back into the approach for half a second, so the
    # heading stays +x (give or take the jitter); after that the jitter (1-2 px, below
    # a quarter of the 20 px short side) never moves it: it is HELD, value for value.
    assert ux[1:] == pytest.approx([1.0] * (len(samples) - 1), abs=0.02)
    assert np.abs(uy[1:]).max() < 0.15
    held = len(frames) + 5
    assert ux[held:].tolist() == [ux[held]] * (len(samples) - held)
    assert uy[held:].tolist() == [uy[held]] * (len(samples) - held)
    assert 2 * math.sqrt(2) < BarnesParams().heading_min_displacement_fraction * 20


def test_a_turn_while_moving_updates_the_heading():
    frames = walk(TABLE.center, (400.0, 214.0), 1.0, RIGHT_EXTENTS)
    frames += walk((400.0, 214.0), (400.0, 300.0), 1.0, RIGHT_EXTENTS)[1:]
    ux, uy = headings(samples_of(frames), 0.3, 0.25)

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

    ux, _uy = headings(samples, 0.5, 0.25)

    assert samples.missing_before.tolist()[11] > 0
    assert ux[10] == pytest.approx(1.0)
    assert np.isnan(ux[11:]).all()  # 2 s unseen: it may have turned


def test_a_short_tracking_gap_keeps_the_heading():
    # 2 processed frames lost (0.3 s between the samples), below the 0.5 s window: the rat
    # cannot have turned unseen, so the heading carries over the gap.
    before = trajectory(walk(TABLE.center, (400.0, 214.0), 1.0, RIGHT_EXTENTS))
    after = trajectory(stay((400.0, 214.0), 0.3, RIGHT_EXTENTS), first_frame=13)
    samples = subject_samples(
        pd.concat([before, after], ignore_index=True),
        pixelcm_x=1.0,
        pixelcm_y=1.0,
        gap_threshold_s=math.inf,
    )

    ux, _uy = headings(samples, 0.5, 0.25)

    assert samples.missing_before.tolist()[11] == 2
    assert ux[11:] == pytest.approx([1.0] * (len(samples) - 11))


def test_sparse_samples_take_the_previous_consecutive_frame():
    # One detection per second (analysis interval of 10 frames): no sample falls
    # within a 0.5 s window, so each heading comes from the previous processed frame.
    frames = trajectory(walk(TABLE.center, (420.0, 214.0), 1.0, RIGHT_EXTENTS))
    sparse = frames.iloc[::5].assign(frame=lambda df: df["frame"] // 5)
    samples = subject_samples(sparse, pixelcm_x=1.0, pixelcm_y=1.0, gap_threshold_s=math.inf)

    ux, _uy = headings(samples, 0.2, 0.25)

    assert samples.missing_before.tolist() == [0, 0, 0]
    assert ux.tolist()[1:] == pytest.approx([1.0, 1.0])
    assert np.isnan(ux[0])


def test_no_sample_means_no_geometry():
    empty = subject_samples(pd.DataFrame(), pixelcm_x=1.0, pixelcm_y=1.0, gap_threshold_s=1.0)

    points = head_point_frames(empty, BarnesParams(n_holes=20))

    assert (len(points.hx), len(points.area_ok)) == (0, 0)
    assert headings(empty, 0.5, 0.25)[0].size == 0


# --- review round 1: a slow creep, oblique headings, a box changing shape ------

#: A 100x30 box (long axis along x): its short side is 30 px, so the heading changes
#: once the centre is 7.5 px from the anchor.
LONG_EXTENTS = (50.0, 50.0, 15.0, 15.0)


def run_then_creep() -> list[Frame]:
    """2 s running +x at 10 px per frame, then 6 s creeping back -x at 1.2 px per frame."""
    frames = walk((100.0, 214.0), (300.0, 214.0), 2.0, LONG_EXTENTS)
    return frames + walk((300.0, 214.0), (228.0, 214.0), 6.0, LONG_EXTENTS)[1:]


def test_a_slow_creep_turns_the_heading_once_it_has_covered_the_distance():
    samples = samples_of(run_then_creep())

    ux, uy = headings(samples, 0.5, 0.25)
    points = head_point_frames(samples, BarnesParams(n_holes=20))

    # The creep's 7th frame is 8.4 px from where the run left the anchor (x = 300):
    # past the 7.5 px threshold, so the heading flips to -x there and stays -x. A 0.5 s
    # window would only ever see 6 px of creep and keep the run's +x heading for good.
    creep = 21
    assert ux[1:creep] == pytest.approx([1.0] * (creep - 1))
    assert ux[creep : creep + 6] == pytest.approx([1.0] * 6)
    assert ux[creep + 6 :] == pytest.approx([-1.0] * (len(samples) - creep - 6))
    assert uy[1:] == pytest.approx([0.0] * (len(samples) - 1))
    # The head is the box's LEFT edge while it creeps left, not the tail end.
    assert points.hx[creep + 6 :] == pytest.approx(samples.cx[creep + 6 :] - 50.0)


def test_the_displacement_fraction_is_a_parameter():
    samples = samples_of(run_then_creep())

    ux, _uy = headings(samples, 0.5, 0.5)
    tuned = head_point_frames(
        samples, BarnesParams(n_holes=20, heading_min_displacement_fraction=0.5)
    )

    # Half the 30 px short side: 15 px, the creep's 13th frame (15.6 px).
    assert ux[21 + 11] == pytest.approx(1.0)
    assert ux[21 + 12 :] == pytest.approx([-1.0] * (len(samples) - 33))
    assert tuned.hx[33:] == pytest.approx(samples.cx[33:] - 50.0)
    assert tuned.hx[32] == pytest.approx(samples.cx[32] + 50.0)


#: A 100x20 box, the long axis along x.
SLIM_EXTENTS = (50.0, 50.0, 10.0, 10.0)


@pytest.mark.parametrize(
    ("degrees", "head_dy"), [(20.0, 10.0 * math.tan(math.radians(20))), (45.0, 10.0)]
)
def test_an_oblique_heading_puts_the_head_on_the_front_of_an_elongated_box(degrees, head_dy):
    angle = math.radians(degrees)
    end = (100.0 + 200.0 * math.cos(angle), 100.0 + 200.0 * math.sin(angle))
    samples = samples_of(walk((100.0, 100.0), end, 2.0, SLIM_EXTENTS))

    points = head_point_frames(samples, BarnesParams(n_holes=20))

    # The box normalised to a square: the heading's dominant axis (x) reaches the far
    # short side, x = centre + 50; y follows the heading's slope. A ray exit would
    # leave through the long side at 20 deg (x = centre + 27.5) and slide the head
    # back along the flank.
    assert points.has_heading[1:].all()
    assert points.hx[1:] == pytest.approx(samples.cx[1:] + 50.0)
    assert points.hy[1:] == pytest.approx(samples.cy[1:] + head_dy)


def pause_with_box(extents: tuple[float, float, float, float]) -> list[Frame]:
    """Walk +x to (440, 214), then 2 s still while the box takes ``extents``."""
    frames = walk(TABLE.center, (440.0, 214.0), 1.5, RIGHT_EXTENTS)
    return frames + stay((440.0, 214.0), 2.0, extents)


def test_a_box_that_changes_less_than_the_threshold_keeps_the_heading():
    # Paused: the tail swings 6 px further back and 8 px up. The bbox centre moves
    # (-3, -4) px, 5 px from the anchor, below a quarter of the new 28 px short side.
    samples = samples_of(pause_with_box((46.0, 10.0, 18.0, 10.0)))

    points = head_point_frames(samples, BarnesParams(n_holes=20))
    ux, uy = headings(samples, 0.5, 0.25)

    paused = 16
    assert ux[paused:] == pytest.approx([1.0] * (len(samples) - paused))
    assert uy[paused:] == pytest.approx([0.0] * (len(samples) - paused))
    # The head stays the front edge, 10 px ahead of where the rat stands.
    assert points.hx[paused:] == pytest.approx([450.0] * (len(samples) - paused))


def test_a_box_that_changes_more_than_the_threshold_turns_the_heading_to_that_side():
    # Paused: the tail swings 30 px up. The bbox centre moves 15 px up, past a quarter
    # of the new 50 px short side (12.5 px): the rule reads it as motion and the head
    # goes to the TOP edge, where the tail is. The documented blind spot of the rule.
    samples = samples_of(pause_with_box((40.0, 10.0, 40.0, 10.0)))

    points = head_point_frames(samples, BarnesParams(n_holes=20))

    paused = 16
    assert (points.hx[paused], points.hy[paused]) == pytest.approx((425.0, 174.0))
    # A stretch FORWARD past the threshold keeps +x: the head follows the snout.
    stretch = samples_of(pause_with_box((40.0, 30.0, 10.0, 10.0)))
    forward = head_point_frames(stretch, BarnesParams(n_holes=20))
    assert forward.hx[paused:] == pytest.approx([470.0] * (len(stretch) - paused))
    assert forward.hy[paused:] == pytest.approx([214.0] * (len(stretch) - paused))


# --- review round 1: the centre fallback is reported --------------------------


def test_the_fallback_fraction_is_the_spans_share_without_a_heading():
    samples = samples_of(tail_walk())
    params = BarnesParams(n_holes=20)

    # 4 of the 31 samples before the first heading (see the test above).
    assert head_point_frames(samples, params).fallback_fraction == pytest.approx(4 / 31)
    assert head_point_frames(samples, params, area_span=(0.0, 0.3)).fallback_fraction == 1.0
    assert head_point_frames(samples, params, area_span=(0.4, 9.0)).fallback_fraction == 0.0
    assert head_point_frames(samples, params, area_span=(50.0, 60.0)).fallback_fraction is None


def test_only_head_point_reports_a_fallback_fraction():
    assert LAYOUT is not None
    samples = samples_of(tail_walk())

    cover = detect_hole_visits(samples, LAYOUT.holes, BarnesParams(n_holes=20))
    head = detect_hole_visits(
        samples, LAYOUT.holes, BarnesParams(n_holes=20, visit_rule="head_point")
    )

    assert cover.head_point_fallback_fraction is None
    assert head.head_point_fallback_fraction == pytest.approx(4 / 31)


#: A rat 70 px long (head 35 px ahead of the centre) and 20 px wide: heading threshold 5 px.
LONG_POSE = (35.0, 35.0, 10.0, 10.0)


def test_the_centre_fallback_can_add_a_poke_the_head_would_not_make():
    # Never moved, body centre over hole +5 for 2 s: no heading for the whole trial, so the
    # centre stands in for the head and the rule counts a visit (the fraction and the warning
    # tell the user). Its head, wherever it points, is 35 px from the hole.
    still = stay(HOLE_5, 2.0, LONG_POSE)
    # The same pose reached by a 20 px shuffle to the right: the heading is +x from the third
    # frame (6 px >= 5 px), before the centre is within 10 px of the hole, and the head at
    # x = 485 .. 505 never comes near it. The head rule makes no visit.
    shuffled = walk((450.0, 214.0), HOLE_5, 1.0, LONG_POSE) + stay(HOLE_5, 2.0, LONG_POSE)

    assert [v.roi for v in detect(still, visit_rule="head_point")] == ["buraco_+05"]
    assert detect(shuffled, visit_rule="head_point") == []
    assert head_point_frames(samples_of(still), BarnesParams(n_holes=20)).fallback_fraction == 1.0
    reached = head_point_frames(samples_of(shuffled), BarnesParams(n_holes=20))
    assert reached.has_heading.tolist()[:4] == [False, False, False, True]
    assert reached.hx[-1] == pytest.approx(505.0)


def still_then_poke(still_s: float) -> pd.DataFrame:
    """``still_s`` without moving, then 2 s to hole +5 and 2 s poking it."""
    frames = stay(TABLE.center, still_s, (10.0, 10.0, 10.0, 10.0))
    frames += walk(TABLE.center, (455.0, 214.0), 2.0, (10.0, 10.0, 10.0, 10.0))[1:]
    return trajectory(frames + stay((455.0, 214.0), 2.0, (10.0, 10.0, 10.0, 10.0)))


@pytest.mark.parametrize(
    ("rule", "still_s", "fraction", "warned"),
    [
        ("head_point", 1.0, 10 / 50, False),  # exactly the threshold: not above it
        ("head_point", 1.1, 11 / 51, True),
        ("bbox_cover", 1.1, None, False),
    ],
)
def test_the_metrics_report_and_warn_the_centre_fallback(rule, still_s, fraction, warned):
    df = still_then_poke(still_s)
    context = make_context(
        df,
        TABLE.rois(),
        table=TABLE,
        window=window(0.0, float(df["timestamp"].iloc[-1]), reason="end_of_stream"),
        params={"visit_rule": rule, "max_trial_s": 60.0},
    )

    result = compute_barnes_metrics(context)

    assert FALLBACK_WARN_FRACTION == 0.2
    if fraction is None:
        assert result["head_point_fallback_fraction"] is None
    else:
        assert result["head_point_fallback_fraction"] == pytest.approx(fraction)
    noted = [w for w in context.warnings if "judged them by the body centre" in w]
    assert len(noted) == int(warned)
    if warned:
        assert f"{100 * fraction:.0f} %" in noted[0]
        # The centre may miss a poke AND add one (a still rat over a rim hole).
        assert noted[0].endswith("which may miss or add nose pokes.")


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
