# TASK-089 — Inventory: where the code assumes one video per (group, day, subject)

Stage S0. Lists every call site that keys, groups, counts, names or looks up results by
group/day/subject, or that assumes a subject has one video per day. For each site: what it
assumes, what breaks with 3 trials (`GC1-1`, `GC1-2`, `GC1-3` all on group GC, day 1,
subject 1), which stage owns the fix, and whether the no-trial path must stay byte-identical
(**"=" = yes, guarded by the characterisation net**).

Line numbers are those of the hub base commit `49d9fdf4`. Contracts referred to as "C§n" are
in [`CONTRACTS.md`](CONTRACTS.md). Existing bugs found along the way are listed at the end
(§9): they are reported, not fixed.

Impact analysis (`python scripts/impact_analyzer.py`) was run on the central pieces; the
dependents it reports are folded into the tables below:

| Piece | Dependents reported |
|---|---|
| `resolve_results_directory` | 16 files: `_single_video_mixin`, `_unified_report_mixin`, `_video_selection_mixin`, `live_camera_session_coordinator`, `multi_aquarium_coordinator`, `report_generation_coordinator`, `sequential_processing_coordinator`, `project_manager`, `project_service`, `zone_autoimport_policy`, `batch_configuration_service`, `video_context_factory`, `analysis_control_view_model`, `report_asset_actions`, `report_tree_builder` |
| `resolve_entry_results_dir` | `report_generation_coordinator`, `analysis_control_view_model` |
| `build_combined_regex_pattern` | `_single_video_mixin`, `multi_aquarium_coordinator`, `output_registration_manager`, `project_lifecycle_manager`, `project_workflow_service`, `detection_step`, `models` |
| `pattern_match` | `project_workflow_service`, `custom_regex_dialog`, `detection_step` |
| `duration_override_key` | `project_lifecycle_manager`, `experiment_notes`, `session_duration_resolver`, `block_detail_dialog` |
| `start_live_project_session` | `live_session_ui_prep`, `external_trigger_gate`, `session_duration_resolver`, `hardware_status_view_model`, `dialog_manager`, `block_detail_dialog` |
| `get_completed_sessions` | `metadata_manager`, `project_manager`, `project_widgets`, `dialog_manager`, `block_detail_dialog` |
| `experiment_notes` | `_unified_report_mixin`, `project_widgets`, `block_detail_dialog` |
| `barnes_aggregates` | `project_reporter`, `_unified_report_mixin`, `block_detail_dialog` |
| `validation_manager` | `analysis_widgets`, `components/__init__`, `analysis_view_controller`, `report_tree_builder`, `ui_coordinator` |

## 1. Identity and design metadata (who decides "which trial")

