"""
Unit tests for VisualizationGenerator class.

Phase: Code Quality Improvements (Task 2.5)
Tests plot generation (trajectory, heatmap, ROI reference, angular velocity),
parallel plot generation, and color normalization.
"""

import io
from unittest.mock import Mock, patch

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import Polygon

from zebtrack.analysis.behavior import ConcreteBehavioralAnalyzer
from zebtrack.analysis.roi import ROI, ROIAnalyzer
from zebtrack.analysis.visualization_generator import (
    VisualizationGenerator,
    _normalize_color_for_matplotlib,
)


@pytest.fixture
def mock_settings():
    """Create mock settings for analyzers."""
    settings = Mock()
    settings.trajectory_smoothing = Mock()
    settings.trajectory_smoothing.window_length = 5
    settings.trajectory_smoothing.polyorder = 2
    settings.angular_velocity = Mock()
    settings.angular_velocity.min_displacement_threshold_cm = 0.5
    settings.angular_velocity.angle_calculation_window = 3
    settings.angular_velocity.angular_velocity_smoothing_window = 5
    settings.roi_inclusion_rule = "centroid_in"
    settings.roi_buffer_radius_value = 0.0
    settings.roi_min_bbox_overlap_ratio = 0.5
    settings.performance = Mock()
    settings.performance.max_parallel_plots = 3
    return settings


@pytest.fixture
def sample_trajectory_df():
    """Create sample trajectory DataFrame for testing."""
    timestamps = pd.date_range("2025-01-01", periods=20, freq="100ms")
    x_positions = [10.0 + i * 2.0 for i in range(20)]
    y_positions = [20.0 + i * 1.5 for i in range(20)]

    return pd.DataFrame(
        {
            "timestamp": timestamps,
            "frame": range(20),
            "track_id": [1] * 20,
            "x1": [x - 5 for x in x_positions],
            "y1": [y - 5 for y in y_positions],
            "x2": [x + 5 for x in x_positions],
            "y2": [y + 5 for y in y_positions],
            "confidence": [0.95] * 20,
            "x_center_px": x_positions,
            "y_center_px": y_positions,
        }
    )


@pytest.fixture
def sample_rois():
    """Create sample ROI list for testing."""
    return [
        ROI(
            name="center",
            geometry=Polygon([(20, 20), (40, 20), (40, 40), (20, 40)]),
            coordinate_space="px",
        ),
        ROI(
            name="periphery",
            geometry=Polygon([(60, 60), (80, 60), (80, 80), (60, 80)]),
            coordinate_space="px",
        ),
    ]


@pytest.fixture
def behavior_analyzer(sample_trajectory_df, mock_settings):
    """Create ConcreteBehavioralAnalyzer instance with test data."""
    arena_polygon_px = [(0.0, 0.0), (100.0, 0.0), (100.0, 100.0), (0.0, 100.0)]
    analyzer = ConcreteBehavioralAnalyzer(
        trajectory_df=sample_trajectory_df,
        pixelcm_x=10.0,
        pixelcm_y=10.0,
        video_height_px=100,
        arena_polygon_px=arena_polygon_px,
        fps=10.0,
    )
    return analyzer


@pytest.fixture
def roi_analyzer(behavior_analyzer, sample_rois, mock_settings):
    """Create ROIAnalyzer instance with test data."""
    analyzer = ROIAnalyzer(
        behavior_analyzer=behavior_analyzer,
        rois=sample_rois,
    )
    return analyzer


@pytest.fixture
def generator(behavior_analyzer, roi_analyzer, mock_settings):
    """Create VisualizationGenerator instance."""
    metadata = {"experiment_id": "test_001", "group_id": "control"}
    roi_colors = {"center": (255, 0, 0), "periphery": (0, 255, 0)}

    return VisualizationGenerator(
        b_analyzer=behavior_analyzer,
        r_analyzer=roi_analyzer,
        metadata=metadata,
        roi_colors=roi_colors,
        calibration=None,
        pixelcm_x=10.0,
        pixelcm_y=10.0,
        video_height_px=100,
        sharp_turn_threshold=90.0,
        settings_obj=mock_settings,
    )


# ============================================================================
# Tests for Color Normalization
# ============================================================================


def test_normalize_color_for_matplotlib_rgb_255():
    """Test color normalization from 0-255 range to 0-1 range."""
    color = (255, 128, 64)
    normalized = _normalize_color_for_matplotlib(color)
    assert normalized == (1.0, 128 / 255.0, 64 / 255.0)


def test_normalize_color_for_matplotlib_rgb_already_normalized():
    """Test color normalization when already in 0-1 range."""
    color = (0.5, 0.3, 0.7)
    normalized = _normalize_color_for_matplotlib(color)
    assert normalized == (0.5, 0.3, 0.7)


