"""ViewCube et profils souris : calculs purs, sans fenêtre ni contexte OpenGL."""
from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPointF, Qt

from src.core import transform as tf
from src.ui.mouse_profiles import CLICK_TOLERANCE_PX, DEFAULT_PROFILE, PROFILES, camera_action, is_drag
from src.ui.viewcube import CONTROLS, ELEMENTS, FACE_LABELS, describe, hit_test, rotated_view, view_for

NONE, CTRL, SHIFT = Qt.NoModifier, Qt.ControlModifier, Qt.ShiftModifier
L, M, R = Qt.LeftButton, Qt.MiddleButton, Qt.RightButton


# ---------------------------------------------------------------------- souris
@pytest.mark.parametrize("profile, button, mods, background, expected", [
    ("freecad", L, NONE, False, None), ("freecad", L, NONE, True, None),
    ("freecad", R, NONE, False, "orbit"), ("freecad", M, NONE, False, "pan"),
    ("solidworks", M, NONE, False, "orbit"), ("solidworks", M, CTRL, False, "pan"), ("solidworks", R, NONE, False, None),
    ("fusion", M, NONE, False, "pan"), ("fusion", M, SHIFT, False, "orbit"), ("fusion", R, NONE, False, None),
    ("classic", L, NONE, True, "orbit"), ("classic", L, NONE, False, None), ("classic", R, NONE, False, "orbit"),
    ("classic", M, NONE, False, "pan"),
])
def test_mouse_profiles(profile, button, mods, background, expected):
    assert camera_action(profile, button, mods, background) == expected


def test_freecad_is_the_default_profile():
    from src.core.settings import Settings

    assert DEFAULT_PROFILE == "freecad" == Settings().display.mouse_preset
    assert list(PROFILES) == ["freecad", "solidworks", "fusion", "classic"]


def test_short_click_is_not_a_drag():
    p = QPointF(100.0, 100.0)
    assert CLICK_TOLERANCE_PX == 4.0
    assert not is_drag(p, QPointF(104.0, 100.0))
    assert not is_drag(p, QPointF(102.0, 103.0))
    assert is_drag(p, QPointF(104.5, 100.0))
    assert is_drag(p, QPointF(97.0, 103.0))


def test_old_mouse_value_is_migrated(tmp_path):
    import json

    from src.core.settings import load_settings

    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"schema_version": 1, "display": {"mouse_preset": "snapbox"}}), encoding="utf-8")
    assert load_settings(path).display.mouse_preset == "freecad"


# ---------------------------------------------------------------------- ViewCube
def test_cube_has_faces_edges_and_corners():
    assert len(ELEMENTS) == 26
    kinds = [sum(1 for c in k if c) for k in ELEMENTS]
    assert (kinds.count(1), kinds.count(2), kinds.count(3)) == (6, 12, 8)
    assert set(FACE_LABELS.values()) == {"AVANT", "ARRIÈRE", "GAUCHE", "DROITE", "DESSUS", "DESSOUS"}
    for key, poly in ELEMENTS.items():  # toutes les zones tournées vers l'extérieur
        normal = tf.cross(tf.sub(poly[1], poly[0]), tf.sub(poly[2], poly[0]))
        assert tf.dot(normal, key) > 0


@pytest.mark.parametrize("key", list(ELEMENTS))
def test_clicking_any_zone_faces_it(key):
    d, up = view_for(key)
    assert tf.dot(d, tf.normalize(key)) == pytest.approx(1.0, abs=1e-9)
    assert abs(tf.dot(tf.normalize(up), d)) < 0.99, "le haut de la vue n'est jamais confondu avec la direction"
    assert hit_test(0.0, 0.0, d, up) == ("cube", key), "une fois la vue orientée, la zone est au centre"
    assert describe(("cube", key)).startswith("Vue ")


def test_controls_are_reachable_and_do_not_overlap_the_cube():
    d, up = view_for((1, -1, 1))
    for name, ((x, y), tip) in CONTROLS.items():
        assert hit_test(x, y, d, up) == ("control", name)
        assert describe(("control", name)) == tip
    assert hit_test(0.99, 0.99, d, up) is None


@pytest.mark.parametrize("there, back", [("left", "right"), ("up", "down"), ("cw", "ccw")])
def test_rotation_arrows(there, back):
    d0, u0 = (0.0, -1.0, 0.0), (0.0, 0.0, 1.0)
    d, u = rotated_view(d0, u0, there)
    assert abs(tf.dot(d, u)) < 1e-9
    assert (d, u) != (d0, u0)
    d1, u1 = rotated_view(d, u, back)
    assert d1 == pytest.approx(d0, abs=1e-9) and u1 == pytest.approx(u0, abs=1e-9)
    for _ in range(3):
        d, u = rotated_view(d, u, there)
    assert d == pytest.approx(d0, abs=1e-9) and u == pytest.approx(u0, abs=1e-9), "quatre quarts de tour = un tour"