| # | Site | Assumption today | With 3 trials | Stage | No-trial |
|---|---|---|---|---|---|
| 1.1 | `core/project/project_workflow_service.py:1676` `_enrich_videos_with_design_metadata` (+ `_extract_group` 1574, `_extract_day` 1614, `_extract_subject` 1644) | A video gets group/day/subject from the wizard patterns, written to `entry["metadata"][k]` **and** top-level `entry[k]`. No fourth field. | `GC1-1..3` get identical metadata; nothing distinguishes them. | S1 (enrich `trial` through `trial_policy`) | = |
| 1.2 | `core/services/pattern_match.py:65` `search_value`, `:71` `finditer_values` | One rule for all patterns, searched **on the full path**, case-insensitive, first participating group. | Unchanged rule; but a trial pattern written as `-(\d+)$` (the plan's M1 example) never matches `.../GC1-1.mp4` because the path ends in `.mp4`. The pattern must be `-(\d+)\.\w+$` (C§2.4). | S1/S2 (rule unchanged; document the anchor) | = |
| 1.3 | `ui/wizard/models.py:343` `MultiAquariumData.build_combined_regex_pattern`, `:521` `extract_metadata` | Combines group/subject/day atomic patterns into one named-group regex; returns `""` for full-context patterns. Keys `group_pattern`, `day_pattern`, `subject_pattern`. | No `trial` named group; `extract_metadata` returns no trial. | S2 (4th field) | = (combined regex for 3 fields pinned in `design_rules` golden) |
| 1.4 | `core/project/output_registration_manager.py:407` / `project_manager.py:1170` `derive_processing_metadata` | Fallback derivation from `_wizard_metadata["custom_regex_patterns"]` (3 keys). | A re-derived entry loses the trial. | S1 | = |
| 1.5 | `coordinators/_single_video_mixin.py:206`, `report_generation_coordinator.py:1001` `_extract_metadata_from_config` | Single video defaults: group `single_video`, day `"1"`, subject `"1"`. | — (single video never has trials, C§3.6). | none | = |
| 1.6 | `coordinators/live_camera_session_coordinator.py:2437` | `experiment_id = f"day{day}_{group}_{subject}"`; metadata `group`, `day = f"Dia_{day}"` (2462, 2541, 2558, 2573, 2594, 2636), `subject_id`. | Every trial of a subject gets the same `experiment_id`. | S5 | = |
| 1.7 | `coordinators/recording_session_coordinator.py:220` `start_recording`, `:282`/`:303` details `day/group/cobaia`, `:665` `_schedule_recording` (`subject_id` at 709) | Legacy live start path, keyed by (day, group, cobaia). | No trial on the second start path. | S5 (both paths, C§4.1) | = |
| 1.8 | `core/services/session_duration_resolver.py:108` `duration_override_key`, `:99` `normalize_day`; `core/services/experiment_notes.py:111/132` | Keys `Dia_N\|group\|subject`, block = subject `*`. | Must **not** change: a trial inherits its subject's duration and notes (C§4.3). | none (contract: unchanged) | = |

## 2. Results folders and file names

| # | Site | Assumption today | With 3 trials | Stage | No-trial |
|---|---|---|---|---|---|
| 2.1 | `core/project/output_registration_manager.py:138` `resolve_results_directory` (+ `_format_day_component` 343, `_format_subject_component` 379, `_DESIGN_KEYS` 43) | `<project>/Grupo_X/Dia_YY/Sujeito_ZZ/` from design metadata. | All three trials resolve to the same folder; trial 2 **overwrites** trial 1's trajectory, reports and summary (`start_recording` deletes stale `3b_/3c_/7_` of the same base, but the bases differ: `GC1-1` vs `GC1-2`, so files pile up side by side and every "first `3_CoordMovimento_*`" reader picks one at random — §3). | S1 (`Tentativa_N/`, C§3) | = |
| 2.2 | `output_registration_manager.py:66` `should_use_per_video_results_dir` | Design-less non-live project → `<project>/<stem>/`. | — (no design, no trial). | none | = |
| 2.3 | `output_registration_manager.py:80` `resolve_entry_results_dir` | Stored `results_dir` > trajectory parent > resolver with entry metadata + top-level group/day/subject. | Resolver branch must pass the trial; the first two branches are already per entry. | S1 | = |
| 2.4 | `output_registration_manager.py:251` | No project → `<video_dir>/<stem>_results`. | — | none | = |
| 2.5 | `core/video/processing_worker.py:1297-1320` | Multi-aquarium: a **second folder rule** `<results_dir>/Grupo_{g}/Dia_{d}/Sujeito_{s}` with `_sanitize_component` (gives `Sujeito_1`, not `Sujeito_01`), nested under the per-video folder. | A trial must go under each aquarium's `Sujeito_*` folder; two rules to keep in step. | S1 (C§3.4) | = (pinned in `multi_aquarium_project` golden) |
| 2.6 | `coordinators/sequential_processing_coordinator.py:240-251` | Sequential multi-aquarium resolves `experiment_id=f"{id}_aq{n}"` with aquarium metadata. | Needs the trial in `aq_metadata`. | S1 | = |
| 2.7 | `coordinators/report_generation_coordinator.py:479` `_build_aquarium_report_base` | Report base `Grupo_Sujeito_DiaN` (`4_Relatorio_CTRL_1_Dia1`). | Three trials → same report name in different folders (fine once folders differ). | S1 (folder only) | = |
| 2.8 | `live_camera_session_coordinator.py:394` `_resolve_session_paths` | `resolve_results_directory(experiment_id, metadata={group, day, subject_id})` + `live_<ts>`. | Trials share `Sujeito_ZZ/`; told apart only by timestamp. | S5 (`.../Tentativa_N/live_<ts>/`) | = |
| 2.9 | `report_generation_coordinator.py:882` (multi), `:887-985` (standard) | Summary named `{exp_id}_summary.parquet` / `{exp_id}_aq{N}_summary.parquet` in the resolved folder. | Same `exp_id` stem for a repeated live subject (1.6) → same summary name. | S1/S5 | = |

## 3. Readers that take the first match

| # | Site | Assumption | With 3 trials | Stage | No-trial |
|---|---|---|---|---|---|
| 3.1 | `coordinators/live_batch_coordinator.py:268`, `:394` (`next(...)`) | First `3_CoordMovimento_*` in the folder is THE trajectory. | Picks one trial arbitrarily. | S1 (readers honour the trial) | = |
| 3.2 | `live_camera_session_coordinator.py:1562` | idem | idem | S5 | = |
| 3.3 | `sequential_processing_coordinator.py:423` (`traj_candidates[0]`) | idem | idem | S1 | = |
| 3.4 | `core/project/metadata_manager.py:488` | idem (completed-session probe) | A folder with any trial counts as done. | S4/S5 | = |
| 3.5 | `core/recording/live_analysis_post_processor.py:350` (`sorted(...)[0]`), `:636` | idem | idem | S5 | = |
| 3.6 | `core/recording/live_session_manager.py:300` | idem | idem | S5 | = |
| 3.7 | `coordinators/_unified_report_mixin.py:419` `_summary_candidate_on_disk` (also looks one level above the video dir), `:397`, `:432-437` | Summary found by `{exp_id}_summary.parquet` next to the video or one level up (live keeps it above the session folder). | With trials the "one level up" probe can match a sibling trial's summary. | S3 | = |
| 3.8 | `analysis_pipeline_runner.py:276`, `core/viewmodels/analysis_control_view_model.py:540`, `ui/.../report_asset_actions.py:425` | Summary path by `exp_id`. | As 3.7. | S3/S4 | = |
| 3.9 | `ui/dialogs/block_detail_dialog.py:402` `_find_session_folder`, `:444` `_results_dir_for_subject` | **First** entry matching the subject. | Partial report shows one trial of three. | S4 | = |

## 4. Counting animals and grouping statistics (the pseudo-replication)

| # | Site | Assumption | With 3 trials | Stage | No-trial |
|---|---|---|---|---|---|
| 4.1 | `coordinators/_unified_report_mixin.py:818` `_generate_descriptive_stats` (groupby `group_id × day` at 840; mean/std/count/min/max) | One row = one animal. | n tripled; SD/SEM of trials, not animals. Also averages `subject`/`day` themselves as metrics (§9 B5). | S3 (`aggregation_policy`, n = distinct (group, subject)) | = (the existing sheet stays as is) |
| 4.2 | `_unified_report_mixin.py:474-483` priority columns `group, subject, day, experiment_id, aquarium_id, is_multi_aquarium`, rest sorted | Fixed identity order. | Trial must be inserted after `day` (C§5.1) only when on. | S3 | = |
| 4.3 | `_unified_report_mixin.py:276` `_append_entry_summaries` (dedupe by summary path) | One summary per entry. | Already per entry: safe once paths differ. | S1 (paths) | = |
| 4.4 | `report_generation_coordinator.py:1033` `_enrich_unified_report_metadata` | Sets `group_id`, `subject`, `day`, `experiment_id`, `aquarium_id`, `is_multi_aquarium`; drops `group`. | No trial column. | S3 | = |
| 4.5 | `analysis/reporters/project_reporter.py:116` (groupby `group_id`) | Rows are animals. | Pseudo-replication in the project `.docx`. | S3 | = |
| 4.6 | `analysis/reporters/barnes_aggregates.py:181-188` `_groups`, `:210` `learning_curves`, `:247` `strategy_distribution`, `:279/289` `probe_comparison`, `:401` figure | Group × day; one row per trial is treated as one animal. | Learning curve has no trial axis; n counts trials. | S3 (aggregate levels) + S6 (Barnes keys) | Barnes golden changes on purpose in S6 only |
| 4.7 | `ui/dialogs/block_detail_dialog.py:1315` `df["animal"] = subject`, `:1426`, `:1569` groupby `animal` | One summary per animal. | Trials of a subject are averaged implicitly — or only the first is read (3.9). | S4 (read all) + S3 (statistic) | = |
| 4.8 | `analysis/track_significance.count_subjects` (CLAUDE.md "um animal é um animal") | Subjects within ONE trajectory. | Unaffected (per-video). | none | = |

## 5. Completed sessions, progress grid and project views

| # | Site | Assumption | With 3 trials | Stage | No-trial |
|---|---|---|---|---|---|
| 5.1 | `core/project/metadata_manager.py:299` `get_completed_sessions` → `set[(day:int, group, subject)]`; root patterns `:163`, `:317-323` (`day{d}_{g}_{s}_{ts}`, `D{d}_G{g}_S{s}`), hierarchical `:384-392` (`Grupo_(.+)` / `Dia_0*(\d+)` / `Sujeito_0*(\d+)` and only the **immediate** child dirs of `Sujeito_*`) | A cell is done when any session exists. | `.../Tentativa_N/live_<ts>/` is two levels below `Sujeito_*` and is **not seen**; a 3-trial cell is either "not done" or "done" after one trial. | S4 (views) / S5 (live grid) | = (completed set pinned in `live_project` and `design_rules` goldens) |
| 5.2 | `core/project/project_manager.py:1485` | Wraps 5.1. | idem | S4 | = |
| 5.3 | `ui/builders/project_widgets.py:104-247` (completed at 135) | Progress grid counts `(d, g, s)`. | No trial cells. | S5 | = |
| 5.4 | `ui/components/dialog_manager.py:896-975` (completed at 938) | A grid cell = one subject session. | No "next trial" suggestion. | S5 | = |
| 5.5 | `ui/dialogs/block_detail_dialog.py:104-118`, `:451-493` | Block = (day, group); subjects listed once; day parsing. | No trial level. | S4 | = |
| 5.6 | `ui/components/validation_manager.py:110-290`, `:819-1100` (hierarchy `{group: {days: {day: {subject: [videos]}}}}`), `:683` `_normalize_day_id`, live placeholders `:893-1035` | A subject holds a list of videos, but the status per subject is "has a video". | Three videos under one subject with no trial label; status cannot say "2 of 3". | S4 | = |
| 5.7 | `ui/components/project_views/report_tree_builder.py:153-380`, multi-aquarium `:594-686` | Nodes group/day/subject. | No trial node. | S4 | = |
| 5.8 | `coordinators/live_batch_coordinator.py:57` `batch_key`, `:147` `_create_batch_key(group, day, subject_id)` | One batch per (group, day, subject). | All trials of a subject fall into one batch. | S5 | = |

## 6. Live start paths

| # | Site | Assumption | With 3 trials | Stage | No-trial |
|---|---|---|---|---|---|
| 6.1 | `live_camera_session_coordinator.py:2327` `start_live_project_session(day, group, subject, duration_s, *, ...)` | No trial argument; pending-zone and external-trigger contexts store (day, group, subject). | Re-arming after zones/trigger loses the trial. | S5 (C§4.1) | = |
| 6.2 | `core/services/external_trigger_gate.py` `decide_external_trigger` | One rule for both paths. | Unchanged; the trial travels in the context dicts. | S5 | = |
| 6.3 | `core/services/live_session_ui_prep`, `hardware_status_view_model` (impact list) | Call 6.1 without a trial. | Must pass the trial or `None`. | S5 | = |

## 7. Wizard and templates

| # | Site | Assumption | With 3 trials | Stage | No-trial |
|---|---|---|---|---|---|
| 7.1 | `ui/wizard/models.py:256` `ExperimentalDesignData` (`experiment_days`, `num_groups`, `subjects_per_group`, `group_names`) | Live design has three dimensions, persisted at the **top level** of `project_data` (there is no `experimental_design` dict in `project_data`). | No `trials_per_day`. | S5 (C§2.3) | = |
| 7.2 | `ui/wizard/detection_step.py`, `custom_regex_dialog.py` | Three patterns, preview without a Trial column. | — | S2 | = |
| 7.3 | `ui/wizard/templates.py` (schema v5) | No trial pattern / aggregation choices. | — | S2 (schema v6; v5 still loads) | = |
| 7.4 | `ui/wizard/confirmation_step.py`, `experimental_design_step.py` | idem | — | S2 / S5 | = |

## 8. Multi-aquarium composed with Trial

A multi-aquarium video holds one animal per aquarium, each with its own group/subject/day
(`AquariumData.group`, `.subject_id`, `.day`). A trial is a property of the **video** (the
recording session), so all aquariums of one video share the trial number: `GC1-2.mp4` with two
tanks is trial 2 of both animals.

- The worker's folder rule (2.5) and the sequential path (2.6) must append `Tentativa_N` under
  each aquarium's `Sujeito_*` folder, not under the per-video folder.
- `multi_aquarium_outputs[aq]` (output registration, `output_registration_manager.py:878-885`)
  needs `trial` next to `group`/`subject_id`/`day` — but see §9 B1: today group and subject are
  stored **empty** there in the parallel path.
- Unified rows are per aquarium (`experiment_id = <stem>_aq<N>`); the trial column comes from the
  video entry.
- Global track ids (`aquarium_id * 1000 + local`) are unaffected.

## 9. Existing bugs found by the inventory and the net (reported, NOT fixed)

Each is reproducible on `49d9fdf4` and, where marked, pinned by a characterisation golden
**as today's behaviour** (fixing one is a deliberate golden change).

| # | Bug | Where | Evidence | Severity |
|---|---|---|---|---|
| B1 | **Multi-aquarium unified report loses group and subject.** The parallel path registers aquarium outputs found by a folder scan (`_video_completion_mixin.py:167-201` → `_scan_multi_aquarium_outputs`), which carries no design metadata, so `multi_aquarium_outputs[aq]` stores `group: ""`, `subject_id: ""` (`output_registration_manager.py:881-882`). `_unified_report_mixin.py:140-143` falls back to the video's metadata (none), and `_enrich_unified_report_metadata` writes `N/A`. Every aquarium of every video lands in group `N/A`, so the `Descriptive Stats` sheet pools all groups. The folders and `4_Relatorio_CTRL_1_Dia1` are correct (the worker had the metadata). | `coordinators/_video_completion_mixin.py:167`, `core/project/output_registration_manager.py:878` | `multi_aquarium_project.json`: `Group ['N/A','N/A']`, `Subject ['N/A','N/A']`; entry `multi_aquarium_outputs.*.group == ""` | High (silent wrong statistics) |
| B2 | **A project with no calibration gets no summaries and an empty unified report.** `create_new_project` documents `aquarium_width_cm = 0` as valid ("no calibration") and defaults to 0, but `_prepare_summary_geometry` (`report_generation_coordinator.py:1336-1338`) builds `Calibration(poly, 0, 0)`, which divides by zero (`core/detection/calibration.py:55`). Each video logs `processing.summary.failed` at warning level and the `unified_reports/total/` folder is created empty; the user sees no error. Individual reports still work (they use `_resolve_pixel_cm`). | `report_generation_coordinator.py:1336` | Reproduced by the net before every scenario declared a tank (`TANK_CM` in the test) | High (silent loss of the unified report) |
| B3 | **A project's `analysis_interval_frames = 1` is silently ignored.** The settings snapshot rejects the whole `video_processing` sub-model when the global `processing_offset` (1 in `config.yaml`) is not smaller than the interval (`project_settings_snapshot.submodel.rejected`, warning only), so the run keeps the global interval **and** loses the project's `display_interval`. | `core/services/project_settings_snapshot.py` + `settings.py:1508-1517` | Observed while building the multi-aquarium scenario (12 detected frames of 120 with interval 1 requested) | Medium |
| B4 | **Live summaries record `experiment_id = "unknown"`** and the unified report then shows `Experiment ID = live_<ts>`, not the `day{d}_{g}_{s}` the coordinator computed. | `live_analysis_post_processor` → summary | `live_project.json`: summary `experiment_id ['unknown']`, unified `live_<TS>` | Low-medium (identity lost in exports) |
| B5 | **`Descriptive Stats` averages identity columns.** `select_dtypes("number")` picks `subject` and `day` when they are numeric, producing `subject_mean`, `subject_std`, `day_mean`… as if they were metrics. Live writes `day` as `"Dia_1"` (string) and pre-recorded as `1` (int) in the same column, so the same project type yields different stats columns per flow. | `_unified_report_mixin.py:827-835` | `prerecorded_project.json` header `subject_mean…day_max`; `live_project.json` `Day ['Dia_1']` vs pre-recorded `1` | Low (noise columns), but S3 must exclude identity columns (and `trial`) explicitly |
| B6 | **Live summaries carry the legacy Portuguese ROI keys next to the English ones**, and one gets a garbled display name: `tempo_no_Esquerda_s`, `percentual_tempo_no_Esquerda`, `entradas_no_Esquerda`, `Latency to latencia_para_Esquerda (s)`, alongside `Time in Esquerda (s)` etc. Pre-recorded does not have them. | live post-processing → `data_transformer` | `live_project.json` unified header | Low-medium (duplicate, misleading columns) |
| B7 | **Multi-aquarium folders follow a second rule**: `<project>/<stem>/Grupo_X/Dia_01/Sujeito_1/` (no zero padding, nested under the per-video folder), while the project rule gives `<project>/Grupo_X/Dia_01/Sujeito_01/`. | `processing_worker.py:1297-1320` | `multi_aquarium_project.json` tree | Low (two rules to keep in step; readers that rebuild the path from metadata miss the folder) |
| B8 | **`get_completed_sessions` hierarchical scan needs a numeric subject** (`^Sujeito_0*(\d+)$`, `metadata_manager.py:392`) while `_format_subject_component` writes `Sujeito_S01` for subject `"S01"`. A live session of subject `S01` is never "completed". | `metadata_manager.py:392` vs `output_registration_manager.py:379-401` | `design_rules.json` (`completed_sessions` on a synthetic tree) | Medium for projects with non-numeric subject labels |
| B9 | **Partial (block) report reads one video per subject** (`_results_dir_for_subject` returns the first entry). Two videos of a subject in a block — possible today if two files carry the same metadata — silently drop the second. | `block_detail_dialog.py:444` | code reading | Medium (becomes certain with trials, §3.9) |
| B10 | **`build_combined_regex_pattern` docstring promises a combined pattern for full-context patterns; it returns `""`.** | `ui/wizard/models.py:343` | `design_rules.json` `combined_regex.full_context == ""` | Low (docs) |
| B11 | **Barnes v2 window closes at the burrow entry and leaves the encounter censored** at the trial ceiling while the entry is measured (`Barnes Encounter Latency 240`, censored, with `Barnes Entry Latency 2.4`). Already in the plan's findings table (S6 fixes it). | `analysis/protocols/barnes/metrics.py` | `barnes_project.json` | Known (S6) |
| B12 | **Unified `Group` column is not first.** The priority list names `group`, but `_enrich_unified_report_metadata` drops `group` and writes `group_id` (displayed `Group`), which the list does not name, so it lands in the alphabetical tail. | `_unified_report_mixin.py:474-483` vs `report_generation_coordinator.py:1040-1044` | `prerecorded_project.json` Data header (`Subject, Day, Experiment ID, …, Group, …`) | Low (cosmetic, but S3's column contract must state the order it really wants) |

**Status after S0 (user decision Q1: fix what no later stage covers).** Fixed on this branch:
B1 (`82ef7fd2`), B2 (`f43bbbe4`), B3 (`9e627a98`), B4 + B6 (`2acfb2da`), B5 + B12
(`cd3e4651`), B8 + B10 (`ebb91e0a`), and the hub review's corrections of those fixes (listed
after this paragraph). Each fix has a failing-first test and a justified golden change in its
commit. Left to their stages: **B7** (S1, below), **B9** (S4, block report per trial) and
**B11** (S6, Barnes encounter). Since B12, the unified table leads with
`group_id, subject, day, experiment_id, aquarium_id`; S3 must keep that order. Q3 was also
applied (`01505484`): "Attempts to target" is now "Buracos até o alvo" in pt_BR.

**B7 goes to S1: the collisions a shared folder rule must handle.** S0 first sent the parallel
worker the project's `Grupo/Dia/Sujeito` folders (the sequential path's rule) and then reverted
it (hub review item 2): dropping the per-video `<stem>/` level makes every video with the same
aquarium design share one folder, and that design does not follow the video. `AquariumData.day`
comes from the zones (default 0, read as day 1), so reused zones or `apply_to_all` give two
videos, even of two different days, the same `Grupo_X/Dia_YY/Sujeito_Z`. In that folder:

- `_build_aquarium_report_base` names the report `4_Relatorio_{group}_{subject}_Dia{day}`, with
  no stem: the second video overwrites the first one's report;
- `asset_manager.remove_video_entry` / `remove_aquarium_subject_data` `rmtree` a folder that
  holds the other videos' outputs;
- `_relocate_multi_aquarium_folders` moves those outputs along with this video's;
- `sequential_processing_coordinator.py:420-427` registers the first `3_CoordMovimento*` it
  lists, possibly another video's.

**The sequential mode already has every one of these risks today**: it writes to the project
folders. S1's unified rule (with the trial level) must keep two videos apart, by stem or by
refusing the collision, and S1 should fix the sequential exposure with it.

**Hub review corrections of the S0 fixes** (one commit each, failing-first):

- `905138a2` — B5's day normalisation mixed `int` and `"N/A"` in one column; parquet refused it
  (ArrowInvalid lost the `.parquet`, ArrowTypeError lost the whole report). The column is now a
  nullable `Int64` or all text, `Day01` is day 1, and the parquet export also catches `TypeError`.
  **Accepted output change:** when every present day is a number, a missing day is `<NA>`, so it
  is a blank cell in the `.xlsx` / `.csv` instead of `"N/A"` (still `"N/A"` when some day is a text
  label). `2bd7befa` fixed the one reader that broke on it (the Barnes learning-curve figure) and
  the Word export now also catches `TypeError`.