def test_normalize_color_for_matplotlib_string_color():
    """Test color normalization with string color names."""
    assert _normalize_color_for_matplotlib("red") == "red"
    assert _normalize_color_for_matplotlib("blue") == "blue"
    assert _normalize_color_for_matplotlib("#FF0000") == "#FF0000"


def test_normalize_color_for_matplotlib_mixed_values():
    """Test color normalization with mixed values (some >1, some <=1)."""
    # When any value > 1, assume all are in 0-255 range
    color = (255, 0.5, 128)
    normalized = _normalize_color_for_matplotlib(color)
    assert normalized == (1.0, 0.5 / 255.0, 128 / 255.0)


# ============================================================================
# Tests for generate_trajectory_plot
# ============================================================================


def test_generate_trajectory_plot_basic(generator):
    """Test basic trajectory plot generation."""
    fig = generator.generate_trajectory_plot()

    assert fig is not None
    assert len(fig.get_axes()) > 0

    ax = fig.get_axes()[0]
    assert "Trajectory" in ax.get_title()
    assert "test_001" in ax.get_title()
    assert ax.get_xlabel() == "Position (cm)"
    assert ax.get_ylabel() == "Position (cm)"

    # Clean up
    plt.close(fig)


def test_generate_trajectory_plot_with_custom_axes(generator):
    """Test trajectory plot generation with custom axes."""
    fig, ax = plt.subplots(figsize=(8, 8))

    result_fig = generator.generate_trajectory_plot(ax=ax)

    assert result_fig is fig
    assert "Trajectory" in ax.get_title()

    # Clean up
    plt.close(fig)


@patch("pathlib.Path.exists")
@patch("cv2.VideoCapture")
def test_generate_trajectory_plot_with_video_background(mock_video_capture, mock_exists, generator):
    """Test trajectory plot generation with video background."""
    # Mock Path.exists to return True
    mock_exists.return_value = True

    # Mock video capture
    mock_cap = Mock()
    mock_cap.isOpened.return_value = True
    mock_frame = np.zeros((100, 100, 3), dtype=np.uint8)
    mock_cap.read.return_value = (True, mock_frame)
    mock_video_capture.return_value = mock_cap

    fig = generator.generate_trajectory_plot(video_path="/fake/video.mp4")

    assert fig is not None
    assert mock_cap.read.called
    assert mock_cap.release.called

    # Clean up
    plt.close(fig)


@patch("pathlib.Path.exists")
@patch("cv2.VideoCapture")
def test_generate_trajectory_plot_applies_frame_crop(mock_video_capture, mock_exists, generator):
    """Ensure frame_crop_box crops the background and updates extent."""

    mock_exists.return_value = True

    # Mock a frame larger than the crop box
    mock_cap = Mock()
    mock_cap.isOpened.return_value = True
    frame = np.zeros((120, 80, 3), dtype=np.uint8)
    mock_cap.read.return_value = (True, frame)
    mock_video_capture.return_value = mock_cap

    # Set crop box: width=30, height=40 -> expect extent width 3cm (px_per_cm=10)
    generator.frame_crop_box = (10, 20, 30, 40)

    fig, ax = plt.subplots(figsize=(6, 6))
    with patch.object(ax, "imshow", wraps=ax.imshow) as spy_imshow:
        generator.generate_trajectory_plot(ax=ax, video_path="/fake/video.mp4")

    assert spy_imshow.called
    _, kwargs = spy_imshow.call_args
    extent = kwargs.get("extent")
    # Extent is (left, right, bottom, top) in cm
    # With crop_box=(10,20,30,40), pixelcm=10, video_height=100:
    # x_left = 10/10 = 1.0, x_right = (10+30)/10 = 4.0
    # y_bottom = (100-60)/10 = 4.0, y_top = (100-20)/10 = 8.0
    assert extent == (1.0, 4.0, 4.0, 8.0)

    plt.close(fig)


# ============================================================================
# Tests for generate_heatmap
# ============================================================================


def test_generate_heatmap(generator):
    """Test heatmap generation."""
    fig = generator.generate_heatmap()

    assert fig is not None
    assert len(fig.get_axes()) > 0

    ax = fig.get_axes()[0]
    assert "Heatmap" in ax.get_title()
    assert "test_001" in ax.get_title()
    assert ax.get_xlabel() == "Position (cm)"
    assert ax.get_ylabel() == "Position (cm)"

    # Clean up
    plt.close(fig)


def test_generate_heatmap_with_custom_axes(generator):
    """Test heatmap generation with custom axes."""
    fig, ax = plt.subplots(figsize=(8, 8))

    result_fig = generator.generate_heatmap(ax=ax)

    assert result_fig is fig
    assert "Heatmap" in ax.get_title()

    # Clean up
    plt.close(fig)


