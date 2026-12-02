import logging
import logging.handlers
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import structlog

if TYPE_CHECKING:
    from zebtrack.settings import Settings


class CompactConsoleRenderer(structlog.dev.ConsoleRenderer):
    """Custom renderer with minimal spacing for compact output."""

    def __call__(self, logger, name, event_dict):
        """Render log with minimal spacing."""
        # Call parent renderer
        result = super().__call__(logger, name, event_dict)
        # Reduce excessive whitespace to single space
        import re

        # Replace multiple spaces with single space (but preserve single spaces)
        result = re.sub(r"  +", " ", result)
        return result


def _prepare_console_stream(stream: object) -> bool:
    """Make ``stream`` safe for any log text and report whether it speaks UTF-8.

    A non-UTF-8 console is switched to ``errors="backslashreplace"``, so a
    character it cannot encode is escaped instead of raising inside the logging
    handler. ``None`` (pythonw.exe, no console) and streams without
    ``reconfigure`` are left alone.
    """
    if stream is None:
        return True
    encoding = str(getattr(stream, "encoding", None) or "").lower().replace("-", "")
    is_utf8 = encoding in {"utf8", "utf8sig"}
    if not is_utf8:
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(errors="backslashreplace")
            except Exception:
                logging.debug("logging_config.console_reconfigure.failed", exc_info=True)
    return is_utf8


def resolve_log_path(log_file: str) -> str:
    """Resolve the effective path for a log file.

    - If `log_file` already includes a directory, it is used as-is.
    - Otherwise, logs are written to a fixed directory under the project root.
    - The directory can be overridden via the `ZEBTRACK_LOG_DIR` env var.
    """

    def _find_project_root() -> Path:
        # Prefer finding a repository/project root (pyproject.toml) relative to this file.
        here = Path(__file__).resolve()
        for parent in [here.parent, *here.parents]:
            if (parent / "pyproject.toml").exists():
                return parent
        # Fallback to current working directory.
        return Path.cwd()

    log_path = Path(log_file)
    if log_path.parent != Path("."):
        return str(log_path)

    override_dir = os.environ.get("ZEBTRACK_LOG_DIR")
    if override_dir:
        base_dir = Path(override_dir)
    else:
        base_dir = _find_project_root() / "logs"

    return str(base_dir / log_path.name)


