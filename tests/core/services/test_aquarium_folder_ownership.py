"""The one rule for "is this file this video's own?" in an aquarium's shared folder."""

from __future__ import annotations

from typing import Any

import pytest

from zebtrack.core.services.aquarium_folder_ownership import (
    PER_VIDEO_PREFIXES,
    claimed_by_others,
    entry_stems,
    foreign_results,
    foreign_trajectories,
    other_videos_in_folder,
    own_video_output,
    own_video_trajectory,
    split_by_ownership,
    unambiguous_video_output,
)


class TestOwnVideoOutput:
    @pytest.mark.parametrize("prefix", PER_VIDEO_PREFIXES)
    def test_every_per_video_prefix_is_claimed_with_the_stem_and_aquarium(self, prefix):
        own = own_video_output("/in/vid.mp4")

        assert own.fullmatch(f"{prefix}vid_aq1.parquet")
        assert own.fullmatch(f"{prefix}vid_aq12.json")
        assert own.fullmatch(f"{prefix}vid_aquarium_2.parquet")

    @pytest.mark.parametrize(
        "name",
        [
            "vid_aq1.mp4",
            "vid_aq2_summary.xlsx",
            "vid_aq1_report.docx",
            "vid.mp4",
            "3_CoordMovimento_vid.parquet",
        ],
    )
    def test_the_unprefixed_and_bare_names_of_the_video_are_claimed(self, name):
        assert own_video_output("/in/vid.mp4").fullmatch(name)

    @pytest.mark.parametrize(
        "name",
        [
            "3_CoordMovimento_vid2_aq1.parquet",
            "3_CoordMovimento_vid-2_aq1.parquet",
            "3_CoordMovimento_other_aq1.parquet",
            "3_CoordMovimento_vid_x_aq1.parquet",
            "3_CoordMovimento_vid_x.parquet",
            "xx3_CoordMovimento_vid_aq1.parquet",
            "4_Relatorio_Grupo_X_S1_Dia1.docx",
            "4_Relatorio_G_vid_aq1_extra",
            "9_Unknown_vid_aq1.parquet",
        ],
    )
    def test_another_videos_files_and_the_stemless_report_are_not_claimed(self, name):
        assert own_video_output("/in/vid.mp4").fullmatch(name) is None

    def test_the_stem_is_taken_literally_not_as_a_pattern(self):
        own = own_video_output("/in/a.b+c.mp4")

        assert own.fullmatch("3_CoordMovimento_a.b+c_aq1.parquet")
        assert own.fullmatch("3_CoordMovimento_aXb+c_aq1.parquet") is None

    def test_one_aquarium_claims_only_its_own_number(self):
        own = own_video_output("/in/vid.mp4", aquarium_id=0)

        assert own.fullmatch("3_CoordMovimento_vid_aq1.parquet")
        assert own.fullmatch("3_CoordMovimento_vid_aquarium_1.parquet")
        assert own.fullmatch("4_Relatorio_vid_aq1_summary.xlsx")
        assert own.fullmatch("3_CoordMovimento_vid_aq2.parquet") is None
        assert own.fullmatch("3_CoordMovimento_vid_aq10.parquet") is None
        assert own.fullmatch("3_CoordMovimento_vid_aq11.parquet") is None
        assert own.fullmatch("3_CoordMovimento_vid.parquet") is None

    def test_the_tenth_aquarium_is_not_the_first(self):
        own = own_video_output("/in/vid.mp4", aquarium_id=9)

        assert own.fullmatch("3_CoordMovimento_vid_aq10.parquet")
        assert own.fullmatch("3_CoordMovimento_vid_aq1.parquet") is None

    @pytest.mark.parametrize("windows", [True, False])
    def test_case_matters_only_where_the_file_system_ignores_it(self, windows):
        own = own_video_output("/in/vid.MP4", case_insensitive=windows)

        assert bool(own.fullmatch("3_CoordMovimento_VID_aq1.parquet")) is windows
        assert bool(own.fullmatch("3_coordmovimento_vid_aq1.parquet")) is windows


