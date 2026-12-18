# TASK-089 — Contracts: the Trial dimension, configurable aggregation, Barnes metrics v2

Written in stage S0 (2026-12-14) and owned by the hub from then on: a stage that needs a change
here stops, reports it and waits. Decision record:
[`ADR-015`](../ADR-015-trial-dimension.md). Call sites: [`INVENTORY.md`](INVENTORY.md). Plan:
[`PLAN.md`](PLAN.md).

**The rule above every other one: a project that declares no trials produces byte-identical
output to today's.** The characterisation net (§11) is how that is checked; a difference on a
no-trial golden blocks the merge. The only golden that changes on purpose is
`barnes_project.json`, in S6. The goldens are the ones at the end of S0 (`fb0c5f19`), which
already include the S0 fixes of the existing bugs (INVENTORY §9).

## 1. Vocabulary

| Concept | Code (English) | Persisted token (never translated) | Displayed (pt_BR) |
|---|---|---|---|
| One recording session of a subject on a day | trial | `trial` (key), `Tentativa_` (folder prefix) | "Tentativa" |
| How many trials per subject per day (live) | trials per day | `trials_per_day` | "Tentativas por dia" |
| Filename pattern that yields the trial (pre-recorded) | trial pattern | `trial_pattern` | "Padrão de tentativa" |
| Report aggregation choices | report aggregation | `report_aggregation` | "Agregação dos relatórios" |

The Barnes "attempts to the target" metric (§6) is a different thing (holes visited before the
target, within ONE trial). Its pt_BR label is "Buracos até o alvo" (decided in S0, Q3,
`01505484`), never "Tentativa"; its key stays `attempts_to_target`.

A trial is a property of the **video** (of the recording session), not of the aquarium: in a
multi-aquarium video every aquarium has the same trial number.

## 2. `core/services/trial_policy.py` — the only reader and writer (S1 implements)

### 2.1 Where the trial lives

- On a video entry: `entry["metadata"]["trial"]`, mirrored at `entry["trial"]`, exactly like
  `group` / `day` / `subject` today (the enrichment writes both; readers take `metadata` first).
- Type: `int >= 1`. Stored as a JSON integer, never `"1"` or `"Tentativa_1"`.
- **Absent = undeclared.** An entry with no `trial` key has no trial. `1` is a declared value and
  is only ever written when the project has trials enabled. A no-trial project never gets the
  key, not even with `None`.
- Project keys:
  - `project_data["trials_per_day"]`: `int >= 1`, live projects. Written at the **top level**,
    next to `num_groups`, `experiment_days`, `subjects_per_group`, `group_names` (the plan's
    `experimental_design.trials_per_day` is the WIZARD field
    `ExperimentalDesignData.trials_per_day`; `project_data` has no `experimental_design` dict).
    Absent or `1` = no trials.
  - `project_data["_wizard_metadata"]["custom_regex_patterns"]["trial_pattern"]`: pre-recorded,
    next to `group_pattern` / `day_pattern` / `subject_pattern`. Absent, `None` or `""` = no
    trials.

### 2.2 Public API

