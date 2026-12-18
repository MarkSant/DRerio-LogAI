# Trials per subject per day (universal) + a Barnes maze faithful to the lab protocol

**Task:** TASK-089. **Hub branch:** `claude/barnes-maze-protocol-audit-b66457` (from `main`,
64f44211). **Approved by the user:** 2026-12-14. **Contracts:** `CONTRACTS.md` (written by S0,
then owned by the hub). Related: [Barnes v8.1 plan](../../v8.1/barnes/PLAN.md),
[Barnes contracts](../../v8.1/barnes/CONTRACTS.md), [ADR-014](../../v8.1/ADR-014-experiment-profile-and-protocols.md).

## Context

The lab protocol (`PROTOCOLO DE ANÁLISE DO LABIRINTO DE BARNES`, 18 numbered steps) and the
lab's manual scoring sheet (the training-trials workbook) expose two gaps. Both are private lab
files kept outside the repository, next to the videos folder
`VideosGC-Dia1\`: group GC, day 1, 15 animals × 3 sequential trials, files named
`GC<animal>-<trial>.mp4` (`GC1-1.mp4` … `GC15-3.mp4`).

1. **A project knows one video per subject per day.** The design is Group/Day/Subject. GC1-1,
   GC1-2 and GC1-3 fall on the same subject and the same results folder, and the group statistics
   (`_UnifiedReportMixin._generate_descriptive_stats` groups by `group_id × day`) count every
   trial as an animal: n tripled, pseudo-replication. This holds for every protocol, pre-recorded
   and live.
2. **The Barnes metrics diverge from the protocol** (table below).

Goal: **Trial** becomes the optional 4th dimension of a project (Group/Day/Subject/Trial) in
every flow; reports become rich and configurable; the Barnes metrics measure what the lab
measures, validated against the lab sheet. **Main constraint (user request): no regression.** A
project that declares no trials produces byte-identical output to today's.

### User decisions (2026-12-14)

| Topic | Decision |
|---|---|
| First-hole score, first-error latency, attempts to the target | In **every** trial (training and probe) |
| Trial ceiling | **240 s, configurable** per project (validation compares at 180 s, the sheet's ceiling) |
| "Direct" strategy | **At most 3 holes counting the target** (≤ 2 errors) |
| Nose poke | **Head-point heuristic + validation**, no retraining of the weight |
| Split of the 45 videos | **39 / 3 / 3 by animal**: 13 animals calibrate, 1 animal tests, 1 animal validates |
| Folders | **`Grupo_X/Dia_Y/Sujeito_Z/Tentativa_N/`**, only when the project declares trials |
| Scope | **Pre-recorded and live**, delivered gradually by sub-sessions merged in sequence |
| Statistics | As descriptive and analytical as possible, with synthetic forms, **configurable when the project is created** |

### Barnes audit findings

| Protocol step | Today | Fix |
|---|---|---|
| Search strategy (direct / serial / random) | Already automatic from the tracking (`strategy.py`), correctable afterwards from the report tree; never set beforehand | "Direct" accepts 3 **errors**; becomes ≤ 2. Improves with the nose poke |
| Nose poke (encounter) | A "visit" = bbox covers ≥ 30 % of the hole disk for 2 frames (`visits.py`); the body or tail passing by counts (#651) | `head_point` rule, calibrated |
| Entry (four paws in) | `BurrowEntry` (area ≤ 0.35 × median over the hole, or vanished in it). The encounter can come out censored while the entry is measured | Encounter ≤ entry; validate thresholds |
| Ceiling | `max_trial_s = 240`, not in the UI | Expose it in the UI |
| Score / first error / attempts | Only with `trial_type == "probe"` | Every trial; keys lose the `probe_` prefix |
| Distance, time outside the quadrant | Distance only up to the entry (`None` when censored); no "outside" | `trial_path_length_cm`, `outside_quadrant_time_s` |

## Part I — guarantees against regression (every stage)

1. **Off by default.** A project without `experimental_design.trials_per_day > 1` and without a
   `trial_pattern` has no trial: same folders, columns and sheets as today. The only addition
   allowed is an empty `trial` column in the unified report, declared in the contract like the
   `window_*` columns, and only if S0 shows that no consumer breaks. If in doubt, the column only
   appears with trials on.
2. **Characterisation net built BEFORE any change (S0).** Golden fixtures of today's output for a
   multi-group pre-recorded project, a single video, a live project, a live ad-hoc session,
   multi-aquarium, Barnes and the legacy `tests/fixtures/legacy/project_7_2_0/`. Compared: folder
   tree, file names, columns and values of summaries and unified report, `.xlsx` sheets and
   `.docx` sections. Every stage runs this net; a difference on a project without trials is a
   regression and blocks the merge.
3. **The four flow e2e tests** (`tests/integration/test_flow_e2e_*`) stay green at every merge;
   each gains a "with trials" variant.
4. **One rule, guarded.** `core/services/trial_policy.py` is the only reader/writer of
   `metadata["trial"]` / `trials_per_day`; `tests/quality/test_single_source_rules.py` gains a
   rule that fails a direct read (same pattern as `experiment_profile`).
5. **Persistence contracts untouched.** `Grupo_*/Dia_*/Sujeito_*`, the keys of
   `session_duration_overrides` / `experiment_notes`, the `por_animal` sheet, the parquet schema.
   `Tentativa_N` is a new token, never translated (goes into `scripts/i18n_allowlist.txt`). A
   trial inherits its subject's duration and notes; the keys do not change.
6. **Gate per stage:** `scripts/impact_analyzer.py` before the code; `pytest -q`;
   `pytest -m gui -n0` when UI changed; `ruff check .`; `mypy .`;
   `scripts/mutation_check.py --changed-since <hub branch>`; `bandit -r src/zebtrack -ll`. The hub
   reviews with `pr-review-toolkit:review-pr` before asking the user to merge.
7. **Read-only migration.** No existing project is rewritten on open; the trial default is
   derived in memory.

## Part II — orchestration (hub + sub-sessions)

- **Hub** = the conversation that wrote this plan, on the hub branch. It does not write product
  code: it starts sessions, reviews diffs, runs the characterisation net, **asks the user before
  every merge**, and tracks progress.
- Every session works in its own worktree, `source_branch` = the hub branch, on an **exclusive**
  set of files (ownership table in `CONTRACTS.md`). Shared artefacts (i18n catalogue,
  `CHANGELOG.md`, `docs/testing/TEST_MAP.md`, `COVERAGE_BASELINE.md`,
  `docs/reference/system_integration.md`, wiki, `CLAUDE.md`, `ROLLING_TASK_LOG.md`, this plan,
  `CONTRACTS.md` after S0) belong to the hub. A session that needs a contract change stops,
  reports it, and waits.
- **Gradual delivery to `main`:** one PR per milestone, each self-contained with the four flows
  green: **M1** foundation + wizard + project views (pre-recorded); **M2** reports/statistics;
  **M3** live; **M4** Barnes.

### Stages

| # | Session (model / effort) | Needs | Delivers |
|---|---|---|---|
| S0 | **Contracts + inventory + characterisation net** (Opus, high) | — | `CONTRACTS.md`, ADR-015, inventory of every call site that assumes one video per subject per day, golden fixtures of Part I §2 |
| S1 | **Trial foundation** (Opus, high) | S0 | `trial_policy.py`; `metadata["trial"]` enrichment through `pattern_match` in `ProjectWorkflowService`; `OutputRegistrationManager.resolve_results_directory` + `resolve_entry_results_dir` with `Tentativa_N/`; readers that glob `3_CoordMovimento_*` honour the trial |
| S2 | **Pre-recorded wizard** (Sonnet, high) | S1 | "Trial" pattern in `detection_step` / `custom_regex_dialog` (`build_combined_regex_pattern` with 4 fields), preview with a Trial column, confirmation, templates schema v6, report-aggregation choices at creation |
| S3 | **Reports and statistics** (Opus, high) | S1 | `analysis/aggregation_policy.py` + aggregation levels (below); unified, partial (block) and `.docx` |
| S4 | **Project views** (Sonnet, medium-high) | S1 | Report tree, project overview / status (`validation_manager`), `block_detail_dialog` with the Trial level |
| S5 | **Live** (Opus, high) | S1, S4 | `ExperimentalDesignData.trials_per_day`; Progress grid Day × Group × Subject × Trial with the next trial suggested; `start_live_project_session(..., trial=)` on BOTH start paths (external-trigger gate intact); folder `…/Tentativa_N/live_<ts>/`; live e2e with trials |
| S6 | **Barnes metrics v2** (Opus, high) | S0 (metrics), S3 (aggregates) | Findings table; `METRICS_VERSION = 2`; `max_trial_s` in `behavioral_config_widget` and the wizard, the window preset re-applied when it changes |
| S7 | **Barnes validation tooling** (Sonnet, high) | S0 | `barnes_validation.py import-wide` (wide lab sheet → long sheets); `calibrate --split-by subject --test-subjects 1 --validation-subjects 1 --seed`; baseline of today's rule on the 45 videos, recorded in `docs/tasks/v8.1/barnes/VALIDATION.md` |
| S8 | **`head_point` nose poke + calibration** (Opus, high) | S6, S7 | Split in two. **S8a** (done 2026-12-18): the rule next to the old one (`visit_rule`, default unchanged), the tool's `--set`, `head_point` grid group and `calibrate --cv loso`, an unmeasured-trials loss term. **S8b** (after the user processes the 45 videos): the calibration on the 39/3/3 split on record (VALIDATION.md §7.4; §7.5 keeps the hub's 10-LOSO/5 alternative); the default switches only if the test animal improves and the validation animal does not contradict it |
| S9 | **Hub integration** | all | i18n, CHANGELOG, TEST_MAP, coverage, wiki, `CLAUDE.md` ("Trial" section), mutation catalogue, milestone PRs |

Possible parallelism: S7 right after S0; S2 / S3 / S4 in parallel after S1 (disjoint files);
S6's metrics part in parallel with S1–S4.

### Configurable aggregation (S3; the UI to configure it lives in S2 / S5)

`project_data["report_aggregation"]`, chosen in the wizard with everything on by default, read
only through `aggregation_policy.resolve_report_aggregation()`. Levels exported as `.xlsx`
sheets / `.docx` tables, always with **n = distinct animals** (`group` + `subject`), never trials:

- **Raw:** one row per video/trial (long format, ready for R / GraphPad / SPSS).
- **Per animal × day:** summary of the trials by the chosen statistic (mean, median, best, first,
  last), plus Δ last − first.
- **Group × day × trial:** mean, SD, SEM, median, IQR, min, max, 95 % CI, n.
- **Group × day:** from the per-animal means, no pseudo-replication.
- **Learning curve** along the session sequence (D1-T1, D1-T2 …), with a figure.
- **Wide format per animal** (one row per animal, columns Day × Trial), the lab sheet's layout.
- Censoring (latencies at the ceiling) stated at every level where it exists (`n_censored`).

Without declared trials, only today's tables come out (Part I §1).

### Barnes (S6–S8)

- `first_hole_offset`, `first_hole_score`, `first_error_latency_s`, `attempts_to_target` in every
  trial; updated together: tidy columns, `barnes_section`, `excel_reporter`, `barnes_aggregates`,
  the validation script. "Probe" stays the declared trial type (no escape box).
- `strategy_direct_max_errors` 3 → 2; the encounter is filled from the entry when missing (with a
  warning); `trial_path_length_cm`; `outside_quadrant_time_s`.
- `head_point` (as built in S8a): heading = the centre's displacement from where the heading was
  last set, once it reaches `heading_min_displacement_fraction` × the bbox's short side (held
  through pauses; a gap longer than `heading_window_s` drops it); head = the bbox's front edge along
  that heading (box-normalised exit, so an oblique heading still lands on the front edge). A visit
  needs the head in the hole disk, ≥ 1 paused frame (`visit_max_speed_cm_s`) and area ≥
  `poke_min_area_fraction` × the trial's median (below that it is an entry). `bbox_cover` stays
  available and stays the default.
- Contracts touched: Barnes `CONTRACTS.md` §3.2, §3.3, §6, §7.

## Critical files (detailed ownership in `CONTRACTS.md`)

- New: `core/services/trial_policy.py`, `analysis/aggregation_policy.py`
- `core/project/{output_registration_manager,project_workflow_service,project_manager}.py`
- `core/services/pattern_match.py` (reused, rule unchanged)
- `ui/wizard/{models,detection_step,custom_regex_dialog,confirmation_step,experimental_design_step,templates}.py`
- `coordinators/{_unified_report_mixin,report_generation_coordinator,live_camera_session_coordinator}.py`
- `ui/components/{validation_manager,project_views/report_tree_builder}.py`, `ui/dialogs/block_detail_dialog.py`
- `analysis/protocols/barnes/*`, `analysis/reporters/{barnes_section,barnes_aggregates,excel_reporter,project_reporter}.py`
- `scripts/barnes_validation.py`, `tests/quality/test_single_source_rules.py`

## Verification

- **Every stage:** the gate of Part I §6 and the characterisation net with no difference on
  projects without trials.
- **M1:** a pre-recorded project created over `VideosGC-Dia1` with patterns group `GC`, day from
  the folder, subject `GC(\d+)-`, trial `-(\d+)$` gives 15 subjects × 3 trials, folders
  `Tentativa_1..3`, correct tree and status; an old project opened and reprocessed comes out
  identical.
- **M2:** unified and partial reports of GC with every level; n = 15 per group; the wide format
  matches the lab sheet's layout.
- **M3:** live e2e with 3 trials per subject; both start paths and the external trigger tested.
- **M4:** `barnes_validation.py validate` against the imported sheet: baseline (S7) vs
  `head_point` (S8) on the test animal and, once, on the validation animal; numbers in
  `VALIDATION.md`.