def _background_frame_call(spy_imshow):
    """Return the (args, kwargs) of the imshow call that drew the video frame.

    The background frame is drawn by ``_draw_background_frame`` with
    ``zorder=0`` and no ``cmap``; the heatmap layer is drawn with
    ``cmap="hot"``. This lets tests target the frame layer unambiguously.
    """
    for call in spy_imshow.call_args_list:
        _, kwargs = call
        if kwargs.get("zorder") == 0 and "cmap" not in kwargs:
            return call
    raise AssertionError("background-frame imshow call not found")


def _heatmap_data_call(spy_imshow):
    """Return the (args, kwargs) of the imshow call that drew the density layer."""
    for call in spy_imshow.call_args_list:
        _, kwargs = call
        if kwargs.get("cmap") == "hot":
            return call
    raise AssertionError("heatmap-data imshow call not found")


@patch("pathlib.Path.exists")
@patch("cv2.VideoCapture")
def test_generate_heatmap_background_frame_extent_and_origin(
    mock_video_capture, mock_exists, generator
):
    """Heatmap background frame must use the same extent/origin as trajectory.

    Regression guard for the partial-distortion bug: ``_draw_background_frame``
    previously used an additive ``y_top`` formula, the default
    ``origin="upper"`` and ``aspect="equal"``, which stretched the lower part of
    the frame and forced a heatmap row-flip workaround.
    """
    mock_exists.return_value = True

    mock_cap = Mock()
    mock_cap.isOpened.return_value = True
    frame = np.zeros((120, 80, 3), dtype=np.uint8)
    mock_cap.read.return_value = (True, frame)
    mock_video_capture.return_value = mock_cap

    # Same crop box as the trajectory test so the expected extent is identical.
    generator.frame_crop_box = (10, 20, 30, 40)

    fig, ax = plt.subplots(figsize=(6, 6))
    with patch.object(ax, "imshow", wraps=ax.imshow) as spy_imshow:
        generator.generate_heatmap(ax=ax, video_path="/fake/video.mp4")

    _, kwargs = _background_frame_call(spy_imshow)
    # Identical to test_generate_trajectory_plot_applies_frame_crop:
    # x_left=1.0, x_right=4.0, y_bottom=4.0, y_top=8.0
    assert kwargs.get("extent") == (1.0, 4.0, 4.0, 8.0)
    assert kwargs.get("origin") == "lower"

    plt.close(fig)


@patch("pathlib.Path.exists")
@patch("cv2.VideoCapture")
def test_heatmap_and_trajectory_background_extent_consistent(
    mock_video_capture, mock_exists, generator
):
    """The frame extent must be identical between heatmap and trajectory plots."""
    mock_exists.return_value = True

    mock_cap = Mock()
    mock_cap.isOpened.return_value = True
    frame = np.zeros((120, 80, 3), dtype=np.uint8)
    mock_cap.read.return_value = (True, frame)
    mock_video_capture.return_value = mock_cap

    generator.frame_crop_box = (10, 20, 30, 40)

    fig_t, ax_t = plt.subplots(figsize=(6, 6))
    with patch.object(ax_t, "imshow", wraps=ax_t.imshow) as spy_t:
        generator.generate_trajectory_plot(ax=ax_t, video_path="/fake/video.mp4")
    _, kwargs_t = spy_t.call_args  # trajectory draws the frame in a single imshow
    extent_traj = kwargs_t.get("extent")
    plt.close(fig_t)

    fig_h, ax_h = plt.subplots(figsize=(6, 6))
    with patch.object(ax_h, "imshow", wraps=ax_h.imshow) as spy_h:
        generator.generate_heatmap(ax=ax_h, video_path="/fake/video.mp4")
    _, kwargs_h = _background_frame_call(spy_h)
    extent_heat = kwargs_h.get("extent")
    plt.close(fig_h)

    assert extent_heat == extent_traj