```python
TRIAL_KEY: Final = "trial"
TRIALS_PER_DAY_KEY: Final = "trials_per_day"
TRIAL_PATTERN_KEY: Final = "trial_pattern"
TRIAL_COLUMN: Final = "trial"          # column name in summaries and the unified report
TRIAL_DIR_PREFIX: Final = "Tentativa_"  # persistence token (scripts/i18n_allowlist.txt)

def trials_enabled(project_data: Mapping[str, Any] | None) -> bool:
    """True iff trials_per_day > 1 OR a non-empty trial_pattern is stored. None -> False."""

def trials_per_day(project_data: Mapping[str, Any] | None) -> int | None:
    """The declared count (>= 2), else None. Corrupt values degrade to None with a warning."""

def trial_pattern(project_data: Mapping[str, Any] | None) -> str | None: ...

def parse_trial(value: object) -> int | None:
    """1, "1", "01", 1.0, "T1", "Trial 1", "Tentativa_1", "tentativa 01" -> 1.
    bool, 0, negatives, non-integers (1.5) and unparseable text -> None (never raises)."""

def extract_trial(path: str | os.PathLike[str], pattern: str) -> int | None:
    """parse_trial(pattern_match.search_value(pattern, str(path))) — the SAME rule as the
    other three patterns (full path, case-insensitive, first participating group)."""

def trial_of_entry(entry: Mapping[str, Any] | None) -> int | None:
    """The STORED trial (metadata first, then top level), parsed; None = undeclared."""

def set_trial(entry: MutableMapping[str, Any], trial: int | None) -> None:
    """Write both places; None removes both keys. ValueError on an invalid trial."""

def resolve_entry_trial(
    entry: Mapping[str, Any] | None,
    project_data: Mapping[str, Any] | None,
    *,
    explicit: int | None = None,
) -> int | None:
    """The trial to USE. Precedence: explicit > stored > pattern on entry["path"] > 1.
    Returns None whenever trials_enabled(project_data) is False, whatever is stored.
    Pure: never writes (read-only migration, §2.4)."""

def trial_dirname(trial: int) -> str:            # 3 -> "Tentativa_3"
def parse_trial_dirname(name: str) -> int | None:  # "^Tentativa_0*(\d+)$"; "Tentativa_03" -> 3

def next_trial(done: Iterable[int], trials_per_day: int | None) -> int | None:
    """Smallest of 1..trials_per_day not in done; None when the cell is complete
    or trials are off. A suggestion only: recording an explicit trial is always allowed."""

def duplicate_cells(
    entries: Iterable[Mapping[str, Any]], project_data: Mapping[str, Any] | None
) -> dict[tuple[str, str, str, int], list[str]]:
    """(group, day, subject, trial) -> paths, for cells holding more than one video.
    Day normalised with session_duration_resolver.normalize_day. Empty when trials are off."""
```

Errors: invalid input to `set_trial` raises `ValueError` (developer-facing, English, no `_()`).
Everything that reads project or entry data **degrades** (returns `None` and logs
`trial_policy.<what>.invalid` at warning level), like `session_duration_resolver`.

### 2.3 Precedence and defaults

1. **Explicit**: the live start argument (§4.1), or a trial the user typed in the wizard preview
   (S2).
2. **Stored**: what the enrichment wrote (`entry["metadata"]["trial"]`).
3. **Pattern**: `extract_trial(entry["path"], trial_pattern)`, computed in memory for an entry
   enriched before the pattern existed.
4. **Default `1`**, only when trials are enabled. The wizard (S2) and the project views (S4)
   list the entries that fell to the default (they are not "detected") and the cells that
   `duplicate_cells()` reports; the app warns, never renumbers.

### 2.4 Read-only migration

Opening a project never writes a trial. `resolve_entry_trial` is pure; nothing calls `set_trial`
on open or on save. A project saved by 8.1 and opened and saved again by 8.2 without the user
touching trials has a byte-identical `project_config.json` apart from fields that already change
on every save today (`last_modified` and the like). Guarded by the legacy golden (§11).

### 2.5 Patterns

- The fourth field rides on the existing rule: `pattern_match.search_value(pattern, full_path)`.
  The pattern is searched on the **full path**, so it must anchor on the extension, not the end
  of the string: the lab's `GC1-1.mp4` needs **`-(\d+)\.\w+$`**; the plan's `-(\d+)$` never
  matches a path ending in `.mp4`. S2's dialog previews the extracted trial per file, which is
  how a user sees this; its placeholder/example uses the extension-anchored form.
- `MultiAquariumData.build_combined_regex_pattern(group_pattern, day_pattern, subject_pattern,
  trial_pattern=None)`: a keyword-only 4th field joined like the others with a named group
  `trial`. With `trial_pattern=None` the output is **identical** to today's for every input
  (pinned in `design_rules.json`). `extract_metadata` returns `trial` only when the named group
  took part.
- `derive_processing_metadata` reads the pattern via `trial_policy.trial_pattern()`, never from
  the dict.

### 2.6 Single-source guard (S1 adds it to `tests/quality/test_single_source_rules.py`)

Same pattern as the experiment-profile rule (`reads_key` detector, home file excluded, empty
allowlist):

