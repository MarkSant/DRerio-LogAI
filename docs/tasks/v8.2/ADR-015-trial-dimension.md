# ADR-015: Trial as the optional fourth design dimension

**Status:** Accepted · **Date:** 2026-12-14 · **Version:** 8.2.0 (in progress) · **Task:** TASK-089

## Context

A project knows three design dimensions: Group, Day, Subject. Every path that names, finds,
counts or aggregates results assumes **one video per (group, day, subject)**
([`trials/INVENTORY.md`](trials/INVENTORY.md) lists 50-odd call sites). The lab's Barnes
protocol records each rat three times per day: `VideosGC-Dia1/GC1-1.mp4 … GC15-3.mp4` (group GC,
animal 1–15, trial 1–3). Fed to the app today:

- the three trials of an animal share one results folder, where every "first
  `3_CoordMovimento_*`" reader picks one of them arbitrarily;
- the group statistics (`_generate_descriptive_stats`, group × day) count each trial as an
  animal: n triples and the dispersion is the trials', not the animals' (pseudo-replication);
- the live Progress grid marks a subject done after its first session.

This holds for every protocol and for pre-recorded and live projects alike. The user's decisions
(PLAN.md, 2026-12-14): trials are optional, folders `Grupo_X/Dia_Y/Sujeito_Z/Tentativa_N/` only
when a project declares trials, pre-recorded and live, statistics with n = animals and
configurable at creation, and **no regression**: a project without trials keeps byte-identical
output.

## Decision

1. **Trial is a fourth design dimension of the video**, stored exactly like the other three:
   `entry["metadata"]["trial"]` mirrored at `entry["trial"]`, an `int >= 1`, **absent when
   undeclared**. In a multi-aquarium video all aquariums share the video's trial.
2. **One rule, one module.** `core/services/trial_policy.py` is the only reader and writer of
   `trial`, `trials_per_day` and `trial_pattern` (guarded by
   `tests/quality/test_single_source_rules.py`). Precedence: explicit (live argument, user edit)
   > stored > pattern on the path > `1` when trials are enabled > none.
3. **Declared by the project, off by default.** Trials are on only when a live project declares
   `trials_per_day > 1` or a pre-recorded project stores a `trial_pattern`. Off, every resolver
   returns "no trial" and nothing downstream branches.
4. **A folder level below the subject**: `Tentativa_N` (unpadded, never translated), appended
   only when a trial resolves. Single videos and live ad-hoc sessions never have trials.
5. **The trial pattern rides on the existing pattern rule** (`pattern_match`, full path,
   case-insensitive, first participating group). No second matching rule.
6. **Duration overrides and experiment notes keep their keys**: a trial inherits its subject's.
7. **Statistics count animals.** A new `project_data["report_aggregation"]`, read only through
   `analysis/aggregation_policy.resolve_report_aggregation()`, drives extra report levels (per
   animal × day, group × day × trial, group × day from per-animal values, learning curve, wide
   layout) with n = distinct (group, subject). Without trials only today's tables exist.
8. **Read-only migration.** Opening a project never writes a trial; defaults are derived in
   memory.
9. **A characterisation net comes first** (S0): goldens of today's outputs for every flow, run by
   every stage; a no-trial golden diff blocks the merge.

Contracts: [`trials/CONTRACTS.md`](trials/CONTRACTS.md).

## Alternatives considered

### A. Keep every trial in the subject's folder

`Grupo_GC/Dia_01/Sujeito_01/` holds `GC1-1`, `GC1-2` and `GC1-3` side by side; the stem tells them
apart. No new folder level, no folder code to touch.

Rejected. Eight readers take "the first `3_CoordMovimento_*`" of a folder (INVENTORY §3); each
would need to learn to pick a trial by stem anyway, and the stem is exactly the identity that
fails elsewhere (`experiment_id` collides across days, CLAUDE.md "the path, never the basename").
The `7_AnalysisWindow_`, `3b_`/`3c_` cleanup on `start_recording` is per base name and would keep
working, but the live layout (`Sujeito_ZZ/live_<ts>/`) would mix trials distinguishable only by
timestamp, and the completed-session scan could not tell trial 2 from a re-recording of trial 1.
The researcher browsing the folders could not see the design either.

### B. Make the trial part of the subject id (`Sujeito_01-2`, or subject `"1-2"`)

No new dimension: a "subject" per trial, so every existing path keeps working unchanged.

Rejected. It is the pseudo-replication itself, written into the data model: n would count
subject-trials as animals in every statistic, present and future; the per-animal summaries
(mean / best / Δ last − first across trials) would need to parse the id back apart; the session
duration and experiment-note keys (`Dia_N|group|subject`) would split per trial, losing the
inheritance the user asked for; and the Barnes learning curve would have no trial axis to plot.

### C. A flat per-video folder for trial projects (`<project>/<stem>/`)

Reuses the existing design-less layout. Rejected: it throws away the group/day/subject hierarchy
the project views, the completed-session scan and the partial reports are built on.

## Consequences

- **Positive.** The lab's design (15 animals × 3 trials × day) is expressible in both flows; the
  unified report gets statistics with the right n; the live grid can suggest the next trial; the
  Barnes learning curve gets its trial axis.
- **No-trial projects are untouched**, which is why every change is gated on
  `trials_enabled()` and why the net pins today's outputs — including bugs it found
  (INVENTORY §9). Fixing those is deliberate, separate work with a golden diff of its own.
- **Two folder rules must stay in step**: the project resolver and the worker's multi-aquarium
  rule both append `Tentativa_N` (INVENTORY B7 records that they already disagree on padding).
- **A wrong trial pattern is silent at runtime**, so the wizard preview (S2) shows the trial
  extracted per file and lists videos that fell back to the default or share a cell
  (`duplicate_cells`). The pattern is searched on the full path, so it must anchor on the
  extension (`-(\d+)\.\w+$`), not on the end of the string.
- **New persistence tokens** (`trial`, `trials_per_day`, `trial_pattern`, `report_aggregation`,
  `Tentativa_`, the new sheet names): never translated, listed in `scripts/i18n_allowlist.txt`
  when the scanner would flag them.
- **Templates** move to schema v6 (trial pattern, aggregation choices); v5 templates load
  unchanged, with no trial.