class TestOwnVideoTrajectory:
    @pytest.mark.parametrize("windows", [True, False])
    def test_only_the_trajectory_of_the_video_whichever_aquarium(self, windows):
        own = own_video_trajectory("/in/vid.MP4", case_insensitive=windows)

        assert own.fullmatch("3_CoordMovimento_vid_aq2.parquet")
        assert own.fullmatch("3_CoordMovimento_vid_aq2.csv") is None
        assert own.fullmatch("3_CoordMovimento_vid.parquet") is None
        assert own.fullmatch("3c_Objetos_vid_aq2.parquet") is None
        assert bool(own.fullmatch("3_CoordMovimento_VID_aq1.parquet")) is windows


class TestFolderScans:
    def test_foreign_trajectories_are_sorted_and_skip_the_videos_own(self, tmp_path):
        for name in (
            "3_CoordMovimento_b_aq1.parquet",
            "3_CoordMovimento_a_aq1.parquet",
            "3_CoordMovimento_vid_aq1.parquet",
            "3_CoordMovimento_c_aq1.csv",
            "3c_Objetos_b_aq1.parquet",
        ):
            (tmp_path / name).write_bytes(b"x")

        found = foreign_trajectories(tmp_path, own_video_output("/in/vid.mp4"))

        assert found == ["3_CoordMovimento_a_aq1.parquet", "3_CoordMovimento_b_aq1.parquet"]

    def test_a_missing_folder_has_nothing_foreign(self, tmp_path):
        own = own_video_output("/in/vid.mp4")

        assert foreign_trajectories(tmp_path / "missing", own) == []

    def test_an_unreadable_folder_raises_instead_of_reading_as_free(self, tmp_path, monkeypatch):
        from pathlib import Path

        monkeypatch.setattr(Path, "iterdir", lambda self: (_ for _ in ()).throw(OSError("no")))

        with pytest.raises(OSError):
            foreign_trajectories(tmp_path, own_video_output("/in/vid.mp4"))

    def test_another_registered_video_in_the_folder_is_named_by_its_file(self, tmp_path):
        folder = tmp_path / "Sujeito_1"
        folder.mkdir()
        entries: list[dict[str, Any]] = [
            {"path": str(tmp_path / "vid.mp4"), "results_dir": str(folder)},
            {
                "path": str(tmp_path / "B.mp4"),
                "multi_aquarium_outputs": {"0": {"results_dir": str(folder)}},
            },
            {"path": str(tmp_path / "C.mp4"), "results_dir": str(tmp_path / "elsewhere")},
            {"path": str(tmp_path / "D.mp4"), "results_dir": str(folder)},
            {"path": "", "results_dir": str(folder)},
            {"path": str(tmp_path / "E.mp4"), "multi_aquarium_outputs": {"0": "not-a-dict"}},
        ]

        found = other_videos_in_folder(folder, tmp_path / "vid.mp4", entries)

        assert found == ["B.mp4", "D.mp4"]

    def test_foreign_results_lists_trajectories_then_registered_videos(self, tmp_path):
        folder = tmp_path / "Sujeito_1"
        folder.mkdir()
        (folder / "3_CoordMovimento_other_aq1.parquet").write_bytes(b"x")
        entries = [{"path": str(tmp_path / "B.mp4"), "results_dir": str(folder)}]

        assert foreign_results(folder, tmp_path / "vid.mp4", entries) == [
            "3_CoordMovimento_other_aq1.parquet",
            "B.mp4",
        ]

    def test_foreign_results_is_empty_for_the_videos_own_folder(self, tmp_path):
        folder = tmp_path / "Sujeito_1"
        folder.mkdir()
        (folder / "3_CoordMovimento_vid_aq1.parquet").write_bytes(b"x")
        (folder / "4_Relatorio_G_S_Dia1.docx").write_bytes(b"x")

        assert foreign_results(folder, tmp_path / "vid.mp4", []) == []

    def test_split_by_ownership_sends_folders_and_unattributable_files_to_the_rest(self, tmp_path):
        (tmp_path / "3_CoordMovimento_vid_aq1.parquet").write_bytes(b"x")
        (tmp_path / "3_CoordMovimento_b_aq1.parquet").write_bytes(b"x")
        (tmp_path / "4_Relatorio_G_S_Dia1.docx").write_bytes(b"x")
        (tmp_path / "3_CoordMovimento_vid_aq2.parquet").mkdir()

        mine, rest = split_by_ownership(tmp_path, own_video_output("/in/vid.mp4"))

        assert [p.name for p in mine] == ["3_CoordMovimento_vid_aq1.parquet"]
        assert [p.name for p in rest] == [
            "3_CoordMovimento_b_aq1.parquet",
            "3_CoordMovimento_vid_aq2.parquet",
            "4_Relatorio_G_S_Dia1.docx",
        ]


