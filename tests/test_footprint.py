"""Empreinte déduite des sous-corps qui traversent la paroi."""
import math

import pytest

from src.core import geometry as geo
from src.core import profile2d as p2
from src.core.footprint import as_feature, footprint, section, through_contours


def test_barrel_gives_its_circle():
    feats = footprint([geo.safe_fuse([geo.cylinder(4.0, 20.0), geo.cylinder(6.0, 2.0, (0, 0, -2.0))])])
    assert [f.shape for f in feats] == ["circle"]
    assert feats[0].diameter == pytest.approx(8.0, abs=1e-3), "la collerette reste devant la paroi"


def test_box_and_rounded_box_give_editable_rectangles():
    (f,) = footprint([geo.box(20.0, 10.0, 30.0, (5.0, -5.0, -2.0))])
    assert (f.shape, f.x, f.y, f.width, f.height, f.corner_radius) == ("rect", 15.0, 0.0, 20.0, 10.0, 0.0)
    body = geo.prism(geo.rect_face(20.0, 10.0, 2.0), (0.0, 0.0, 12.0))
    (f,) = footprint([body])
    assert (f.shape, f.width, f.height, f.corner_radius) == ("rect", 20.0, 10.0, 2.0)


def test_any_profile_keeps_its_exact_contour():
    contour = p2.fillet(p2.polygon([(0, 0), (30, 0), (24, 12), (6, 12)]), 0, 2.0)
    body = geo.prism(geo.path_face(contour), (0.0, 0.0, 15.0))
    (f,) = footprint([body])
    assert f.shape == "path" and abs(p2.area(p2.from_feature(f))) == pytest.approx(abs(p2.area(contour)), abs=0.01)


def test_staggered_body_falls_back_to_its_envelope():
    """Deux étages décalés : aucune coupe ne laisse passer l'autre, il faut l'encombrement des deux."""
    body = geo.safe_fuse([geo.box(10.0, 10.0, 10.0), geo.box(10.0, 10.0, 10.0, (6.0, 0.0, 10.0))])
    (f,) = footprint([body])
    assert f.shape == "rect" and (f.width, f.height) == pytest.approx((16.0, 10.0), abs=1e-3)


def test_bodies_in_front_of_the_wall_need_no_hole():
    assert footprint([geo.box(10.0, 10.0, 5.0, (0.0, 0.0, -5.0))]) == []
    assert through_contours(geo.cylinder(3.0, 4.0, (0, 0, -4.0))) == []


def test_separate_bodies_and_enclosed_ones():
    pins = [geo.cylinder(1.0, 10.0, (x, 0.0, -1.0)) for x in (0.0, 10.0)]
    assert len(footprint(pins)) == 2
    shell = geo.box(40.0, 20.0, 12.0, (-10.0, -10.0, 0.0))
    assert [f.shape for f in footprint([shell, *pins])] == ["rect"], "les broches passent avec le boîtier"


def test_section_ignores_inner_holes():
    tube = geo.safe_cut(geo.cylinder(5.0, 10.0), [geo.cylinder(3.0, 12.0, (0, 0, -1.0))])
    contours = section(tube, 5.0)
    assert len(contours) == 1 and abs(p2.area(contours[0])) == pytest.approx(math.pi * 25.0, abs=1e-3)
    assert as_feature(contours[0]).shape == "circle"
