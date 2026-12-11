"""Moteur géométrique OCP : primitives, booléens, topologie, maillage, sérialisation B-Rep."""
from __future__ import annotations

import math

import pytest

from src.core import geometry as geo
from src.core import transform as tf


def test_box_volume_bounds():
    b = geo.box(10, 20, 30)
    vol, c = geo.volume_and_centroid(b)
    assert vol == pytest.approx(6000.0)
    assert c == pytest.approx((5, 10, 15))
    assert geo.bounds(b, False) == pytest.approx((0, 0, 0, 10, 20, 30), abs=1e-6)
    assert geo.count(b, "face") == 6
    assert geo.is_valid(b)


def test_cylinder_and_mass():
    c = geo.cylinder(5, 10)
    vol, _ = geo.volume_and_centroid(c)
    assert vol == pytest.approx(math.pi * 25 * 10, rel=1e-6)
    assert geo.mass_grams(1000.0, 2.7) == pytest.approx(2.7)


def test_boolean_cut_hole():
    plate = geo.box(50, 50, 5)
    hole = geo.cylinder(3, 20, (25, 25, -5))
    res = geo.safe_cut(plate, [hole])
    vol, _ = geo.volume_and_centroid(res)
    assert vol == pytest.approx(50 * 50 * 5 - math.pi * 9 * 5, rel=1e-6)
    assert geo.is_valid(res)
    assert geo.line_intersections(res, (25, 25, -1), (0, 0, 1)) == []


def test_boolean_fuse_and_common():
    a = geo.box(10, 10, 10)
    b = geo.box(10, 10, 10, (5, 0, 0))
    fused = geo.safe_fuse([a, b])
    assert geo.volume_and_centroid(fused)[0] == pytest.approx(1500.0)
    assert geo.common_volume(a, b) == pytest.approx(500.0)
    common = geo.safe_common(a, b)
    assert geo.volume_and_centroid(common)[0] == pytest.approx(500.0)
    far = geo.box(1, 1, 1, (100, 0, 0))
    assert geo.common_volume(a, far) == pytest.approx(0.0, abs=1e-9)


def test_cut_with_history_keeps_face_mapping():
    plate = geo.box(40, 30, 4)
    hole = geo.cylinder(2, 10, (20, 15, -2))
    res, mapping = geo.cut_with_history(plate, [hole])
    assert geo.count(res, "face") == 7
    assert mapping is not None and len(mapping) >= 6


def test_transformations():
    b = geo.box(2, 2, 2)
    moved = geo.moved(b, tf.translation(10, 0, 0))
    assert geo.bounds(moved, False)[0] == pytest.approx(10)
    rotated = geo.transformed_copy(geo.box(10, 1, 1), tf.rot_z(90))
    bb = geo.bounds(rotated, False)
    assert bb[3] - bb[0] == pytest.approx(1, abs=1e-6)
    assert bb[4] - bb[1] == pytest.approx(10, abs=1e-6)


def test_topology_face_infos():
    shape = geo.safe_cut(geo.box(20, 20, 5), [geo.cylinder(2.5, 10, (10, 10, -2))])
    topo = geo.ShapeTopology(shape)
    infos = topo.face_infos()
    planes = [f for f in infos if f.kind == "plane"]
    cyl = [f for f in infos if f.kind == "cylinder"]
    assert len(planes) == 6 and len(cyl) == 1
    top = max(planes, key=lambda f: f.normal[2])
    assert top.normal == pytest.approx((0, 0, 1))
    assert top.center == pytest.approx((10, 10, 5), abs=0.5)
    assert cyl[0].radius == pytest.approx(2.5)


def test_tessellation_matches_topology():
    shape = geo.box(10, 10, 10)
    mesh = geo.tessellate(shape, 0.1, 0.5)
    topo = geo.ShapeTopology(shape)
    assert len(mesh.indices) // 3 >= 12 and len(mesh.tri_faces) == len(mesh.indices) // 3
    assert len(mesh.edges) == 12
    assert set(mesh.tri_faces) == set(range(len(topo.face_infos())))


def test_brep_roundtrip(tmp_path):
    shape = geo.safe_cut(geo.box(10, 10, 3), [geo.cylinder(1, 10, (5, 5, -1))])
    data = geo.shape_to_bytes(shape)
    back = geo.shape_from_bytes(data)
    assert geo.volume_and_centroid(back)[0] == pytest.approx(geo.volume_and_centroid(shape)[0])
    p = tmp_path / "piece.brep"
    geo.write_brep(shape, p)
    assert geo.count(geo.read_brep(p), "face") == geo.count(shape, "face")


def test_profiles_and_prism():
    face = geo.rect_face(20, 10, 2.0)
    solid = geo.prism(face, (0, 0, 3))
    vol, _ = geo.volume_and_centroid(solid)
    assert vol == pytest.approx((200 - (4 - math.pi) * 4) * 3, rel=1e-4)
    hexa = geo.hex_prism(5.5, 4)
    assert geo.count(hexa, "face") == 8


def test_min_distance():
    a = geo.box(1, 1, 1)
    b = geo.box(1, 1, 1, (4, 0, 0))
    d, pa, pb = geo.min_distance(a, b)
    assert d == pytest.approx(3.0)
