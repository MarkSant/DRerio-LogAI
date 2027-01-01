"""ttkbootstrap 2 must keep the look the UI was built on under ttkbootstrap 1.x.

Three 1.x defaults changed in 2.x and the UI depends on all of them: stock
tkinter widgets themed on construction, bare buttons filled ``primary``, and the
``"cosmo"`` theme selected without a warning. The unit tests pin what
``create_style`` asks of the library; the subprocess test proves the real
library delivers it in a fresh interpreter, where no earlier test has built the
``Style`` singleton or patched the widget classes.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import warnings
from pathlib import Path
from types import SimpleNamespace

import pytest

from zebtrack.ui import ttkbootstrap_compat

SRC_DIR = Path(__file__).resolve().parents[2] / "src"


class _FakeTtkb:
    """Records the calls ``create_style`` makes, in order."""

    def __init__(self, warn_with: Warning | None = None) -> None:
        self.calls: list[tuple[str, dict]] = []
        self._warn_with = warn_with

    def enable_global_api(self) -> None:
        self.calls.append(("enable_global_api", {}))

    def Style(self, **kwargs):  # mirrors ttkbootstrap.Style
        self.calls.append(("Style", kwargs))
        if self._warn_with is not None:
            warnings.warn(self._warn_with, stacklevel=1)
        return SimpleNamespace(**kwargs)


def test_create_style_themes_stock_widgets_before_building_the_style(monkeypatch):
    fake = _FakeTtkb()
    monkeypatch.setattr(ttkbootstrap_compat, "ttkb", fake)

    style = ttkbootstrap_compat.create_style("cosmo")

    assert [name for name, _ in fake.calls] == ["enable_global_api", "Style"]
    assert style.theme == "cosmo"


def test_create_style_restores_the_primary_default_button(monkeypatch):
    fake = _FakeTtkb()
    monkeypatch.setattr(ttkbootstrap_compat, "ttkb", fake)

    ttkbootstrap_compat.create_style("flatly")

    assert fake.calls[-1] == ("Style", {"theme": "flatly", "default_button": "primary"})


def test_the_legacy_theme_name_warning_is_silenced(monkeypatch):
    legacy = DeprecationWarning(
        "'cosmo' is a legacy (pre-2.0) theme name, kept as a migration convenience"
    )
    monkeypatch.setattr(ttkbootstrap_compat, "ttkb", _FakeTtkb(warn_with=legacy))

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        ttkbootstrap_compat.create_style("cosmo")

    assert caught == []


def test_any_other_deprecation_still_reaches_the_caller(monkeypatch):
    other = DeprecationWarning("ttkbootstrap.publisher is internal and has moved")
    monkeypatch.setattr(ttkbootstrap_compat, "ttkb", _FakeTtkb(warn_with=other))

    with pytest.warns(DeprecationWarning, match="publisher is internal"):
        ttkbootstrap_compat.create_style("cosmo")


def test_without_ttkbootstrap_create_style_refuses_and_theming_is_a_no_op(monkeypatch):
    monkeypatch.setattr(ttkbootstrap_compat, "ttkb", None)

    ttkbootstrap_compat.enable_legacy_widget_theming()
    with pytest.raises(RuntimeError, match="not installed"):
        ttkbootstrap_compat.create_style("cosmo")


_PROBE = """
import json, sys, tkinter, warnings
warnings.simplefilter("error", DeprecationWarning)
root = tkinter.Tk()
root.withdraw()
from zebtrack.ui.ttkbootstrap_compat import create_style
style = create_style("cosmo")
frame = tkinter.Frame(root)
toplevel = tkinter.Toplevel(root)
print(json.dumps({
    "theme": style.theme_use(),
    "default_button": style.default_button,
    "theme_bg": style.colors.bg,
    "frame_bg": frame.cget("background"),
    "toplevel_bg": toplevel.cget("background"),
    "button_bg": style.lookup("TButton", "background"),
    "primary": style.colors.primary,
}))
root.destroy()
"""


@pytest.mark.gui
def test_real_ttkbootstrap_reproduces_the_1x_look_in_a_fresh_interpreter():
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(SRC_DIR), env.get("PYTHONPATH")]))
    completed = subprocess.run(
        [sys.executable, "-c", _PROBE],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    probe = json.loads(completed.stdout.strip().splitlines()[-1])

    assert probe["theme"] == "cosmo"
    assert probe["default_button"] == "primary"
    assert probe["button_bg"] == probe["primary"]
    # Stock tk widgets built AFTER the style take the theme's background.
    assert probe["frame_bg"] == probe["theme_bg"]
    assert probe["toplevel_bg"] == probe["theme_bg"]