- `42edb6e9` — B7 reverted (above); B1 kept.
- `e34b414d` — B1's design fill: day 0 is "undeclared", every skip is logged, `AttributeError` is
  no longer swallowed, and the unified report no longer gives aquarium 2 aquarium 1's design (it
  shows `N/A` and warns).
- `e215af01` — B2 is visible: metadata-first precedence, the real reason in the log, a
  `summary_distance_units: "px"` mark on the entry, and a warning plus a `.docx` caveat in the
  unified / partial report (a second sentence when px and cm are mixed). `b5b306b3`: once a tank
  size resolves, the unified report regenerates a pixel summary instead of reusing it, so the
  advice "set the tank size and generate the report again" works.

**Recorded, not fixed (side effects of S0 fixes, owned by later stages):**

- **B8 → S4.** The relaxed subject regex (`^Sujeito_(.+)$`) also counts
  `Sujeito_Indefinido/<session>/` as a completed session, so the Progress grid's
  `completed_count` (`ui/builders/project_widgets.py:160`) can exceed `subjects_per_group`. S4
  owns the Progress grid with trials and should exclude the undefined-subject folder there.
- **B4 → S5 / S7.** Live sessions now show their `day{d}_{g}_{s}` id, so re-recorded sessions of
  one subject on one day share `day1_CTRL_1`. `scripts/barnes_validation.py:1052-1060` numbers
  trials by sorting on `experiment_id` and then `video_path`, so with equal ids it falls back to
  row order. The trial dimension (S5) and the Barnes validation (S7) must number trials from the
  trial key, never from the id.

