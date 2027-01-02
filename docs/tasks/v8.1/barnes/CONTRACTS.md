# Barnes v8.1 — contracts every front codes against

**Owner:** the hub session. **Status:** frozen for stage 1 (2026-11-19). **Issue:** #633.
**Decision record:** [ADR-014](../ADR-014-experiment-profile-and-protocols.md). **Plan:**
[PLAN.md](PLAN.md).

This file is the single source of truth for names, types, units, defaults and semantics shared by
more than one front. The code that already implements a contract is named next to it; where a
front still has to implement something, its owner is named. **Only the hub changes this file.** A
front that needs a different contract stops, writes the problem in its report, and waits.

All paths are relative to `src/zebtrack/` unless they start with `tests/`, `docs/` or `scripts/`.

## 1. Experiment profile (done in stage 0)

Module: `core/services/experiment_profile.py`. Reader: `resolve_experiment_profile(project_data=None,
behavioral_config=None) -> ExperimentProfile`. Reading the keys anywhere else fails
`tests/quality/test_single_source_rules.py` (rule c).

| `behavioral_config` key | Type | Values | Default |
|---|---|---|---|
| `animal_model` | `str` | `zebrafish`, `rodent`, `other` (`AnimalModel`) | `zebrafish` |
| `protocol` | `str` | `generic`, `barnes` (`ProtocolId`) | `generic` |
| `protocol_params` | `dict[str, dict]` | `{<protocol>: {...}}`, e.g. `{"barnes": {"n_holes": 18}}` | absent |

- Precedence, **per key**: the run's `behavioral_config` > `project_data["behavioral_config"]`
  (or the legacy `behavioral_analysis` block when `behavioral_config` is absent) > default. A key
  whose value is `None` is undeclared.
- Tokens are normalised (`strip().lower()`).
- **Degrade, never raise.** Unknown model → `other` + warning. Unknown protocol → `GENERIC` with
  `declared_protocol` set + warning; `is_generic` is then `False` and the report says
  `unknown_protocol`. A non-mapping `protocol_params` (or its own block) → `{}` + warning.
- `forced_animal_model(ProtocolId.BARNES) is AnimalModel.RODENT`: a declared model that differs is
  replaced with a warning; an undeclared one is replaced silently.
- `ExperimentProfile` fields: `animal_model`, `protocol`, `protocol_params` (read-only mapping of
  the effective protocol's block), `declared_protocol`, `warnings` (translated);
  property `is_generic`.
- Writers (UI) put the keys in the dicts they already produce (`behavioral_analysis` /
  `behavioral_config`); building a dict literal is not a "read". `resolve_behavioral_config`
  already passes unknown keys through (`config.update(project_block)`), so no plumbing is needed
  for the analysis to see them.

## 2. Protocol layer (done in stage 0)

Package: `analysis/protocols/` (`base.py` types, `registry.py` registry and dispatch).

### 2.1 `report["protocol_metrics"]`

Always present (key `PROTOCOL_METRICS_KEY`). Written by `AnalysisService._attach_protocol_metrics`
at the very end of `run_full_analysis` (both return paths), after every generic metric, with the
analysers already restricted to the window.

| `status` | Meaning | Other keys |
|---|---|---|
| `none` | generic project | none: the dict is exactly `{"status": "none"}` |
| `ok` | computed | `protocol`, `version`, `reason=None`, protocol keys |
| `unavailable` | asked for, cannot compute | `protocol`, `version` (may be `None`), `reason` |
| `error` | building the context or `compute_metrics` raised, or the result was garbage | `protocol`, `version=None`, `reason="exception"`, `error` |

`reason` tokens (`UnavailableReason`): `unknown_protocol`, `unregistered`, `no_rois`,
`layout_unresolved`, `multi_animal`, `multi_aquarium`, `no_trajectory`, `exception`. Build them
with `unavailable_metrics(protocol, reason, version=..., status=..., error=...)`.

The hook decides two cases before any protocol code runs, so no front can get them wrong:

- **Multi-aquarium.** The multi-aquarium paths pass `aquarium_id` (and never `protocol_inputs`):
  `ReportGenerationCoordinator._process_single_aquarium_in_multi` and
  `_process_one_aquarium_summary`, and `AnalysisService.run_multi_aquarium_analysis` (batch and
  live multi-aquarium). With `aquarium_id` set, a non-generic profile gets
  `{"status": "unavailable", "protocol": ..., "version": None, "reason": "multi_aquarium"}`
  plus a warning naming the aquarium (1-based); the spec is never called. A generic profile still
  gets `{"status": "none"}`. Every protocol so far assumes one arena per video.
- **Guarded branch.** Everything after the generic short-circuit (building the
  `ProtocolContext` included) runs inside one `try`: any exception becomes status `error`,
  reason `exception`, the message in `error`, and a translated warning. A protocol can never
  raise into a report whose generic metrics are complete.

### 2.2 `ProtocolSpec`

```python
@dataclass(frozen=True, slots=True)
class ProtocolSpec:
    protocol: ProtocolId
    display_name: Callable[[], str]                     # _() at call time
    compute_metrics: Callable[[ProtocolContext], dict]  # returns status/protocol/version at least
    tidy_columns: Callable[[Mapping[str, Any]], tuple[str, ...]] = lambda params: ()
    suppressed_report_sections: frozenset[GenericReportSection] = frozenset()
    window_preset: Callable[[Mapping[str, Any]], WindowSpec] | None = None
    zone_assistant: str | None = None
```

- `GenericReportSection`: `thigmotaxis`, `geotaxis` (extend through the hub).
- Registration: add the spec to `analysis/protocols/registry.py::_builtin_specs()`; the registry is
  built lazily on first use. `generic` has no spec.
- Dispatch: `compute_protocol_metrics(context)` never raises; generic → `{"status": "none"}`
  without calling anything.

### 2.3 `ProtocolContext`

Every field shares ONE coordinate space: the space `run_full_analysis` was called in (arena-local
raw pixels for `4_Relatorio`; the homography's warped space for the `_summary.parquet` that feeds
the unified report). Never mix in `ZoneData` coordinates.

| Field | Type | Notes |
|---|---|---|
| `profile` | `ExperimentProfile` | `profile.protocol_params` = raw params of this protocol |
| `trajectory` | `pd.DataFrame` | after `screen_subjects`; the WHOLE recording, NOT cut; columns as recorded (`timestamp`, `frame`, `track_id`, `x1..y2`, `confidence`, optional `x_center_px`/`y_center_px`); `timestamp` = event clock |
| `rois` | `tuple[ROI, ...]` | stored order; `ROI.name`, `ROI.geometry` (shapely) |
| `arena_polygon_px` | `tuple[tuple[float, float], ...]` | |
| `pixelcm_x`, `pixelcm_y` | `float` | px per cm |
| `window` | `WindowResolution \| None` | `window.cut` on the `timestamp` clock; `window.stop.reason`; `window.spec` (JSON) |
| `time_base` | `TimeBase` | |
| `behavioral_config` | `Mapping` | read-only |
| `inputs` | `Mapping` | `protocol_inputs[<protocol>]`, `{}` when none |
| `behavioral_analyzer` | `ConcreteBehavioralAnalyzer` | already restricted; read-only |
| `roi_analyzer` | `ROIAnalyzer \| None` | report's rule, already restricted; read-only |
| `warnings` | `list[str]` | the SAME list as `report["validacao"]["avisos"]`; append only |

### 2.4 Per-video inputs

- Stored in `video_entry["protocol_inputs"][<protocol>]` (key `PROTOCOL_INPUTS_KEY`). Read with
  `protocol_inputs_of_entry(entry)` / `protocol_inputs_for(inputs, protocol)`; write with
  `set_protocol_input(entry, protocol, key, value)` / `clear_protocol_input(...)`, then save the
  project. Any other read fails rule c.
- Plumbed (stage 0) as `run_full_analysis(..., protocol_inputs=...)` /
  `run_full_analysis_as_dto(..., protocol_inputs=...)` / `ReporterContext(..., protocol_inputs=...)`
  from: the individual report (`ReportGenerationCoordinator._generate_standard_report`), the
  single-arena summary (`_process_standard_summary_video`), the pre-recorded pipeline
  (`AnalysisPipelineRunnerMixin._video_protocol_inputs`), "Generate summaries"
  (`AnalysisControlViewModel`) and the live post-analysis.
- **Live:** `LiveAnalysisPostProcessorMixin._live_protocol_inputs` looks the session video up
  with `find_video_entry(path=...)` (path pass only, never the stem fallback) and reads that
  entry's inputs. A session that is not registered (ad-hoc live, or a project that registers the
  video after this analysis) has none: every protocol uses its project-level defaults (Barnes:
  `BarnesParams.default_trial_type`), with a structlog warning
  `live_post_analysis.protocol_inputs.no_entry` only when the profile is non-generic. The
  session's analysis params are NOT a source of protocol inputs.