class TestExtraStems:
    def test_the_experiment_id_is_a_second_name_for_the_same_video(self):
        own = own_video_output("/in/vid.mp4", extra_stems=["EXP7"])

        assert own.fullmatch("3_CoordMovimento_EXP7.parquet")
        assert own.fullmatch("3_CoordMovimento_EXP7_aq2.parquet")
        assert own.fullmatch("3_CoordMovimento_vid_aq2.parquet")
        assert own.fullmatch("3_CoordMovimento_EXP8.parquet") is None
        assert own_video_output("/in/vid.mp4").fullmatch("3_CoordMovimento_EXP7.parquet") is None

    def test_blank_and_repeated_names_are_ignored(self):
        own = own_video_output("/in/vid.mp4", extra_stems=["", "vid", "EXP7", "EXP7"])

        assert own.fullmatch("3_CoordMovimento_vid_aq1.parquet")
        assert own.fullmatch("3_CoordMovimento_x.parquet") is None
        assert own.fullmatch("3_CoordMovimento_.parquet") is None
        assert own.fullmatch("3_CoordMovimento__aq1.parquet") is None

    def test_the_names_are_taken_literally(self):
        own = own_video_output("/in/vid.mp4", extra_stems=["a.b"])

        assert own.fullmatch("3_CoordMovimento_a.b.parquet")
        assert own.fullmatch("3_CoordMovimento_aXb.parquet") is None


class TestKnownSuffixesOnly:
    """After ``_aq<N>`` only what the writers really produce: ``VID`` never claims ``VID_aq1``."""

    @pytest.mark.parametrize(
        "name",
        [
            "3_CoordMovimento_vid_aq1_aq1.parquet",
            "1_ProcessingArea_vid_aq1_aq1.parquet",
            "vid_aq1_aq1_summary.xlsx",
            "3_CoordMovimento_vid_aquarium_1_aq1.parquet",
            "4_Relatorio_vid_aq1_aq1.docx",
            "3_CoordMovimento_vid_aq1_x.parquet",
            "4_Relatorio_vid_aq1_aq1_G_S1_Dia1.docx",
            "4_Relatorio_vid_aq1_aq2_G_S1_Dia1_Tentativa2.xlsx",
            "4_Relatorio_vid_aq1_aquarium_1_G_S1_Dia1.docx",
            "vid_aq1_extra.parquet",
            "3_CoordMovimento_vid_aq1.parquet.bak",
            "3_CoordMovimento_vid_aq1",
        ],
    )
    def test_a_longer_stem_that_starts_like_this_one_is_another_video(self, name):
        assert own_video_output("/in/vid.mp4").fullmatch(name) is None
        assert own_video_output("/in/vid.mp4", aquarium_id=0).fullmatch(name) is None

    @pytest.mark.parametrize(
        "name",
        [
            "3_CoordMovimento_vid_aq1.parquet",
            "3b_Mascaras_vid_aq1.parquet",
            "3c_Objetos_vid_aq1.parquet",
            "5_ClosedLoop_vid_aq1.csv",
            "6_FrameLedger_vid_aq1.parquet",
            "6_FrameLedger_vid_aq1_anchor.json",
            "7_AnalysisWindow_vid_aquarium_1.json",
            "vid_aq1_summary.parquet",
            "vid_aq1_summary.xlsx",
            "vid_aq1_report.docx",
            "vid_aq1.mp4",
            "4_Relatorio_vid_aq1_G_S1_Dia1.docx",
            "4_Relatorio_vid_aq1_G_S1_Dia12_Tentativa2.xlsx",
        ],
    )
    def test_what_the_writers_produce_is_claimed(self, name):
        assert own_video_output("/in/vid.mp4").fullmatch(name)
        assert own_video_output("/in/vid.mp4", aquarium_id=0).fullmatch(name)

    def test_the_longer_stems_own_report_is_claimed_by_it(self):
        own = own_video_output("/in/vid_aq1.mp4")

        assert own.fullmatch("4_Relatorio_vid_aq1_aq1_G_S1_Dia1.docx")
        assert own.fullmatch("4_Relatorio_vid_aq1_aq1_G_S1_Dia1_Tentativa2.xlsx")

    def test_a_group_may_start_with_the_letters_aq(self):
        own = own_video_output("/in/vid.mp4")

        assert own.fullmatch("4_Relatorio_vid_aq1_Aquario_S1_Dia1.docx")

    def test_the_report_naming_belongs_to_the_report_prefix_only(self):
        own = own_video_output("/in/vid.mp4")

        assert own.fullmatch("3_CoordMovimento_vid_aq1_G_S1_Dia1.parquet") is None
        assert own.fullmatch("4_Relatorio_vid_aq1_G_S1.docx") is None


