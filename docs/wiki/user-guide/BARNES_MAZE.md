# Barnes maze (rats)

User guide for the Barnes-maze protocol introduced in version 8.1 (#633), with the metrics v2 of
TASK-089. Technical details live in [`docs/tasks/v8.1/barnes/`](../../tasks/v8.1/barnes/).
Portuguese version: [Labirinto de Barnes](LABIRINTO_BARNES.md).

## 1. Create the project

1. In the project wizard's first step, open **Experiment Profile** and choose **Animal model:
   Rodent (rat or mouse)** and **Protocol: Barnes maze (rodents)**, or load the built-in
   **Barnes maze (rat)** template.
2. Barnes fixes the top-down view, analyses every frame (`analysis_interval_frames = 1`) and sets
   the analysis window to the Barnes preset v2.
3. In **Calibration**, enter the **Table diameter (cm)** (default 184 cm); it is used for both
   width and height. The **Barnes Maze Trial** frame holds the **Trial ceiling (s)**: the time
   after which a trial without an entry counts as censored. The default is 240 s, and the lab's
   sheet uses 180 s.
4. Pick the rat detection weight. It needs the classes `arena`, `experimenter`, `rat` and
   `start_box` with their roles set (arena, context, subject, context).
5. **Several trials a day:** when each rat runs several trials on the same day (for example
   `GC1-1.mp4`, `GC1-2.mp4`, `GC1-3.mp4`), declare the trial in the wizard. Pre-recorded, use the
   **Trial pattern** under **🔧 Custom Regex**. Live, set **Trials per Day**. Each trial gets its
   own `Tentativa_N/` folder, and the reports count animals, not trials. See
   [Trials](GETTING_STARTED.md#trials-several-sessions-of-one-animal-on-one-day).

For a single video or an ad-hoc live session, the same fields appear in the configuration dialog.

## 2. Draw the arena with the Barnes assistant

The **Barnes assistant** button in the **Zones** tab appears only in Barnes projects.

1. **Table:** **Detect table (auto)** uses the weight's `arena` class; otherwise click 5 or more
   points on the table rim.
2. **Escape hole:** click the hole the rat can enter (**Click the escape hole**). The app places
   the holes around the table, snaps each one to the real dark hole and shows a preview.
3. **Hole count:** the assistant tries 18 and 20 and shows "detected: N · project: M". The lab's
   current table has 18. If the detected count differs from the project's, it asks before
   changing it.
4. **Trial type:** **Training** or **Probe**, per video.
5. **Apply.** It creates the arena, the `quadrante_alvo` ROI (the slice with the escape hole and
   two holes on each side), the `toca` ROI and one ROI per decoy hole, named by its distance from
   the escape hole (`buraco_+01`, `buraco_-01`, …, `buraco_oposto`; positive = clockwise).
6. **Apply to other videos…** copies the layout and re-snaps it on each video. For working-memory
   trials, where the escape hole moves daily, click each video's escape hole. A doubtful copy goes
   to manual review, and a video framed differently is not written.

Do not rename these ROIs: the names are what the metrics read.

## 3. How the app decides visits, encounter and entry

- **Start:** the start box and the experimenter leave the view and the rat is visible.
- **Hole visit (nose poke):** the rat's detection box covers at least 30 % of a hole's disk for 2
  frames. A tail or flank passing beside a hole can count too; see §5.
- **Encounter:** the first visit to the escape hole. It is never later than the entry. When no
  poke is detected before the entry, the encounter is the entry, with a warning (the rat cannot
  enter without finding the hole).
- **Entry (four paws):** the rat is mostly over the escape hole and visibly smaller than during
  the rest of the trial (part of the body already in the hole) for half a second, or it vanishes
  with its last position in the hole. Without an entry, the latency is the ceiling, marked
  censored.
- **Effective ceiling:** the smaller of the trial ceiling and the analysis window's ceiling. A
  window that stopped earlier never lets the report claim a time nobody observed; the warning
  says which ceiling applied.

The analysis window closes at the entry, not at the first touch. A window created before 8.1 (v1)
still works; in the window editor, **Update to Barnes preset v2…** explains what changes before
switching.

## 4. Results

The metrics follow the lab's manual scoring sheet (metrics v2):

- **In every trial** (training and probe):
  - the **first-hole score** (the sheet's "Score Erro": escape hole = 1, +1 per hole away,
    opposite = 10);
  - the **first-error latency**;
  - the **attempts** up to the escape hole.
- **Strategy:** **Direct** means up to 2 errors. Correct it by right-clicking the video in the
  reports tree; the report marks it as "manually corrected", so regenerate the report afterwards.
- **Trial span:** from the start to the entry, or to the ceiling when there is none, capped by the
  end of the recording and by the window's STOP. The **distance**, the **time in the target
  quadrant** and the **time outside it** are measured over it, so the two times add up to the
  span.
- **Nothing is invented.** With no real hole visit detected, the score, attempts and automatic
  strategy read "not measured". A visit already under way at the start keeps its hole, but its
  latency is not measured.
- **Individual report (`.docx`):** latencies (censored ones read "≥" the ceiling, for example
  "≥ 240 s"), primary, total and
  perseverative errors, the strategy, the first hole, the quadrant times, a hole diagram with the
  visit order and the numbered trajectory.
- **Spreadsheet (`.xlsx`):** `barnes_*` columns and a `barnes_visits` sheet with the visit
  sequence.
- **Partial and unified reports:** learning curves per group and day, and per session (D1-T1,
  D1-T2, …), strategy distribution and probe comparison, with **n = distinct animals**: an
  animal's trials are averaged first. Censored latencies are counted separately.
- **Reports from 8.1:** a report that mixes 8.1 and v2 summaries says which metrics changed.
  Regenerate the individual reports to update them.
- **Failures:** a failure in a Barnes section becomes a "Barnes section unavailable" line; the
  generic report is still written.

## 5. Calibrate against manual scoring

The thresholds were calibrated against one lab's manual scoring of 45 trials (15 rats, 3 trials
each; results in [`VALIDATION.md`](../../tasks/v8.1/barnes/VALIDATION.md) §7.6). With your own
sheets you can repeat the comparison on your videos. The step-by-step guide, including what to
export from the spreadsheets and a recommended split of the videos, is in the same file. Start
with:

```bash
python scripts/barnes_validation.py init-mapping --out mapping.yaml
```

What that calibration changed:

- **Burrow entry:** the old thresholds missed most entries, because the escape hole is smaller
  than a rat going in. The new defaults (30 % of the box over the hole, at most half its usual
  size, for 0.3 s) find them. A project created before keeps the window it saved: open the
  analysis-window editor, press **Barnes maze preset**, save, and regenerate the reports.
- **Visit rule:** `bbox_cover` stays. The `head_point` rule (the front of the box along the
  direction of movement) missed real pokes, because a rat walks along the rim and turns its head
  into the hole sideways.
- **Path length:** the app's distance is about half of what a threshold-based tracker measures
  on the same videos, with the same ranking of the animals. Compare distances within one tool.

## 6. Known limits

- One trial per video; several trials of one rat on one day are separate videos, one per trial.
- One arena with one animal (multi-aquarium is not supported for Barnes).
- When the detection box includes the tail, a hole visit may be counted where there was only a
  tail, and the entry may be detected late or not at all.
- The rodent defaults (freezing 2.0 cm/s for 1.0 s) are provisional.