```python
TRIAL_HOME = "src/zebtrack/core/services/trial_policy.py"
TRIAL_KEYS = frozenset({"trial", "trials_per_day", "trial_pattern"})
ALLOWED_TRIAL_READS: dict[str, tuple[int, str]] = {}

AGGREGATION_HOME = "src/zebtrack/analysis/aggregation_policy.py"
AGGREGATION_KEYS = frozenset({"report_aggregation"})
ALLOWED_AGGREGATION_READS: dict[str, tuple[int, str]] = {}
```

A literal read (`x["trial"]`, `x.get("trial")`, `.pop`, `.setdefault`) anywhere in `src/` outside
the home fails. DataFrame columns are read through `trial_policy.TRIAL_COLUMN`, which also keeps
the column name in one place. Both rules join the `allowlists_have_no_stale_entries` /
`every_allowance_states_its_reason` parametrisations. Base commit `49d9fdf4` has zero reads of
these keys, so the allowlists start (and should stay) empty.

## 3. Folders and file names

Built only by `OutputRegistrationManager.resolve_results_directory` (+ the worker's
multi-aquarium rule, §3.4); `Tentativa_N` is appended **only** when
`resolve_entry_trial(...)` returns an int. Unpadded: `Tentativa_1`, `Tentativa_2` (the user's
decision and the M1 check name these folders; trials per day stay well under 10). Readers parse
with `parse_trial_dirname` (which accepts `Tentativa_01`) and sort numerically, never by string.

### 3.1 Pre-recorded project without trials — unchanged

```text
<project>/Grupo_X/Dia_YY/Sujeito_ZZ/{1_,2_,3_,3b_,3c_,7_,4_Relatorio_}<stem>...
<project>/<stem>/...                          design-less non-live project (unchanged)
```

### 3.2 Pre-recorded project with trials

```text
<project>/Grupo_GC/Dia_01/Sujeito_01/Tentativa_1/3_CoordMovimento_GC1-1.parquet
                                    /Tentativa_2/3_CoordMovimento_GC1-2.parquet
                                    /Tentativa_3/...
```

File names keep the video stem. A design-less video in a trials project keeps its per-video
folder (no design, no trial). `resolve_entry_results_dir` keeps its order (stored `results_dir` >
trajectory parent > resolver); only the resolver branch learns the trial.

### 3.3 Single video, live ad-hoc — never trials

`<video_dir>/<stem>_results/` and `live_analysis_sessions/<id>_<ts>/` are unchanged.
`trials_enabled(None)` is `False`.

### 3.4 Multi-aquarium

The trial is the video's; each aquarium's own `Sujeito_*` folder gets it:

```text
<project>/<stem>/Grupo_CTRL/Dia_01/Sujeito_1/Tentativa_2/3_CoordMovimento_<stem>_aquarium_1.parquet
```

The worker's rule (`processing_worker.py:1297-1320`) and the sequential path
(`sequential_processing_coordinator.py:240`) append `trial_dirname(trial)` when the task carries a
trial. The parallel worker's folders come from `_WorkerProcess._aquarium_output_folders`,
anchored at the video's own results folder; the sequential path uses the project's
`Grupo_X/Dia_YY/Sujeito_Z`. **S1 owns making these one rule**, and must design it against the
collisions INVENTORY B7 lists: S0 tried the project folders for the parallel mode too and
reverted it, because the aquarium design does not follow the video.

### 3.5 Live project

```text
<project>/Grupo_X/Dia_YY/Sujeito_ZZ/Tentativa_N/live_<ts>/...   with trials
<project>/Grupo_X/Dia_YY/Sujeito_ZZ/live_<ts>/...               without (unchanged)
```

The live summary sits inside the session folder in both cases
(`…/Sujeito_ZZ[/Tentativa_N]/live_<ts>/live_<ts>_summary.parquet`, from the entry's stored
`results_dir`; pinned by `live_project.json`). S5 corrected this line, which said "one level
above". `experiment_id` becomes `day{d}_{g}_{s}_t{n}` with trials; unchanged without.

### 3.6 Completed sessions

`MetadataManager.get_completed_sessions()` keeps its signature and its 3-tuples. With trials a
cell `(day, group, subject)` counts as completed only when **every** trial `1..trials_per_day`
has a session. A new `get_completed_trials(project_path) -> set[tuple[int, str, str, int]]`
scans `Sujeito_*/Tentativa_*/<session>/` (S1 writes it; S4/S5 consume it).