@patch("pathlib.Path.exists")
@patch("cv2.VideoCapture")
def test_generate_heatmap_density_not_flipped_by_video_background(
    mock_video_capture, mock_exists, generator
):
    """The density layer must be orientation-stable regardless of video_path.

    Guards the removal of the ``heatmap[::-1, :]`` round-6 workaround: the
    occupancy array is computed identically with or without a background frame,
    so both renders must pass the same data to imshow (no extra inversion).
    """
    mock_exists.return_value = True

    mock_cap = Mock()
    mock_cap.isOpened.return_value = True
    frame = np.zeros((100, 100, 3), dtype=np.uint8)
    mock_cap.read.return_value = (True, frame)
    mock_video_capture.return_value = mock_cap

    fig_no, ax_no = plt.subplots(figsize=(6, 6))
    with patch.object(ax_no, "imshow", wraps=ax_no.imshow) as spy_no:
        generator.generate_heatmap(ax=ax_no)
    args_no, _ = _heatmap_data_call(spy_no)
    density_no = np.asarray(args_no[0]).copy()
    plt.close(fig_no)

    fig_yes, ax_yes = plt.subplots(figsize=(6, 6))
    with patch.object(ax_yes, "imshow", wraps=ax_yes.imshow) as spy_yes:
        generator.generate_heatmap(ax=ax_yes, video_path="/fake/video.mp4")
    args_yes, _ = _heatmap_data_call(spy_yes)
    density_yes = np.asarray(args_yes[0]).copy()
    plt.close(fig_yes)

    assert np.array_equal(density_no, density_yes)


# ============================================================================
# Tests for generate_roi_reference_plot
# ============================================================================


def test_generate_roi_reference_plot(generator):
    """Test ROI reference map generation."""
    fig = generator.generate_roi_reference_plot()

    assert fig is not None
    assert len(fig.get_axes()) > 0

    ax = fig.get_axes()[0]
    assert "ROI Reference Map" in ax.get_title()
    assert "test_001" in ax.get_title()

    # Clean up
    plt.close(fig)


def test_generate_roi_reference_plot_no_rois(behavior_analyzer, mock_settings):
    """Test ROI reference map generation without ROIs."""
    metadata = {"experiment_id": "test_002"}
    generator_no_rois = VisualizationGenerator(
        b_analyzer=behavior_analyzer,
        r_analyzer=None,
        metadata=metadata,
        roi_colors={},
        pixelcm_x=10.0,
        pixelcm_y=10.0,
        video_height_px=100,
        settings_obj=mock_settings,
    )

    fig = generator_no_rois.generate_roi_reference_plot()

    assert fig is not None
    ax = fig.get_axes()[0]
    # Should show message about no ROIs (in Portuguese)
    assert any("no ROIs defined" in text.get_text() for text in ax.texts)

    # Clean up
    plt.close(fig)


# ============================================================================
# Tests for generate_angular_velocity_plot
# ============================================================================


def test_generate_angular_velocity_plot(generator):
    """Test angular velocity plot generation."""
    fig = generator.generate_angular_velocity_plot()

    assert fig is not None
    assert len(fig.get_axes()) > 0

    ax = fig.get_axes()[0]
    assert "Angular Velocity" in ax.get_title()

    # Clean up
    plt.close(fig)


def test_generate_angular_velocity_plot_insufficient_data(behavior_analyzer, mock_settings):
    """Test angular velocity plot with insufficient data."""
    # Create minimal trajectory (insufficient for angular velocity)
    minimal_df = pd.DataFrame(
        {
            "timestamp": pd.to_timedelta([0, 100], unit="ms"),
            "frame": [0, 1],
            "track_id": [1, 1],
            "x1": [10.0, 11.0],
            "y1": [20.0, 21.0],
            "x2": [30.0, 31.0],
            "y2": [40.0, 41.0],
            "confidence": [0.95, 0.95],
            "x_center_px": [20.0, 21.0],
            "y_center_px": [30.0, 31.0],
        }
    )

    arena_polygon_px = [(0.0, 0.0), (100.0, 0.0), (100.0, 100.0), (0.0, 100.0)]
    minimal_analyzer = ConcreteBehavioralAnalyzer(
        trajectory_df=minimal_df,
        pixelcm_x=10.0,
        pixelcm_y=10.0,
        video_height_px=100,
        arena_polygon_px=arena_polygon_px,
        fps=10.0,
    )

    metadata = {"experiment_id": "test_minimal"}
    minimal_generator = VisualizationGenerator(
        b_analyzer=minimal_analyzer,
        metadata=metadata,
        pixelcm_x=10.0,
        pixelcm_y=10.0,
        video_height_px=100,
        settings_obj=mock_settings,
    )

    fig = minimal_generator.generate_angular_velocity_plot()

    assert fig is not None
    # Should show message about insufficient data
    ax = fig.get_axes()[0]
    assert "Angular Velocity" in ax.get_title()

    # Clean up
    plt.close(fig)


# ============================================================================
# Tests for generate_position_vs_time_plot
# ============================================================================


def test_generate_position_vs_time_plot(generator):
    """Test position vs. time plot generation."""
    fig = generator.generate_position_vs_time_plot()

    assert fig is not None
    assert len(fig.get_axes()) > 0

    ax = fig.get_axes()[0]
    assert "Position vs. Time" in ax.get_title()
    assert ax.get_xlabel() == "Time (s)"
    assert ax.get_ylabel() == "Position (cm)"

    # Clean up
    plt.close(fig)


