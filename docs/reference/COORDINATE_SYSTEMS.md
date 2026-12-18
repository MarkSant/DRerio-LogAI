# Coordinate Systems & Perspective Transformations

**Category:** Reference (Diátaxis)
**Status:** Canonical
**Last Updated:** February 2, 2026

## 1. Overview

DRerio LogAI manages spatial data across three distinct coordinate spaces. Understanding these transformations is critical for accurate behavioral analysis and visualization.

---

## 2. The Three Coordinate Spaces

### 2.1. Original Video Space (Pixels)

**Resolution:** Raw capture resolution (e.g., 1920x1080).
**Usage:**

- Raw camera frames.
- User-drawn Arena and ROI polygons, in the pixels of the video (or camera frame) they were
  drawn on.
- Raw YOLO/OpenVINO detections.
  **Characteristics:** May contain perspective distortion; the arena is often an irregular quadrilateral.

**Scaling base of a zone.** A zone's points are pixels of the frame it was drawn on, so
the detector must scale them FROM that frame's size TO the frame being processed. The
batch worker (`_WorkerProcess._process_single_video`) resolves that source size as:

1. `ZoneData.metadata["source_video_width/height"]` (or `MultiAquariumZoneData.video_width/height`)
   when the zone states it;
2. otherwise, for a single-aquarium zone, **the video's own size** — never
   `camera.desired_width/height`, which is the live camera's resolution (A8-001). A 640x480
   video on a machine whose camera reference is 1280x720 used to get an arena half its
   drawn size, with detections past it dropped and the run reported as successful.

The project batch (`VideoSelectionMixin._load_zones_for_eligible_videos`) must carry the
zone's `metadata` into the worker payload, or step 1 never happens (A8-002).

### 2.2. Warped Space (Normalized Pixels)

**Resolution:** Fixed width of **600 pixels**. Height ($N$) is calculated to maintain the real aspect ratio of the aquarium.
**Usage:**

- Summary geometry of a **quadrilateral** arena with a tank size (arena, ROIs and trajectory
  warped together at report time, see § 3.2). Any other arena's summary is computed in
  arena-local pixels, like the individual report (§ 3.3). The `.parquet` trajectory itself is
  **not** warped: it stays in Original Video Space.
- Internal normalization and mapping.
  **Characteristics:** The arena becomes a perfect rectangle `[(0,0), (600,0), (600,N), (0,N)]`. Perspective correction is applied via a homography matrix.

### 2.3. Real-World Space (Centimeters)

**Dimensions:** Physical dimensions provided by the user (e.g., 54x24 cm).
**Usage:**

- All scientific behavioral metrics.
- Reporting and plotting.
  **Characteristics:** Origin (0,0) is at the bottom-left corner of the tank.

---

## 3. Transformation Pipeline

```mermaid
graph TD
    A[Original Space: 1920x1080px] -- "Homography Transform" --> B[Warped Space: 600xN px]
    B -- "Metric Scaling" --> C[Real Space: WxH cm]
```

### 3.1. Pixel-to-CM Conversion

The mapping from Warped Space to Real Space is linear:
$$ \text{Scale factor} = \frac{\text{Width}_{cm}}{600} $$
$$ y_{cm} = \text{Height}_{cm} - (y_{warped} \times \text{Scale factor}) $$
_(Note: The Y-axis is inverted to match standard Cartesian coordinates for scientific reporting.)_

---

### 3.2. Which Space Each Artifact and Report Path Uses

Everything **recorded** is in Original Video Space; the report paths move it, and
whatever an analysis compares must be moved **together**.

| Artifact / path | Space | Notes |
| --- | --- | --- |
| `3_CoordMovimento` (`x1..y2`, centres) | Original video pixels | Never warped at record time (see `CLAUDE.md`, Parquet schema). |
| `3b_Mascaras` (`mask_wkb`) | Original video pixels | Same space as `x1..y2`; joined to it by `(frame, track_id)`. |
| `1_ProcessingArea`, `2_AreasOfInterest` | Original video pixels | |
| Individual report (`_generate_standard_report`, per-aquarium report) | Arena-local pixels | df, ROIs **and masks** shifted by the arena bbox offset; masks via `mask_sidecar_in_local_space()`. |
| Summaries (`_process_standard_summary_video`, multi-aquarium summary), quadrilateral arena | Warped space (raw pixels without a tank size) | Arena and ROIs warped by `_prepare_summary_geometry`; the `ReporterContext` receives the same `calibration` and warps the trajectory. |
| Summaries, any other arena (round table, clipped disk, octagon) | Arena-local pixels | `_prepare_summary_local_space`: the individual report's offset, clip and px/cm; no `calibration`. The rule is `analysis/summary_space.py` (§ 3.3). |
| Analysis window (`_resolve_window`) | Whatever pair it is handed | Its `local_offset` must be the offset of that pair, so the `3b` masks follow. |

Mixing two of these spaces fails **silently**: before #640 the masks stayed raw
next to a shifted ROI (0 s in a ROI the animal never left, no warning), and the
single-aquarium summary measured a raw trajectory against a warped arena.

### 3.3. The Homography Needs Four Corners

`Calibration` rectifies the arena with a four-corner homography, and takes the four corners
from `cv2.minAreaRect`. That is exact for a quadrilateral, whose outline _has_ four corners,
and a guess for anything else. On the lab's round Barnes table, cut by the top and bottom of
the frame (479 × 422 px, 64 points), the minimum rectangle comes out **rotated by −7°** and is
stretched to the 184 × 184 cm square. The hole disks are turned and stretched with the table,
but the rat's box is re-boxed after the rotation (`Calibration.transform_bbox` keeps the
axis-aligned box around the four warped corners), so it also grows. The summary then saw
visits the individual report did not. On 45 lab videos the unified report's
first hole differed in 3 and one encounter was 161 s apart (TASK-089 S8b,
`docs/tasks/v8.1/barnes/VALIDATION.md` § 7.6).

`analysis/summary_space.summary_in_arena_local_space()` is the one rule:

- **quadrilateral** (four distinct vertices, or more that simplify to four at 2 % of the
  perimeter, such as a segmentation outline): the summary geometry is unchanged, homography
  with a tank size and raw pixels without one;
- **any other arena of three or more vertices**: the summary is computed exactly as the
  individual report (arena-local pixels, trajectory clipped to the arena's box, px/cm = box /
  tank size).

A summary computed in the arena-local space is marked on its entry
(`summary_space: "arena_local"`). The unified report regenerates any summary on disk whose
mark disagrees with the rule (`_summary_space_outdated`), so a summary written before this
rule existed is never reused. A quadrilateral project never gains the key.

## 4. Multi-Aquarium Handling

In multi-aquarium projects, each detected zone (Aquarium 0, Aquarium 1) maintains its own independent transformation matrix.

- **Global Frame:** The full video frame.
- **Local Frame:** Each sub-region is treated as an independent coordinate system during the warping stage.
- **Track Separation:** Global IDs ensure that subject "S01" in Aquarium 0 doesn't collide with "S02" in Aquarium 1, even if they share the same local pixel coordinates.