## 4. Live

### 4.1 Both start paths take the trial

- `LiveCameraSessionCoordinator.start_live_project_session(day, group, subject, duration_s, *,
  trial: int | None = None, camera_index_override=..., ...)`: keyword-only, default `None`, so
  every current caller compiles unchanged. The pending-zone and external-trigger context dicts
  carry `"trial"` and hand it back on re-arm.
- `RecordingSessionCoordinator.start_recording`: the `details` dict gains an optional `"trial"`;
  `_schedule_recording` passes it into the session metadata next to `subject_id`.
- `external_trigger_gate.decide_external_trigger()` is untouched: the trial is data, not a
  gating condition.
- Session metadata: `metadata["trial"]` set through `set_trial`, only when trials are enabled.

### 4.2 Next-trial suggestion

The Progress grid (Day × Group × Subject × Trial) suggests `next_trial(done, trials_per_day)`
for a cell, from `get_completed_trials()`. Recording an explicit trial again is allowed (it
writes a new `live_<ts>` in the same `Tentativa_N`); the grid shows the cell's sessions.

As built by S5 (2026-12-17), `core/services/live_trial.py` is the one rule both paths apply:

- **Without trials:** `None`, no disk scan.
- **Explicit trial:** it wins. An invalid trial, or one above `trials_per_day`, is refused
  (`INVALID_TRIAL`).
- **No explicit trial:** the next trial missing from `MetadataManager.scan_completed_trials()`
  plus the trials started in this run. An entry of this run counts until its session stops.
  The suggestion is refused when:
  - every trial of the cell is recorded (`CELL_COMPLETE`);
  - an unreadable folder hides the cell (`UNREADABLE`): the cell's own folder, an ancestor or
    a descendant. Other cells are unaffected.

Every refusal publishes its own message, and the outcome is `REFUSED_SHOWN`
(`core/services/live_start_outcome`).

Re-recording a recorded trial from the overview or the legacy dialog asks first, with the
"Redo trial…" text. A trial session never falls back to an untrialed folder.
`trial_policy.set_trials_per_day` is the writer, with a limit of 10.

### 4.3 Duration and notes

A trial inherits its subject's duration and notes. `duration_override_key(day, group, subject)`
and the `experiment_notes` key space do not change and gain no trial component. No per-trial
override exists in this task.

## 5. Reports

### 5.1 The trial column

- **Only when trials are enabled.** Summaries (`<id>_summary.parquet`) and the unified report
  (`Data` sheet, `.csv`, `.parquet`) get a `trial` column; without trials no column at all, not
  even empty. Why not the empty column the plan allowed: no in-app code reads the unified
  columns back (the app only opens `latest_unified_run.json`), but the lab's R / GraphPad
  scripts and the characterisation goldens pin the column set, and the plan says "if in doubt,
  only with trials on".
- Position: right after `day` in `_unified_report_mixin._IDENTITY_LEAD`, the order the table
  has led with since S0 (`group_id, subject, day, experiment_id, aquarium_id,
  is_multi_aquarium`; INVENTORY B12).
- Display name: through the existing display mapping, like `subject` (English "Trial", pt_BR
  "Tentativa").
- `Descriptive Stats` already excludes identity columns in every project since S0
  (`_NON_METRIC_COLUMNS`, INVENTORY B5); `trial` joins that set, so the no-trial sheet does not
  change.

### 5.2 `project_data["report_aggregation"]`

```json
{
  "version": 1,
  "levels": {
    "raw": true,
    "per_animal_day": true,
    "group_day_trial": true,
    "group_day": true,
    "learning_curve": true,
    "wide": true
  },
  "per_animal_statistic": "mean",
  "delta_last_first": true,
  "group_statistics": ["mean", "sd", "sem", "median", "iqr", "min", "max", "ci95", "n"],
  "ci_level": 0.95
}
```

- Every field optional; a missing field takes the default above (**everything on**). Unknown
  levels or statistics are dropped with a warning; a corrupt value degrades to the default for
  that field, never raises (same contract as `session_duration_resolver`).
