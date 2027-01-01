"""The one place that adapts ttkbootstrap 2 to the 1.x behaviour the UI was built on.

ttkbootstrap 2 (required since Pillow 13: every 1.x release caps ``pillow<13``)
changed three defaults the whole UI silently depends on:

- **Stock widgets are no longer themed.** 1.x patched every ``tkinter`` and
  ``tkinter.ttk`` widget class when it was imported, so the ``tk.Frame``,
  ``tk.Label``, ``tk.Toplevel`` and ``tk.Button`` built across the app took the
  theme's colours. 2.x only themes its own subclasses unless
  ``enable_global_api()`` is called. Without it the wizard and every dialog
  render on the system grey, with grey text.
- **A bare button is no longer ``primary``.** 2.x defaults ``default_button`` to
  ``"neutral"``; the app's action buttons turn from the theme's blue to grey.
- **The pre-2.0 theme names are legacy.** ``"cosmo"`` still resolves, adapted by
  the new engine, but warns on every start.

:func:`create_style` is how the UI builds its ``Style``. Nothing else in the
application should call ``ttkbootstrap.Style(...)`` directly, so the three
decisions above stay in one place.

``enable_global_api()`` also makes ``pack``/``grid``/``place`` return the
widget instead of ``None`` on every widget class. No code here reads their
return value, so the side effect is harmless, but it is global.
"""

from __future__ import annotations

import warnings
from typing import Any, cast

try:
    import ttkbootstrap as ttkb
except ImportError:  # pragma: no cover - optional dependency
    ttkb = cast(Any, None)

#: The 1.x fill of a button created without a ``bootstyle``.
LEGACY_DEFAULT_BUTTON = "primary"

#: The text ttkbootstrap 2 warns with when a pre-2.0 theme name is selected.
_LEGACY_THEME_WARNING = r".*is a legacy \(pre-2\.0\) theme name.*"


def enable_legacy_widget_theming() -> None:
    """Theme stock ``tkinter``/``ttk`` widgets, as ttkbootstrap 1.x did on import.

    Idempotent. Must run before the widgets are built: a widget created earlier
    is only restyled when the theme next changes.
    """
    if ttkb is None:
        return
    ttkb.enable_global_api()


def create_style(theme_name: str) -> Any:
    """Build (or retarget) the application's ``ttkbootstrap.Style``.

    Applies the 1.x defaults first: stock widgets themed, bare buttons
    ``primary``. The warning for a pre-2.0 theme name is silenced here because
    the name is the app's own choice, not a caller's mistake; any other warning
    still propagates.

    ``default_button`` is read only when the first ``Style`` of the process is
    built; a later call retargets the theme of the existing singleton.

    Raises:
        RuntimeError: ttkbootstrap is not installed.
        tkinter.TclError: ``theme_name`` is not a theme ttkbootstrap knows.
    """
    if ttkb is None:
        raise RuntimeError("ttkbootstrap is not installed")
    enable_legacy_widget_theming()
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore", message=_LEGACY_THEME_WARNING, category=DeprecationWarning
        )
        return ttkb.Style(theme=theme_name, default_button=LEGACY_DEFAULT_BUTTON)
