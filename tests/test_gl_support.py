"""Repli OpenGL après plantage du pilote (témoin gl_init.pending)."""
from __future__ import annotations

import pytest

from src.core.settings import Settings, load_settings, save_settings
from src.render import gl_support


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("SNAPBOX_APP_ROOT", str(tmp_path))
    monkeypatch.delenv("SNAPBOX_GL", raising=False)
    # ne jamais charger Mesa dans le processus de test
    monkeypatch.setattr(gl_support, "enable_software_gl", lambda: True)
    monkeypatch.setitem(gl_support._STATE, "pending", False)
    yield
    gl_support.apply_mode("gpu")


def _crash_during_init() -> None:
    gl_support.begin_gl_init()
    gl_support._STATE["pending"] = False  # le processus « meurt » sans retirer le témoin


def test_default_is_gpu_with_msaa():
    s = Settings()
    assert gl_support.choose_mode(s) == "gpu"
    assert gl_support.multisamples(4) == 4
    assert gl_support.status_message() == ""
    assert s.display.gl_fallback == ""


def test_successful_init_removes_marker():
    gl_support.choose_mode(Settings())
    gl_support.begin_gl_init()
    assert gl_support._marker().exists()
    gl_support.end_gl_init()
    assert not gl_support._marker().exists()
    assert gl_support.choose_mode(Settings()) == "gpu"


def test_crash_escalates_gpu_then_nomsaa_then_software():
    s = Settings()
    gl_support.choose_mode(s)
    _crash_during_init()
    assert gl_support.choose_mode(s) == "gpu_nomsaa"
    assert s.display.gl_fallback == "gpu_nomsaa"
    assert gl_support.multisamples(4) == 0
    assert "compatibilité" in gl_support.status_message()
    assert not gl_support._marker().exists()
    _crash_during_init()
    assert gl_support.choose_mode(s) == "software"
    _crash_during_init()
    assert gl_support.choose_mode(s) == "software"  # dernier recours


def test_fallback_is_persisted_and_silent_afterwards():
    s = Settings()
    gl_support.choose_mode(s)
    _crash_during_init()
    gl_support.choose_mode(s)
    save_settings(s)
    s2 = load_settings()
    assert s2.display.gl_fallback == "gpu_nomsaa"
    assert gl_support.choose_mode(s2) == "gpu_nomsaa"
    assert gl_support.status_message() == ""  # message uniquement au lancement qui suit le plantage


def test_forced_backend_and_env_override(monkeypatch):
    s = Settings()
    s.display.gl_fallback = "software"
    s.display.render_backend = "gpu"
    assert gl_support.choose_mode(s) == "gpu"
    monkeypatch.setenv("SNAPBOX_GL", "gpu_nomsaa")
    assert gl_support.choose_mode(s) == "gpu_nomsaa"


def test_software_unavailable_degrades_to_nomsaa(monkeypatch):
    monkeypatch.setattr(gl_support, "enable_software_gl", lambda: False)
    gl_support.apply_mode("software")
    assert gl_support.current_mode() == "gpu_nomsaa"


def test_mesa_dll_is_shipped_with_pyside6():
    assert gl_support.software_dll() is not None