- `per_animal_statistic` ∈ `mean | median | best | first | last`. `first` / `last` follow the
  trial number. `best` needs a direction per metric: `aggregation_policy.METRIC_DIRECTIONS`
  (latencies, errors, path length: lower is better; time in the target quadrant: higher;
  confirmed by the user in S0, Q2). A
  metric without a direction gets no "best" value, and a note in the `Notes` sheet says which.
- `ci95` is the t-based interval of the mean over animals (`scipy.stats.t`, already a
  dependency); with n < 2 the interval is empty.

### 5.3 `analysis/aggregation_policy.py` (S1 writes the model and the resolver; S3 the statistics)

```python
class ReportAggregation(BaseModel):  # pydantic v2, frozen, extra="forbid"
    enabled: bool                    # False whenever trials are off
    levels: frozenset[AggregationLevel]
    per_animal_statistic: AnimalStatistic
    delta_last_first: bool
    group_statistics: tuple[GroupStatistic, ...]
    ci_level: float

def resolve_report_aggregation(project_data: Mapping[str, Any] | None) -> ReportAggregation:
    """The only reader of project_data["report_aggregation"].
    enabled = trial_policy.trials_enabled(project_data)."""

def set_report_aggregation(project_data: MutableMapping[str, Any], value: ReportAggregation) -> None:
    """The only writer (the wizard, S2). Serialises without `enabled`."""

def default_report_aggregation() -> ReportAggregation: ...
```

S1 owning the model lets S2 (wizard choices) and S3 (statistics) work in parallel against a
fixed shape.

### 5.4 Levels and sheets

New sheet names only: never rename `Data`, `Descriptive Stats`, `Notes`, `por_animal` or the
`barnes_*` sheets.

| Level | Sheet of the unified `.xlsx` | Rows | n |
|---|---|---|---|
| raw | existing `Data` (+ `trial` column) | one per video/trial | — |
| per animal × day | `animal_day` | one per (group, subject, day); the chosen statistic per metric, plus `<metric>_delta_last_first` | `n_trials` |
| group × day × trial | `group_day_trial` | one per (group, day, trial) | distinct animals |
| group × day | `group_day` | one per (group, day), computed **from `animal_day`** | distinct animals |
| learning curve | `learning_curve` (+ a `.docx` figure) | one per (group, session index `D1-T1`, `D1-T2`, …) | distinct animals |
| wide | `wide_by_animal` | one per (group, subject); columns `<metric>_D<d>_T<t>` | — |

- **n = number of distinct (group, subject)**, never trials or rows. Rows whose group or
  subject is missing or `N/A` are not merged into one animal: each such row is its own animal,
  with a warning in `Notes`. (Today every multi-aquarium unified row has group and subject
  `N/A`, INVENTORY B1; until that is fixed, S3 must not collapse them.)
- Day is normalised with `session_duration_resolver.normalize_day()` before grouping (live
  writes `"Dia_1"`, pre-recorded `1`; INVENTORY B5).
- Censoring: a metric with a `<metric>_censored` / `... Censored` companion gets
  `<metric>_n_censored` at every level where it is aggregated.
- The partial (block) report applies the same levels to its block; the `.docx` gets one table
  per enabled level. Sheet names stay English snake_case tokens, never translated.

## 6. Barnes metrics v2 (S6; S8 for the visit rule)