def configure_logging(log_file: str = "analysis.log"):
    """
    Configures logging for the application.

    This function sets up structlog to process logs with a consistent format
    for both application logs and standard library/third-party logs.
    Uses CompactConsoleRenderer for minimal spacing in output.

    Args:
        log_file: Path to the log file. Defaults to "analysis.log".
                  Worker processes should use a different file to avoid locking issues.
                  Default logs are overwritten on each application start.
    """
    # Requirement: keep only the current execution in the default log files.
    # - Always truncate analysis.log on start
    # - Also truncate analysis_worker.log on start (even if the worker never runs)
    effective_log_file = resolve_log_path(log_file)
    log_name = Path(log_file).name
    overwrite_each_run_files = {"analysis.log", "analysis_worker.log"}

    def _truncate_file(path: Path | str, create_if_missing: bool = True) -> None:
        """Truncate a file.

        Args:
            path: Path to the file.
            create_if_missing: If True (default), create the file and parent dirs if missing.
                               If False, do nothing if the file doesn't exist.
        """
        if not create_if_missing and not os.path.exists(path):
            return

        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        except Exception:
            logging.debug("logging_config.truncate.mkdir_failed: %s", path, exc_info=True)

        try:
            with open(path, "w", encoding="utf-8"):
                pass
        except Exception:
            # Best-effort: do not crash the app if the filesystem is read-only/locked.
            logging.debug("logging_config.truncate.write_failed: %s", path, exc_info=True)

    def _truncate_if_exists_in_cwd(filename: str) -> None:
        cwd_path = str(Path.cwd() / filename)
        if os.path.exists(cwd_path):
            _truncate_file(cwd_path)

    if log_name == "analysis.log":
        _truncate_file(effective_log_file)
        # Truncate worker log only if it exists (don't create empty files)
        _truncate_file(resolve_log_path("analysis_worker.log"), create_if_missing=False)
        _truncate_if_exists_in_cwd("analysis.log")
        _truncate_if_exists_in_cwd("analysis_worker.log")
    elif log_name in overwrite_each_run_files:
        _truncate_file(effective_log_file)
        _truncate_if_exists_in_cwd(log_name)
    # Shared processors for both structlog and stdlib logging
    shared_processors: list[structlog.typing.Processor] = [
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="%Y-%m-%d %H:%M:%S", utc=False),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.UnicodeDecoder(),
    ]

    # Configure structlog with ConsoleRenderer for compact output
    structlog.configure(
        processors=[
            *shared_processors,  # type: ignore[list-item]
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    console_stream = sys.stdout
    console_is_utf8 = _prepare_console_stream(console_stream)

    # Formatter for console output (human-readable, compact).
    #
    # The default exception formatter draws the traceback with box characters,
    # which a cp1252 console (a plain Windows terminal, VS Code's integrated one)
    # cannot encode. The handler then failed inside ``emit`` and printed
    # "--- Logging error ---" in place of the record, so the one line that
    # explained a crash never reached the console.
    if console_is_utf8:
        console_renderer = CompactConsoleRenderer(
            colors=True,
            pad_event_to=1,  # Minimal padding (1 space between event and fields)
        )
    else:
        console_renderer = CompactConsoleRenderer(
            colors=True,
            pad_event_to=1,
            exception_formatter=structlog.dev.plain_traceback,
        )
    console_formatter = structlog.stdlib.ProcessorFormatter(
        processor=console_renderer,
        foreign_pre_chain=shared_processors,
    )

    # Formatter for file output (JSON for structured logs).
    #
    # ``format_exc_info`` is what turns ``exc_info=True`` into the traceback
    # text. Without it JSONRenderer wrote the literal ``"exc_info": true`` and
    # every crash logged with ``exc_info`` reached analysis.log with no stack.
    # ``foreign_pre_chain`` gives stdlib records (PIL, OpenVINO, warnings) the
    # level, logger name and timestamp the structlog records already carry.
    file_formatter = structlog.stdlib.ProcessorFormatter(
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        foreign_pre_chain=shared_processors,
    )

    # File handler
    # For default logs, avoid rotation and overwrite per execution.
    if log_name in overwrite_each_run_files:
        file_handler = logging.FileHandler(effective_log_file, mode="w", encoding="utf-8")
    else:
        # For any non-default log files, keep rotation as a safeguard.
        file_handler = logging.handlers.RotatingFileHandler(
            effective_log_file, maxBytes=10 * 1024 * 1024, backupCount=1, mode="a"
        )
    file_handler.setFormatter(file_formatter)

    # Console handler for development.
    #
    # ``sys.stdout`` is None when the process has no console at all, which is
    # exactly how the desktop shortcut launches the app: pythonw.exe, so the
    # researcher gets the GUI and no terminal window behind it. Building a
    # StreamHandler anyway would NOT save us -- ``StreamHandler(None)`` falls
    # back to ``sys.stderr``, which under pythonw is also None -- so every
    # single log record would raise AttributeError inside ``emit`` before the
    # window ever appeared. The file handler above is the real diagnostic
    # channel and is unaffected; it is where ``logs/analysis.log`` comes from.
    console_handler = logging.StreamHandler(console_stream) if console_stream is not None else None
    if console_handler is not None:
        console_handler.setFormatter(console_formatter)

    # Configure root logger to route ALL logs (including stdlib/libs) through structlog
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.DEBUG)

    # Configure handlers levels
    file_handler.setLevel(logging.DEBUG)  # All levels in file

    # Check if running in test environment - suppress console output to keep terminal clean
    if console_handler is not None:
        if os.environ.get("ZEBTRACK_SUPPRESS_CONSOLE_LOGS") or os.environ.get(
            "PYTEST_CURRENT_TEST"
        ):
            # Above CRITICAL = effectively disabled (only dots/letters in pytest output)
            console_handler.setLevel(logging.CRITICAL + 1)
        else:
            console_handler.setLevel(logging.INFO)  # INFO and above in console (hides DEBUG)

    # Clear existing handlers to avoid duplication if called multiple times.
    # Close them first to reduce Windows file locking issues.
    if root_logger.hasHandlers():
        for handler in list(root_logger.handlers):
            try:
                handler.close()
            except Exception:
                logging.debug("logging_config.handler_close.error", exc_info=True)
        root_logger.handlers.clear()

    root_logger.addHandler(file_handler)

    # Only add console handler if NOT in test mode, and only if there is a
    # console to write to (see the construction above).
    # Tests set ZEBTRACK_SUPPRESS_CONSOLE_LOGS or pytest sets PYTEST_CURRENT_TEST
    if console_handler is not None and not (
        os.environ.get("ZEBTRACK_SUPPRESS_CONSOLE_LOGS") or os.environ.get("PYTEST_CURRENT_TEST")
    ):
        root_logger.addHandler(console_handler)

    # Log session start marker to track execution count
    logger = structlog.get_logger()
    logger.info("logging.session.start")
    logger.info(
        "logging.configured",
        log_file=effective_log_file,
        cwd=str(Path.cwd()),
    )


def configure_logging_levels(settings_obj: "Settings | None" = None):
    """Apply per-module log levels from settings.

    **Double Call Pattern**: This function is intentionally called twice during
    application startup in __main__.py:

    1. **First call (before settings load)**: `configure_logging_levels(None)`
       - Purpose: Import must happen before load_settings() to avoid circular imports
       - Behavior: No-op when settings_obj is None, returns immediately
       - Location: __main__.py line 122

    2. **Second call (after settings load)**: `configure_logging_levels(settings_obj)`
       - Purpose: Apply per-module log levels from config.yaml
       - Behavior: Sets logging levels for configured modules
       - Location: __main__.py line 160

    This pattern ensures:
    - Import order is correct (no circular dependencies)
    - Logging levels from config.yaml are applied once settings are loaded
    - CLI overrides (--log-level) can be applied after settings

    Args:
        settings_obj: Settings instance (optional). If None, warnings are still captured
                     but no per-module log levels are applied.

    Example:
        >>> # In __main__.py
        >>> configure_logging_levels()  # Capture warnings, no module levels
        >>> settings_obj = load_settings()
        >>> configure_logging_levels(settings_obj)  # Apply levels from config.yaml
    """
    # Configure warning capture - this should always happen to redirect Python warnings
    # to the logging system, regardless of whether settings are available
    logging.captureWarnings(True)

    if settings_obj is None:
        return

    if not hasattr(settings_obj, "logging") or not hasattr(settings_obj.logging, "levels"):
        return

    for module_name, level_str in settings_obj.logging.levels.items():
        level = getattr(logging, level_str.upper(), logging.INFO)
        logger = logging.getLogger(module_name)
        logger.setLevel(level)
        structlog.get_logger().info(
            "logging.level.set",
            module=module_name,
            level=level_str,
        )
