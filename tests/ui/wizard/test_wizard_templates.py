import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from zebtrack.analysis.aggregation_policy import (
    AGGREGATION_KEY,
    default_report_aggregation,
    resolve_report_aggregation,
    set_report_aggregation,
)
from zebtrack.core.conditions.presets import barnes_maze_preset, external_trigger_preset
from zebtrack.core.services.experiment_profile import (
    AnimalModel,
    ProtocolId,
    resolve_experiment_profile,
)
from zebtrack.ui.wizard import templates
from zebtrack.ui.wizard.templates import (
    NO_TRIALS_TEMPLATE_SCHEMA_VERSION,
    NOTE_ANALYSIS_WINDOW_DROPPED,
    NOTE_CLASS_ROLES_DROPPED,
    NOTE_EXPERIMENT_PROFILE_NORMALISED,
    NOTE_EXTERNAL_TRIGGER_CONVERTED,
    NOTE_REPORT_AGGREGATION_DROPPED,
    NOTE_REPORT_AGGREGATION_REPAIRED,
    NOTE_TRIAL_PATTERN_DROPPED,
    TEMPLATE_SCHEMA_VERSION,
    TemplateManager,
    builtin_templates_dir,
    format_template_banner,
    migrate_template,
    protocol_window_spec,
    template_migration_note_text,
)


def _need(value):
    """A widget the test just built must exist; narrows ``X | None`` for mypy."""
    assert value is not None
    return value


_TRIGGER_WINDOW = external_trigger_preset().model_dump(mode="json", by_alias=True)