| Change | Detail |
|---|---|
| Rename | `probe_first_hole_offset` → `first_hole_offset`, `probe_first_hole_score` → `first_hole_score`, `probe_first_error_latency_s` → `first_error_latency_s`, `probe_attempts_to_target` → `attempts_to_target`; computed in **every** trial. Updated together: `METRICS_KEYS`, `_SCALAR_TIDY_COLUMNS` (`barnes_<key>`), `barnes_section.py`, `excel_reporter`, `barnes_aggregates.PROBE_METRICS`, `data_transformer` display names, `scripts/barnes_validation.py`. "Probe" stays the declared trial type. |
| Version | `METRICS_VERSION = 2`. |
| Strategy | `strategy_direct_max_errors` default 3 → **2** (≤ 3 holes counting the target). S6 adds a fixture with exactly 3 errors: the current synthetic trials have 1 error each and do not tell 2 from 3 (proved in S0). |
| Encounter | When the encounter is missing and the entry is measured, encounter := entry, with a `barnes.encounter_from_entry` warning (encounter ≤ entry always). |
| New metrics | `trial_path_length_cm` and `outside_quadrant_time_s`, both over the TRIAL SPAN: from the start up to the burrow entry, or up to the ceiling (`max_trial_s`, capped by the end of the recording) when the rat never enters. `target_quadrant_time_s` moves to the same span, so Toca + Fora = the span. User decision 2026-12-15: this is how the lab's sheet measures "Distância" and "Tempo Quadrante (Toca/Fora)". `entry_path_length_cm` keeps its meaning (`None` when censored). |
| Score | `first_hole_score` is the lab's "Score Erro (1 - 10)" (user decision 2026-12-15): target = 1, +1 per hole away, opposite = 10. |
| Ceiling | `max_trial_s` default 240, user-editable (behavioural config widget and wizard); changing it re-applies the window preset. |
| Visit rule (S8a, as built) | `visit_rule` ∈ {`bbox_cover`, `head_point`} (default `bbox_cover` until the calibration says otherwise). `head_point` reads `heading_min_displacement_fraction` (the heading turns once the centre is that fraction of the short side away from where it was last set, held through pauses), `heading_window_s` (a gap longer than it drops the heading) and `poke_min_area_fraction`, and reuses `visit_max_speed_cm_s`. The rule used is `protocol_metrics["visit_rule"]` / `barnes_visit_rule`; the share of the trial span without a heading is `head_point_fallback_fraction` / `barnes_head_point_fallback_fraction` (None under `bbox_cover`; warning above 20 %). Offline only. |
| Tidy columns | `barnes_` + key, as today; no `barnes_probe_*` left. |
| Aggregates | `barnes_aggregates` gains the trial dimension (learning curve per session index) and n = distinct animals, consuming S3's helpers. |

Touches Barnes `CONTRACTS.md` §3.2, §3.3, §6, §7 (S6 updates that file; it is not hub-owned).
`barnes_project.json` is regenerated by S6 and only by S6.

## 7. Ownership (exclusive files per stage)

A file belongs to one stage at a time. "after X" = edit only once X is merged into the hub
branch.

