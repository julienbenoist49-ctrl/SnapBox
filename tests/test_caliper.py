"""Pied à coulisse : accroche d'un sommet, d'un milieu, d'un centre de perçage, d'une arête ou d'une face ; mesures."""
from __future__ import annotations

import pytest

from src.core import caliper
from src.core import geometry as geo
from src.core import transform as tf


@pytest.fixture(scope="module")
def plate():
    """Plaque 100 × 60 × 10 percée d'un trou Ø 8 en (30, 30)."""
    shape = geo.safe_cut(geo.box(100, 60, 10), [geo.cylinder(4.0, 30.0, (30.0, 30.0, -10.0))])
    topo = geo.ShapeTopology(shape)
    top = next(f for f in topo.face_infos() if f.kind == "plane" and f.normal[2] > 0.99)
    return topo, top.index


def _pick(plate, p, tol=2.0, m=None):
    topo, face = plate
    return caliper.pick(topo, face, p, tol, m or tf.identity(), "p", "Plaque")


def test_points_have_priority_corner_middle_and_hole_center(plate):
    e = _pick(plate, (0.6, 0.8, 10.0))
    assert e.kind == "point" and e.label == "Sommet" and tf.distance(e.point, (0, 0, 10)) < 1e-9
    e = _pick(plate, (50.5, 0.3, 10.0))
    assert e.kind == "point" and e.label == "Milieu d'arête" and tf.distance(e.point, (50, 0, 10)) < 1e-9
    e = _pick(plate, (30.5, 30.5, 10.0))
    assert e.kind == "point" and e.label == "Centre Ø8.00" and e.radius == pytest.approx(4.0)


def test_edge_then_face(plate):
    e = _pick(plate, (20.0, 0.4, 10.0))
    assert e.kind == "edge" and e.edge_kind == "line" and e.length == pytest.approx(100.0) and "100.00" in e.label
    r = caliper.single(e)
    assert r.label == "L = 100.00 mm" and any("Longueur : 100.000" in s for s in r.lines)
    e = _pick(plate, (34.2, 30.0, 10.0))  # bord du trou, loin de son centre
    assert e.kind == "edge" and e.edge_kind == "circle" and e.label == "Cercle Ø8.00"
    assert caliper.single(e).label == "Ø 8.00 mm"
    e = _pick(plate, (70.0, 40.0, 10.0))
    assert e.kind == "face" and e.label == "Face plane" and e.normal == pytest.approx((0, 0, 1))
    assert caliper.single(e) is None


def test_world_matrix_and_point_to_point(plate):
    m = tf.translation((10.0, 0.0, 5.0))
    a = _pick(plate, (0.2, 0.2, 10.0), m=m)
    b = _pick(plate, (99.8, 59.8, 10.0), m=m)
    assert a.point == pytest.approx((10, 0, 15)) and b.point == pytest.approx((110, 60, 15))
    r = caliper.between(a, b)  # deux points : pas de calcul OCC
    assert r.distance == pytest.approx((100 ** 2 + 60 ** 2) ** 0.5) and r.delta == pytest.approx((100, 60, 0))
    assert any("ΔX = 100.000" in s for s in r.lines) and r.label.startswith("d = ")


def _min_distance(topos):
    def fn(x, y):
        return geo.min_distance(caliper.shape_of(topos[x.part_id], x), caliper.shape_of(topos[y.part_id], y))
    return fn


def test_parallel_faces_give_the_normal_distance(plate):
    """Deux parois parallèles décalées : la distance normale, pas la distance minimale entre leurs bords."""
    topo, face = plate
    m = tf.translation((150.0, 0.0, 25.0))
    a = caliper.pick(topo, face, (50, 30, 10), 2.0, tf.identity(), "a", "Bas")
    b = caliper.pick(topo, face, (50, 30, 10), 2.0, m, "b", "Haut")
    r = caliper.between(a, b, _min_distance({"a": topo, "b": topo}))
    assert r.distance == pytest.approx(25.0) and r.delta == pytest.approx((0, 0, 25))
    assert any("Distance normale" in s for s in r.lines) and any("Distance minimale" in s for s in r.lines)


def test_parallel_edges_and_angle(plate):
    topo, face = plate
    a = caliper.pick(topo, face, (20.0, 0.4, 10.0), 2.0, tf.identity(), "a", "P")
    b = caliper.pick(topo, face, (80.0, 59.6, 10.0), 2.0, tf.identity(), "a", "P")
    r = caliper.between(a, b, _min_distance({"a": topo}))
    assert r.distance == pytest.approx(60.0) and any("parallèles" in s for s in r.lines)
    c = caliper.pick(topo, face, (0.4, 20.0, 10.0), 2.0, tf.identity(), "a", "P")
    r = caliper.between(a, c, _min_distance({"a": topo}))
    assert r.distance == pytest.approx(0.0, abs=1e-6) and any("Angle entre les arêtes : 90.00" in s for s in r.lines)