# ============================================================================
# Tests for generate_cumulative_distance_plot
# ============================================================================


def test_generate_cumulative_distance_plot(generator):
    """Test cumulative distance plot generation."""
    fig = generator.generate_cumulative_distance_plot()

    assert fig is not None
    assert len(fig.get_axes()) > 0

    ax = fig.get_axes()[0]
    assert "Cumulative Distance" in ax.get_title()
    assert ax.get_xlabel() == "Time (s)"
    assert ax.get_ylabel() == "Cumulative Distance (cm)"

    # Clean up
    plt.close(fig)


# ============================================================================
# Tests for generate_comparative_boxplot
# ============================================================================


def test_generate_comparative_boxplot():
    """Test comparative boxplot generation for group analysis."""
    df = pd.DataFrame(
        {
            "group_id": ["control", "control", "treatment", "treatment"],
            "total_distance_cm": [42.5, 38.2, 55.3, 60.1],
        }
    )

    fig = VisualizationGenerator.generate_comparative_boxplot(
        df, metric="total_distance_cm", title="Distance Comparison"
    )

    assert fig is not None
    assert len(fig.get_axes()) > 0

    ax = fig.get_axes()[0]
    assert "Distance Comparison" in ax.get_title()
    assert "Experimental Group" in ax.get_xlabel()

    # Clean up
    plt.close(fig)


# Four groups of different sizes, one with a lone animal: seaborn never jitters a
# category with a single point, and the fix must keep that.
_STRIP_GROUPS = {
    "control": [42.5, 38.2, 40.0, 44.1, 39.9],
    "low_dose": [55.3, 60.1, 58.7, 52.0],
    "single": [47.0],
    "high_dose": [70.2, 66.6, 73.9, 69.0, 71.5, 68.3],
}


def _strip_df() -> pd.DataFrame:
    rows = [(group, value) for group, values in _STRIP_GROUPS.items() for value in values]
    return pd.DataFrame(rows, columns=["group_id", "total_distance_cm"])


def _render_boxplot_png(df: pd.DataFrame) -> bytes:
    """Render the comparison figure exactly as the project report embeds it."""
    fig = VisualizationGenerator.generate_comparative_boxplot(
        df, metric="total_distance_cm", title="Comparison of Total Distance"
    )
    try:
        buffer = io.BytesIO()
        fig.savefig(buffer, format="png", dpi=300, bbox_inches="tight")
        return buffer.getvalue()
    finally:
        plt.close(fig)


def _strip_offsets(df: pd.DataFrame) -> list[np.ndarray]:
    """The point positions of each category, in the order seaborn draws them."""
    fig = VisualizationGenerator.generate_comparative_boxplot(
        df, metric="total_distance_cm", title="t"
    )
    try:
        ax = fig.get_axes()[0]
        return [np.asarray(c.get_offsets(), dtype=float) for c in ax.collections]
    finally:
        plt.close(fig)


def test_comparative_boxplot_png_is_byte_identical_whatever_the_global_rng():
    """The same data gives the same PNG bytes, run after run.

    Seaborn 0.13 draws the strip jitter from the GLOBAL numpy generator, so before
    the fix two runs of the characterization and e2e tests differed in 68 report
    figures and nothing could be checked byte-wise. The global state is moved
    between the renders on purpose: a run of the app reaches the figure with
    whatever state the analysis left behind.
    """
    df = _strip_df()

    np.random.seed(1)
    first = _render_boxplot_png(df)
    np.random.seed(2)
    np.random.random(17)
    second = _render_boxplot_png(df)

    assert first[:8] == b"\x89PNG\r\n\x1a\n"
    assert first == second


def test_comparative_boxplot_leaves_the_user_seed_in_charge_of_the_global_rng():
    """The figure never reseeds the global generator (``reproducibility.seed`` is the user's).

    Reseeding it inside the figure would also make the PNG reproducible, but every
    random draw made after the report would then follow the figure's seed instead of
    the one the user configured.
    """
    df = _strip_df()

    np.random.seed(42)
    _render_boxplot_png(df)
    after_seed_42 = np.random.random()
    np.random.seed(43)
    _render_boxplot_png(df)
    after_seed_43 = np.random.random()

    assert after_seed_42 != after_seed_43