| Stage | Owns |
|---|---|
| S1 | `core/services/trial_policy.py` (new), `analysis/aggregation_policy.py` (new: model + resolver + writer only), `core/project/output_registration_manager.py`, `core/project/project_workflow_service.py`, `core/project/project_manager.py` (delegators), `core/project/metadata_manager.py`, `core/video/processing_worker.py` (folder rule), `coordinators/sequential_processing_coordinator.py`, `coordinators/_video_completion_mixin.py`, `tests/quality/test_single_source_rules.py`, `scripts/i18n_allowlist.txt` (`Tentativa_` next to `Sujeito_`), the "with trials" variant of `tests/integration/test_flow_e2e_prerecorded_project.py` |
| S2 | `ui/wizard/models.py` (`MultiAquariumData` patterns), `ui/wizard/detection_step.py`, `ui/wizard/custom_regex_dialog.py`, `ui/wizard/confirmation_step.py`, `ui/wizard/templates.py` (schema v6; v5 loads unchanged), the wizard's report-aggregation choices (new widget file) |
| S3 | `analysis/reporters/trial_aggregates.py` (new), `coordinators/_unified_report_mixin.py`, `coordinators/report_generation_coordinator.py`, `analysis/reporters/project_reporter.py`, the unified/partial `.docx` sections, `analysis/data_transformer.py` (trial display name only) |
| S4 | `ui/components/validation_manager.py`, `ui/components/project_views/report_tree_builder.py`, `ui/dialogs/block_detail_dialog.py`, `ui/components/project_views/report_asset_actions.py`, `core/viewmodels/analysis_control_view_model.py` |
| S5 (after S2 for `models.py`) | `ui/wizard/models.py` (`ExperimentalDesignData` only), `ui/wizard/experimental_design_step.py`, `coordinators/live_camera_session_coordinator.py`, `coordinators/recording_session_coordinator.py`, `coordinators/live_batch_coordinator.py`, `core/recording/live_analysis_post_processor.py`, `core/recording/live_session_manager.py`, `ui/builders/project_widgets.py`, `ui/components/dialog_manager.py`, the live start-path helpers (`coordinators/live_session_ui_prep.py`, `core/viewmodels/hardware_status_view_model.py`), the "with trials" variants of the two live flow e2e tests |
| S6 (metrics: any time; aggregates, `data_transformer`, wizard: after S3 / S2) | `analysis/protocols/barnes/*` (except S8's visit rule), `analysis/reporters/barnes_section.py`, `analysis/reporters/barnes_aggregates.py`, Barnes parts of `excel_reporter.py` and `data_transformer.py`, `max_trial_s` in `ui/components/behavioral_config_widget.py` and the wizard, `docs/tasks/v8.1/barnes/CONTRACTS.md`, `tests/fixtures/characterization/barnes_project.json` |
| S7 | `scripts/barnes_validation.py`, `docs/tasks/v8.1/barnes/VALIDATION.md` |
| S8 (after S6, S7) | `analysis/protocols/barnes/visits.py` and a new head-point module, the `visit_rule` fields of `BarnesParams` |
| S1b (after S1; added by the hub 2026-12-15) | `core/project/asset_manager.py` (`remove_video_entry`, `remove_aquarium_subject_data`), `coordinators/multi_aquarium_coordinator.py` (`_relocate_multi_aquarium_folders`), and a shared helper module for the "is this file this video's own?" rule now in `sequential_processing_coordinator._own_video_trajectory` / `_foreign_aquarium_results` (the coordinator then imports it) |

Parallel windows: S2 / S3 / S4 / S1b after S1 (disjoint); S6 metrics alongside S1–S4; S7 right
after S0. `models.py` is the one shared file: S2 first, then S5.

### 7.1 Hand-offs recorded by the hub after S1 (binding on the named stage)

- **S2** calls `trial_policy.duplicate_cells(entries, project_data)` in the detection and
  confirmation steps and shows every cell holding more than one video (warn, never renumber);
  shows the videos `ProjectWorkflowService._enrich_videos_with_trials(...)` returns (pattern
  missed → default trial 1); validates the trial pattern as the user types with
  `pattern_match.compile_user_pattern` (a stored invalid pattern reads as `None`); writes
  `report_aggregation` with `aggregation_policy.set_report_aggregation`.
- **S3** names each aquarium's report with the video stem, the aquarium number and the trial when
  declared (`_build_aquarium_report_base` today writes `4_Relatorio_<group>_<subject>_Dia<N>`, so
  two videos, two aquariums of one video sharing a design, or two trials overwrite each other).
  A deliberate golden change (`multi_aquarium_project.json`), justified in the commit.
- **S4** shows `duplicate_cells` and the defaulted-trial videos in the project views; the
  progress grid reads `ProjectManager.get_completed_trials()` / `get_completed_sessions()`
  (the latter already requires every declared trial).
- **S5** must land the live `trial` argument on both start paths in the same merge that lets a
  project set `trials_per_day`: until then a live cell with `trials_per_day > 1` never completes
  (`live_camera_session_coordinator.py` passes no trial). `next_trial(done, trials_per_day)`
  suggests the next one.
- **S1b** deletes only the video's own files when a video or an aquarium's subject data is
  removed (the folder only if it ends up empty), and refuses with a warning, instead of moving,
  when `_relocate_multi_aquarium_folders` would move files into a folder that holds another
  video's results or would overwrite a same-name file.
- **User decisions on report content (2026-12-15):**
  - Two videos in the same (group, subject, day, trial) cell: the MOST RECENT one replaces the
    earlier one in every statistic; the earlier stays recorded, is marked superseded in the raw
    `Data` sheet and is listed in the Notes/`.docx`. Recency: a live session's capture timestamp,
    else the video file's modification time, ties by path. One helper in `trial_policy` (S3);
    the block report (S4) and Barnes aggregates (S6) reuse it.
  - An animal missing some trials enters the partial report and "Mark block complete", named
    in a note ("2 of 3").
  - The `Data` sheet always exists; turning the `raw` level off only drops its note.
  - Generic ROI latencies (`latency_to_<roi>_s`) have no "best" direction.
  - Wizard-detected subjects keep today's `S01` labels (`Sujeito_S01/`); changing them would
    move existing projects' folders.
  - A wizard template without trial fields is saved exactly as today (schema 5); schema 6 only
    when it carries `trial_pattern` or `report_aggregation`.
- **S5 also owns:** "Start Trial N" in the block dialog (coordinator `trial: int | None = None`,
  sent only when not None; `BlockDetailDialog._next_trial_for`); `get_completed_sessions`
  counting `Sujeito_Indefinido/` (B8 side effect, Progress grid can exceed `subjects_per_group`);
  planned vs recorded subject spelling (`"01"` vs `"1"`) in the live planned-session hierarchy.
- **Vocabulary (decided by the user, 2026-12-15): "Tentativa" everywhere in pt_BR.** Folders,
  wizard, columns and the Barnes texts say "tentativa"; `reporter.po` `msgid "Trial"` becomes
  "Tentativa" and the ~12 Barnes msgstrs that say "ensaio" are re-translated (msgstr only, no
  msgid change). S3 does it, as a catalogue-only commit; English is unchanged.

## 8. Shared artefacts

- **i18n.** As Barnes `CONTRACTS.md` §10: entries by hand at the end of
  `locales/zebtrack.pot` / `locales/reporter.pot`, translated entries before the first obsolete
  `#~` entry of the `.po`, pairs in `locales/_pairs/trials-<stage>.json`,
  `python scripts/compile_translations.py`; never `scripts/update_translations.py`. Two stages
  appending at the same spot conflict at merge; the hub keeps both blocks and recompiles the
  `.mo`.
- **Persistence tokens** never translated: `trial`, `trials_per_day`, `trial_pattern`,
  `report_aggregation` and its field values, `Tentativa_`, the new sheet names of §5.4,
  `<metric>_delta_last_first`, `<metric>_n_censored`, `<metric>_D<d>_T<t>`.
- **Mutation catalogue.** Append blocks at the end of `scripts/mutation_catalog.yaml` under a
  `# --- TASK-089 <stage> ---` comment; run
  `python scripts/mutation_check.py --changed-since claude/barnes-maze-protocol-audit-b66457`.
  An edit next to an older block's `find` text: update that block, never delete it.
- **Dead-code guard.** S1 publishes `trial_policy` / `aggregation_policy` ahead of their callers
  in S2–S5: those names go in a `[contract-ahead]` section of
  `tests/quality/vulture_whitelist.txt` (absent at `49d9fdf4`: S1 re-creates it, as the Barnes
  stage 0 did); each stage deletes its own lines in the commit that
  first calls them from production code; the section is empty before each milestone PR.
- **Hub only:** `CHANGELOG.md`, `docs/testing/TEST_MAP.md`, `docs/testing/COVERAGE_BASELINE.md`,
  `.copilot-impact-map.yaml`, `docs/reference/system_integration.md`, `docs/wiki/`, `CLAUDE.md`,
  `docs/tasks/active/ROLLING_TASK_LOG.md`, `PLAN.md`, this file, the i18n `.mo` merge, the
  characterisation net's no-trial goldens.

## 9. Flow e2e tests

The four `tests/integration/test_flow_e2e_*` stay green at every merge. "With trials" variants:
pre-recorded project (S1, extended by S3 for the report levels), live project (S5); single
video and live ad-hoc get a test that `trials_enabled` is `False` and nothing changes (S1).

## 10. What a stage reports

Besides the plan's gate: the characterisation net green with **no** golden diff (S6: only
`barnes_project.json`, with the diff justified), the hub-owned files it needs updated, and any
contract change it needs.

## 11. Characterisation net

`tests/integration/test_characterization_outputs.py` + `tests/helpers/characterization.py`,
goldens in `tests/fixtures/characterization/` (list and what each pins: INVENTORY §10).
Regenerate deliberately with

```bash
ZEBTRACK_UPDATE_CHARACTERIZATION=1 pytest tests/integration/test_characterization_outputs.py -n0
```

and justify the golden diff in the commit. Volatile values (absolute root, `YYYYMMDD_HHMMSS`
stamps, ISO datetimes, `_integrity_hash`, `created_at`, `last_modified`, …) are normalised; floats
are compared at 1e-6. Live scenarios pin structure and identity columns only (their timestamps
are a processing clock). A failure names each differing cell by its column header.
