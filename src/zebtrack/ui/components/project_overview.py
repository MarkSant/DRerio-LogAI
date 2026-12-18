"""Project overview widget component - project status and video tree display."""

import tkinter as tk
from tkinter import StringVar, ttk
from typing import Any

import structlog

from zebtrack.i18n import _
from zebtrack.ui import payloads
from zebtrack.ui.components.base import BaseWidget
from zebtrack.ui.event_bus_v2 import EventBusV2, UIEvents
from zebtrack.ui.terminology import term

log = structlog.get_logger()


class ProjectOverviewWidget(BaseWidget):
    """
    Reusable project overview widget displaying project status and video tree.

    Provides:
    - Project status summary cards
    - Video tree with hierarchy (group > day > subject)
    - Video status indicators
    - Context menu for video actions

    Events emitted:
    - project.video_selected: User selected a video from tree
    - project.video_double_click: User double-clicked a video
    - project.video_right_click: User right-clicked a video
    - project.refresh_requested: User requested overview refresh
    """

    def __init__(self, parent, event_bus: EventBusV2 | None = None, **kwargs):
        """
        Initialize the project overview widget.

        Args:
            parent: Parent Tkinter widget
            event_bus: Optional event bus for emitting events
            **kwargs: Additional arguments passed to BaseWidget
        """
        # Status tracking
        self.project_status_vars: dict[str, StringVar] = {}

        # Widget references
        self.project_overview_tree: ttk.Treeview | None = None
        self.status_cards_frame: ttk.Frame | None = None

        # Reverse mapping: treeview iid → video_path
        self._iid_to_path: dict[str, str] = {}
        self._iid_to_report_path: dict[str, str] = {}

        # Reverse mapping: treeview iid (group/day/subject nodes only) →
        # {"group": ..., "day": ..., "subject": ...}. Lets callers resolve
        # which scheduled session is selected without re-parsing iid strings.
        self._iid_to_scope: dict[str, dict[str, Any]] = {}

        super().__init__(parent, event_bus=event_bus, **kwargs)

    def _build_ui(self) -> None:
        """Build the project overview widget UI."""
        # Title
        title_label = ttk.Label(
            self, text=_("Project Overview"), font=("TkDefaultFont", 12, "bold")
        )
        title_label.pack(pady=(0, 10))

        # Status cards
        self._build_status_cards()

        # Video tree
        self._build_video_tree()

    def _build_status_cards(self) -> None:
        """Build the status summary cards."""
        self.status_cards_frame = ttk.Frame(self)
        self.status_cards_frame.pack(fill="x", pady=(0, 10))

        # Create status cards in a grid
        status_types = [
            ("total", "📊", _("Total")),
            ("pending", "⏳", _("Pending")),
            ("processing", "🔁", _("Processing")),
            ("processed", "📦", _("With data")),
            ("complete", "✅", _("Completed")),
            ("failed", "⚠️", _("Failed")),
        ]

        for idx, (status_key, icon, label) in enumerate(status_types):
            card = ttk.Frame(self.status_cards_frame, relief="raised", borderwidth=1)
            card.grid(row=idx // 3, column=idx % 3, padx=2, pady=2, sticky="ew")

            # Compact horizontal layout: icon + number + label
            ttk.Label(card, text=icon, font=("TkDefaultFont", 10)).pack(side="left", padx=(5, 2))

            self.project_status_vars[status_key] = StringVar(value="0")
            ttk.Label(
                card,
                textvariable=self.project_status_vars[status_key],
                font=("TkDefaultFont", 10, "bold"),
            ).pack(side="left", padx=2)

            ttk.Label(card, text=label, font=("TkDefaultFont", 9)).pack(side="left", padx=(2, 5))

        # Configure grid weights
        for i in range(3):
            self.status_cards_frame.columnconfigure(i, weight=1)

    def _build_video_tree(self) -> None:
        """Build the video tree view."""
        tree_frame = ttk.LabelFrame(self, text=_("Project Videos"), padding=10)
        tree_frame.pack(fill="both", expand=True)

        # Tree controls
        controls_frame = ttk.Frame(tree_frame)
        controls_frame.pack(fill="x", pady=(0, 5))

        ttk.Button(controls_frame, text=_("🔄 Refresh"), command=self._on_refresh_clicked).pack(
            side="right"
        )

        # Treeview
        tree_container = ttk.Frame(tree_frame)
        tree_container.pack(fill="both", expand=True)

        from zebtrack.ui.window_utils import create_scrollbar

        self.project_overview_tree = ttk.Treeview(
            tree_container,
            columns=("status", "metadata"),
            show="tree headings",
            height=12,
            # "extended" (not "browse") so Ctrl/Shift-click can queue several
            # videos for one analysis run. Callers that only want one row still
            # read ``selection()[0]`` and are unaffected.
            selectmode="extended",
        )
        self.project_overview_tree.heading("#0", text=_("Videos"))
        self.project_overview_tree.heading("status", text=_("Status"))
        self.project_overview_tree.heading("metadata", text=_("Metadata"))

        self.project_overview_tree.column("#0", width=250, minwidth=150, stretch=True)
        self.project_overview_tree.column("status", width=80, minwidth=60, anchor="center")
        self.project_overview_tree.column("metadata", width=350, minwidth=200, stretch=True)

        scrollbar = create_scrollbar(
            tree_container, orient="vertical", command=self.project_overview_tree.yview
        )
        self.project_overview_tree.configure(yscrollcommand=scrollbar.set)
        self.project_overview_tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        # Bind events
        self.project_overview_tree.bind("<<TreeviewSelect>>", self._on_video_selected)
        self.project_overview_tree.bind("<Double-Button-1>", self._on_video_double_click)
        self.project_overview_tree.bind("<Button-3>", self._on_video_right_click)

        # Legend
        self._build_legend(tree_frame)

    def _build_legend(self, parent) -> None:
        """Build the status legend."""
        legend_frame = ttk.Frame(parent)
        legend_frame.pack(fill="x", pady=(5, 0))

        # Define symbols locally to avoid circular imports
        symbols = {
            "arena": "\U0001f3df",
            "rois": "\U0001f3af",
            "trajectory": "\U0001f9ed",
            "summary": "\u03a3",
        }

        legend_text = _(
            "Legend: {arena} Arena | {rois} ROIs | {trajectory} Trajectory | {summary} Summary"
        ).format(
            arena=symbols["arena"],
            rois=symbols["rois"],
            trajectory=symbols["trajectory"],
            summary=symbols["summary"],
        )

        ttk.Label(
            legend_frame, text=legend_text, font=("TkDefaultFont", 8), foreground="#555555"
        ).pack(anchor="w")

    # Event handlers

    def _on_refresh_clicked(self) -> None:
        """Handle refresh button click."""
        self.emit_event(
            UIEvents.PROJECT_REFRESH_REQUESTED, payloads.ProjectRefreshRequestedPayload()
        )

    # ==================================================================
    # Canonical selection resolution
    # ==================================================================
    #
    # ``_iid_to_path`` is the ONLY authoritative map from a tree row to a video
    # file. ``add_tree_item`` never sets Treeview tags, and the ``values`` tuple
    # holds just (status, metadata) -- so any caller that reads tags or values to
    # find a path silently resolves nothing. Two callers used to do exactly that,
    # which is why "Load video" did nothing and no button could tell what was
    # selected. Everything that needs a path goes through these two methods.

    def resolve_video_path(self, item_id: str) -> str | None:
        """Return the video path behind one row, or ``None`` if it is not a video.

        Group, day, subject and partial-report rows legitimately have no video, so
        ``None`` is an ordinary answer here, not a failure.
        """
        if not item_id:
            return None

        video_path = self._iid_to_path.get(item_id)
        if video_path:
            return str(video_path)

        # Legacy fallback: some trees (and older tests) carry the path in a tag.
        tree = self.project_overview_tree
        if tree is not None:
            try:
                tags = tree.item(item_id, "tags") or ()
            except tk.TclError:
                return None
            for tag in tags:
                if tag and not str(tag).startswith("status_"):
                    return str(tag)
        return None

    def resolve_selected_video_paths(self) -> list[str]:
        """Return the videos covered by the current selection, in tree order.

        Selecting a group, day or subject row resolves to every video beneath it.
        Returning nothing for a parent row would reproduce the exact "I clicked
        and nothing happened" failure this method exists to fix. Duplicates are
        collapsed so that selecting both a parent and one of its children does not
        queue the same video twice.
        """
        tree = self.project_overview_tree
        if tree is None:
            return []

        try:
            selection = tree.selection()
        except tk.TclError:
            return []

        paths: list[str] = []
        seen: set[str] = set()

        def _collect(item_id: str) -> None:
            video_path = self.resolve_video_path(item_id)
            if video_path and video_path not in seen:
                seen.add(video_path)
                paths.append(video_path)
            try:
                children = tree.get_children(item_id)
            except tk.TclError:
                return
            for child in children:
                _collect(child)

        for item_id in selection:
            _collect(item_id)

        return paths

    def _on_video_selected(self, event) -> None:
        """Handle video selection in tree."""
        if self.project_overview_tree:
            selection = self.project_overview_tree.selection()
            if selection:
                item_id = selection[0]
                video_path = self._iid_to_path.get(item_id)
                if video_path:
                    self.emit_event(
                        UIEvents.PROJECT_VIDEO_SELECTED,
                        payloads.ProjectVideoSelectedPayload(video_path=video_path),
                    )
                else:
                    log.debug(
                        "project_overview.video_selected.no_path",
                        item_id=item_id,
                    )

    def _on_video_double_click(self, event) -> None:
        """Handle video double-click in tree."""
        if self.project_overview_tree:
            selection = self.project_overview_tree.selection()
            if selection:
                item_id = selection[0]
                self.emit_event(
                    UIEvents.PROJECT_VIDEO_DOUBLE_CLICK_WIDGET,
                    payloads.ItemIdPayload(item_id=item_id),
                )

    def _on_video_right_click(self, event) -> None:
        """Handle video right-click in tree."""
        # Get item at click position
        if self.project_overview_tree:
            item_id = self.project_overview_tree.identify_row(event.y)
            if item_id:
                self.project_overview_tree.selection_set(item_id)
                self.emit_event(
                    UIEvents.PROJECT_VIDEO_RIGHT_CLICK_WIDGET,
                    payloads.ProjectContextMenuClickPayload(
                        item_id=item_id, x=event.x_root, y=event.y_root
                    ),
                )

    def get_selected_scope(self) -> dict[str, Any] | None:
        """Resolve the (group, day, subject) scope of the current tree selection.

        Video and partial-report leaves aren't registered directly — they
        inherit their nearest ancestor's (subject/day/group) scope by walking
        up ``Treeview.parent()``. Returns ``None`` if nothing is selected or
        the tree no longer exists.
        """
        tree = self.project_overview_tree
        if tree is None:
            return None
        selection = tree.selection()
        if not selection:
            return None

        item_id: str = selection[0]
        while item_id:
            scope = self._iid_to_scope.get(item_id)
            if scope is not None:
                return scope
            try:
                item_id = tree.parent(item_id)
            except tk.TclError:
                return None
        return None

    # Public API for updating widget state

    def update_summary(self, status_counts: dict[str, int]) -> None:
        """
        Update summary cards (alias for update_status_counts).

        Args:
            status_counts: Dictionary mapping status keys to counts
        """
        self.update_status_counts(status_counts)

    def update_legend(self) -> None:
        """Update the legend display (placeholder)."""
        pass

    def update_status_counts(self, counts: dict[str, int]) -> None:
        """
        Update the status card counts.

        Args:
            counts: Dictionary mapping status keys to counts
        """
        for status_key, count in counts.items():
            if status_key in self.project_status_vars:
                self.project_status_vars[status_key].set(str(count))

    def clear_tree(self) -> None:
        """Clear all items from the video tree."""
        if self.project_overview_tree:
            for item in self.project_overview_tree.get_children():
                self.project_overview_tree.delete(item)

    def add_tree_item(self, item_id: str, text: str, parent: str = "", values: tuple = ()) -> None:
        """
        Add an item to the video tree.

        Args:
            item_id: Unique identifier for the item
            text: Display text for the item
            parent: Parent item ID (empty string for root items)
            values: Tuple of values for the columns
        """
        if self.project_overview_tree:
            self.project_overview_tree.insert(parent, "end", iid=item_id, text=text, values=values)

    def expand_tree_item(self, item_id: str) -> None:
        """Expand a tree item to show its children."""
        if self.project_overview_tree:
            self.project_overview_tree.item(item_id, open=True)

    def update_tree(self, snapshot: list[dict]) -> None:
        """Update tree with new snapshot data."""
        hierarchy_data = {"groups": snapshot}
        # Build simplified video index for context menus
        video_index = {}
        for group in snapshot:
            for day in group.get("days", []):
                for subject in day.get("subjects", []):
                    for video in subject.get("videos", []):
                        if "path" in video:
                            video_index[video["path"]] = video

        self.populate_tree_with_hierarchy(hierarchy_data, video_index)

    def _add_video_item(self, video: dict, parent: str) -> None:
        """Insert one video row under ``parent`` and remember the path behind its id."""
        video_id = video["id"]
        video_path = video.get("path", "")
        if video_path:
            self._iid_to_path[video_id] = video_path

        self.add_tree_item(
            item_id=video_id,
            parent=parent,
            text=video["display_name"],
            values=(video["status"], video["data_badges"]),
        )

    def populate_tree_with_hierarchy(self, hierarchy_data: dict, video_index: dict) -> None:
        """
        Populate the tree with pre-formatted hierarchy data.

        Args:
            hierarchy_data: Dictionary with structure:
                {
                    'groups': [
                        {
                            'id': str,
                            'display': str,
                            'status_summary': str,
                            'data_summary': str,
                            'days': [
                                {
                                    'id': str,
                                    'title': str,
                                    'status': str,
                                    'data': str,
                                    'subjects': [
                                        {
                                            'id': str,
                                            'label': str,
                                            'status': str,
                                            'data': str,
                                            'videos': [
                                                {
                                                    'id': str,
                                                    'display_name': str,
                                                    'status': str,
                                                    'data_badges': str,
                                                    'path': str (optional)
                                                }
                                            ],
                                            'trials': [   # optional: only with trials
                                                {
                                                    'id': int,
                                                    'label': str,
                                                    'status': str,
                                                    'data': str,
                                                    'video_ids': [str]  # ids in 'videos'
                                                }
                                            ]
                                        }
                                    ],
                                    'partial_reports': [
                                        {
                                            'id': str,
                                            'label': str,
                                            'file_name': str,
                                            'file_path': str,
                                        }
                                    ]
                                }
                            ]
                        }
                    ]
                }
            video_index: Dictionary mapping video paths to video metadata
        """
        # Clear existing tree
        self.clear_tree()

        # Reset reverse mapping
        self._iid_to_path = {}
        self._iid_to_report_path = {}
        self._iid_to_scope = {}

        # Store video index reference (for context menus, etc.)
        self._video_index = video_index

        # Build tree from hierarchy data
        for group in hierarchy_data.get("groups", []):
            group_id = f"group_{group['id']}"

            # Add group node
            self.add_tree_item(
                item_id=group_id,
                text=group.get("label", f"🏷️ {group.get('display', _('Group'))}"),
                values=(group.get("status_summary", ""), group.get("data_summary", "")),
            )
            self.expand_tree_item(group_id)
            self._iid_to_scope[group_id] = {"group": group["id"], "day": None, "subject": None}

            # Add days
            for day in group.get("days", []):
                day_id = f"day_{group['id']}_{day['id']}"

                self.add_tree_item(
                    item_id=day_id,
                    parent=group_id,
                    text=f"📅 {day['title']}",
                    values=(day["status"], day["data"]),
                )
                self._iid_to_scope[day_id] = {
                    "group": group["id"],
                    "day": day["id"],
                    "subject": None,
                }

                # Add subjects
                for subject in day.get("subjects", []):
                    subject_id = f"subject_{group['id']}_{day['id']}_{subject['id']}"

                    self.add_tree_item(
                        item_id=subject_id,
                        parent=day_id,
                        text=subject.get(
                            "label",
                            term(
                                "subject.label",
                                hierarchy_data.get("terms_model"),
                                label=subject["id"],
                            ),
                        ),
                        values=(subject.get("status", ""), subject.get("data", "")),
                    )
                    self._iid_to_scope[subject_id] = {
                        "group": group["id"],
                        "day": day["id"],
                        "subject": subject["id"],
                    }

                    # Add videos: the ones no trial claims hang from the subject, as
                    # they always did; each trial (only in a project with trials) is a
                    # node of its own under the subject and holds its videos. A trial
                    # row's scope is its subject's plus ``trial`` (TASK-089 S5), so
                    # starting a recording from it (or from one of its videos) records
                    # THAT trial again; a video outside any trial keeps the subject's.
                    trials = subject.get("trials") or []
                    in_a_trial = {vid for trial in trials for vid in trial["video_ids"]}
                    videos_by_id = {video["id"]: video for video in subject.get("videos", [])}
                    for video in subject.get("videos", []):
                        if video["id"] not in in_a_trial:
                            self._add_video_item(video, subject_id)

                    for trial in trials:
                        trial_iid = f"trial_{group['id']}_{day['id']}_{subject['id']}_{trial['id']}"
                        self.add_tree_item(
                            item_id=trial_iid,
                            parent=subject_id,
                            text=trial["label"],
                            values=(trial.get("status", ""), trial.get("data", "")),
                        )
                        self._iid_to_scope[trial_iid] = {
                            "group": group["id"],
                            "day": day["id"],
                            "subject": subject["id"],
                            "trial": trial["id"],
                        }
                        for video_id in trial["video_ids"]:
                            self._add_video_item(videos_by_id[video_id], trial_iid)

                partial_reports = day.get("partial_reports", [])
                if partial_reports:
                    partial_node_id = f"partial_reports_{group['id']}_{day['id']}"
                    self.add_tree_item(
                        item_id=partial_node_id,
                        parent=day_id,
                        text=_("🧾 Partial Reports"),
                        values=("", ""),
                    )

                    for report in partial_reports:
                        report_id = report["id"]
                        report_path = report.get("file_path", "")
                        if report_path:
                            self._iid_to_report_path[report_id] = report_path

                        self.add_tree_item(
                            item_id=report_id,
                            parent=partial_node_id,
                            text=report.get("label", report.get("file_name", _("Partial Report"))),
                            values=("", report.get("file_name", "")),
                        )
