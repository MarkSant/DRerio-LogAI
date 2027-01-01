"""ApplicationGUI._initialize_theme: the Style comes from ttkbootstrap_compat.

A failure to build the theme must degrade to plain Tkinter, never abort the
window; a missing ttkbootstrap must skip theming entirely.
"""

from __future__ import annotations

from tkinter import TclError
from types import SimpleNamespace

from zebtrack.ui import ttkbootstrap_compat
from zebtrack.ui.gui import ApplicationGUI


class DummyStyle:
    def __init__(self, theme: str) -> None:
        self.theme = theme

    def theme_use(self) -> str:
        return self.theme

    def lookup(self, style: str, option: str) -> str:
        assert (style, option) == ("TFrame", "background")
        return "#fafafa"


def _bare_app(settings: SimpleNamespace) -> tuple[ApplicationGUI, SimpleNamespace]:
    fake_root = SimpleNamespace(configured=None)
    fake_root.configure = lambda **kwargs: setattr(fake_root, "configured", kwargs)
    app = ApplicationGUI.__new__(ApplicationGUI)
    app.root = fake_root  # type: ignore[assignment]
    app.settings = settings  # type: ignore[assignment]
    app._ttkbootstrap_style = None
    app._ttkbootstrap_theme = None
    return app, fake_root


def _recording_create_style(requested: list[str]):
    def fake_create_style(theme_name: str) -> DummyStyle:
        requested.append(theme_name)
        return DummyStyle(theme_name)

    return fake_create_style


def test_the_style_is_built_by_the_compat_layer_and_paints_the_root(monkeypatch):
    requested: list[str] = []
    monkeypatch.setattr(ttkbootstrap_compat, "create_style", _recording_create_style(requested))
    app, root = _bare_app(SimpleNamespace(ui_theme_name="flatly"))

    app._initialize_theme()

    assert requested == ["flatly"]
    assert isinstance(app._ttkbootstrap_style, DummyStyle)
    assert app._ttkbootstrap_theme == "flatly"
    assert root.configured == {"background": "#fafafa"}


def test_without_a_configured_theme_cosmo_is_requested(monkeypatch):
    requested: list[str] = []
    monkeypatch.setattr(ttkbootstrap_compat, "create_style", _recording_create_style(requested))
    app, _root = _bare_app(SimpleNamespace())

    app._initialize_theme()

    assert requested == ["cosmo"]
    assert app._ttkbootstrap_theme == "cosmo"


def test_a_theme_that_fails_to_build_degrades_to_plain_tkinter(monkeypatch):
    def broken_create_style(theme_name: str) -> DummyStyle:
        raise TclError(f"{theme_name} is not a valid theme.")

    monkeypatch.setattr(ttkbootstrap_compat, "create_style", broken_create_style)
    app, root = _bare_app(SimpleNamespace(ui_theme_name="nonexistent"))

    app._initialize_theme()

    assert app._ttkbootstrap_style is None
    assert app._ttkbootstrap_theme is None
    assert root.configured is None


def test_without_ttkbootstrap_no_style_is_requested(monkeypatch):
    requested: list[str] = []
    monkeypatch.setattr(ttkbootstrap_compat, "ttkb", None)
    monkeypatch.setattr(ttkbootstrap_compat, "create_style", _recording_create_style(requested))
    app, _root = _bare_app(SimpleNamespace(ui_theme_name="cosmo"))

    app._initialize_theme()

    assert requested == []
    assert app._ttkbootstrap_style is None