class TestEntryStems:
    def test_the_experiment_id_comes_from_the_entry_or_from_its_metadata(self):
        assert entry_stems({"experiment_id": "A"}) == ("A",)
        assert entry_stems({"metadata": {"experiment_id": "B"}}) == ("B",)
        assert entry_stems({"experiment_id": "A", "metadata": {"experiment_id": "B"}}) == (
            "A",
            "B",
        )

    def test_blank_missing_and_malformed_values_give_nothing(self):
        assert entry_stems({}) == ()
        assert entry_stems({"experiment_id": "", "metadata": {"experiment_id": None}}) == ()
        assert entry_stems({"metadata": "not a dict"}) == ()
        assert entry_stems({"experiment_id": "A", "metadata": {"experiment_id": "A"}}) == ("A",)


class TestUnambiguousVideoOutput:
    """A name another registered video could also claim is never attributed to either."""

    @staticmethod
    def _entry(path: str, **extra: Any) -> dict[str, Any]:
        return {"path": path, **extra}

    def test_a_homonym_in_another_day_leaves_no_name_to_attribute(self):
        entries = [self._entry("/p/Dia_1/CECT_4.mp4"), self._entry("/p/Dia_2/CECT_4.mp4")]

        rule = unambiguous_video_output("/p/Dia_1/CECT_4.mp4", entries)

        assert rule.fullmatch("3_CoordMovimento_CECT_4_aq1.parquet") is None
        assert own_video_output("/p/Dia_1/CECT_4.mp4").fullmatch(
            "3_CoordMovimento_CECT_4_aq1.parquet"
        )

    def test_a_stem_that_extends_this_one_makes_no_name_ambiguous(self):
        entries = [
            self._entry("/p/VID.mp4"),
            self._entry("/p/VID_aq1.mp4", multi_aquarium_outputs={"0": {}}),
        ]

        rule = unambiguous_video_output("/p/VID.mp4", entries)

        assert rule.fullmatch("3_CoordMovimento_VID_aq1.parquet")
        assert rule.fullmatch("VID_aq1_summary.xlsx")
        assert rule.fullmatch("3_CoordMovimento_VID_aq1_aq1.parquet") is None

    def test_the_videos_own_entry_never_counts_as_another_video(self):
        entries = [self._entry("/p/A.mp4"), self._entry("/p/./A.mp4")]

        assert unambiguous_video_output("/p/A.mp4", entries).fullmatch(
            "3_CoordMovimento_A_aq1.parquet"
        )

    def test_the_experiment_id_of_another_video_counts_too(self):
        entries = [self._entry("/p/A.mp4"), self._entry("/p/B.mp4", experiment_id="A")]

        assert (
            unambiguous_video_output("/p/A.mp4", entries).fullmatch(
                "3_CoordMovimento_A_aq1.parquet"
            )
            is None
        )

    def test_without_other_videos_it_is_the_plain_rule(self):
        rule = unambiguous_video_output("/p/A.mp4", [self._entry("/p/A.mp4"), {}, {"path": ""}])

        assert rule.fullmatch("3_CoordMovimento_A_aq1.parquet")
        assert rule.fullmatch("3_CoordMovimento_B_aq1.parquet") is None

    def test_one_aquarium_scope_and_case_are_kept(self):
        entries = [self._entry("/p/A.mp4"), self._entry("/p/B.mp4")]

        scoped = unambiguous_video_output("/p/A.mp4", entries, aquarium_id=0)
        windows = unambiguous_video_output("/p/a.mp4", entries, case_insensitive=True)
        posix = unambiguous_video_output("/p/a.mp4", entries, case_insensitive=False)

        assert scoped.fullmatch("3_CoordMovimento_A_aq1.parquet")
        assert scoped.fullmatch("3_CoordMovimento_A_aq2.parquet") is None
        assert windows.fullmatch("3_CoordMovimento_A_aq1.parquet")
        assert posix.fullmatch("3_CoordMovimento_A_aq1.parquet") is None

    def test_another_videos_case_spelling_is_judged_by_the_same_flag(self):
        entries = [self._entry("/p/x/A.mp4"), self._entry("/p/y/a.mp4")]

        assert (
            unambiguous_video_output("/p/x/A.mp4", entries, case_insensitive=True).fullmatch(
                "3_CoordMovimento_A_aq1.parquet"
            )
            is None
        )
        assert unambiguous_video_output("/p/x/A.mp4", entries, case_insensitive=False).fullmatch(
            "3_CoordMovimento_A_aq1.parquet"
        )

    def test_a_single_aquarium_namesake_also_owns_the_bare_names(self):
        multi = self._entry("/p/Dia_1/CECT_4.mp4", multi_aquarium_outputs={"0": {}})
        single = self._entry("/p/Dia_2/CECT_4.mp4")

        rule = unambiguous_video_output(multi["path"], [multi, single])

        assert rule.fullmatch("3_CoordMovimento_CECT_4.parquet") is None
        assert rule.fullmatch("1_ProcessingArea_CECT_4.parquet") is None
        assert rule.fullmatch("CECT_4.mp4") is None

    def test_a_multi_aquarium_namesake_never_writes_the_bare_names(self):
        multi = self._entry("/p/Dia_1/CECT_4.mp4", multi_aquarium_outputs={"0": {}})
        other = self._entry("/p/Dia_2/CECT_4.mp4", multi_aquarium_outputs={"0": {}})

        rule = unambiguous_video_output(multi["path"], [multi, other])

        assert rule.fullmatch("3_CoordMovimento_CECT_4.parquet")
        assert rule.fullmatch("3_CoordMovimento_CECT_4_aq1.parquet") is None