- **Multi-aquarium paths** carry no per-video protocol inputs; they pass `aquarium_id` instead
  and the hook reports any non-generic protocol as `multi_aquarium` (§2.1).

## 3. Barnes conventions (done in stage 0)

Module: `analysis/protocols/barnes/contract.py`.

- **Offsets are relative to the target (the escape hole).** `0` = target; `+k` = `k` holes
  **clockwise as seen on screen** (image coordinates, y down, so `atan2(y - cy, x - cx)` grows
  clockwise); `-k` counter-clockwise. With an even `n_holes` the opposite hole is `+n/2`, never
  negative. `circular_offset(abs_index, target_abs_index, n_holes)` returns `(-n/2, n/2]`.
- **Distance** = `abs(offset)`, `0..n_holes // 2` (`max_offset`).
- **Probe score** = `probe_score(offset, cap) = min(abs(offset) + 1, cap)`; `cap = 10` by default,
  so with 20 holes target = 1 … opposite and its neighbours = 10 (to be confirmed by the lab).

### 3.1 ROI names (contract: names, not metadata)

| Name | Constant | Meaning |
|---|---|---|
| `toca` | `TARGET_ROI` (= `core/conditions/presets.BARNES_BURROW_ROI`) | the escape hole |
| `quadrante_alvo` | `QUADRANT_ROI` | target sector |
| `buraco_+01` … `buraco_+0k`, `buraco_-01` … `buraco_-0k` (`k` = 8 for 18 holes, 9 for 20) | `hole_roi_name(offset, n)` | decoys, sign always written, two digits |
| `buraco_oposto` | `OPPOSITE_HOLE_ROI` | opposite hole (even `n` only) |

- Stored order = `expected_roi_names(n_holes)`: `quadrante_alvo`, `toca`, `+01..+k`, `-01..-k`,
  `buraco_oposto`. The quadrant comes first so the holes win `ROIAnalyzer`'s single `stable_roi`
  column where they overlap it. Non-Barnes ROIs the user drew may coexist (after the Barnes ones).
