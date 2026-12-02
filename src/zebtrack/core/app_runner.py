"""Application startup orchestration for DRerio LogAI."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
import warnings
from collections.abc import Callable
from typing import Any, Literal, cast

import structlog

from zebtrack.constants import SPLASH_CLOSE_DELAY_MS, SPLASH_MIN_STEP_SECONDS
from zebtrack.core.exceptions import MissingDetectorWeightsError
from zebtrack.i18n import _
from zebtrack.logging_config import configure_logging
from zebtrack.runtime_check import missing_dependency_message, unsupported_python_message
from zebtrack.ui.tk_exception_handler import install_tk_exception_handler

# Suppress pkg_resources deprecation from docxcompose (setuptools pinned to <81)
warnings.filterwarnings(
    "ignore",
    message="pkg_resources is deprecated",
    category=UserWarning,
    module="docxcompose.properties",
)


def run_app(
    *,
    tk_module: Any,
    messagebox_module: Any,
    configure_logging_fn: Any | None = None,
) -> None:
    """Run the application startup sequence."""
    parser = argparse.ArgumentParser(description="DRerio LogAI: Multi-animal tracking.")
    parser.add_argument(
        "--log-level",
        action="append",
        help="Override log level: MODULE=LEVEL (e.g., zebtrack.core.detector=DEBUG)",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Reset benchmark cache and local config, then exit.",
    )
    parser.add_argument(
        "--reset-weights",
        action="store_true",
        help="Delete weights_config.json (registered weights list), then exit.",
    )
    parser.add_argument(
        "--reset-openvino-cache",
        action="store_true",
        help="Delete the openvino_model_cache/ folder (converted models), then exit.",
    )
    parser.add_argument(
        "--reset-all",
        action="store_true",
        help=(
            "Factory reset: equivalent to --reset + --reset-weights + "
            "--reset-openvino-cache. Deletes everything to a clean slate."
        ),
    )
    args = parser.parse_args()

    if args.reset or args.reset_weights or args.reset_openvino_cache or args.reset_all:
        _perform_reset(
            benchmark_and_config=args.reset or args.reset_all,
            weights_registry=args.reset_weights or args.reset_all,
            openvino_cache=args.reset_openvino_cache or args.reset_all,
        )
        sys.exit(0)

    if configure_logging_fn is None:
        configure_logging_fn = configure_logging

    configure_logging_levels = _setup_logging(args.log_level, configure_logging_fn)
    log = structlog.get_logger()

    from zebtrack import i18n
    from zebtrack.settings import load_settings

    try:
        # The Tk root is created here, earlier than the splash, because the
        # first-launch language question has to be asked *before* settings are
        # read: answering it writes ui.language into config.local.yaml, and
        # load_settings() below is what picks that value up.
        root = tk_module.Tk()
        root.withdraw()

        # Installed before anything is drawn, so no callback runs uncovered.
        # Safe to do ahead of i18n.install(): _() resolves the catalogue at call
        # time, and the handler only calls it when an exception actually fires.
        install_tk_exception_handler(root, messagebox_module=messagebox_module)

        # First thing after the root exists, so the dialog has a parent: an
        # interpreter outside pyproject's range is usually a system Python
        # without the venv's packages, and it would otherwise run on until the
        # first missing import and end in a generic "fatal error".
        unsupported = unsupported_python_message()
        if unsupported is not None:
            log.critical(
                "startup.python.unsupported",
                python=sys.version.split()[0],
                executable=sys.executable,
            )
            _handle_environment_error(
                messagebox_module,
                log,
                "Unsupported Python version",
                unsupported,
                root=root,
                splash=None,
            )
            sys.exit(1)

        _select_language_on_first_run(root, log=log)

        settings_obj = _load_settings_or_exit(
            load_settings=load_settings,
            configure_logging_levels=configure_logging_levels,
            root=root,
            messagebox_module=messagebox_module,
            log=log,
        )

        # Install the translator before anything user-visible exists and,
        # critically, before _warm_container() builds the whole UI tree below.
        i18n.install(settings_obj.ui.language)

        # THE SPLASH IS BUILT HERE, and everything below it is deliberately
        # downstream. It used to be created after the import block further down,
        # and that ordering is what made a double-click look like a dead icon:
        # measured in logs/analysis.log, roughly four seconds passed with no
        # window, no cursor change and no taskbar entry. Under the desktop
        # shortcut (pythonw.exe, no console) there is not even a terminal to
        # suggest something is happening.
        #
        # Two separate costs sat in front of it, both invisible as plain
        # `import` lines:
        #   * `from zebtrack.utils import set_seed` -- zebtrack.utils imports
        #     torch at module level, about 1.1 s.
        #   * the di_registrations block below -- it eagerly builds the whole
        #     coordinator/service graph, pulling ultralytics, cv2 and
        #     matplotlib on top of torch, about 3 s.
        #
        # What this block needs is cheap by comparison: splash_screen imports
        # tkinter, PIL and constants, and icon_utils/window_utils are thin
        # wrappers. Keep it that way -- an expensive import added above or
        # inside here silently moves the dead gap back.
        from zebtrack.ui.icon_utils import set_window_icon
        from zebtrack.ui.splash_screen import create_splash
        from zebtrack.ui.window_utils import maximize_window

        set_window_icon(root)
        splash = create_splash(parent=root)
        splash.update_progress(0.0, _("Starting..."))

        log.info("application.starting", component="main")
        _set_windows_app_id(log)

        splash.update_progress(0.03, _("Loading the tracking engine..."))

        from zebtrack.utils import set_seed

        if settings_obj.reproducibility and settings_obj.reproducibility.seed:
            set_seed(settings_obj.reproducibility.seed)
            log.info("reproducibility.seed.set", seed=settings_obj.reproducibility.seed)

        # Needs hardware_benchmark, hence after the torch import above rather
        # than before it. Puts the first-run hint on screen while the heavier
        # import block below runs.
        _detect_first_launch(settings_obj, splash)

        from zebtrack.core.dependency_container import LazyRef
        from zebtrack.core.di_registrations import (
            ContainerContext,
            build_container,
            resolve_main_view_model,
        )
        from zebtrack.core.state_manager import StateManager
        from zebtrack.core.ui_scheduler import UIScheduler
        from zebtrack.io.recorder_factory import RecorderFactory
        from zebtrack.settings import save_settings
        from zebtrack.ui.event_bus_v2 import EventBusV2

        # Before the benchmark, not after: without weights the run is doomed,
        # and the benchmark now converts a model, which is the slowest step in
        # startup. Failing here turns a long wait ending in a generic error into
        # an immediate, specific one -- and avoids converting a weight for an
        # install that cannot track anyway.
        _require_detector_weights(settings_obj, log)

        _run_benchmark_if_enabled(settings_obj, splash, save_settings, log)

        event_bus = EventBusV2()
        state_manager = StateManager(enable_history=True, max_history_size=100)
        ui_coordinator = UIScheduler(root=root, event_bus=event_bus)
        recorder_factory = RecorderFactory(settings_obj=settings_obj)
        cancel_event = threading.Event()
        controller_ref: LazyRef = LazyRef("MainViewModel")

        context = ContainerContext(
            root=root,
            settings_obj=settings_obj,
            event_bus=event_bus,
            state_manager=state_manager,
            ui_coordinator=ui_coordinator,
            recorder_factory=recorder_factory,
            cancel_event=cancel_event,
            controller_ref=controller_ref,
        )
        container = build_container(context)

        _warm_container(container, splash)

        controller = resolve_main_view_model(container)
        controller.bind_events()

        splash.update_progress(1.0, _("Ready!"))
        root.update()

        def close_splash_and_show_main() -> None:
            splash.destroy()
            maximize_window(root)
            root.deiconify()
            # After deiconify, never before: the window is modal and centres on
            # its parent, and a transient of a withdrawn master is itself
            # withdrawn -- the same trap that made the first-run language
            # chooser hang on a window nobody could see.
            _show_welcome_if_due(container, log)

        root.after(SPLASH_CLOSE_DELAY_MS, close_splash_and_show_main)
        controller.run()

    except MissingDetectorWeightsError as exc:
        # Handled before the blanket clause below, which would reduce by far the
        # most likely fresh-clone failure to "a fatal error occurred, see the
        # log" -- a message that names neither the cause nor the remedy, and
        # that the user only reaches after sitting through a hardware benchmark.
        log.critical("startup.weights.missing", weights_dir=exc.weights_dir)
        splash_obj = locals().get("splash")
        root_obj = locals().get("root")
        _handle_missing_weights(messagebox_module, log, exc, root=root_obj, splash=splash_obj)
    except ModuleNotFoundError as exc:
        # A missing package is an environment problem, not a bug: name the
        # package and the interpreter instead of "a fatal error occurred".
        log.critical(
            "startup.dependency.missing",
            module=exc.name,
            executable=sys.executable,
            exc_info=True,
        )
        _handle_environment_error(
            messagebox_module,
            log,
            "Missing dependency",
            missing_dependency_message(exc),
            root=locals().get("root"),
            splash=locals().get("splash"),
        )
    except Exception:
        log.critical("unhandled.exception", exc_info=True)
        splash_obj = locals().get("splash")
        root_obj = locals().get("root")
        _handle_fatal_error(messagebox_module, log, root=root_obj, splash=splash_obj)
    finally:
        log.info("application.finished", component="main")


def _perform_reset(
    *,
    benchmark_and_config: bool = True,
    weights_registry: bool = False,
    openvino_cache: bool = False,
) -> None:
    """Delete cached state to restore defaults.

    Args:
        benchmark_and_config: When True, deletes the cached benchmark
            (``openvino_model_cache/system_benchmark.json``) and the local
            config override (``config.local.yaml``). Matches the legacy
            ``--reset`` semantics.
        weights_registry: When True, deletes ``weights_config.json`` so the
            app rebuilds it from defaults + weights/ on next launch.
        openvino_cache: When True, removes the entire
            ``openvino_model_cache/`` folder (all converted OpenVINO models).

    Every target is resolved against the repository root, not the working
    directory. Run from anywhere else these paths used to match nothing, so the
    command printed "Reset complete" after deleting exactly nothing.
    """
    from pathlib import Path

    from zebtrack.paths import repo_root

    root = repo_root()
    file_targets: list[Path] = []
    if benchmark_and_config:
        file_targets.append(root / "openvino_model_cache" / "system_benchmark.json")
        file_targets.append(root / "config.local.yaml")
    if weights_registry:
        file_targets.append(root / "weights_config.json")

    for path in file_targets:
        if path.exists():
            path.unlink()
            print(f"Removed: {path}")
        else:
            print(f"Not found (skip): {path}")

    if openvino_cache:
        cache_dir = root / "openvino_model_cache"
        if cache_dir.exists():
            if _rmtree_with_unlock(cache_dir):
                print(f"Removed: {cache_dir}/")
            else:
                print(
                    f"Failed to remove {cache_dir}/. "
                    "Likely a OneDrive sync lock on a .blob file — pause "
                    "OneDrive sync (right-click tray icon → Pause) and retry, "
                    "or delete the folder manually from Explorer."
                )
        else:
            print(f"Not found (skip): {cache_dir}/")

    print("Reset complete. Restart the application to apply defaults.")


def _rmtree_with_unlock(path: Any, retries: int = 3) -> bool:
    """``shutil.rmtree`` with chmod-unlock + retry for OneDrive locks.

    Mirrors the ``WeightManager._rmtree_with_unlock`` helper. Stand-alone
    here because the CLI reset runs before any DI container is built.
    """
    import shutil
    import stat
    import time
    from pathlib import Path

    def _on_rm_error(func, fpath: Path | str, _exc_info):
        fpath = Path(fpath) if isinstance(fpath, str) else fpath
        try:
            os.chmod(fpath, stat.S_IWRITE)
            func(fpath)
        except OSError:
            pass

    for attempt in range(retries):
        try:
            shutil.rmtree(path, onerror=_on_rm_error)
            return True
        except OSError:
            if attempt < retries - 1:
                time.sleep(0.5)
    return False


def _setup_logging(
    overrides: list[str] | None,
    configure_logging_fn: Callable[[], None],
) -> Callable[[Any | None], None]:
    configure_logging_fn()

    from zebtrack.logging_config import configure_logging_levels

    configure_logging_levels()
    _apply_log_level_overrides(overrides)
    return configure_logging_levels


def _apply_log_level_overrides(overrides: list[str] | None) -> None:
    if not overrides:
        return

    for override in overrides:
        try:
            module, level = override.split("=", 1)
            level_upper = level.upper()
            if level_upper not in ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]:
                print(f"Warning: Invalid log level '{level}' in override. Ignoring.")
                continue

            logging.getLogger(module).setLevel(level_upper)
            print(f"CLI override: Set log level for '{module}' to '{level_upper}'")
        except ValueError:
            print(f"Warning: Invalid --log-level format '{override}'. Use MODULE=LEVEL.")


def _load_settings_or_exit(
    *,
    load_settings: Callable[[], Any],
    configure_logging_levels: Callable[[Any | None], None],
    root: Any,
    messagebox_module: Any,
    log: Any,
) -> Any:
    """Load settings, or show a fatal dialog and exit.

    Takes the caller's *root* instead of building its own: by the time this runs
    a Tk root already exists (the language chooser needed one), and creating a
    second Tk interpreter in the same process breaks the first.

    These dialogs stay untranslated -- settings failed to load, so we do not know
    which language was requested.
    """
    try:
        settings_obj = load_settings()
        log.info(
            "settings.loaded",
            camera_index=settings_obj.camera.index,
            yolo_path=settings_obj.yolo_model.path,
        )
        configure_logging_levels(settings_obj)
        return settings_obj
    except FileNotFoundError as e:
        log.critical("settings.load.file_not_found", error=str(e))
        messagebox_module.showerror(
            "Configuration File Not Found",
            f"Could not find configuration file: {e}\n\n"
            "The application requires 'config.yaml' to start.",
            parent=root,
        )
        sys.exit(1)
    except ValueError as e:
        log.critical("settings.load.validation_error", error=str(e))
        messagebox_module.showerror(
            "Configuration Validation Error",
            f"Configuration file contains invalid values:\n\n{e}\n\n"
            "Please check your config.yaml file.",
            parent=root,
        )
        sys.exit(1)


def _select_language_on_first_run(root: Any, *, log: Any) -> None:
    """Ask for a language the first time the application runs, then persist it.

    "First run" means there is no ``config.local.yaml``. That is the same file
    ``--reset`` deletes, so a factory reset deliberately asks again. The cached
    benchmark used by :func:`_detect_first_launch` is not usable here: it needs a
    ``settings_obj`` and a splash that do not exist yet at this point in startup.

    Only ``ui.language`` is written, via
    :func:`zebtrack.settings.write_local_override` -- never ``save_settings``,
    which would freeze the entire current default tree into the override file.

    Any failure degrades to English and lets startup continue. A language
    chooser is not worth aborting the application over.
    """
    from zebtrack.i18n import LANGUAGE_ENV_VAR
    from zebtrack.paths import default_local_config_path

    if os.environ.get("ZEBTRACK_SKIP_LANGUAGE_PROMPT") or os.environ.get(LANGUAGE_ENV_VAR):
        return

    # Must agree with write_local_override() below, which writes to this same
    # anchored path: checking one location and writing to another would re-ask
    # the language on every launch.
    if default_local_config_path().exists():
        return

    try:
        from zebtrack.settings import write_local_override
        from zebtrack.ui.language_dialog import ask_language

        language = ask_language(root)
        write_local_override({"ui": {"language": language}})
        log.info("i18n.first_run.language_selected", language=language)
    except Exception:
        log.warning("i18n.first_run.prompt_failed", exc_info=True)


def _set_windows_app_id(log: Any) -> None:
    if os.name != "nt":
        return

    try:
        import ctypes

        myappid = "DRerio.LogAI.App.v1"
        windll = getattr(ctypes, "windll", None)
        if windll is not None:
            cast(Any, windll).shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
    except Exception:
        log.debug("main.app_user_model_id.suppressed", exc_info=True)


def _detect_first_launch(settings_obj: Any, splash: Any) -> None:
    """Detect first launch and inform the splash screen."""
    if not settings_obj.openvino.auto_benchmark:
        return
    try:
        from zebtrack.utils.hardware_benchmark import load_cached_benchmark

        is_first = load_cached_benchmark() is None
        splash.set_first_launch(is_first)
    except Exception:
        structlog.get_logger().debug("app.detect_first_launch.suppressed", exc_info=True)


def _run_benchmark_if_enabled(
    settings_obj: Any,
    splash: Any,
    save_settings: Callable[[Any], None],
    log: Any,
) -> None:
    if not settings_obj.openvino.auto_benchmark:
        return

    try:
        from zebtrack.utils.hardware_benchmark import (
            get_or_run_benchmark,
            load_cached_benchmark,
        )

        cached = load_cached_benchmark()
        if cached is None:
            splash.update_progress(0.05, _("Optimizing for your hardware (first run)..."))
            log.info("benchmark.running_first_time")

            # Each step is held on screen for a beat before the next one
            # replaces it. Without this the fast steps are unreadable: the
            # messages were always sent to the splash, but a step that finishes
            # in milliseconds is painted and overwritten within one frame, so
            # the sequence only ever existed in the log. The wait is skipped
            # whenever the step already took longer than the floor, which is
            # the normal case for the conversion and pipeline steps.
            last_shown = time.monotonic()

            def progress_cb(step: int, total: int, message: str) -> None:
                nonlocal last_shown
                elapsed = time.monotonic() - last_shown
                remaining = SPLASH_MIN_STEP_SECONDS - elapsed
                if remaining > 0:
                    splash.sleep(remaining)
                # Benchmark occupies progress range 0.05-0.20
                frac = 0.05 + (step / max(total, 1)) * 0.15
                splash.update_progress(frac, message)
                last_shown = time.monotonic()

            benchmark_result = get_or_run_benchmark(
                quick_mode=True,
                progress_callback=progress_cb,
                settings_obj=settings_obj,
            )

            if benchmark_result.recommendation:
                rec = benchmark_result.recommendation

                if rec.backend == "openvino":
                    settings_obj.model_selection.use_openvino = True
                    settings_obj.openvino.device = cast(
                        Literal["AUTO", "CPU", "GPU", "NPU"], rec.device_live
                    )
                    settings_obj.openvino.device_batch = cast(
                        Literal["AUTO", "CPU", "GPU", "NPU"], rec.device_batch
                    )
                    settings_obj.openvino.performance_hint_live = cast(
                        Literal["LATENCY", "THROUGHPUT"], rec.openvino_hint_live
                    )
                    settings_obj.openvino.performance_hint_batch = cast(
                        Literal["LATENCY", "THROUGHPUT"], rec.openvino_hint_batch
                    )
                    settings_obj.openvino.precision = cast(
                        Literal["FP32", "FP16", "INT8"], rec.openvino_precision
                    )
                    settings_obj.openvino.enable_model_cache = rec.enable_model_cache

                # Apply memory mode recommendation
                settings_obj.performance.memory_mode = cast(
                    Literal["normal", "low"], rec.recommended_memory_mode
                )

                # Apply adaptive inference size if enabled
                if settings_obj.performance.auto_inference_size:
                    if rec.recommended_inference_size != 640:
                        settings_obj.yolo_model.inference_size = rec.recommended_inference_size
                        log.info(
                            "benchmark.inference_size_adapted",
                            size=rec.recommended_inference_size,
                        )

                # Apply low-memory overrides
                if rec.recommended_memory_mode == "low":
                    settings_obj.openvino.batch_nireq = 1
                    settings_obj.performance.enable_parallel_analysis = False
                    log.info("benchmark.low_memory_mode_applied")

                try:
                    save_settings(settings_obj)
                    log.info("benchmark.settings_persisted")
                except Exception as e:
                    log.warning("benchmark.settings_persist_failed", error=str(e))

                log.info(
                    "benchmark.applied_recommendations",
                    backend=rec.backend,
                    device_live=rec.device_live,
                    estimated_fps=round(rec.estimated_fps_live, 1),
                )
        else:
            log.info(
                "benchmark.using_cached",
                device=cached.recommendation.device_live if cached.recommendation else "unknown",
            )
    except Exception as e:
        log.warning("benchmark.failed", error=str(e))


def _show_welcome_if_due(container: Any, log: Any) -> None:
    """Offer the getting-started window once the main window is up.

    Lives here rather than inside the GUI's own startup because this is the
    function that owns the splash-to-main-window transition, and "after the
    main window is visible" is the whole constraint.

    Any failure is swallowed: an informational window must never be the reason
    an otherwise working application does not appear.
    """
    try:
        from zebtrack.ui.gui import ApplicationGUI

        gui = container.resolve(ApplicationGUI)
        gui.show_welcome_dialog()
    except Exception:
        log.warning("welcome.startup_show_failed", exc_info=True)


def _warm_container(container: Any, splash: Any) -> None:
    from zebtrack.core.project.project_manager import ProjectManager
    from zebtrack.core.project.project_workflow_service import ProjectWorkflowService
    from zebtrack.core.services.detector_service import DetectorService
    from zebtrack.core.services.model_service import ModelService
    from zebtrack.core.video.video_processing_service import VideoProcessingService
    from zebtrack.ui.gui import ApplicationGUI

    # Phase weights: (cumulative fraction, message)
    # Benchmark phase occupies 0.0-0.15, warm-up occupies 0.15-0.95
    phases = [
        (0.20, _("Loading model system...")),
        (0.35, _("Initializing project manager...")),
        (0.50, _("Configuring detector...")),
        (0.65, _("Preparing video processing...")),
        (0.85, _("Creating graphical interface...")),
        (0.95, _("Finalizing startup...")),
    ]

    splash.update_progress(phases[0][0], phases[0][1])
    container.resolve(ModelService)
    splash.update_progress(phases[1][0], phases[1][1])
    container.resolve(ProjectManager)
    container.resolve(ProjectWorkflowService)
    splash.update_progress(phases[2][0], phases[2][1])
    container.resolve(DetectorService)
    splash.update_progress(phases[3][0], phases[3][1])
    container.resolve(VideoProcessingService)
    splash.update_progress(phases[4][0], phases[4][1])
    container.resolve(ApplicationGUI)
    splash.update_progress(phases[5][0], phases[5][1])


def _require_detector_weights(settings_obj: Any, log: Any) -> None:
    """Fail early, and by name, when no detector weight is installed.

    A deliberately conservative pre-flight: it only fires when the weights
    folder holds no ``.pt`` at all, which is exactly the fresh-clone case and
    can never be a false alarm. Anything subtler -- a weight present but of the
    wrong type or perspective -- is left to the bootstrapper, which has the
    catalogue loaded and can judge it properly.

    Raises:
        MissingDetectorWeightsError: the folder exists but holds no weights, or
            does not exist at all.
    """
    # From zebtrack.paths, not from weight_manager: importing that module pulls
    # in torch, cv2, ultralytics and openvino and spawns a thread pool, and none
    # of that belongs BEFORE a check meant to fail fast.
    from zebtrack.paths import resolve_weights_dir
    from zebtrack.settings import expected_weight_filenames

    weights_dir = resolve_weights_dir(settings_obj)
    if weights_dir.is_dir() and any(weights_dir.glob("*.pt")):
        return

    log.error("startup.weights.none_found", weights_dir=str(weights_dir))
    raise MissingDetectorWeightsError(str(weights_dir), expected_weight_filenames(settings_obj))


def _handle_missing_weights(
    messagebox_module: Any,
    log: Any,
    exc: MissingDetectorWeightsError,
    *,
    root: Any | None,
    splash: Any | None,
) -> None:
    """Tell the user which weights are missing, where, and how to get them."""
    try:
        if splash is not None:
            splash.destroy()
    except Exception:
        log.debug("main.splash_destroy.suppressed", exc_info=True)

    try:
        if root is not None:
            root.deiconify()
    except Exception:
        log.debug("main.root_deiconify.suppressed", exc_info=True)

    listing = "\n".join(f"  - {name}" for name in exc.expected)
    if not listing:
        listing = "  - best_*_lateral.pt / best_*_topdown.pt"

    message = _(
        "The trained detector models are not installed, so tracking cannot start.\n\n"
        "Expected in:\n{folder}\n\n"
        "Missing files:\n{files}\n\n"
        "These models are not part of the repository because of their size. "
        "To download and verify them, run:\n\n"
        "    poetry run fetch-weights"
    ).format(folder=exc.weights_dir, files=listing)

    try:
        messagebox_module.showerror(_("Detector models not found"), message, parent=root)
    except Exception:
        # No usable Tk at this point; the console is the only channel left --
        # and under the desktop shortcut (pythonw.exe) there is no console
        # either, so ``sys.stderr`` is None and printing would raise from
        # inside this handler. The message is already in ``logs/analysis.log``.
        log.debug("main.missing_weights_dialog.suppressed", exc_info=True)
        if sys.stderr is not None:
            print(message, file=sys.stderr)
        else:
            log.error("main.missing_weights", message=message)

    sys.exit(1)


def _handle_environment_error(
    messagebox_module: Any,
    log: Any,
    title: str,
    message: str,
    *,
    root: Any | None,
    splash: Any | None,
) -> None:
    """Report a startup failure caused by the interpreter, not by the code."""
    try:
        if splash is not None:
            splash.destroy()
    except Exception:
        log.debug("main.splash_destroy.suppressed", exc_info=True)

    try:
        if root is not None:
            root.deiconify()
    except Exception:
        log.debug("main.root_deiconify.suppressed", exc_info=True)

    try:
        messagebox_module.showerror(title, message, parent=root)
    except Exception:
        # Same fallback as _handle_missing_weights: under pythonw.exe there is
        # no stderr, and the log already carries the critical record.
        log.debug("main.environment_error_dialog.suppressed", exc_info=True)
        if sys.stderr is not None:
            print(message, file=sys.stderr)
        else:
            log.error("main.environment_error", message=message)


def _handle_fatal_error(
    messagebox_module: Any,
    log: Any,
    *,
    root: Any | None,
    splash: Any | None,
) -> None:
    try:
        if splash is not None:
            splash.destroy()
    except Exception:
        log.debug("main.splash_destroy.suppressed", exc_info=True)

    try:
        if root is not None:
            root.deiconify()
    except Exception:
        log.debug("main.root_deiconify.suppressed", exc_info=True)

    try:
        from zebtrack.logging_config import resolve_log_path

        log_path = resolve_log_path("analysis.log")
    except Exception:
        log.debug("main.resolve_log_path.fallback", exc_info=True)
        log_path = "analysis.log"

    messagebox_module.showerror(
        "Fatal Error",
        f"A fatal error occurred. See {log_path} for details.",
    )
