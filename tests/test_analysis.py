"""Contrôle de collisions (2 passes), zones Keep-Out, pied à coulisse, masse et centre de gravité."""
from __future__ import annotations

import math

import pytest

from src.core import commands as C
from src.core import geometry as geo
from src.core import transform as tf
from src.core.analysis import find_collisions, format_mass, measure


def _plate(doc, x=0.0, y=0.0, z=0.0, w=20, h=20, t=5):
    c = C.InsertGenerated("plate", {"width": w, "height": h, "thickness": t}, world=tf.translation(x, y, z))
    doc.execute(c)
    return c.created_id


def test_solid_collision_detected(document):
    doc = document
    a = _plate(doc)
    b = _plate(doc, 10, 0, 0)
    _plate(doc, 100, 0, 0)
    cols = [c for c in find_collisions(doc) if c.kind == "solid"]
    assert len(cols) == 1
    assert {cols[0].a, cols[0].b} == {a, b}
    assert cols[0].volume == pytest.approx(10 * 20 * 5, rel=1e-6)


def test_touching_faces_are_not_collisions(document):
    doc = document
    _plate(doc)
    _plate(doc, 0, 0, 5)
    assert not [c for c in find_collisions(doc) if c.kind == "solid"]


def test_hidden_parts_ignored(document):
    doc = document
    _plate(doc)
    b = _plate(doc, 5, 0, 0)
    doc.execute(C.SetVisible([b], False))
    assert not find_collisions(doc)


def test_keepout_intrusion(assembled):
    doc, rj = assembled["doc"], assembled["rj"]
    # cube sous le RJ45, dans son volume de dégagement câble mais hors du corps
    o = tf.apply_point(doc.assembly.world(rj), (0, 0, -50))
    c = C.InsertGenerated("plate", {"width": 6, "height": 6, "thickness": 4}, world=tf.translation(*o))
    doc.execute(c)
    kinds = {(x.kind, frozenset((x.a, x.b))) for x in find_collisions(doc)}
    assert ("keepout", frozenset((rj, c.created_id))) in kinds


def test_measure_caliper():
    a = geo.safe_cut(geo.box(30, 30, 3), [geo.cylinder(2.5, 10, (10, 15, -1))])
    b = geo.safe_cut(geo.box(30, 30, 3, (50, 0, 0)), [geo.cylinder(1.6, 10, (60, 15, -1))])
    topo_a, topo_b = geo.ShapeTopology(a), geo.ShapeTopology(b)
    fa = next(topo_a.faces[f.index] for f in topo_a.face_infos() if f.kind == "cylinder")
    fb = next(topo_b.faces[f.index] for f in topo_b.face_infos() if f.kind == "cylinder")
    m = measure(fa, fb)
    assert m.diameter_a == pytest.approx(5.0)
    assert m.diameter_b == pytest.approx(3.2)
    assert m.center_distance == pytest.approx(50.0)
    assert m.distance == pytest.approx(50.0 - 2.5 - 1.6, abs=1e-6)
    m2 = measure(a, b)
    assert m2.distance == pytest.approx(20.0)
    assert m2.delta[0] == pytest.approx(20.0)


def test_mass_and_center_of_gravity(document):
    doc = document
    _plate(doc, 0, 0, 0, 100, 100, 2)  # aluminium 2,7 g/cm³ -> 20 cm³ -> 54 g
    mass, cog = doc.total_mass()
    assert mass == pytest.approx(54.0, rel=1e-3)
    assert cog == pytest.approx((0, 0, 1), abs=1e-6)
    assert format_mass(54.0) == "54.00 g"
    assert format_mass(1540.0) == "1.540 kg"


def test_thread_engagement_is_not_a_collision(document):
    doc = document
    nut = C.InsertGenerated("fastener", {"type": "iso4032", "size": "M4"})
    doc.execute(nut)
    screw = C.InsertGenerated("fastener", {"type": "iso4762", "size": "M4", "length": 12},
                              world=tf.translation(0, 0, -10))
    doc.execute(screw)
    solid = [c for c in find_collisions(doc) if c.kind == "solid"]
    assert not solid
