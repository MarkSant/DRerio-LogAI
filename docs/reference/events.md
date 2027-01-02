# DRerio LogAI Event Contracts & Registry

**Status:** Canonical Reference
**Last Updated:** February 2, 2026
**Category:** Reference (Diátaxis)

This document defines the strict contracts for event-driven communication in DRerio LogAI. All publishers and subscribers must adhere to these payloads.

---

## 1. Dual Event Bus Overview

DRerio LogAI utilizes two coexisting event bus systems to separate domain logic from UI orchestration.

| System            | Enum/Class        | Primary Use Case                          |
| ----------------- | ----------------- | ----------------------------------------- |
| **EventBus (v1)** | `Events` (string) | Domain: Recording, Analysis, Project CRUD |
| **EventBusV2**    | `UIEvents` (enum) | UI: Component sync, Canvas, Selection     |

---

## 2. Domain Events (EventBus v1)

### 2.1. Video Analysis & Processing

| Event Name              | Payload Requirements                          | Description                                    |
| :---------------------- | :-------------------------------------------- | :--------------------------------------------- |
| `VIDEO_ANALYZE_SINGLE`  | `{video_path: str, config: dict}`             | Triggers processing of a single video.         |
| `VIDEO_CANCEL_ANALYSIS` | None                                          | Stop all active processing and worker threads. |
| `UI_DISPLAY_FRAME`      | `{frame: np.ndarray, detections: list (opt)}` | Send frame to Canvas (Worker only).            |
| `UI_SET_STATUS`         | `{message: str}`                              | Update the GUI status bar.                     |

### 2.2. Multi-Aquarium Events (v3.1+)

| Event Name                             | Payload Requirements                        | Description                               |
| :------------------------------------- | :------------------------------------------ | :---------------------------------------- |
| `ZONE_MULTI_AUTO_DETECT`               | `{video_path: str, expected_count: int}`    | Start automatic tank detection.           |
| `ZONE_AQUARIUM_SELECTED`               | `{aquarium_id: int}`                        | Switch active view context.               |
| `ZONE_AQUARIUM_CONFIG_UPDATED`         | `{aquarium_id: int, config: dict}`          | Persist changes to aquarium settings.     |
| `ZONE_SHOW_AQUARIUM_ASSIGNMENT_DIALOG` | `{video_path: str, available_groups: list}` | Trigger the group/subject mapping dialog. |

---

## 3. UI Events (EventBusV2)

### 3.1. Zone & Interaction

| Event Name                        | Payload Requirements                      | Description                              |
| --------------------------------- | ----------------------------------------- | ---------------------------------------- |
| `ZONES_UPDATED`                   | `{'zone_data': ZoneData \| None}`         | Zones (arena/ROIs) were altered.         |
| `POLYGON_EDIT_REQUESTED`          | `{'polygon': np.ndarray}`                 | Request to edit polygon vertices.        |
| `VIDEO_TREE_REFRESH_REQUESTED`    | `{'filter_text': str \| None}`            | Request to refresh video selector tree.  |
| `PROJECT_VIEWS_REFRESH_REQUESTED` | `{'reason': str, 'append_summary': bool}` | Generic request to update project views. |
| `READINESS_SNAPSHOT_UPDATED`      | `{'ready_with_trajectory': [...], ...}`   | Update video readiness status.           |
| `VIDEO_LOADED`                    | `{'video_path': str}`                     | Notification that a new video is loaded. |
| `EXTERNAL_TRIGGER_NOTICE`         | `{'session_label': str, ...}`             | Waiting for external trigger (Arduino).  |

### 3.2. Multi-Aquarium UI Events

| Event Name                       | Payload Requirements                             | Description                            |
| -------------------------------- | ------------------------------------------------ | -------------------------------------- |
| `ZONE_MULTI_AUTO_DETECT`         | `{'video_path': str}`                            | Trigger multi-aquarium auto-detection. |
| `ZONE_MULTI_AUTO_DETECT_SUCCESS` | `{'video_path': str, 'polygons': list}`          | Multi-aquarium detection success.      |
| `ZONE_MULTI_AUTO_DETECT_FAILED`  | `{'video_path': str, 'reason': str}`             | Multi-aquarium detection failure.      |
| `ZONE_AQUARIUM_SELECTED`         | `{'aquarium_id': int}`                           | Specific aquarium selected by user.    |
| `ZONE_MULTI_DETECT_COMPLETED`    | `{'count': int, 'aquariums': list}`              | Detection finished with count results. |
| `ZONE_AQUARIUM_CONFIG_CONFIRMED` | `{'configs': list[AquariumConfig]}`              | Aquarium configuration confirmed.      |
| `ZONE_AQUARIUM_CONFIG_UPDATED`   | `{'id': int, 'config': dict, 'video_path': str}` | Individual aquarium config updated.    |

### 3.3. Analysis Window (v8)

| Event Name                     | Payload Requirements                                | Description                              |
| ------------------------------ | --------------------------------------------------- | ---------------------------------------- |
| `ANALYSIS_WINDOW_SPEC_CHANGED` | `AnalysisWindowSpecChangedPayload(spec, spec_hash)` | The project's analysis window was saved. |

- **Publisher:** `AnalysisWindowPanel.save()` and `adopt_stored_window()` (`ui/components/analysis_window_panel.py`), on the
  Tk thread, after `project_data["analysis_window"]` was written (and persisted, when the
  project has a path).