def test_comparative_boxplot_jitter_matches_seaborn_default_width():
    """Each point stays inside seaborn's default ±0.1 band around its category.

    The fix only changes where the random numbers come from, never what the figure
    shows: the y values are the data, in order; a category with several animals is
    spread inside the band (not stacked on the centre line); a lone animal sits
    exactly on it.
    """
    offsets = _strip_offsets(_strip_df())

    assert len(offsets) == len(_STRIP_GROUPS)
    for position, (values, points) in enumerate(zip(_STRIP_GROUPS.values(), offsets, strict=True)):
        assert points[:, 1].tolist() == values
        x = points[:, 0]
        assert np.all(np.abs(x - position) <= 0.1 + 1e-12)
        if len(values) == 1:
            assert x.tolist() == [float(position)]
        else:
            assert np.unique(x).size == len(values)
            assert np.max(np.abs(x - position)) > 0.01


def test_comparative_boxplot_places_points_exactly_as_seaborn_jitter(monkeypatch):
    """Fed seaborn's own random stream, the points land exactly where seaborn put them.

    The reference is seaborn's unseeded ``stripplot`` after ``np.random.seed(7)``; the
    figure under test gets the same stream by swapping its generator for
    ``RandomState(7)``. Equal offsets, float for float, prove the fix moved only the
    source of the random numbers: same band, same per-point draw, same lone point.
    """
    import seaborn as sns

    df = _strip_df()

    fig, ax = plt.subplots(figsize=(8, 6))
    try:
        np.random.seed(7)
        sns.stripplot(x="group_id", y="total_distance_cm", data=df, ax=ax, color=".25", size=6)
        expected = [np.asarray(c.get_offsets(), dtype=float) for c in ax.collections]
    finally:
        plt.close(fig)

    monkeypatch.setattr(np.random, "default_rng", lambda *_args: np.random.RandomState(7))
    actual = _strip_offsets(df)

    assert len(actual) == len(expected) == len(_STRIP_GROUPS)
    for got, want in zip(actual, expected, strict=True):
        np.testing.assert_array_equal(got, want)


# ============================================================================
# Tests for Parallel Plot Generation
# ============================================================================


def test_generate_single_plot_thread_safe(generator):
    """Test single plot generation in thread-safe manner."""

    # Use a simple plot function
    def simple_plot_func(ax):
        ax.plot([1, 2, 3], [1, 2, 3])
        ax.set_title("Test Plot")

    buffer, name = VisualizationGenerator.generate_single_plot_thread_safe(
        simple_plot_func, "test_plot"
    )

    assert isinstance(buffer, io.BytesIO)
    assert name == "test_plot"
    assert buffer.getvalue()  # Should contain PNG data


def test_generate_single_plot_thread_safe_with_error():
    """Test single plot generation handles errors gracefully."""

    def failing_plot_func(ax):
        raise ValueError("Intentional error")

    buffer, name = VisualizationGenerator.generate_single_plot_thread_safe(
        failing_plot_func, "failing_plot"
    )

    # Should return empty buffer instead of raising
    assert isinstance(buffer, io.BytesIO)
    assert name == "failing_plot"
    # Buffer should be empty or minimal
    assert len(buffer.getvalue()) == 0


def test_generate_plots_parallel(generator):
    """Test parallel plot generation with ThreadPoolExecutor."""

    def plot1(ax):
        ax.plot([1, 2, 3], [1, 2, 3])
        ax.set_title("Plot 1")

    def plot2(ax):
        ax.plot([1, 2, 3], [3, 2, 1])
        ax.set_title("Plot 2")

    def plot3(ax):
        ax.scatter([1, 2, 3], [2, 2, 2])
        ax.set_title("Plot 3")

    plot_configs = [(plot1, "plot1"), (plot2, "plot2"), (plot3, "plot3")]

    results = generator.generate_plots_parallel(plot_configs)

    assert len(results) == 3
    assert all(isinstance(buf, io.BytesIO) for buf, _ in results)
    assert [name for _, name in results] == ["plot1", "plot2", "plot3"]

    # All buffers should contain PNG data
    assert all(buf.getvalue() for buf, _ in results)


def test_generate_plots_parallel_respects_max_workers(generator):
    """Test parallel plot generation respects max_workers setting."""

    def simple_plot(ax):
        ax.plot([1, 2], [1, 2])

    plot_configs = [(simple_plot, f"plot{i}") for i in range(10)]

    # Generator has max_parallel_plots=3 from mock_settings
    results = generator.generate_plots_parallel(plot_configs)

    assert len(results) == 10
    # All plots should complete successfully
    assert all(isinstance(buf, io.BytesIO) for buf, _ in results)