class TestClaimedByOthers:
    @staticmethod
    def _entry(path: str, **extra: Any) -> dict[str, Any]:
        return {"path": path, **extra}

    def test_what_another_video_could_have_written_is_claimed(self):
        entries = [self._entry("/p/A.mp4"), self._entry("/p/B.mp4")]

        rule = claimed_by_others("/p/A.mp4", entries)

        assert rule is not None
        assert rule.fullmatch("3_CoordMovimento_B_aq1.parquet")
        assert rule.fullmatch("3_CoordMovimento_B.parquet")
        assert rule.fullmatch("A_summary.parquet") is None
        assert rule.fullmatch("custom_name.docx") is None

    def test_a_homonym_claims_the_names_of_this_video_too(self):
        entries = [self._entry("/p/x/A.mp4"), self._entry("/p/y/A.mp4")]

        rule = claimed_by_others("/p/x/A.mp4", entries)

        assert rule is not None and rule.fullmatch("3_CoordMovimento_A_aq1.parquet")

    def test_nobody_else_means_nothing_is_claimed(self):
        assert claimed_by_others("/p/A.mp4", [self._entry("/p/A.mp4"), {}]) is None

    def test_a_multi_aquarium_video_never_claims_the_bare_names(self):
        multi = self._entry("/p/B.mp4", multi_aquarium_outputs={"0": {}})

        rule = claimed_by_others("/p/A.mp4", [self._entry("/p/A.mp4"), multi])

        assert rule is not None
        assert rule.fullmatch("3_CoordMovimento_B_aq1.parquet")
        assert rule.fullmatch("3_CoordMovimento_B.parquet") is None