- `parse_barnes_roi_name(name, n_holes) -> BarnesRoiName | None` is exact and case-sensitive.
- Geometry rules (written by `barnes-arena`, relied on by `barnes-metrics`), all raw pixels of the
  frame the zones were drawn on:
  - arena = the table ellipse as a polygon of 64 vertices;
  - hole ROI = circle of radius `min(radius_px * hole_roi_dilation, 0.45 * min_adjacent_spacing)`
    as 32 vertices, centred on the hole (hole ROIs never overlap);
  - `quadrante_alvo` = sector from the ring-ellipse centre, bounded by the rays through the
    mid-points between hole `±quadrant_half_holes` and hole `±(quadrant_half_holes + 1)` (in the
    ring's parametric angle), closed by the table ellipse; at least one vertex per 3°.

### 3.2 `BarnesParams` — `behavioral_config["protocol_params"]["barnes"]`

Read only with `parse_barnes_params(raw) -> (BarnesParams, warnings)`: a bad field falls back to
its default with a warning; unknown keys are ignored.

| Field | Default | Unit / range | Used by |
|---|---|---|---|
| `n_holes` | 18 | 3–99 | all (see the note below the table) |
| `table_diameter_cm` | 184.0 | cm, > 0 | wizard (mirrors it into `aquarium_width_cm`/`aquarium_height_cm`), sanity checks |
| `quadrant_half_holes` | 2 | ≥ 0, `2k+1 ≤ n_holes` | arena, metrics |
| `hole_roi_dilation` | 1.25 | 1–3 | arena |
| `center_radius_ratio` | 0.5 | (0, 1), of the hole-ring radius | metrics (strategy) |
| `max_trial_s` | 240.0 | s, > 0 and finite (`inf`/`nan` fall back with a warning); the UI accepts ≤ 3600 | entry preset (window ceiling), metrics (censoring, trial span) |
| `default_trial_type` | `training` | `training` / `probe` | metrics |
| `probe_score_cap` | 10 | ≥ 1 | metrics (`error_score`, every trial since metrics v2) |
| `visit_min_cover` | 0.3 | (0, 1], fraction of the hole DISK | metrics (`bbox_cover` only) |
| `visit_enter_frames` | 2 | processed frames | metrics |
| `visit_exit_frames` | 3 | processed frames | metrics |
| `visit_max_speed_cm_s` | `None` | cm/s; `None` = filter off | metrics (both visit rules) |
| `visit_rule` | `bbox_cover` | `bbox_cover` / `head_point` (TASK-089 S8; no UI). The S8b calibration rejected `head_point` (VALIDATION §7.6) | metrics |
| `heading_window_s` | 0.5 | s, > 0 and finite: the longest tracking gap the heading survives | metrics (`head_point` only) |
| `heading_min_displacement_fraction` | 0.25 | (0, 1], finite, of the bbox's shorter side | metrics (`head_point` only) |
| `poke_min_area_fraction` | 0.6 | (0, 1], finite, of the trial's median bbox area | metrics (`head_point` only) |
| `entry_min_cover` | 0.3 (0.5 before S8b) | (0, 1], fraction of the subject BBOX | entry |
| `entry_max_visible_fraction` | 0.5 (0.35 before S8b) | (0, 1) | entry |
| `entry_hold_s` | 0.3 (0.5 before S8b) | s | entry |
| `entry_absent_s` | 3.0 | s | entry |
| `entry_min_reference_frames` | 10 | detected frames since START | entry |
| `strategy_direct_max_errors` | 2 (3 in metrics v1) | | metrics |
| `strategy_serial_min_adjacent_fraction` | 2/3 | (0, 1] | metrics |
| `strategy_serial_max_center_crossings` | 1 | | metrics |
| `strategy_adjacent_max_step` | 2 | holes (circular) | metrics |

**Hole count (user decision, 2026-11-25).** The lab's current table (raw videos of 2024-10-04)
has **18** holes; the 2020 protocol photos show a 20-hole table. With 18, the protocol's probe rule
"target = 1, +1 per hole, opposite = 10" is exact (`d` max 9). Therefore:

- `n_holes` defaults to **18** and records the table of the PROJECT (it also fixes the tidy
  `barnes_*` columns, which must not vary between videos).
- The arena assistant DETECTS the count on each video's background (fits 18 and 20 and keeps the
  better snap), shows it and lets the user override it. When the detected count differs from the
  project's `n_holes`, it asks before updating `protocol_params.barnes.n_holes` for the project
  (through the profile's single write path) — never silently.
- The metrics use the EFFECTIVE count `infer_n_holes(roi_names) -> int | None` (contract helper):
  from the Barnes hole names present, `2k + 2` with `buraco_oposto`, `2k + 1` without it, where `k`
  is the largest `|offset|` of the `buraco_±NN` names. `None` (no Barnes hole names) →
  `layout_unresolved`. When it differs from `params.n_holes`, the layout uses the effective count
  and a translated warning is added; the tidy columns stay on `params.n_holes` (a distance with no
  column is reported only in `protocol_metrics`).
- `probe_score_cap` stays 10. It caps `error_score()` (formerly `probe_score()`), which metrics
  v2 applies in EVERY trial; the key keeps its name because it is persisted.

**Trial ceiling (`max_trial_s`, TASK-089 S6).** Editable in the behavioural configuration widget
("Trial ceiling (s)", shown only while the protocol is Barnes). The widget writes the key only
when the field differs from what the carried parameters already give, so an untouched field adds
nothing to the project, and also when the carried value is not a valid ceiling (the field shows
the default in its place and a notice under it says so; saving writes what the field shows). The
field refuses `inf` and `nan`. That parse notice is kept apart from any other notice (the wizard's
window notice is added after it, never put in its place) until the next `set_values()`.

The window's own ceiling is `contract.window_ceiling_s(spec)`: a `delay` after `start` that is the
STOP or a direct child of a top-level `first_of`, earliest wins; `None` without one. It is the one
reader for the metrics, the wizard and the live dialog.

- **Wizard.** The Calibration step re-applies the analysis window with
  `spec.barnes_window_with_ceiling(window, max_s)` only when the window is still a Barnes preset
  exactly as applied (v1 stays v1, v2 stays v2; hold, burrow ROI and entry thresholds are kept; an
  edited or foreign window is left alone) AND its ceiling is the one the field was shown with (the
  window was following the field). A window with a ceiling of its own (a template, an update to
  preset v2) is the researcher's choice too and is never replaced silently: when the project stores
  no `max_trial_s`, the field is seeded from the window; when both were chosen, both are kept and a
  notice under the field names the two values and the one the metrics will use.
- **Advanced Settings of an open project.** The field is shown only while the open project's profile
  is Barnes, and Save writes it to that project alone (never to `Settings` or
  `config.local.yaml`). When the value changes and the stored window is still a Barnes preset
  exactly as applied, with another ceiling, the app offers (`askyesno`, "Barnes Analysis Window")
  to store `barnes_window_with_ceiling(window, max_s)`. On No, or for an edited window, the window
  stays and the result message names the two values and the one the metrics will use. Every changed
  ceiling also marks the registered summaries as outdated (`mark_summaries_outdated` in
  `analysis/summary_window.py`, as a changed ROI rule or smoothing does), because the ceiling is not part of the
  window's `spec_hash`: without the mark, the unified report would reuse the old ones after a No.
  A failed project save puts the ceiling, the window and the marks back. Nothing is re-detected.
- **Live dialog.** Before Start, a Barnes session whose window ceiling differs from the field asks
  (`askyesno`, "Barnes Trial Ceiling"): a live session the window stops early cannot be recorded
  again. The single-video dialog has no analysis window, so nothing can disagree there.
- **Metrics: the effective ceiling.** Wherever the two still differ, the metrics use
  `min(max_trial_s, window ceiling)` — for the censoring of the encounter and the entry, the trial
  end and the trial span — and warn (`barnes.window_ceiling_mismatch`, translated) naming both
  values and the one used. A window that stops sooner stopped watching the rat there; a window that
  runs longer is cut at `max_trial_s`. In §6, `max_trial_s` means this effective ceiling.

### 3.3 `BarnesVideoInputs` — `video_entry["protocol_inputs"]["barnes"]`

`{"trial_type": "training" | "probe" | None, "strategy_override": "direct" | "serial" | "random" |
None}`, read with `parse_barnes_video_inputs(raw)`. `None`/absent = undeclared: the trial type
falls back to `BarnesParams.default_trial_type`, the strategy is the automatic one. Written by the
arena assistant (trial type) and the report UI (strategy override) through `set_protocol_input`.

Since metrics v2 the trial type no longer gates the first-hole metrics (they are computed in every
trial, §6). It still decides whether the entry applies (`not_applicable` in a probe) and which
aggregate a trial feeds: training trials make the learning curves and the strategy distribution,
probes the probe comparison.

### 3.4 Layout cache — `ZoneData.metadata["barnes_layout"]`

`BarnesLayout.to_metadata()` / `BarnesLayout.from_metadata(raw) -> BarnesLayout | None` (invalid →
`None`, logged). It is lost by the `2_AreasOfInterest` parquet, ROI templates and `apply_template`,
so nothing may REQUIRE it: the metrics rebuild the layout from names + polygons.

```json
{
  "schema": 1,
  "n_holes": 18,
  "target_abs_index": 3,
  "source": "snapped",
  "table": {"center_px": [320.0, 214.0], "semi_axes_px": [238.0, 212.0], "angle_deg": 0.0},
  "ring":  {"center_px": [320.0, 214.0], "semi_axes_px": [200.0, 180.0], "angle_deg": 0.0},
  "holes": [
    {"offset": -3, "abs_index": 0, "center_px": [520.0, 214.0], "radius_px": 14.0,
     "snapped": true, "residual_px": 1.5}
  ]
}
```

`holes` has exactly `n_holes` entries sorted by `abs_index` (0 = the assistant's chosen origin,
clockwise); each `offset` must equal `circular_offset(abs_index, target_abs_index, n_holes)`;
`source ∈ {auto, click, snapped, reconstructed}`; ellipses use OpenCV's `fitEllipse` convention.

## 4. Front `barnes-arena` — what it must write

- Visible only when `resolve_experiment_profile(project_data).protocol is ProtocolId.BARNES`. Do
  not compare against `get_protocol(...).zone_assistant` (the spec is registered by another front).
- Writes, for the current video: the arena polygon (`set_main_arena_polygon`), then every name of
  `expected_roi_names(n_holes)` in that order (`add_roi_polygon`), replacing existing Barnes ROIs
  (names that `parse_barnes_roi_name` recognises) and keeping the user's other ROIs; the layout
  cache under `metadata["barnes_layout"]`; the trial type with
  `set_protocol_input(entry, ProtocolId.BARNES, "trial_type", ...)`; then saves the project.
- Clicks go through `CanvasManager._canvas_to_video`; coordinates are raw pixels of the frame shown
  (video or live camera snapshot).
- Pure geometry in `core/detection/barnes_geometry.py` (no Tk), testable on synthetic images.

## 5. Front `barnes-entry` — conditions engine

All in `core/conditions/` plus the two observation builders; one evaluator (ADR-011).

- **`FrameObservation`** gains two fields with defaults (existing constructors keep working):
  - `subject_area_px: float | None = None` — area (px²) of the subject bbox chosen for this frame;
    `None` when no subject detection.
  - `subject_cover: Mapping[str, float] = {}` — for each ROI with non-zero overlap,
    `area(bbox ∩ roi) / area(bbox)` in `(0, 1]`; a missing name means `0.0`.
- **`core/conditions/subject_geometry.py`** (no `analysis/` import: core must not depend on it):

  ```python
  @dataclass(frozen=True, slots=True)
  class SubjectGeometry:
      area_px: float | None
      cover: Mapping[str, float]

  def pick_subject_bbox(
      boxes: Sequence[tuple[float, float, float, float, float]],  # x1, y1, x2, y2, confidence
  ) -> tuple[float, float, float, float] | None: ...  # highest confidence; tie -> larger area

  def observe_subject(
      bbox: tuple[float, float, float, float] | None,
      rois: Sequence[tuple[str, BaseGeometry]],  # (name, shapely geometry), same space as bbox
  ) -> SubjectGeometry: ...
  ```

  Used by BOTH `analysis/window_observations.build_window_observations` and
  `core/recording/condition_runtime.py`, from the same detection that sets `subject_rois`.
- **Level nodes** (`model.py`, compiled in `evaluator._compile_level`):

  | Node (`kind`) | Params | True when |
  |---|---|---|
  | `SubjectOverRoi` (`subject_over_roi`) | `roi: str`, `min_cover: float = 0.5` (0, 1] | `subject_cover.get(roi, 0) >= min_cover` |
  | `SubjectVisibleFraction` (`subject_visible_fraction`) | `max_fraction: float` (0, 1), `min_reference_frames: int = 10` | START has fired, `subject_area_px` is not `None`, at least `min_reference_frames` detected frames since START precede this one, and `subject_area_px <= max_fraction * median(areas of those frames)` (running median, `_RunningMedian`; the current frame joins the reference AFTER the test) |
  | `LastSeenIn` (`last_seen_in`) | `roi: str`, `min_cover: float = 0.5` | `subject_area_px is None` on this frame AND the last frame with a detection had `subject_cover.get(roi, 0) >= min_cover` |

- **Trigger node `BurrowEntry`** (`kind="burrow_entry"`): `roi="toca"`, `min_cover=0.3`,
  `max_visible_fraction=0.5`, `hold=Hold(seconds=0.3)`, `absent_s=3.0`,
  `min_reference_frames=10`, `max_gap_s=None`. Fires on the first of
  `Persist(AllOfLevel(SubjectOverRoi(roi, min_cover), SubjectVisibleFraction(max_visible_fraction,
  min_reference_frames)), hold)` and `Persist(LastSeenIn(roi, min_cover), Hold(seconds=absent_s))`,
  back-dated to the first frame of that run, with reason **`burrow_entry`**
  (`contract.STOP_REASON_BURROW_ENTRY`, added to `WindowReason`). It is refused inside START.
  The defaults of (a) were 0.5 / 0.35 / 0.5 s until the S8b calibration against the lab's
  sheet (VALIDATION §7.6), which missed the entry in 21 of 29 trials with them. A stored
  window keeps the values it was saved with: the defaults reach a window only when it is
  built (new project, template, the editor's "Barnes maze preset" button).
- **Preset v2** in `core/conditions/presets.py` (keyword arguments, NOT `BarnesParams`:
  `contract.py` imports `presets.py`, so the reverse import would be circular):

  ```python
  def barnes_maze_preset_v2(
      *, k_frames: int = 5, max_s: float = 240.0, burrow_roi: str = BARNES_BURROW_ROI,
      entry_min_cover: float = 0.3, entry_max_visible_fraction: float = 0.5,
      entry_hold_s: float = 0.3, entry_absent_s: float = 3.0,
      entry_min_reference_frames: int = 10,
  ) -> WindowSpec
  ```

  START identical to v1; STOP `FirstOf(EndOfStream(), BurrowEntry(...), Delay(after="start",
  seconds=max_s))` (in this order). `barnes_maze_preset` (v1) stays as is; existing specs keep
  their hash. The editor renders, edits and round-trips the new nodes, and offers "update to v2"
  explicitly for a Barnes project whose window is the v1 preset.

## 6. Front `barnes-metrics` — semantics of the Barnes metrics

Files: `analysis/protocols/barnes/{layout,visits,metrics,strategy,spec}.py`, plus the
registration of `BARNES_SPEC` in `registry._builtin_specs()`.

- **Spec:** `protocol=BARNES`, `display_name=lambda: _("Barnes maze")`, `compute_metrics`,
  `tidy_columns=lambda raw: barnes_tidy_columns(parse_barnes_params(raw)[0].n_holes)`,
  `suppressed_report_sections={THIGMOTAXIS, GEOTAXIS}`, `zone_assistant=ASSISTANT_ID`,
  `window_preset=None` until `barnes-entry` is merged; the hub then asks this front to wire it to
  `barnes_maze_preset_v2` with `BarnesParams` mapped to its keyword arguments.
- **Inputs:** `parse_barnes_params(profile.protocol_params)`,
  `parse_barnes_video_inputs(context.inputs)`; their warnings go to `context.warnings`.
  `trial_type = inputs.trial_type or params.default_trial_type`.
- **Unavailable cases** (in this order): no ROIs → `no_rois`; layout not rebuildable (missing
  `toca` or any decoy name of `expected_roi_names(n_holes)`, warning names the missing ones) →
  `layout_unresolved`; `count_subjects(trajectory) > 1` → `multi_animal`; nothing to measure
  (empty trajectory, or empty window) → `no_trajectory`. `quadrante_alvo` is optional: without it
  the quadrant metrics are `None` with a warning. Multi-aquarium runs never reach this code: the
  hook answers `multi_aquarium` itself (§2.1).
- **Layout rebuild:** hole centres = ROI polygon centroids; ring ellipse = `cv2.fitEllipse` of the
  hole centres; centre disk = the ring ellipse scaled by `center_radius_ratio` about its centre.
  The hole count used to parse the names, compute offsets and distances is the EFFECTIVE count
  `infer_n_holes(roi_names)` (§3.2 note); a Barnes name drawn more than once: the first ROI in
  stored order is used, with a warning.
- **t0** (`t_start_s`, absolute on the `timestamp` clock): `window.start.t_s` when the window
  started (`start_source="window"`); else the first trajectory timestamp
  (`start_source="recording"`) plus a warning. **Trial end** = `min(window stop t_s or last
  timestamp, t0 + max_trial_s)`: the interval visits, errors and the strategy are counted in.
- **Trial span** (metrics v2, the lab sheet's trial): the lab's end is the ENTRY when it was
  measured; otherwise the ceiling, capped by the end of the recording —
  `max(min(t0 + max_trial_s, last detection), trial end)`, so it is never shorter than the trial
  and never empty. **The span never runs past the window STOP** (ADR-011: the report's ROI analyser
  is cut there by `restrict_to_window`): span end = `min(lab's end, window.stop.t_s)`. A STOP before
  the lab's end (a v1 window stopping on the first touch, a window shorter than the ceiling) is
  warned (`barnes.span_cut_by_window`, translated): target + outside quadrant time is then not the
  lab's measure. `trial_span_s` = span end − t0. The trial distance, the target-quadrant time, the
  outside time and the undetected time are measured over it.
- **Visits:** per hole, from the subject bbox per processed frame: cover = `area(bbox ∩ hole ROI)
  / area(hole ROI)`. A visit opens after `visit_enter_frames` consecutive frames with cover ≥
  `visit_min_cover` and closes after `visit_exit_frames` consecutive frames below it, both
  back-dated; a frame without a detection counts as below. With `visit_max_speed_cm_s` set, a
  visit also needs one covered frame below that speed.
  **Visit rule (`visit_rule`, TASK-089 S8, #651).** The above is `bbox_cover`, the default. With
  `head_point` (`head_point.py`), a frame "covers" a hole when BOTH hold: the HEAD POINT is inside
  the hole ROI (border included), and the bbox area is ≥ `poke_min_area_fraction` × the median
  bbox area over `[t0, trial end]` (the whole recording when that span has no detection; a smaller
  subject is going DOWN a hole, an entry, not a poke). The head point is the bbox border point
  along the HEADING with the bbox normalised to a square: `(bx + half_w·ux/m, by + half_h·uy/m)`,
  `m = max(|ux|, |uy|)` — the front edge, which stays on the far short side of an elongated box
  for an oblique heading (a ray exit would slide back along the flank); the tail trails behind
  and never becomes the head. The heading is measured from an ANCHOR, the centre where it was
  last set: once the subject centre is ≥ `heading_min_displacement_fraction` × the bbox's shorter
  side away from the anchor, the heading becomes `centre − anchor` and the anchor moves there;
  closer than that it is HELD, so a rat paused at a hole keeps pointing at it and a slow creep
  still turns it once it has covered the distance. A tracking gap (missed processed frames)
  longer than `heading_window_s` drops the heading and the anchor; the reappearance point is the
  new anchor. A bbox that changes shape during a pause moves its centre by half the change: below
  the threshold the heading holds; above it the heading turns towards the side that grew (a
  forward stretch keeps it, a large sideways tail swing points it at the tail — the rule's known
  blind spot). Without a heading the head point is the bbox centre, which may miss or add
  pokes (a still rat whose body centre sits over a rim hole its head is not in counts a visit,
  from the trial start or after a gap longer than the window): the share of the span's detections judged that way is `head_point_fallback_fraction`
  (`protocol_metrics`, tidy `barnes_head_point_fallback_fraction`; `null` under `bbox_cover`),
  and a share above 20 % (`head_point.FALLBACK_WARN_FRACTION`) adds a translated warning.
  Debounce, slowdown filter (same `visit_max_speed_cm_s`),
  unmeasured candidates and `HoleVisit` are shared: metrics, strategy and reports never depend on
  the rule; `visit_rule` is recorded in `protocol_metrics` and the tidy `barnes_visit_rule`. Both
  rules are OFFLINE only: the live analysis window never evaluates visits. The default switches
  only if the calibration against the lab's sheet shows `head_point` is better
  (`VALIDATION.md` §7).
  A visit already open at t0 starts at t0
  (`visits_in_trial`); the metrics recognise it (the same ROI has a detected visit that began
  before t0 and had not ended by t0) and never take a latency from it (see Encounter and First
  hole).
  Only visits that start in `[t0, trial end)` count. A frame gap counts
  `round(Δframe / median Δframe) − 1` processed frames without detection. With
  `visit_max_speed_cm_s` set, a candidate with no measurable speed on any covered frame is dropped
  and counted in a warning.
- **Encounter:** first visit to `toca` (`encounter_source="visit"`). `encounter_latency_s` = its
  start − t0. **Never after the entry (B11, metrics v2):** without a detected visit, a measured
  entry IS the encounter (`encounter_source="entry"`, same latency, not censored, warning
  `barnes.encounter_from_entry`, translated): the window closed on the entry while the nose poke
  went undetected, and the rat cannot enter without finding the hole. Neither → `max_trial_s`,
  `encounter_censored=True`, `encounter_source="censored"`. An encounter taken from the entry
  counts as a visit to the target for the first-hole metrics and the strategy search, but is
  never added to `visit_sequence` or `visits_by_distance` (no visit was detected).
  **Target already under way at t0:** the encounter happened but was not measured —
  `encounter_latency_s` and `primary_path_length_cm` are `None` (never 0), `encounter_censored`
  is `False`, with the warning `barnes.first_visit_open_at_start` (translated).
- **Entry** (training only; never re-detected in the metrics, ADR-011):
  - `window.stop.reason == "burrow_entry"` → `entry_latency_s = stop.t_s - t0`,
    `entry_censored=False`, `entry_source="window"`, unless `stop.t_s − t0` exceeds
    `max_trial_s`: then `max_trial_s`, `True`, `"censored"` (an entry exactly at the ceiling is
    still measured);
  - else, **entry at a recording cut** (metrics v3, `BarnesParams.entry_at_cut`, default on;
    VALIDATION.md §7.7): the spec has a `burrow_entry` node; `stop.reason == "end_of_stream"`
    before `t0 + max_trial_s`; the rat was last seen less than `entry_absent_s` before that end;
    and at that last detection its centre is within `entry_cut_max_distance` (2.0) HOLE radii of
    the `toca` centre (median equal-area radius of the hole ROIs). Then the entry is dated at the
    start of the rat's final stay within that distance, where a gap longer than the visit gap
    breaks the stay. A stay that began at the trial's first detection has no arrival and the trial
    stays censored. The fields are `entry_latency_s` = arrival − t0, `entry_censored=False` and
    `entry_source="recording_cut"`, with the warning `barnes.entry_from_recording_cut`
    (translated). The trial span and the visits end there, as at a window entry. The window's
    entry rule is never re-run: this reads only where the recording left the rat;
  - else, if `window.spec` contains a node of kind `burrow_entry` → `max_trial_s`,
    `entry_censored=True`, `entry_source="censored"`;
  - else → `None`, `entry_censored=None`, `entry_source="unavailable"` plus a warning;
  - probe → `None`, `None`, `"not_applicable"`.
- **Errors:** `primary_errors` = decoy visits that start before the encounter (all decoy visits of
  the trial when there is no encounter); `total_errors` = decoy visits that start before the entry
  (training with an entry) or before the trial end; `perseverative_errors` = decoy visits to a hole
  already visited earlier in the trial (subset of `total_errors`).
- **Paths:** `primary_path_length_cm` (t0 → encounter), `entry_path_length_cm` (t0 → entry,
  unchanged) and `trial_path_length_cm` (t0 → span end, metrics v2; `None` without a pixel scale),
  from the subject centre (`x_center_px`/`y_center_px`, else bbox centre) with `pixelcm_x/y`, not
  counting jumps across gaps longer than `behavioral_analyzer.gap_threshold_s` (same rule as
  `distancia_total_cm`); `None` when the event did not happen.
- **Quadrant:** `target_quadrant_time_s` =
  `roi_analyzer.get_time_spent_in_rois(t0, span_end)["quadrante_alvo"]["seconds"]` (the report's
  rule, measured over the trial SPAN); an answer longer than the span (the analyser counts a
  row's whole dt once it ends after t0, so a long gap right before START can overshoot) is capped
  at the span with a warning (`barnes.quadrant_time_exceeds_span`), never silently;
  `target_quadrant_time_pct` = that / span × 100; `outside_quadrant_time_s` = span − target
  (metrics v2), so target + outside = span as in the lab's sheet. It equals the generic ROI table
  only when window and span coincide.
- **Undetected time** (`trial_span_undetected_s`, round 1 of the S6 review): the seconds of the
  span with no detection of the rat — the steps between consecutive detections, and from t0 to
  the first and from the last to the span end, that are longer than
  `behavioral_analyzer.gap_threshold_s` (the rule that keeps a step out of the path). They are
  INCLUDED in `outside_quadrant_time_s`; this column says how much of "outside" is "not seen".
- **Sequence and histogram:** `visit_sequence` lists every counted visit in time order with
  `VISIT_FIELDS` (times relative to t0; `t_exit_s`/`dwell_s` `None` when still open at the trial
  end); `visits_by_distance` = `{d: count}` for every `d` in `0..n/2` (all keys present, ints).
- **Strategy** (the holes up to and including the first target hole — with an encounter taken
  from the entry, the visits before it and then the target at the entry; all of the trial's visits
  without an encounter):
  - `errors_before_target` = `primary_errors`;
  - `n_transitions` = visits − 1; `adjacent_transition_fraction` = share of transitions whose
    CIRCULAR offset step `min(|a-b|, n-|a-b|)` ≤ `strategy_adjacent_max_step` (`None` with no
    transition);
  - `center_crossings` = outside → inside entries of the subject centre into the centre disk
    after t0 (leaving the start box at the centre is not a crossing);
  - **direct** if there is an encounter (from a visit or from the entry),
    `errors_before_target ≤ strategy_direct_max_errors` (2 since metrics v2) and no crossing; else **serial** if `n_transitions ≥ 1`, the adjacent fraction ≥
    `strategy_serial_min_adjacent_fraction` and crossings ≤ `strategy_serial_max_center_crossings`;
    else **random**; `None` when the trial has no visit, and `None` when the only "visit" is the
    target taken from the entry (see First hole);
  - `strategy_auto` is always the automatic result; with `inputs.strategy_override`, `strategy` is
    the override and `strategy_source="manual"`, otherwise `strategy = strategy_auto`,
    `strategy_source="auto"` (`None` when `strategy` is `None`).
- **First hole** (EVERY trial since metrics v2; 8.1 computed them in probes only, under a
  `probe_` prefix): first hole of the search → `first_hole_offset`,
  `first_hole_score = error_score(offset, probe_score_cap)` (the lab's "Score Erro (1-10)");
  `first_error_latency_s` = its start − t0 when it is a decoy, `None` when it is the target;
  `attempts_to_target` = holes up to and including the first target hole, `None` when never. All
  four are `None` when no hole was visited.
  - **First visit already under way at t0:** the hole and its score are kept (that is where the
    rat was), but `first_error_latency_s` is `None`, never 0, warned
    (`barnes.first_visit_open_at_start`). When that hole is the target, the encounter latency is
    `None` too (see Encounter).
  - **Only the entry, no hole visit detected** (`encounter_source="entry"` and the search is that
    synthetic target alone): `first_hole_offset`, `first_hole_score`, `first_error_latency_s`,
    `attempts_to_target` and `strategy_auto` are `None`, warned
    (`barnes.no_hole_visit_detected`, translated): a "perfect run" there would be a detection
    failure. The encounter := entry still holds; a manual `strategy_override` still applies.
    The individual report says the strategy was "Not measured (no hole visit was detected, only
    the burrow entry)", never "no hole was visited", and a manual correction's automatic result
    reads "not measured".
- **Version:** `version = METRICS_VERSION = 3` (3: the entry at a recording cut; 2: TASK-089 S6).
  Readers of older summaries map the 8.1 tidy names
  with `contract.LEGACY_TIDY_COLUMNS` (a v1 value only fills a cell the v2 column leaves empty)
  and say so: `barnes_aggregates.metrics_version_note()` feeds the Word paragraph, the
  `barnes_notes` sheet and the unified-report popup, and asks to regenerate the individual
  reports.

## 7. `report["protocol_metrics"]` for Barnes (status `ok`)

Keys in order: `contract.METRICS_KEYS` (37 keys, metrics v2; `visit_rule` and
`head_point_fallback_fraction` appended last by TASK-089 S8, no version bump: they change no
value); visit entries:
`contract.VISIT_FIELDS`.

```json
{
  "status": "ok", "protocol": "barnes", "version": 2, "reason": null,
  "trial_type": "training", "n_holes": 18, "t_start_s": 12.4, "start_source": "window",
  "encounter_latency_s": 38.1, "encounter_censored": false, "encounter_source": "visit",
  "entry_latency_s": 41.7, "entry_censored": false, "entry_source": "window",
  "trial_span_s": 41.7,
  "primary_errors": 2, "total_errors": 3, "perseverative_errors": 1,
  "primary_path_length_cm": 412.0, "entry_path_length_cm": 430.5,
  "trial_path_length_cm": 430.5,
  "target_quadrant_time_s": 11.2, "target_quadrant_time_pct": 26.9,
  "outside_quadrant_time_s": 30.5, "trial_span_undetected_s": 0.8,
  "visits_by_distance": {"0": 1, "1": 1, "2": 1, "3": 1, "4": 0, "5": 0, "6": 0,
                         "7": 0, "8": 0, "9": 0, "10": 0},
  "visit_sequence": [
    {"order": 1, "roi": "buraco_+03", "offset": 3, "distance": 3, "t_enter_s": 20.0,
     "t_exit_s": 21.2, "dwell_s": 1.2, "is_target": false, "is_perseverative": false,
     "before_encounter": true}
  ],
  "strategy": "serial", "strategy_source": "auto", "strategy_auto": "serial",
  "strategy_features": {"errors_before_target": 2, "center_crossings": 0,
                        "adjacent_transition_fraction": 1.0, "n_transitions": 2},
  "first_hole_offset": 3, "first_hole_score": 4,
  "first_error_latency_s": 20.0, "attempts_to_target": 3,
  "visit_rule": "bbox_cover", "head_point_fallback_fraction": null
}
```

**`visits_by_distance` key forms.** In memory (the report dict the hook returns, which every
reporter receives) the keys are `int` (`0` … `n/2`). After a JSON round-trip (any report, artefact
or manifest serialised with `json`) they are `str` (`"0"` … `"10"`), as shown above. A consumer
resolving `tidy_column_source(column)` (`visits_by_distance.7`) MUST accept both: look the last
segment up as `int(segment)` first, then as the string `segment`, and treat a missing key as
`0` visits only when `status == "ok"` (otherwise the value is empty). No other metrics key is
int-keyed.

## 8. Front `barnes-reports` — outputs

- **Tidy:** when `profile.protocol is BARNES`, append `spec.tidy_columns(profile.protocol_params)`
  AFTER the `window_*` columns. Values: `tidy_column_source(column)` gives the dotted path into
  `report["protocol_metrics"]` (`strategy_features.center_crossings`, `visits_by_distance.7`).
  When `status != "ok"`, only `barnes_status` (and `barnes_trial_type` / `barnes_metrics_version`
  when the metrics carry them) are filled.
  Generic projects get no `barnes_*` column.
- **Excel:** sheet `barnes_visits` (`EXCEL_VISITS_SHEET`) with `EXCEL_VISIT_COLUMNS`, one row per
  `visit_sequence` entry; written only for Barnes, even when empty (header only).
- **Word:** a Barnes section after "Metrics Summary"; sections in
  `spec.suppressed_report_sections` are omitted.
- **Partial / unified:** learning curves (group × day, mean ± SEM of latencies and errors),
  strategy distribution, probe comparison; censored latencies stated as such. What `n` counts
  (`analysis/reporters/barnes_aggregates.py`):
  - **Learning curves** (`barnes_learning_curves`, `barnes_trial_curves`): `n` = ANIMALS (the mean
    and SEM are over per-animal means), `n_trials` = trials with a value, `n_censored` = those
    censored at the ceiling, `n_from_entry` = those whose encounter was taken from the entry (the
    Word cell says "[encounter from the entry: k/n]"). A row without group or subject is its own
    animal (noted). `barnes_trial_curves` cells are keyed by the NORMALISED day
    (`trial_policy.day_key`), so two spellings of one day are one session; a row without a trial
    number is left out of it and kept in the curves by day (noted).
  - **Strategy** (`barnes_strategy`): a strategy belongs to a TRIAL, so this is the one table of
    trials. Columns `group, day, strategy, n_strategy_trials, n_trials, n_animals, fraction`:
    `n_strategy_trials` = trials of that strategy (8.1 called it `n`), `n_trials` = trials with a
    strategy in the block, the denominator of `fraction` (its 8.1 meaning, which 8.1 scripts
    divide by), `n_animals` = animals the block's trials come from. The figure labels both
    ("trials: k / animals: m").
  - **Probe** (`barnes_probe`): `n` = animals.
  - **Notes** (`aggregate_notes`): `identity`, `untrialed` and `metrics_version`, in the
    `barnes_notes` sheet and the Word section. The version-1 note names every metric whose v1
    value differs or is missing (the distance to the encounter included: v1 left it empty when the
    poke was not detected) and names the videos by group / day / subject / trial (the
    experiment id only without an identity). `barnes_metrics_version` is a label, never a trial
    level of the block report.
  - **Failure degrades:** the Barnes note, sheets and Word section are guarded; a failure leaves a
    translated "Barnes section unavailable" line (a `barnes_notes` row with topic `unavailable`, a
    paragraph, the popup) and the generic exports are still written.
- **Strategy correction UI:** writes `strategy_override` through `set_protocol_input`, saves the
  project, and the next report regenerates with `strategy_source="manual"`.

## 9. Front `exp-profile` — persistence and UI

- Discovery step and `BehavioralConfigWidget` produce `animal_model`, `protocol` and (for Barnes)
  `protocol_params.barnes` inside the `behavioral_analysis` dict they already return;
  `BehavioralAnalysisData` (`ui/wizard/models.py`) gets them as real fields.
  `project_lifecycle_manager._persist_project_data` already copies that dict into
  `project_data["behavioral_config"]`.
- Choosing Barnes: animal model locked to rodent, perspective `top_down`,
  `analysis_interval_frames = 1`, the window preset from `get_protocol(BARNES).window_preset`
  when it is not `None` (the spec is registered by `barnes-metrics`; handle `None`), and the
  Calibration step shows one "Table diameter (cm)" field that writes `aquarium_width_cm`,
  `aquarium_height_cm` and `protocol_params.barnes.table_diameter_cm` with the same value.
- Live ad-hoc dialog: there is no video entry, so a Barnes trial type is set as the session's
  default, `protocol_params.barnes.default_trial_type`, inside the `behavioral_analysis` dict the
  dialog already returns (§2.4: the session params are not a source of protocol inputs).
- Built-in template `resources/wizard_templates/barnes_maze.json`.
- Per-animal defaults (speed ceiling, freezing, thigmotaxis) in `analysis/behavioral_policy.py`;
  `zebrafish` keeps today's numbers.

## 10. Shared artefacts (supersedes the plan's i18n rule)

- **i18n.** `tests/i18n/test_pot_in_sync.py` fails on any `_()` msgid missing from the committed
  `.pot`, and `test_pairs_not_orphaned.py` on any pair whose msgid is missing from the `.po`, so a
  front MUST add its own catalogue entries. Do it by hand, never with
  `scripts/update_translations.py` (it reflows ~2600 unrelated lines):
  1. append the entries at the END of `locales/zebtrack.pot` (or `locales/reporter.pot` for
     strings under `analysis/reporters/`);
  2. insert the translated entries just BEFORE the first obsolete `#~` entry of
     `locales/pt_BR/LC_MESSAGES/zebtrack.po` (`reporter.po`: at the end);
  3. record the pairs in `locales/_pairs/barnes-<session>.json`;
  4. `python scripts/compile_translations.py`.

  Two fronts appending at the same spot conflict at merge; the hub keeps both blocks and
  recompiles the `.mo` (binary: never merge it, recompile).
- **Mutation catalogue.** Append your blocks at the end of `scripts/mutation_catalog.yaml` under a
  `# --- Barnes v8.1 <session> ---` comment. Run
  `python scripts/mutation_check.py --changed-since claude/barnes-maze-arena-automation-68f138
  --jobs 2`. An edit next to an OLD block's `find` text makes that block report "found 0" (it
  shows as a survivor): update that block's `find`/`replace` to the new text, never delete it.
- **Dead-code guard.** `tests/quality/test_no_dead_code.py` runs vulture over `src/` (tests do not
  count as callers). The stage-0 contract published ahead of its callers sits in the
  `[contract-ahead]` section of `tests/quality/vulture_whitelist.txt` (temporary exception
  accepted by the user on 2026-11-19). Each stage-1 front deletes its own `[contract-ahead]`
  lines **in the same commit that first calls them from production code** (the guard reports
  them as stale from that commit on). The section must be **empty before the final PR to
  `main`**; the hub checks it at stage 4. A new definition of yours that only tests use fails the
  guard: call it from production code or delete it; never add an entry without asking the hub.
- **Hub only:** `CHANGELOG.md`, `docs/testing/TEST_MAP.md`, `docs/testing/COVERAGE_BASELINE.md`,
  `.copilot-impact-map.yaml`, `docs/reference/system_integration.md`, `docs/wiki/`,
  `docs/tasks/active/ROLLING_TASK_LOG.md`, this file. List what you need there in your report.
- **Persistence tokens** never translated: everything in sections 1, 2.4, 3 and 7. Barnes ROI names
  contain no accent, so the i18n scanner does not flag them; do not add them to
  `scripts/i18n_allowlist.txt` unless the scanner does.