def test_generate_plots_parallel_maintains_order(generator):
    """Test parallel plot generation maintains original order."""

    def plot_with_delay(ax, plot_num):
        import time

        # intentional jitter delay - testing plot ordering despite variable timing
        time.sleep(0.001 * (plot_num % 3))
        ax.plot([1, 2], [plot_num, plot_num + 1])
        ax.set_title(f"Plot {plot_num}")

    plot_configs = [(lambda ax, n=i: plot_with_delay(ax, n), f"plot{i}") for i in range(5)]

    results = generator.generate_plots_parallel(plot_configs)

    # Order should be preserved
    assert [name for _, name in results] == [f"plot{i}" for i in range(5)]


def _line_plot(ax):
    ax.plot([1, 2], [1, 2])


@pytest.mark.parametrize(
    ("enable_parallel", "memory_mode"),
    [(False, "normal"), (True, "low"), (False, "low")],
    ids=["parallel-off", "low-memory-overrides-parallel-on", "both"],
)
def test_sequential_analysis_renders_plots_inline_without_a_pool(
    generator, mock_settings, enable_parallel, memory_mode
):
    """#725: enable_parallel_analysis=False or memory_mode="low" -> no thread pool."""
    mock_settings.performance.enable_parallel_analysis = enable_parallel
    mock_settings.performance.memory_mode = memory_mode
    calls: list[str] = []
    real = VisualizationGenerator.generate_single_plot_thread_safe

    def recording(plot_func, name):
        calls.append(name)
        return real(plot_func, name)

    with (
        patch(
            "zebtrack.analysis.visualization_generator.ThreadPoolExecutor",
            side_effect=AssertionError("sequential analysis must not build a pool"),
        ) as pool,
        patch.object(generator, "generate_single_plot_thread_safe", side_effect=recording),
    ):
        results = generator.generate_plots_parallel(
            [(_line_plot, "a"), (_line_plot, "b"), (_line_plot, "c")]
        )

    pool.assert_not_called()
    assert calls == ["a", "b", "c"]
    assert [name for _, name in results] == ["a", "b", "c"]
    assert all(buf.getvalue() for buf, _ in results)


def test_sequential_analysis_keeps_a_failing_plot_as_an_empty_buffer(generator, mock_settings):
    mock_settings.performance.enable_parallel_analysis = False
    mock_settings.performance.memory_mode = "normal"

    def broken(ax):
        raise RuntimeError("boom")

    results = generator.generate_plots_parallel([(broken, "bad"), (_line_plot, "good")])

    assert [name for _, name in results] == ["bad", "good"]
    assert results[0][0].getvalue() == b""
    assert results[1][0].getvalue()


def test_default_settings_keep_the_pool_at_max_parallel_plots(generator, mock_settings):
    """Defaults (parallel on, normal memory) -> unchanged: a pool of max_parallel_plots."""
    mock_settings.performance.enable_parallel_analysis = True
    mock_settings.performance.memory_mode = "normal"
    mock_settings.performance.max_parallel_plots = 3

    from concurrent.futures import ThreadPoolExecutor as RealPool

    with patch(
        "zebtrack.analysis.visualization_generator.ThreadPoolExecutor", wraps=RealPool
    ) as pool:
        results = generator.generate_plots_parallel([(_line_plot, "a"), (_line_plot, "b")])

    pool.assert_called_once_with(max_workers=3)
    assert [name for _, name in results] == ["a", "b"]


# ============================================================================
# Tests for Thread Safety and GIL
# ============================================================================


def test_visualization_generator_is_stateless(behavior_analyzer, mock_settings):
    """Test that VisualizationGenerator can be safely used in parallel."""
    metadata = {"experiment_id": "test_parallel"}

    gen1 = VisualizationGenerator(
        b_analyzer=behavior_analyzer,
        metadata=metadata,
        pixelcm_x=10.0,
        pixelcm_y=10.0,
        video_height_px=100,
        settings_obj=mock_settings,
    )

    gen2 = VisualizationGenerator(
        b_analyzer=behavior_analyzer,
        metadata=metadata,
        pixelcm_x=10.0,
        pixelcm_y=10.0,
        video_height_px=100,
        settings_obj=mock_settings,
    )

    # Both generators should produce similar plots independently
    fig1 = gen1.generate_trajectory_plot()
    fig2 = gen2.generate_trajectory_plot()

    assert fig1 is not fig2
    assert fig1.get_axes()[0].get_title() == fig2.get_axes()[0].get_title()

    # Clean up
    plt.close(fig1)
    plt.close(fig2)


# ============================================================================
# Tests for ROI Geometry Conversion
# ============================================================================


def test_roi_geometry_to_cm_conversion(generator):
    """Test ROI geometry conversion from pixels to cm."""
    roi = ROI(
        name="test_roi",
        geometry=Polygon([(10, 10), (20, 10), (20, 20), (10, 20)]),
        coordinate_space="px",
    )

    geom_cm = generator._roi_geometry_to_cm(roi)

    assert geom_cm is not None
    # Geometry should be scaled by pixelcm conversion
    bounds = geom_cm.bounds
    assert all(isinstance(b, float) for b in bounds)