class TestTemplateManager:
    @pytest.fixture(autouse=True)
    def setup(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.templates_dir = Path(self._tmpdir.name)
        self.manager = TemplateManager(templates_dir=self.templates_dir)
        yield
        self._tmpdir.cleanup()

    def test_save_template_to_custom_path(self):
        destination = self.templates_dir / "custom" / "meu_template.json"

        payload = {
            "project_type": "experimental",
            "num_aquariums": 2,
        }

        saved = self.manager.save_template(
            "Template Manual",
            payload,
            destination_path=destination,
        )

        assert saved
        assert destination.exists()

        with open(destination, encoding="utf-8") as handle:
            data = json.load(handle)

        assert data["name"] == "Template Manual"
        assert data["project_type"] == "experimental"

    def test_load_template_from_path(self):
        """The raw loader returns the file verbatim -- including legacy values.

        ``"exploratory"`` is a project type this wizard no longer offers, but
        the loader must not silently rewrite a user's file. Normalization to a
        selectable type happens later, in ``DiscoveryStep`` (see
        ``ProjectType.normalize``).
        """
        template_path = self.templates_dir / "externo.json"
        template_path.write_text(
            json.dumps({"name": "Externo", "project_type": "exploratory"}),
            encoding="utf-8",
        )

        loaded = self.manager.load_template_from_path(template_path)
        assert loaded is not None
        assert loaded["name"] == "Externo"
        assert loaded["project_type"] == "exploratory"

    def test_save_template_includes_live_capture_and_behavioral(self):
        """Schema v3: LiveConfig (incl. camera) + behavioral_analysis are persisted.

        The camera is safe to store because LiveConfigStep reconciles it against
        the host hardware on load (graceful fallback when absent).
        """
        payload = {
            "project_type": "live",
            # Live capture block (Step 3), camera included.
            "camera_index": 2,
            "camera_friendly_name": "Cam Y",
            "use_arduino": True,
            "arduino_port": "COM7",
            "external_trigger_mode": True,
            "use_timed_recording": True,
            "recording_duration_s": 600.0,
            "use_countdown": True,
            "countdown_duration_s": 15,
            "preserve_real_aquarium_shape": True,
            "selected_live_mode": "MULTI",
            # Behavioral analysis (Step 4).
            "behavioral_analysis": {"freezing": True},
            # Experimental design (Step 2).
            "experiment_days": 5,
            "num_groups": 3,
            "subjects_per_group": 6,
            "group_names": ["g1", "g2", "g3"],
        }

        assert self.manager.save_template("Live T", payload)

        with open(self.templates_dir / "live_t.json", encoding="utf-8") as handle:
            data = json.load(handle)

        assert data["schema_version"] == 5
        for key, expected in payload.items():
            assert data[key] == expected, f"{key!r} not persisted correctly"


@pytest.mark.gui
class TestApplyTemplateData:
    """DiscoveryStep._apply_template_data must seed wizard_data with every
    step's keys so steps 2-4 repopulate from a loaded template."""

    @pytest.fixture(autouse=True)
    def setup(self, wizard_dependencies):
        self.root = wizard_dependencies["root"]

    def test_apply_template_populates_design_live_and_behavioral_keys(self):
        from zebtrack.ui.wizard.discovery_step import DiscoveryStep

        wizard_data: dict = {}
        step = DiscoveryStep(self.root, wizard_data)
        step.build_ui()

        template = {
            "name": "T",
            "project_type": "live",
            "experiment_days": 3,
            "num_groups": 2,
            "subjects_per_group": 4,
            "group_names": ["A", "B"],
            "camera_index": 1,
            "camera_friendly_name": "Cam X",
            "use_arduino": True,
            "arduino_port": "COM5",
            "external_trigger_mode": True,
            "use_timed_recording": False,
            "recording_duration_s": 120.0,
            "use_countdown": False,
            "countdown_duration_s": 5,
            "preserve_real_aquarium_shape": True,
            "selected_live_mode": "SINGLE",
            "behavioral_analysis": {"enabled": True},
            # v4: the legacy trigger flag is taken verbatim (no conversion).
            "schema_version": 4,
        }

        step._apply_template_data(template, "T.json")

        expected_keys = [
            "experiment_days",
            "num_groups",
            "subjects_per_group",
            "group_names",
            "camera_index",
            "camera_friendly_name",
            "use_arduino",
            "arduino_port",
            "external_trigger_mode",
            "use_timed_recording",
            "recording_duration_s",
            "use_countdown",
            "countdown_duration_s",
            "preserve_real_aquarium_shape",
            "selected_live_mode",
            "behavioral_analysis",
        ]
        for key in expected_keys:
            assert wizard_data[key] == template[key], f"{key!r} not applied to wizard_data"

    def test_builtin_rodent_template_prefills_the_behavioural_widget(self):
        """#695: loading the shipped template fills the calibration step's widget."""
        from zebtrack.ui.components.behavioral_config_widget import BehavioralConfigWidget
        from zebtrack.ui.wizard.discovery_step import DiscoveryStep
        from zebtrack.ui.wizard.templates import RODENT_TOP_DOWN_TEMPLATE, builtin_templates_dir

        path = builtin_templates_dir() / RODENT_TOP_DOWN_TEMPLATE
        wizard_data: dict = {}
        step = DiscoveryStep(self.root, wizard_data)
        step.build_ui()
        step._apply_template_data(json.loads(path.read_text(encoding="utf-8")), path)

        widget = BehavioralConfigWidget(self.root)
        widget.set_values(wizard_data["behavioral_analysis"])
        values = widget.get_values()

        assert values["aquarium_perspective"] == "top_down"
        assert values["geotaxis_enabled"] is False
        assert values["thigmotaxis_distance_cm"] == 15.0
        assert values["max_plausible_speed_cm_s"] == 100.0
        assert widget.validate() == (True, [])

    def test_v3_trigger_template_arrives_as_an_analysis_window(self):
        from zebtrack.ui.wizard.discovery_step import DiscoveryStep

        wizard_data: dict = {}
        step = DiscoveryStep(self.root, wizard_data)
        step.build_ui()

        step._apply_template_data(
            {
                "name": "Old",
                "schema_version": 3,
                "use_arduino": True,
                "external_trigger_mode": True,
            },
            "Old.json",
        )

        assert wizard_data["external_trigger_mode"] is False
        assert wizard_data["analysis_window"] == _TRIGGER_WINDOW
        assert wizard_data["template_metadata"]["migration_notes"] == [
            NOTE_EXTERNAL_TRIGGER_CONVERTED
        ]
        assert wizard_data["template_metadata"]["schema_version"] == 3

    def test_loading_a_template_without_window_clears_the_previous_one(self):
        from zebtrack.ui.wizard.discovery_step import DiscoveryStep

        wizard_data: dict = {}
        step = DiscoveryStep(self.root, wizard_data)
        step.build_ui()
        step._apply_template_data(
            {"schema_version": 3, "use_arduino": True, "external_trigger_mode": True}, "a.json"
        )

        step._apply_template_data({"schema_version": 4, "analysis_window": None}, "b.json")

        assert wizard_data["analysis_window"] is None
        assert "migration_notes" not in wizard_data["template_metadata"]

    def test_v5_class_roles_reach_wizard_data(self):
        from zebtrack.ui.wizard.discovery_step import DiscoveryStep

        wizard_data: dict = {}
        step = DiscoveryStep(self.root, wizard_data)
        step.build_ui()

        step._apply_template_data(
            {"schema_version": 5, "model_overrides": {"class_roles": {"Rat": "subject"}}},
            "rat.json",
        )

        assert wizard_data["template_class_roles"] == {
            "class_roles": {"rat": "subject"},
            "class_roles_weight_sha256": None,
        }

    def test_v4_template_clears_the_previous_class_roles(self):
        from zebtrack.ui.wizard.discovery_step import DiscoveryStep

        wizard_data: dict = {}
        step = DiscoveryStep(self.root, wizard_data)
        step.build_ui()
        step._apply_template_data(
            {"schema_version": 5, "model_overrides": {"class_roles": {"rat": "subject"}}},
            "a.json",
        )

        step._apply_template_data({"schema_version": 4, "name": "Old"}, "old.json")

        assert wizard_data["template_class_roles"] is None
        assert wizard_data["template_metadata"]["schema_version"] == 4


class TestFormatTemplateBanner:
    def test_banner_with_name_and_path(self):
        banner = format_template_banner(
            {
                "name": "Template Banner",
                "path": "C:/tmp/template_banner.json",
            }
        )

        assert "Template Banner" in banner
        assert "template_banner.json" in banner

    def test_banner_without_metadata(self):
        assert format_template_banner(None) == ""
        assert format_template_banner({}) == ""


class TestSaveTemplateAnalysisWindow:
    def test_window_is_saved_with_the_template(self, tmp_path: Path):
        manager = TemplateManager(templates_dir=tmp_path)
        window = barnes_maze_preset().model_dump(mode="json", by_alias=True)

        assert manager.save_template("Barnes", {"analysis_window": window})

        data = json.loads((tmp_path / "barnes.json").read_text(encoding="utf-8"))
        assert data["schema_version"] == NO_TRIALS_TEMPLATE_SCHEMA_VERSION == 5
        assert data["analysis_window"] == window

    def test_saved_template_loads_back_unchanged(self, tmp_path: Path):
        manager = TemplateManager(templates_dir=tmp_path)
        window = barnes_maze_preset().model_dump(mode="json", by_alias=True)
        manager.save_template("Barnes", {"analysis_window": window})

        migrated, notes = migrate_template(manager.load_template("Barnes") or {})

        assert migrated["analysis_window"] == window
        assert notes == ()


class TestMigrateTemplate:
    """Pure v3 -> v4 migration (no Tk)."""

    def test_v3_external_trigger_becomes_an_arduino_window(self):
        template: dict[str, Any] = {
            "schema_version": 3,
            "use_arduino": True,
            "external_trigger_mode": True,
        }

        migrated, notes = migrate_template(template)

        assert migrated["analysis_window"] == _TRIGGER_WINDOW
        assert migrated["analysis_window"]["start"] == {
            "kind": "external",
            "source": "arduino",
            "code": 1,
        }
        assert migrated["analysis_window"]["stop"]["code"] == 0
        assert migrated["external_trigger_mode"] is False
        assert notes == (NOTE_EXTERNAL_TRIGGER_CONVERTED,)

    def test_input_is_not_modified(self):
        template: dict[str, Any] = {"schema_version": 3, "external_trigger_mode": True}

        migrate_template(template)

        assert template == {"schema_version": 3, "external_trigger_mode": True}

    def test_schema_version_is_kept_as_found(self):
        migrated, _notes = migrate_template({"schema_version": 3, "external_trigger_mode": True})

        assert migrated["schema_version"] == 3

    def test_v3_without_trigger_has_no_window(self):
        migrated, notes = migrate_template(
            {"schema_version": 3, "external_trigger_mode": False, "use_arduino": True}
        )

        assert migrated["analysis_window"] is None
        assert migrated["external_trigger_mode"] is False
        assert notes == ()

    def test_v3_stray_window_is_replaced(self):
        """v3 had no window; a key there is not trusted."""
        migrated, _notes = migrate_template(
            {"schema_version": 3, "analysis_window": {"version": 1}}
        )

        assert migrated["analysis_window"] is None

    @pytest.mark.parametrize("version", [None, "x", True, 1, 2])
    def test_unversioned_or_older_templates_are_legacy(self, version: Any):
        template: dict[str, Any] = {"external_trigger_mode": True}
        if version is not None:
            template["schema_version"] = version

        migrated, notes = migrate_template(template)

        assert migrated["analysis_window"] == _TRIGGER_WINDOW
        assert notes == (NOTE_EXTERNAL_TRIGGER_CONVERTED,)

    def test_v4_window_is_kept(self):
        window = barnes_maze_preset().model_dump(mode="json", by_alias=True)

        migrated, notes = migrate_template({"schema_version": 4, "analysis_window": window})

        assert migrated["analysis_window"] == window
        assert notes == ()

    def test_v4_trigger_flag_is_not_converted(self):
        """A v4 file wrote its flag knowing windows exist; it is left alone."""
        migrated, notes = migrate_template(
            {"schema_version": 4, "external_trigger_mode": True, "analysis_window": None}
        )

        assert migrated["external_trigger_mode"] is True
        assert migrated["analysis_window"] is None
        assert notes == ()

    def test_v4_without_window_key(self):
        migrated, notes = migrate_template({"schema_version": 4})

        assert migrated["analysis_window"] is None
        assert notes == ()

    def test_v4_unreadable_window_is_dropped_with_a_note(self):
        migrated, notes = migrate_template(
            {"schema_version": 4, "analysis_window": {"version": 1, "start": {"kind": "?"}}}
        )

        assert migrated["analysis_window"] is None
        assert notes == (NOTE_ANALYSIS_WINDOW_DROPPED,)

    def test_v4_window_is_normalized(self):
        """A hand-written window gains its defaults: the project stores one canonical form."""
        migrated, _notes = migrate_template(
            {
                "schema_version": 4,
                "analysis_window": {"start": {"kind": "external", "source": "manual"}},
            }
        )

        assert migrated["analysis_window"] == {
            "version": 1,
            "start": {"kind": "external", "source": "manual", "code": None},
            "stop": None,
            "on_start_not_met": "whole_recording",
            "on_stop": "mark",
        }

    def test_note_texts(self):
        converted = template_migration_note_text(NOTE_EXTERNAL_TRIGGER_CONVERTED)
        assert converted.startswith("This template used 'External Trigger Mode'.")
        assert "code 1 starts it, code 0 stops it" in converted
        assert template_migration_note_text(NOTE_ANALYSIS_WINDOW_DROPPED).startswith(
            "The template's analysis window could not be read"
        )
        assert template_migration_note_text("unknown_note") == "unknown_note"


_BARNES_ROLES = {
    "arena": "arena",
    "experimenter": "context",
    "rat": "subject",
    "start_box": "context",
}
_SHA = "ab" * 32


class TestTemplateClassRoles:
    """#646: v5 templates keep the class roles BY NAME, with the weight's sha."""

    def _saved(self, tmp_path: Path, wizard_data: dict[str, Any]) -> dict[str, Any]:
        manager = TemplateManager(templates_dir=tmp_path)
        assert manager.save_template("Roles", wizard_data)
        return json.loads((tmp_path / "roles.json").read_text(encoding="utf-8"))

    def test_edited_roles_are_saved_by_normalised_name_with_the_sha(self, tmp_path: Path):
        data = self._saved(
            tmp_path,
            {
                "class_roles": {" Rat ": "subject", "ARENA": "arena"},
                "class_roles_weight_sha256": _SHA,
            },
        )

        assert data["model_overrides"] == {
            "class_roles": {"rat": "subject", "arena": "arena"},
            "class_roles_weight_sha256": _SHA,
        }

    def test_loaded_template_roles_are_carried_forward(self, tmp_path: Path):
        block = {"class_roles": _BARNES_ROLES, "class_roles_weight_sha256": None}
        data = self._saved(tmp_path, {"class_roles": None, "template_class_roles": block})

        assert data["model_overrides"] == block

    def test_edited_roles_win_over_the_loaded_template(self, tmp_path: Path):
        data = self._saved(
            tmp_path,
            {
                "class_roles": {"mouse": "subject"},
                "class_roles_weight_sha256": _SHA.upper(),
                "template_class_roles": {"class_roles": _BARNES_ROLES},
            },
        )

        assert data["model_overrides"] == {
            "class_roles": {"mouse": "subject"},
            "class_roles_weight_sha256": _SHA,
        }

    def test_unreadable_edited_roles_fall_back_to_the_template(self, tmp_path: Path):
        data = self._saved(
            tmp_path,
            {
                "class_roles": {"rat": "boss"},
                "template_class_roles": {"class_roles": {"rat": "subject"}},
            },
        )

        assert data["model_overrides"]["class_roles"] == {"rat": "subject"}

    def test_no_roles_save_none(self, tmp_path: Path):
        assert self._saved(tmp_path, {"project_type": "live"})["model_overrides"] is None

    def test_saved_roles_load_back_unchanged(self, tmp_path: Path):
        manager = TemplateManager(templates_dir=tmp_path)
        manager.save_template(
            "Barnes", {"class_roles": _BARNES_ROLES, "class_roles_weight_sha256": _SHA}
        )

        migrated, notes = migrate_template(manager.load_template("Barnes") or {})

        assert migrated["model_overrides"] == {
            "class_roles": _BARNES_ROLES,
            "class_roles_weight_sha256": _SHA,
        }
        assert notes == ()

    def test_old_v4_template_still_loads(self, tmp_path: Path):
        """A v4 file on disk loads through the same path, with no class roles."""
        window = barnes_maze_preset().model_dump(mode="json", by_alias=True)
        path = tmp_path / "old_v4.json"
        path.write_text(
            json.dumps(
                {
                    "schema_version": 4,
                    "name": "Old v4",
                    "project_type": "experimental",
                    "num_aquariums": 2,
                    "analysis_window": window,
                }
            ),
            encoding="utf-8",
        )

        loaded = TemplateManager(templates_dir=tmp_path).load_template_from_path(path)
        assert loaded is not None
        migrated, notes = migrate_template(loaded)

        assert migrated["model_overrides"] is None
        assert migrated["analysis_window"] == window
        assert migrated["num_aquariums"] == 2
        assert migrated["schema_version"] == 4
        assert notes == ()

    def test_v4_stray_roles_are_not_trusted(self):
        migrated, notes = migrate_template(
            {"schema_version": 4, "model_overrides": {"class_roles": {"rat": "subject"}}}
        )

        assert migrated["model_overrides"] is None
        assert notes == ()

    def test_v5_roles_are_normalised(self):
        migrated, notes = migrate_template(
            {
                "schema_version": 5,
                "model_overrides": {
                    "class_roles": {"Start Box": "context", "RAT": "subject"},
                    "class_roles_weight_sha256": " " + _SHA.upper() + " ",
                },
            }
        )

        assert migrated["model_overrides"] == {
            "class_roles": {"start_box": "context", "rat": "subject"},
            "class_roles_weight_sha256": _SHA,
        }
        assert notes == ()

    @pytest.mark.parametrize("sha", ["abc", 42, None, "z" * 64, "a" * 63])
    def test_v5_invalid_sha_is_dropped_not_the_roles(self, sha: Any):
        migrated, notes = migrate_template(
            {
                "schema_version": 5,
                "model_overrides": {
                    "class_roles": {"rat": "subject"},
                    "class_roles_weight_sha256": sha,
                },
            }
        )

        assert migrated["model_overrides"] == {
            "class_roles": {"rat": "subject"},
            "class_roles_weight_sha256": None,
        }
        assert notes == ()

    @pytest.mark.parametrize(
        "block",
        [
            {"class_roles": {"rat": "boss"}},
            {"class_roles": {}},
            {"class_roles": ["rat"]},
            "rat",
        ],
    )
    def test_v5_unreadable_roles_are_dropped_with_a_note(self, block: Any):
        migrated, notes = migrate_template({"schema_version": 5, "model_overrides": block})

        assert migrated["model_overrides"] is None
        assert notes == (NOTE_CLASS_ROLES_DROPPED,)

    @pytest.mark.parametrize("block", [None, {}, {"class_roles": None}])
    def test_v5_without_roles(self, block: Any):
        template: dict[str, Any] = {"schema_version": 5}
        if block is not None:
            template["model_overrides"] = block

        migrated, notes = migrate_template(template)

        assert migrated["model_overrides"] is None
        assert notes == ()

    def test_window_and_roles_notes_are_both_kept(self):
        migrated, notes = migrate_template(
            {
                "schema_version": 5,
                "analysis_window": {"version": 1, "start": {"kind": "?"}},
                "model_overrides": {"class_roles": {"rat": "boss"}},
            }
        )

        assert notes == (NOTE_ANALYSIS_WINDOW_DROPPED, NOTE_CLASS_ROLES_DROPPED)
        assert migrated["analysis_window"] is None

    def test_roles_note_text(self):
        assert template_migration_note_text(NOTE_CLASS_ROLES_DROPPED).startswith(
            "The template's class roles could not be read"
        )


class TestBuiltinRodentTemplate:
    """#695: a shipped "rodent, top view" template carries the three rodent defaults."""

    @staticmethod
    def _rodent() -> dict[str, Any]:
        from zebtrack.ui.wizard.templates import RODENT_TOP_DOWN_TEMPLATE, builtin_templates_dir

        path = builtin_templates_dir() / RODENT_TOP_DOWN_TEMPLATE
        return json.loads(path.read_text(encoding="utf-8"))

    def test_it_lives_in_the_curated_resources_folder(self):
        from zebtrack.paths import repo_root
        from zebtrack.ui.wizard.templates import builtin_templates_dir

        assert builtin_templates_dir() == repo_root() / "resources" / "wizard_templates"

    def test_behavioural_block_is_the_rodent_one(self):
        migrated, notes = migrate_template(self._rodent())
        behavioural = migrated["behavioral_analysis"]

        assert notes == ()
        assert behavioural["aquarium_perspective"] == "top_down"
        assert behavioural["geotaxis_enabled"] is False
        assert 10.0 <= behavioural["thigmotaxis_distance_cm"] <= 20.0
        # A rat sprints well past the 50 cm/s zebrafish ceiling.
        assert behavioural["max_plausible_speed_cm_s"] > 50.0

    def test_behavioural_block_passes_the_wizard_model(self):
        from zebtrack.ui.wizard.models import BehavioralAnalysisData

        data = BehavioralAnalysisData.model_validate(self._rodent()["behavioral_analysis"])

        assert (
            data.max_plausible_speed_cm_s
            == self._rodent()["behavioral_analysis"]["max_plausible_speed_cm_s"]
        )

    def test_no_class_roles_are_invented_without_a_shipped_rodent_weight(self):
        migrated, _notes = migrate_template(self._rodent())

        # A shipped v5 file: the migration leaves the version as found.
        assert migrated["schema_version"] == 5
        assert migrated["model_overrides"] is None


class TestBuiltinTemplateInstall:
    """Curated templates reach the folder the wizard's Load dialog opens."""

    @staticmethod
    def _builtin(tmp_path: Path) -> Path:
        source = tmp_path / "builtin"
        source.mkdir()
        (source / "rodent.json").write_text(
            json.dumps({"name": "Rodent", "builtin_id": "rodent", "schema_version": 5}),
            encoding="utf-8",
        )
        (source / "legacy.json").write_text(json.dumps({"name": "Legacy"}), encoding="utf-8")
        return source

    def test_flagged_templates_are_installed_into_an_empty_folder(self, tmp_path):
        user_dir = tmp_path / "user"
        TemplateManager(templates_dir=user_dir, builtin_templates_dir=self._builtin(tmp_path))

        assert (user_dir / "rodent.json").exists()
        # Only templates that declare a builtin_id are shipped to users.
        assert not (user_dir / "legacy.json").exists()

    def test_an_existing_user_file_is_never_overwritten(self, tmp_path):
        user_dir = tmp_path / "user"
        user_dir.mkdir()
        (user_dir / "rodent.json").write_text('{"name": "Mine"}', encoding="utf-8")

        TemplateManager(templates_dir=user_dir, builtin_templates_dir=self._builtin(tmp_path))

        assert json.loads((user_dir / "rodent.json").read_text(encoding="utf-8")) == {
            "name": "Mine"
        }

    def test_a_deleted_builtin_stays_deleted(self, tmp_path):
        user_dir = tmp_path / "user"
        source = self._builtin(tmp_path)
        TemplateManager(templates_dir=user_dir, builtin_templates_dir=source)
        (user_dir / "rodent.json").unlink()

        TemplateManager(templates_dir=user_dir, builtin_templates_dir=source)

        assert not (user_dir / "rodent.json").exists()

    def test_an_explicit_folder_without_a_source_installs_nothing(self, tmp_path):
        TemplateManager(templates_dir=tmp_path)

        assert list(tmp_path.glob("*.json")) == []

    def test_a_missing_source_folder_is_not_an_error(self, tmp_path):
        user_dir = tmp_path / "user"

        manager = TemplateManager(templates_dir=user_dir, builtin_templates_dir=tmp_path / "nope")

        assert manager.list_templates() == []

    def test_the_shipped_rodent_template_is_flagged_for_install(self, tmp_path):
        from zebtrack.ui.wizard.templates import RODENT_TOP_DOWN_TEMPLATE, builtin_templates_dir

        user_dir = tmp_path / "user"
        TemplateManager(templates_dir=user_dir, builtin_templates_dir=builtin_templates_dir())

        assert (user_dir / RODENT_TOP_DOWN_TEMPLATE).exists()


class TestExperimentProfileInTemplates:
    """ADR-014: the profile rides in ``behavioral_analysis``; no schema bump."""

    def test_a_template_saved_before_the_profile_is_untouched(self):
        template: dict[str, Any] = {
            "schema_version": 5,
            "behavioral_analysis": {"aquarium_perspective": "lateral", "geotaxis_enabled": True},
            "analysis_interval_frames": 7,
        }

        migrated, notes = migrate_template(template)

        assert migrated["behavioral_analysis"] == template["behavioral_analysis"]
        assert migrated["analysis_interval_frames"] == 7
        assert notes == ()

    def test_a_template_without_a_behavioural_block_is_untouched(self):
        migrated, notes = migrate_template({"schema_version": 5})

        assert "behavioral_analysis" not in migrated
        assert notes == ()

    def test_a_valid_profile_round_trips_without_a_note(self):
        block = {
            "animal_model": "rodent",
            "protocol": "generic",
            "aquarium_perspective": "top_down",
        }

        migrated, notes = migrate_template({"schema_version": 5, "behavioral_analysis": block})

        assert migrated["behavioral_analysis"]["animal_model"] == "rodent"
        assert migrated["behavioral_analysis"]["protocol"] == "generic"
        assert notes == ()

    def test_unknown_tokens_are_replaced_and_noted(self):
        block = {"animal_model": "dragon", "protocol": "stroop"}

        migrated, notes = migrate_template({"schema_version": 5, "behavioral_analysis": block})

        assert migrated["behavioral_analysis"]["animal_model"] == "other"
        assert migrated["behavioral_analysis"]["protocol"] == "generic"
        assert notes == (NOTE_EXPERIMENT_PROFILE_NORMALISED,)

    def test_barnes_carries_what_the_protocol_forces(self):
        block = {
            "animal_model": "rodent",
            "protocol": "barnes",
            "aquarium_perspective": "lateral",
            "geotaxis_enabled": True,
            "protocol_params": {"barnes": {"table_diameter_cm": 150.0}},
        }

        migrated, notes = migrate_template(
            {"schema_version": 5, "analysis_interval_frames": 10, "behavioral_analysis": block}
        )

        assert migrated["analysis_interval_frames"] == 1
        migrated_block = migrated["behavioral_analysis"]
        assert migrated_block["aquarium_perspective"] == "top_down"
        assert migrated_block["geotaxis_enabled"] is False
        assert migrated_block["protocol_params"] == {"barnes": {"table_diameter_cm": 150.0}}
        assert notes == ()

    def test_barnes_with_another_animal_is_corrected_and_noted(self):
        block = {"animal_model": "zebrafish", "protocol": "barnes"}

        migrated, notes = migrate_template({"schema_version": 5, "behavioral_analysis": block})

        assert migrated["behavioral_analysis"]["animal_model"] == "rodent"
        assert notes == (NOTE_EXPERIMENT_PROFILE_NORMALISED,)

    def test_malformed_parameters_are_dropped(self):
        block = {"protocol": "barnes", "protocol_params": "oops"}

        migrated, _notes = migrate_template({"schema_version": 5, "behavioral_analysis": block})

        assert "protocol_params" not in migrated["behavioral_analysis"]

    def test_the_input_is_not_modified(self):
        template = {
            "schema_version": 5,
            "behavioral_analysis": {"protocol": "barnes", "aquarium_perspective": "lateral"},
        }

        migrate_template(template)

        assert template["behavioral_analysis"] == {
            "protocol": "barnes",
            "aquarium_perspective": "lateral",
        }

    def test_the_note_has_user_facing_text(self):
        assert "experiment profile" in template_migration_note_text(
            NOTE_EXPERIMENT_PROFILE_NORMALISED
        )

    def test_a_saved_profile_loads_back_unchanged(self, tmp_path: Path):
        manager = TemplateManager(
            templates_dir=tmp_path / "user", builtin_templates_dir=tmp_path / "none"
        )
        block = {
            "animal_model": "rodent",
            "protocol": "barnes",
            "protocol_params": {"barnes": {"table_diameter_cm": 150.0}},
            "aquarium_perspective": "top_down",
        }
        path = tmp_path / "t.json"
        assert manager.save_template("t", {"behavioral_analysis": block}, destination_path=path)

        loaded = manager.load_template_from_path(path)

        assert loaded is not None
        migrated, notes = migrate_template(loaded)
        assert migrated["behavioral_analysis"]["protocol"] == "barnes"
        assert migrated["behavioral_analysis"]["protocol_params"] == block["protocol_params"]
        assert notes == ()


class TestProtocolWindowSpec:
    def test_generic_proposes_no_window(self):
        profile = resolve_experiment_profile(behavioral_config={"protocol": "generic"})

        assert protocol_window_spec(profile) is None

    def test_a_protocol_without_a_spec_proposes_no_window(self, monkeypatch):
        monkeypatch.setattr(templates, "get_protocol", lambda protocol: None)
        profile = resolve_experiment_profile(behavioral_config={"protocol": "barnes"})

        assert protocol_window_spec(profile) is None

    def test_a_spec_without_a_preset_proposes_no_window(self, monkeypatch):
        monkeypatch.setattr(
            templates, "get_protocol", lambda protocol: SimpleNamespace(window_preset=None)
        )
        profile = resolve_experiment_profile(behavioral_config={"protocol": "barnes"})

        assert protocol_window_spec(profile) is None

    def test_the_preset_is_called_with_the_protocol_params_and_stored_as_json(self, monkeypatch):
        seen: list = []

        def preset(params):
            seen.append(dict(params))
            return barnes_maze_preset()

        monkeypatch.setattr(
            templates, "get_protocol", lambda protocol: SimpleNamespace(window_preset=preset)
        )
        profile = resolve_experiment_profile(
            behavioral_config={
                "protocol": "barnes",
                "protocol_params": {"barnes": {"max_trial_s": 120}},
            }
        )

        window = protocol_window_spec(profile)

        assert window == barnes_maze_preset().model_dump(mode="json", by_alias=True)
        assert seen == [{"max_trial_s": 120}]

    def test_the_registered_barnes_spec_proposes_preset_v2(self):
        """The real registry, no patch: a new Barnes project gets preset v2 (#633)."""
        import json

        from zebtrack.core.conditions.presets import barnes_maze_preset_v2

        profile = resolve_experiment_profile(
            behavioral_config={
                "protocol": "barnes",
                "protocol_params": {"barnes": {"max_trial_s": 180.0, "entry_hold_s": 1.0}},
            }
        )

        window = protocol_window_spec(profile)

        assert window == barnes_maze_preset_v2(max_s=180.0, entry_hold_s=1.0).model_dump(
            mode="json", by_alias=True
        )
        assert "burrow_entry" in json.dumps(window)


class TestBuiltinBarnesTemplate:
    def _template(self) -> dict[str, Any]:
        path = builtin_templates_dir() / "barnes_maze.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_it_declares_the_barnes_profile_and_the_lab_table(self):
        template = self._template()
        profile = resolve_experiment_profile(behavioral_config=template["behavioral_analysis"])

        assert template["builtin_id"] == "barnes_maze"
        assert profile.protocol is ProtocolId.BARNES
        assert profile.animal_model is AnimalModel.RODENT
        assert profile.warnings == ()
        assert profile.protocol_params["table_diameter_cm"] == 184.0
        assert template["aquarium_width_cm"] == template["aquarium_height_cm"] == 184.0

    def test_it_loads_without_migration_notes_and_with_what_barnes_forces(self):
        migrated, notes = migrate_template(self._template())

        assert notes == ()
        assert migrated["analysis_interval_frames"] == 1
        assert migrated["behavioral_analysis"]["aquarium_perspective"] == "top_down"
        assert migrated["behavioral_analysis"]["geotaxis_enabled"] is False

    def test_it_is_a_valid_current_schema_template(self):
        # The shipped file stays v5 (no trial keys): a v5 template must keep loading.
        assert self._template()["schema_version"] == 5 <= TEMPLATE_SCHEMA_VERSION

    def test_it_is_installed_for_a_new_user(self, tmp_path: Path):
        manager = TemplateManager(
            templates_dir=tmp_path / "user", builtin_templates_dir=builtin_templates_dir()
        )

        assert (tmp_path / "user" / "barnes_maze.json").exists()
        assert "Barnes maze (rat)" in [entry["name"] for entry in manager.list_templates()]


@pytest.mark.gui
class TestDiscoveryAppliesAProfileTemplate:
    @pytest.fixture(autouse=True)
    def setup(self, wizard_dependencies):
        self.root = wizard_dependencies["root"]

    def test_loading_the_barnes_template_shows_and_locks_the_profile(self):
        from zebtrack.ui.wizard.discovery_step import DiscoveryStep

        wizard_data: dict = {}
        step = DiscoveryStep(self.root, wizard_data)
        step.build_ui()

        step._apply_template_data(
            json.loads((builtin_templates_dir() / "barnes_maze.json").read_text(encoding="utf-8")),
            "barnes_maze.json",
        )

        assert _need(step.protocol_combo).get() == "Barnes maze (rodents)"
        assert _need(step.animal_model_combo).get() == "Rodent (rat or mouse)"
        assert str(_need(step.animal_model_combo).cget("state")) == "disabled"
        assert wizard_data["behavioral_analysis"]["protocol"] == "barnes"
        assert wizard_data["analysis_interval_frames"] == 1


_LAB_PATTERNS = {
    "group_pattern": "GC",
    "day_pattern": r"Dia(\d+)",
    "subject_pattern": r"GC(\d+)-",
    "trial_pattern": r"-(\d+)\.\w+$",
}


def _stored_aggregation(**changes: Any) -> dict[str, Any]:
    """An aggregation block as the wizard stores it (the policy's contract JSON)."""
    value = default_report_aggregation().model_copy(update=changes)
    holder: dict[str, Any] = {}
    set_report_aggregation(holder, value)
    return holder[AGGREGATION_KEY]


class TestTrialsInTemplates:
    """Schema v6 (TASK-089): the trial pattern and the aggregation choices."""

    @pytest.fixture(autouse=True)
    def setup(self, tmp_path: Path):
        self.manager = TemplateManager(templates_dir=tmp_path)
        self.tmp_path = tmp_path

    def _save(self, wizard_data: dict) -> dict:
        destination = self.tmp_path / "t.json"
        assert self.manager.save_template("T", wizard_data, destination_path=destination)
        return json.loads(destination.read_text(encoding="utf-8"))

    def test_the_schema_is_v6(self):
        assert TEMPLATE_SCHEMA_VERSION == 6

    def test_a_template_without_trials_is_saved_as_schema_5(self):
        saved = self._save({"project_type": "experimental"})

        assert saved["schema_version"] == NO_TRIALS_TEMPLATE_SCHEMA_VERSION == 5
        assert AGGREGATION_KEY not in saved
        assert "trial_pattern" not in (saved["custom_regex_patterns"] or {})

    def test_an_unusable_trial_pattern_still_makes_a_v6_file_without_choices(self):
        saved = self._save(
            {
                "project_type": "experimental",
                "custom_regex_patterns": {"group_pattern": "G", "trial_pattern": "(unclosed"},
            }
        )

        assert saved["schema_version"] == TEMPLATE_SCHEMA_VERSION
        assert AGGREGATION_KEY not in saved

    def test_a_stale_aggregation_without_trials_still_saves_schema_5(self):
        patterns = {k: v for k, v in _LAB_PATTERNS.items() if k != "trial_pattern"}
        saved = self._save(
            {
                "project_type": "experimental",
                "custom_regex_patterns": patterns,
                AGGREGATION_KEY: _stored_aggregation(),
            }
        )

        assert saved["schema_version"] == 5

    def test_a_template_without_trials_is_byte_identical_to_the_schema_5_one(self):
        wizard_data = {
            "project_type": "experimental",
            "custom_regex_patterns": {"group_pattern": "G"},
        }
        saved = self._save(wizard_data)

        assert set(saved) == {
            "schema_version", "wizard_schema_version", "name", "created_at", "project_type",
            "num_aquariums", "animals_per_aquarium", "aquarium_width_cm", "aquarium_height_cm",
            "analysis_interval_frames", "display_interval_frames", "parquet_import_scope",
            "detected_design", "custom_regex_patterns", "model_selection", "weight_assignments",
            "detector_parameters", "use_openvino", "experiment_days", "num_groups",
            "subjects_per_group", "group_names", "camera_index", "camera_friendly_name",
            "use_arduino", "arduino_port", "external_trigger_mode", "use_timed_recording",
            "recording_duration_s", "use_countdown", "countdown_duration_s",
            "preserve_real_aquarium_shape", "selected_live_mode", "behavioral_analysis",
            "analysis_window", "model_overrides", "has_folder_structure", "folder_meaning",
        }  # fmt: skip

    def test_a_project_with_trials_saves_its_pattern_and_its_aggregation(self):
        saved = self._save(
            {
                "project_type": "experimental",
                "custom_regex_patterns": dict(_LAB_PATTERNS),
                AGGREGATION_KEY: _stored_aggregation(per_animal_statistic="best"),
            }
        )

        assert saved["schema_version"] == 6
        assert saved["custom_regex_patterns"]["trial_pattern"] == r"-(\d+)\.\w+$"
        assert saved[AGGREGATION_KEY]["per_animal_statistic"] == "best"
        assert saved[AGGREGATION_KEY]["levels"]["raw"] is True

    def test_trials_without_choices_save_the_defaults(self):
        saved = self._save(
            {"project_type": "experimental", "custom_regex_patterns": dict(_LAB_PATTERNS)}
        )

        assert saved[AGGREGATION_KEY] == _stored_aggregation()

    def test_a_project_without_trials_saves_no_aggregation_even_with_a_stale_value(self):
        patterns = {k: v for k, v in _LAB_PATTERNS.items() if k != "trial_pattern"}
        saved = self._save(
            {
                "project_type": "experimental",
                "custom_regex_patterns": patterns,
                AGGREGATION_KEY: _stored_aggregation(),
            }
        )

        assert AGGREGATION_KEY not in saved
        assert "trial_pattern" not in saved["custom_regex_patterns"]

    def test_a_project_without_any_pattern_saves_no_aggregation(self):
        assert AGGREGATION_KEY not in self._save({"project_type": "experimental"})

    def test_a_saved_template_round_trips_through_load_and_migration(self):
        wizard_data = {
            "project_type": "experimental",
            "custom_regex_patterns": dict(_LAB_PATTERNS),
            AGGREGATION_KEY: _stored_aggregation(delta_last_first=False, ci_level=0.99),
        }
        self._save(wizard_data)

        migrated, notes = migrate_template(self.manager.load_template("t") or {})

        assert notes == ()
        assert migrated["custom_regex_patterns"] == _LAB_PATTERNS
        resolved = resolve_report_aggregation({AGGREGATION_KEY: migrated[AGGREGATION_KEY]})
        assert resolved.delta_last_first is False
        assert resolved.ci_level == 0.99

    def test_a_v5_template_has_neither_key_and_none_is_added(self):
        v5 = {
            "schema_version": 5,
            "project_type": "experimental",
            "custom_regex_patterns": {"group_pattern": "G", "day_pattern": "D"},
            "analysis_window": None,
            "model_overrides": None,
        }

        migrated, notes = migrate_template(v5)

        assert notes == ()
        assert AGGREGATION_KEY not in migrated
        assert migrated["custom_regex_patterns"] == v5["custom_regex_patterns"]
        assert migrated["schema_version"] == 5

    @pytest.mark.parametrize("name", ["barnes_maze.json", "rodent_top_down.json"])
    def test_the_shipped_v5_templates_load_unchanged(self, name: str):
        template = json.loads((builtin_templates_dir() / name).read_text(encoding="utf-8"))
        assert template["schema_version"] == 5

        migrated, notes = migrate_template(template)

        assert notes == ()
        assert AGGREGATION_KEY not in migrated
        assert "trial_pattern" not in (migrated.get("custom_regex_patterns") or {})
        assert migrated.get("custom_regex_patterns") == template.get("custom_regex_patterns")

    def test_an_invalid_trial_pattern_is_dropped_with_a_note(self):
        patterns = {"group_pattern": "G", "trial_pattern": "(unclosed"}
        template: dict[str, Any] = {"schema_version": 6, "custom_regex_patterns": patterns}

        migrated, notes = migrate_template(template)

        assert notes == (NOTE_TRIAL_PATTERN_DROPPED,)
        assert migrated["custom_regex_patterns"] == {"group_pattern": "G"}
        assert patterns["trial_pattern"] == "(unclosed"

    def test_a_blank_trial_pattern_is_removed_without_a_note(self):
        template = {
            "schema_version": 6,
            "custom_regex_patterns": {"group_pattern": "G", "trial_pattern": "  "},
        }

        migrated, notes = migrate_template(template)

        assert notes == ()
        assert migrated["custom_regex_patterns"] == {"group_pattern": "G"}

    def test_a_valid_trial_pattern_is_kept_as_written(self):
        template = {"schema_version": 6, "custom_regex_patterns": dict(_LAB_PATTERNS)}

        migrated, notes = migrate_template(template)

        assert notes == ()
        assert migrated["custom_regex_patterns"] == _LAB_PATTERNS

    def test_a_non_mapping_aggregation_is_dropped_with_a_note(self):
        migrated, notes = migrate_template({"schema_version": 6, AGGREGATION_KEY: "mean"})

        assert notes == (NOTE_REPORT_AGGREGATION_DROPPED,)
        assert AGGREGATION_KEY not in migrated

    @pytest.mark.parametrize(
        "corrupt",
        [
            {"levels": {"mystery": True}},
            {"levels": {"raw": "yes"}},
            {"levels": ["raw"]},
            {"per_animal_statistic": "mode"},
            {"delta_last_first": "yes"},
            {"group_statistics": ["mean", "kurtosis"]},
            {"group_statistics": "mean"},
            {"ci_level": 5},
            {"ci_level": True},
            {"version": 99},
        ],
        ids=lambda corrupt: next(iter(corrupt)) + "=" + repr(next(iter(corrupt.values()))),
    )
    def test_a_corrupt_field_is_reset_with_a_visible_note(self, corrupt):
        migrated, notes = migrate_template(
            {"schema_version": 6, AGGREGATION_KEY: {"version": 1, **corrupt}}
        )

        assert notes == (NOTE_REPORT_AGGREGATION_REPAIRED,)
        stored = migrated[AGGREGATION_KEY]
        assert stored["ci_level"] == pytest.approx(0.95)
        assert stored["per_animal_statistic"] == "mean"

    @pytest.mark.parametrize(
        "valid",
        [
            {},
            {"levels": {"raw": False}},
            {"per_animal_statistic": "best", "delta_last_first": False, "ci_level": 0.9},
            {"group_statistics": ["mean", "sem", "mean"]},
            {"group_statistics": []},
        ],
    )
    def test_valid_choices_are_kept_without_a_note(self, valid):
        migrated, notes = migrate_template(
            {"schema_version": 6, AGGREGATION_KEY: {"version": 1, **valid}}
        )

        assert notes == ()
        assert migrated[AGGREGATION_KEY]["version"] == 1

    def test_only_the_corrupt_field_is_reset(self):
        migrated, notes = migrate_template(
            {
                "schema_version": 6,
                AGGREGATION_KEY: {"per_animal_statistic": "best", "ci_level": 5},
            }
        )

        assert notes == (NOTE_REPORT_AGGREGATION_REPAIRED,)
        assert migrated[AGGREGATION_KEY]["per_animal_statistic"] == "best"
        assert migrated[AGGREGATION_KEY]["ci_level"] == pytest.approx(0.95)

    def test_a_null_aggregation_is_dropped_quietly(self):
        migrated, notes = migrate_template({"schema_version": 6, AGGREGATION_KEY: None})

        assert notes == ()
        assert AGGREGATION_KEY not in migrated

    def test_a_partial_aggregation_is_completed_by_the_policy(self):
        migrated, notes = migrate_template(
            {"schema_version": 6, AGGREGATION_KEY: {"per_animal_statistic": "median"}}
        )

        assert notes == ()
        assert migrated[AGGREGATION_KEY] == _stored_aggregation(per_animal_statistic="median")

    def test_a_value_the_policy_does_not_know_falls_back_to_the_defaults(self):
        migrated, _notes = migrate_template(
            {"schema_version": 6, AGGREGATION_KEY: {"per_animal_statistic": "geometric_mean"}}
        )

        assert migrated[AGGREGATION_KEY] == _stored_aggregation()

    def test_the_input_template_is_never_modified(self):
        template = {
            "schema_version": 6,
            AGGREGATION_KEY: {"per_animal_statistic": "last"},
            "custom_regex_patterns": {"trial_pattern": "(unclosed"},
        }
        snapshot = json.loads(json.dumps(template))

        migrate_template(template)

        assert template == snapshot

    def test_the_notes_have_texts(self):
        assert "trial pattern" in template_migration_note_text(NOTE_TRIAL_PATTERN_DROPPED)
        assert "aggregation" in template_migration_note_text(NOTE_REPORT_AGGREGATION_DROPPED)
        assert "replaced" in template_migration_note_text(NOTE_REPORT_AGGREGATION_REPAIRED)


@pytest.mark.gui
class TestDiscoveryAppliesTrialTemplates:
    @pytest.fixture(autouse=True)
    def setup(self, wizard_dependencies):
        self.root = wizard_dependencies["root"]

    def _step(self, wizard_data: dict):
        from zebtrack.ui.wizard.discovery_step import DiscoveryStep

        step = DiscoveryStep(self.root, wizard_data)
        step.build_ui()
        return step

    def test_a_trial_template_puts_its_pattern_and_choices_in_the_wizard_data(self):
        wizard_data: dict = {}
        stored = _stored_aggregation(per_animal_statistic="first")

        self._step(wizard_data)._apply_template_data(
            {
                "schema_version": 6,
                "project_type": "experimental",
                "custom_regex_patterns": dict(_LAB_PATTERNS),
                AGGREGATION_KEY: stored,
            },
            "t.json",
        )

        assert wizard_data["custom_regex_patterns"] == _LAB_PATTERNS
        assert wizard_data[AGGREGATION_KEY] == stored
        assert wizard_data[AGGREGATION_KEY] is not stored

    def test_a_template_without_trials_clears_what_an_earlier_one_left(self):
        wizard_data: dict = {AGGREGATION_KEY: _stored_aggregation()}

        self._step(wizard_data)._apply_template_data(
            {"schema_version": 5, "project_type": "experimental"}, "old.json"
        )

        assert AGGREGATION_KEY not in wizard_data

    def test_a_template_with_a_broken_trial_pattern_loads_with_a_note_and_no_trials(self):
        wizard_data: dict = {}

        self._step(wizard_data)._apply_template_data(
            {
                "schema_version": 6,
                "project_type": "experimental",
                "custom_regex_patterns": {"group_pattern": "G", "trial_pattern": "(unclosed"},
            },
            "bad.json",
        )

        assert wizard_data["template_metadata"]["migration_notes"] == [NOTE_TRIAL_PATTERN_DROPPED]
        assert wizard_data["custom_regex_patterns"] == {"group_pattern": "G"}


_LIVE_DESIGN: dict[str, Any] = {
    "project_type": "live",
    "experiment_days": 1,
    "num_groups": 1,
    "subjects_per_group": 15,
    "group_names": ["GC"],
}


class TestLiveTrialsInTemplates:
    """TASK-089 S5: a live template carries ``trials_per_day`` (schema 6 only then)."""

    @pytest.fixture(autouse=True)
    def setup(self, tmp_path: Path):
        self.manager = TemplateManager(templates_dir=tmp_path)
        self.tmp_path = tmp_path

    def _save(self, wizard_data: dict) -> dict:
        destination = self.tmp_path / "live.json"
        assert self.manager.save_template("L", wizard_data, destination_path=destination)
        return json.loads(destination.read_text(encoding="utf-8"))

    def test_a_live_template_with_trials_is_v6_with_the_count_and_choices(self):
        saved = self._save({**_LIVE_DESIGN, "trials_per_day": 3})

        assert saved["schema_version"] == TEMPLATE_SCHEMA_VERSION
        assert saved["trials_per_day"] == 3
        assert resolve_report_aggregation(saved) == default_report_aggregation().model_copy(
            update={"enabled": True}
        )

    @pytest.mark.parametrize("extra", [{}, {"trials_per_day": 1}])
    def test_a_live_template_without_trials_is_schema_5_without_the_key(self, extra):
        saved = self._save({**_LIVE_DESIGN, **extra})

        assert saved["schema_version"] == NO_TRIALS_TEMPLATE_SCHEMA_VERSION
        assert "trials_per_day" not in saved
        assert AGGREGATION_KEY not in saved

    def test_the_count_survives_a_save_and_a_load(self):
        destination = self.tmp_path / "live.json"
        self.manager.save_template(
            "L", {**_LIVE_DESIGN, "trials_per_day": 4}, destination_path=destination
        )

        loaded = self.manager.load_template_from_path(destination)

        assert loaded is not None and loaded["trials_per_day"] == 4


@pytest.mark.gui
class TestDiscoveryAppliesLiveTrialTemplates:
    @pytest.fixture(autouse=True)
    def setup(self, wizard_dependencies):
        self.root = wizard_dependencies["root"]

    def _apply(self, wizard_data: dict, template: dict) -> None:
        from zebtrack.ui.wizard.discovery_step import DiscoveryStep

        step = DiscoveryStep(self.root, wizard_data)
        step.build_ui()
        step._apply_template_data(template, "live.json")

    def test_a_live_trial_template_puts_its_count_in_the_wizard_data(self):
        wizard_data: dict = {}

        self._apply(wizard_data, {"schema_version": 6, **_LIVE_DESIGN, "trials_per_day": 3})

        assert wizard_data["trials_per_day"] == 3

    def test_a_template_without_trials_clears_an_earlier_count(self):
        wizard_data: dict = {"trials_per_day": 3}

        self._apply(wizard_data, {"schema_version": 5, **_LIVE_DESIGN})

        assert "trials_per_day" not in wizard_data

    def test_a_corrupt_template_count_is_dropped_with_a_visible_notice(self):
        """Round 1, item 12: no more "dropped with a log only"."""
        from zebtrack.ui.wizard.discovery_step import DiscoveryStep

        wizard_data: dict = {"trials_per_day": 3}
        step = DiscoveryStep(self.root, wizard_data)
        step.build_ui()
        step._apply_template_data(
            {"schema_version": 6, **_LIVE_DESIGN, "trials_per_day": "abc"}, "live.json"
        )

        assert "trials_per_day" not in wizard_data
        (notice,) = step._template_notices
        assert "unreadable" in notice
        assert wizard_data["template_metadata"]["migration_notes"] == [notice]

    def test_a_count_above_the_maximum_is_capped_with_a_visible_notice(self):
        from zebtrack.core.services import trial_policy
        from zebtrack.ui.wizard.discovery_step import DiscoveryStep

        wizard_data: dict = {}
        step = DiscoveryStep(self.root, wizard_data)
        step.build_ui()
        step._apply_template_data(
            {"schema_version": 6, **_LIVE_DESIGN, "trials_per_day": 15}, "live.json"
        )

        assert wizard_data["trials_per_day"] == trial_policy.MAX_TRIALS_PER_DAY
        (notice,) = step._template_notices
        assert "15" in notice and str(trial_policy.MAX_TRIALS_PER_DAY) in notice
        assert notice in wizard_data["template_metadata"]["migration_notes"]

    def test_a_valid_count_brings_no_notice(self):
        from zebtrack.ui.wizard.discovery_step import DiscoveryStep

        wizard_data: dict = {}
        step = DiscoveryStep(self.root, wizard_data)
        step.build_ui()
        step._apply_template_data({"schema_version": 6, **_LIVE_DESIGN, "trials_per_day": 10}, "l")

        assert wizard_data["trials_per_day"] == 10
        assert step._template_notices == []
        assert "migration_notes" not in wizard_data["template_metadata"]

    def test_the_load_message_shows_the_notice(self, tmp_path):
        from unittest.mock import patch

        from zebtrack.ui.wizard.discovery_step import DiscoveryStep

        step = DiscoveryStep(self.root, {})
        step.build_ui()
        template = {"schema_version": 6, **_LIVE_DESIGN, "trials_per_day": 15}
        with (
            patch(
                "zebtrack.ui.wizard.discovery_step.filedialog.askopenfilename",
                return_value=str(tmp_path / "t.json"),
            ),
            patch.object(step.template_manager, "load_template_from_path", return_value=template),
            patch("zebtrack.ui.wizard.discovery_step.messagebox.showinfo") as info,
        ):
            step._load_template()

        assert "15" in info.call_args.args[1]
