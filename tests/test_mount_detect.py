"""Détection des accroches à l'import : trous de fixation, plan d'appui, encoche de clipsage DIN 35 mm."""
from __future__ import annotations

import pytest

from src.core import geometry as geo
from src.core import mount_detect as md
from src.core import transform as tf


def din_module():
    """Module de 18 mm, encoche de 35,4 mm sous la base (fond à Z = 4), centrée en Y = −2."""
    body = geo.box(18.0, 80.0, 60.0, (-9.0, -40.0, 0.0))
    notch = geo.box(20.0, 35.4, 5.0, (-10.0, -2.0 - 17.7, -1.0))
    return geo.safe_cut(body, [notch])


def drilled_block():
    """Bloc 100 × 60 × 20 : 4 trous traversants Ø3,4, un borgne Ø5 par le dessus, un Ø20 et un tenon Ø4."""
    block = geo.box(100.0, 60.0, 20.0, (-50.0, -30.0, 0.0))
    tools = [geo.cylinder(1.7, 30.0, (x, y, -5.0)) for x in (-40.0, 40.0) for y in (-20.0, 20.0)]
    tools.append(geo.cylinder(2.5, 8.0, (0.0, 10.0, 12.0)))
    tools.append(geo.cylinder(10.0, 30.0, (0.0, -5.0, -5.0)))
    return geo.safe_fuse([geo.safe_cut(block, tools), geo.cylinder(2.0, 5.0, (25.0, 0.0, 20.0))])


def test_din_notch_becomes_a_centred_clip_anchor_and_the_rail_rule():
    det = md.detect(din_module())
    assert det.rules == ["rail"] and "DIN" in det.summary
    clip = next(a for a in det.anchors if a.kind == "rail")
    assert clip.origin == pytest.approx((0.0, -2.0, 4.0), abs=1e-6), "fond de l'encoche, entre les deux parois"
    assert clip.normal == pytest.approx((0.0, 0.0, -1.0)) and clip.xdir == pytest.approx((1.0, 0.0, 0.0)), "rail le long de X"
    base = next(a for a in det.anchors if a.name == md.DETECTED_MOUNT)
    assert base.origin == pytest.approx((0.0, 0.0, 0.0), abs=1e-6) and base.kind == "mount"
    assert md.is_detected(clip) and md.is_detected(base)


def test_no_notch_for_a_plain_box_or_a_wrong_width():
    assert md.detect(geo.box(18.0, 80.0, 60.0, (-9.0, -40.0, 0.0))).rules == ["face", "holes", "edges"]
    body = geo.box(18.0, 80.0, 60.0, (-9.0, -40.0, 0.0))
    narrow = geo.safe_cut(body, [geo.box(20.0, 30.0, 5.0, (-10.0, -15.0, -1.0))])
    assert not any(a.kind == "rail" for a in md.detect(narrow).anchors), "encoche de 30 mm : pas un rail de 35"


def test_mounting_holes_are_found_at_their_opening_with_their_diameter():
    shape = drilled_block()
    det = md.detect(shape)
    holes = [a for a in det.anchors if a.kind == "hole"]
    assert len(holes) == 5, [h.name for h in holes]
    base = [h for h in holes if h.diameter == pytest.approx(3.4)]
    assert len(base) == 4 and all(h.origin[2] == pytest.approx(0.0) and h.normal == pytest.approx((0.0, 0.0, -1.0)) for h in base)
    assert holes[:4] == base, "les trous qui débouchent sous l'appui d'abord"
    blind = next(h for h in holes if h.diameter == pytest.approx(5.0))
    assert blind.origin == pytest.approx((0.0, 10.0, 20.0)) and blind.normal == pytest.approx((0.0, 0.0, 1.0)), "borgne : par le haut"
    assert det.rules == ["face", "holes", "edges"] and "dont 4 sous l'appui" in det.summary
    assert "Trou Ø3,4" in {h.name for h in holes}


def test_face_holes_lists_inner_circles_only():
    shape = drilled_block()
    topo = geo.ShapeTopology(shape)
    bottom = topo.largest_planar_face((0.0, 0.0, -1.0))
    found = md.face_holes(topo, bottom.index)
    assert sorted(round(r, 3) for _c, r in found) == [1.7] * 4 + [10.0]
    assert sorted((round(c[0]), round(c[1])) for c, r in found if r < 2) == [(-40, -20), (-40, 20), (40, -20), (40, 20)]
    boss_top = next(f for f in topo.face_infos() if f.kind == "plane" and f.center[2] == pytest.approx(25.0))
    assert md.face_holes(topo, boss_top.index) == [], "dessus du tenon : son contour extérieur n'est pas un trou"
    side = topo.largest_planar_face((1.0, 0.0, 0.0))
    assert md.face_holes(topo, side.index) == []
    assert md.face_holes(topo, 10_000) == []


def test_detection_follows_the_model_after_re_axing():
    shape = geo.transformed_copy(din_module(), tf.translation(0.0, 0.0, 10.0))
    clip = next(a for a in md.detect(shape).anchors if a.kind == "rail")
    assert clip.origin == pytest.approx((0.0, -2.0, 14.0), abs=1e-6)