## 10. What the characterisation net pins

`tests/integration/test_characterization_outputs.py` with goldens in
`tests/fixtures/characterization/` (regenerate deliberately with
`ZEBTRACK_UPDATE_CHARACTERIZATION=1 pytest tests/integration/test_characterization_outputs.py -n0`
and justify the diff in the commit):

| Golden | Scenario | Values pinned |
|---|---|---|
| `prerecorded_project` | 4 videos, 2 groups, 2 days; unified total + partial | everything (tree, names, workbooks, `.docx` headings, run JSON) |
| `prerecorded_project_entries` | same project: entries + `resolve_entry_results_dir` per video | everything |
| `single_video` | no project | everything |
| `live_project` | live project, one session | tree, columns, identity columns only (processing clock) |
| `live_adhoc` | ad-hoc session | idem |
| `multi_aquarium_project` | one video, 2 aquariums, parallel | everything (incl. B1, B7 as today's behaviour) |
| `barnes_project` | 3 Barnes trials (burrow entry / escape / touch-only probe), 18 holes | everything — **S6 changes it on purpose; nothing else may** |
| `legacy_project_7_2_0` | `tests/fixtures/legacy/project_7_2_0/` opened | keys, design, folders per cell, completed sessions, tree |
| `design_rules` | resolver/pattern/key rules without trials | everything |

The net was proved to bite (each break applied locally, run with `--maxfail=1000`, reverted,
never committed):

| Break | Failed |
|---|---|
| `_format_subject_component`: `Sujeito_` → `Animal_` | 6 tests (pre-recorded ×2, live, Barnes, legacy, design rules) |
| worker multi-aquarium `Sujeito_{s}` → `Sujeito_0{s}` | multi-aquarium |
| Barnes `max_trial_s` 240 → 180 | Barnes (11 cells, each named by column) |
| Barnes tidy column `barnes_probe_first_hole_offset` renamed | Barnes |
| unified sheet `Descriptive Stats` renamed | pre-recorded, live, multi-aquarium, Barnes |
| no-project folder `<stem>_results` → `<stem>_out` | single video, design rules |
| Barnes `strategy_direct_max_errors` 3 → 2 | **not caught**: every synthetic trial has exactly 1 error, so 2 and 3 classify alike. S6 must add a fixture with 3 errors when it changes this default. |