- **Payload:** `spec` is `WindowSpec.model_dump(mode="json")` exactly as stored, or `None` for
  "analyse the whole recording"; `spec_hash` is `core.conditions.spec_hash(spec)` (`None` with
  it).
- **Subscriber:** `EventDispatcher._on_analysis_window_spec_changed` (zone-tab wiring) writes
  the status bar: the window applies to the NEXT analysis run, not to results already on disk.

### 3.4. Class Roles (v8)

| Event Name            | Payload Requirements                                                                  | Description                                     |
| --------------------- | ------------------------------------------------------------------------------------- | ----------------------------------------------- |
| `CLASS_ROLES_CHANGED` | `ClassRolesChangedPayload(scope, weight_name, weight_sha256, class_roles, source)` | The roles of a weight's classes were saved.     |

- **Publisher:** `ClassRolesEditor.save()` / `restore_automatic()`
  (`ui/components/class_roles_panel.py`), on the Tk thread, after the roles were stored: in the
  weight's `weights_config.json` entry (`scope="weight"`, global model configuration →
  "Class roles…") or in `project_data["model_overrides"]["class_roles"]` plus
  `class_roles_weight_sha256` (`scope="project"`, "AI Model Config." tab).
- **Payload:** `class_roles` is the `{normalised class name: role token}` just written, `None`
  after "Restore automatic"; `source` is the `ClassRoleSource` token the weight resolves to after
  the save (`project`, `weight`, `aliases` or `legacy_positional`). Role tokens are never
  translated.
- **Subscriber:** `EventDispatcher._on_class_roles_changed` (registered once per GUI in
  `register_event_bus_handlers`, so a save from the global dialog with no project open is still
  heard) writes the status bar — the roles apply from the next detector load / worker start — and
  calls `gui.class_roles_context.refresh()`, which re-resolves the project weight's roles for the
  overlays and the class names offered by the analysis-window editor.
- **Related (#645):** every payload that carries detections to the UI —
  `DetectionOverlayPayload` (`UI_UPDATE_DETECTION_OVERLAY`), `FrameDisplayPayload`
  (`UI_DISPLAY_FRAME`), `UIUpdateLiveFramePayload` (`UI_UPDATE_LIVE_FRAME`) and the batch worker's
  `frame` message (inside the `info` handed to `on_frame_processed`) — carries
  `class_roles: {class id: role token}`, the map the DETECTOR that produced the detections
  resolved (`class_roles.overlay_class_roles`). `{}` means a legacy alias/positional map (7.2
  colours); the UI draws with the published map even when its own resolution differs. Only `None`
  (a publisher that knows no map) falls back to `gui.overlay_class_roles`.

### 3.5. Live Analysis Window State (v8)

| Event Name                      | Payload Requirements                                                                       | Description                                  |
| ------------------------------- | ------------------------------------------------------------------------------------------ | -------------------------------------------- |
| `ANALYSIS_WINDOW_STATE_CHANGED` | `AnalysisWindowStatePayload(state, t_s, reason, on_start_not_met, on_stop, experiment_id, aquarium_id, source, frame, start_t_s, start_frame, video_index)` | Phase of the analysis window changed: the live session's (`source="live"`) or the one of the pre-recorded video being shown (`source="video"`, display only).   |

- **Publisher:** `FrameProcessingMixin._post_window_state` (`core/recording/frame_processing_pipeline.py`)
  computes the payload on the processing thread and publishes it through `root.after(0, ...)`,
  i.e. on the Tk thread (`EventBusV2.publish` is synchronous). Published once when the session's
  runtime is armed and on every phase change.
- **Payload:** `state` is a `core.recording.condition_runtime.WindowPhase` token —
  `waiting_start`, `in_analysis`, `finished`, `start_not_met`. `t_s` is the START instant while
  in analysis and the STOP instant once finished, in seconds on the session's capture clock;
  `None` while waiting or when never met.
- **Subscriber:** `EventDispatcher._on_analysis_window_state_changed` →
  `DialogManager.show_analysis_window_state`: the external-trigger notice becomes a generic
  "waiting for the start condition" banner (highlighted while waiting / never met), and the
  status bar carries the same sentence (ad hoc sessions have no project banner).

---

## 4. How to Use (Implementation Patterns)

### 4.1. Publishing an Event (Publisher)

Use when an action occurs that other components need to know about.

```python
from zebtrack.ui.event_bus_v2 import Event, UIEvents

if self.event_bus_v2:
    self.event_bus_v2.publish(Event(
        type=UIEvents.ZONES_UPDATED,
        data={'zone_data': new_zone_data},
        source='MyComponent'
    ))
```

### 4.2. Subscribing to an Event (Subscriber)

Typically implemented in the `UICoordinator`.

```python
self.event_bus.subscribe(UIEvents.ZONES_UPDATED, self._on_zones_updated)

def _on_zones_updated(self, data: dict):
    zone_data = data.get('zone_data')
    # React to the data...
```

---

## 5. Track ID Convention

**Global ID = `aquarium_id * 1000 + local_track_id`**

- Aquarium 0: 0 - 999
- Aquarium 1: 1000 - 1999
- Aquarium 2: 2000 - 2999

---

## 5. Payloads & Types

### 5.1. ZoneData

Zones must be serialized using `ZoneManager.zone_data_to_dict()` before being sent across boundaries (e.g., to the `ProcessingWorker`).

### 5.2. Processing Stats

Published via `PROCESSING_STATS_UPDATED`:

```json
{
  "fps": 30.5,
  "frame": 500,
  "total_frames": 1800,
  "eta_seconds": 42
}
```