def test_roi_geometry_to_cm_empty_geometry(generator):
    """Test ROI geometry conversion with empty geometry."""
    roi = ROI(name="empty_roi", geometry=Polygon(), coordinate_space="px")

    geom_cm = generator._roi_geometry_to_cm(roi)

    assert geom_cm is None


def test_iter_polygon_parts():
    """Test polygon parts iteration utility."""
    from shapely.geometry import MultiPolygon

    # Single polygon
    single_poly = Polygon([(0, 0), (1, 0), (1, 1), (0, 1)])
    parts = VisualizationGenerator._iter_polygon_parts(single_poly)
    assert len(parts) == 1
    assert parts[0] == single_poly

    # MultiPolygon
    poly1 = Polygon([(0, 0), (1, 0), (1, 1), (0, 1)])
    poly2 = Polygon([(2, 2), (3, 2), (3, 3), (2, 3)])
    multi_poly = MultiPolygon([poly1, poly2])
    parts = VisualizationGenerator._iter_polygon_parts(multi_poly)
    assert len(parts) == 2

    # None geometry
    parts = VisualizationGenerator._iter_polygon_parts(None)
    assert parts == []


# ============================================================================
# Time axes and the analysis window (ADR-011, F4b)
# ============================================================================


def _pts_analyzer(start_s: float = 5.0) -> ConcreteBehavioralAnalyzer:
    """40 samples at 10 fps on a PTS clock that starts at ``start_s``."""
    n = 40
    x = [10.0 + i * 20.0 for i in range(n)]
    y = [200.0 + (i % 5) * 150.0 for i in range(n)]
    df = pd.DataFrame(
        {
            "timestamp": [round(start_s + i / 10, 9) for i in range(n)],
            "frame": range(n),
            "x_center_px": x,
            "y_center_px": y,
            "x1": [v - 5 for v in x],
            "x2": [v + 5 for v in x],
            "y1": [v - 5 for v in y],
            "y2": [v + 5 for v in y],
        }
    )
    return ConcreteBehavioralAnalyzer(
        trajectory_df=df,
        pixelcm_x=10.0,
        pixelcm_y=10.0,
        video_height_px=100,
        arena_polygon_px=[(0.0, 0.0), (1000.0, 0.0), (1000.0, 1000.0), (0.0, 1000.0)],
        fps=10.0,
    )


class TestWindowTimeAxes:
    @pytest.mark.parametrize(
        "method",
        ["generate_position_vs_time_plot", "generate_cumulative_distance_plot"],
    )
    def test_window_axes_start_at_start(self, method):
        analyzer = _pts_analyzer()
        analyzer.restrict_to_window(6.0, 8.0)
        viz = VisualizationGenerator(b_analyzer=analyzer, metadata={})

        fig = getattr(viz, method)()

        ax = fig.axes[0]
        x = np.asarray(ax.lines[0].get_xdata())
        assert x[0] == pytest.approx(0.0)
        assert x[-1] == pytest.approx(2.0)
        assert ax.get_xlabel() == "Time since window START (s)"
        plt.close(fig)

    def test_axes_are_relative_to_start_even_when_its_first_sample_is_later(self):
        analyzer = _pts_analyzer()
        analyzer.restrict_to_window(5.95, 7.0)
        viz = VisualizationGenerator(b_analyzer=analyzer, metadata={})

        fig = viz.generate_position_vs_time_plot()

        assert np.asarray(fig.axes[0].lines[0].get_xdata())[0] == pytest.approx(0.05)
        plt.close(fig)

    def test_without_window_the_first_sample_is_zero(self):
        viz = VisualizationGenerator(b_analyzer=_pts_analyzer(), metadata={})

        fig = viz.generate_position_vs_time_plot()

        ax = fig.axes[0]
        assert np.asarray(ax.lines[0].get_xdata())[0] == pytest.approx(0.0)
        assert ax.get_xlabel() == "Time (s)"
        plt.close(fig)

    def test_angular_velocity_axis_and_turns_share_the_start_origin(self):
        analyzer = _pts_analyzer()
        analyzer.restrict_to_window(6.0, 8.5)
        viz = VisualizationGenerator(b_analyzer=analyzer, metadata={}, sharp_turn_threshold=1.0)

        fig = viz.generate_angular_velocity_plot()

        ax = fig.axes[0]
        x = np.asarray(ax.lines[0].get_xdata())
        assert x[0] == pytest.approx(0.0)
        assert x[-1] == pytest.approx(2.5)
        assert ax.get_xlabel() == "Time since window START (s)"
        plt.close(fig)
