"""Atelier d'usinage (sans interface) : formes, ancrage, cotes aux bords, réouverture d'une opération."""
from __future__ import annotations

import math

import pytest

from src.core import commands as C
from src.core import transform as tf
from src.core.document import Document
from src.core.settings import Settings
from src.core.workshop import ANCHORS, NOTCHES, MachiningSession, ToolSpec, self_intersects


@pytest.fixture()
def plate():
    doc = Document(None, Settings())
    cmd = C.InsertGenerated("plate", {"width": 100, "height": 60, "thickness": 4})
    doc.execute(cmd)
    return doc, cmd.created_id


def _top(doc, pid) -> int:
    topo = doc.provider.topology(doc.assembly.part(pid))
    return max((f for f in topo.face_infos() if f.kind == "plane"), key=lambda f: (f.normal[2], f.area)).index


def _session(doc, pid, **spec) -> MachiningSession:
    return MachiningSession.on_face(doc, pid, _top(doc, pid), ToolSpec(**spec))


def _volume(doc, pid) -> float:
    return doc.provider.volume(doc.assembly.part(pid))[0]


@pytest.mark.parametrize("spec, area", [
    ({"shape": "hole", "diameter": 8.0}, math.pi * 16.0),
    ({"shape": "rect", "width": 20.0, "height": 10.0}, 200.0),
    ({"shape": "rect", "width": 20.0, "height": 10.0, "corner_radius": 2.0, "angle": 30.0}, 200.0 - (4 - math.pi) * 4.0),
    ({"shape": "slot", "slot_length": 20.0, "slot_width": 6.0}, 14.0 * 6.0 + math.pi * 9.0),
    ({"shape": "polygon", "sides": 6, "across_flats": 12.0}, 2 * math.sqrt(3) * 36.0),
    ({"shape": "notch", "notch": "l", "width": 20.0, "height": 10.0}, 150.0),
    ({"shape": "notch", "notch": "custom", "points": [(0, 0), (10, 0), (0, 10)]}, 50.0),
])
def test_every_shape_removes_the_previewed_area(plate, spec, area):
    doc, pid = plate
    before = _volume(doc, pid)
    s = _session(doc, pid, **spec)
    assert doc.execute(C.AddOps(pid, s.build_ops()))
    assert before - _volume(doc, pid) == pytest.approx(area * 4.0, rel=2e-3)


def test_preview_matches_machined_position_for_asymmetric_shape(plate):
    """Une encoche en L tournée doit être découpée là où elle est dessinée (pas en miroir)."""
    doc, pid = plate
    s = _session(doc, pid, shape="notch", notch="l", width=20.0, height=12.0, angle=25.0)
    s.u, s.v = 8.0, -3.0
    expected = [s.frame.to_local(s.center()[0] + a, s.center()[1] + b) for a, b in s.spec.contours()[0]]
    doc.execute(C.AddOps(pid, s.build_ops()))
    vertices = doc.provider.topology(doc.assembly.part(pid)).vertices
    for p in expected:
        assert min(tf.distance(p, v) for v in vertices) < 1e-4


def test_anchor_switch_keeps_shape_in_place(plate):
    doc, pid = plate
    s = _session(doc, pid, shape="rect", width=20.0, height=10.0)
    s.x, s.y = 30.0, 25.0
    center = s.center()
    for anchor in ANCHORS:
        s.set_anchor(anchor)
        assert s.center() == pytest.approx(center)
    s.set_anchor((-1, 0))
    assert s.x == pytest.approx(20.0) and s.y == pytest.approx(25.0)
    s.x = 15.0  # bord gauche de la découpe à 15 mm du bord gauche de la pièce
    assert s.center()[0] - 10.0 == pytest.approx(s.frame.bounds[0] + 15.0)
    # agrandir la forme ne déplace pas le bord coté
    s.edit(width=40.0)
    assert s.x == pytest.approx(15.0) and s.center()[0] == pytest.approx(s.frame.bounds[0] + 35.0)


def test_distances_and_reference_edges(plate):
    doc, pid = plate
    s = _session(doc, pid)
    s.set_distance("right", 12.5)
    s.set_distance("top", 7.0)
    dims = {d["edge"]: d for d in s.dimension_lines()}
    assert dims["right"]["value"] == pytest.approx(12.5) and dims["left"]["value"] == pytest.approx(87.5)
    assert dims["top"]["value"] == pytest.approx(7.0) and dims["bottom"]["value"] == pytest.approx(53.0)
    assert dims["right"]["primary"] and dims["top"]["primary"] and not dims["left"]["primary"]


def test_follow_snaps_to_axes_then_grid(plate):
    doc, pid = plate
    s = _session(doc, pid)
    mid = s.middle()
    s.follow(s.frame.to_local(mid[0] + 0.4, mid[1] + 13.37), step=1.0, magnet=1.0)
    assert s.u == pytest.approx(mid[0])
    assert s.y == pytest.approx(round(s.y))


def test_repeat_is_one_undo_step(plate):
    doc, pid = plate
    s = _session(doc, pid, diameter=4.0)
    s.x, s.y, s.count, s.pitch = 15.0, 30.0, 4, 20.0
    doc.execute(C.AddOps(pid, s.build_ops()))
    assert len(doc.assembly.part(pid).ops) == 4
    doc.undo()
    assert doc.assembly.part(pid).ops == []


@pytest.mark.parametrize("spec", [
    {"shape": "hole", "hole_mode": "clearance", "size": "M4", "counterbore": True},
    {"shape": "rect", "width": 18.0, "height": 9.0, "corner_radius": 1.5, "angle": 15.0},
    {"shape": "slot", "slot_length": 16.0, "slot_width": 4.0, "through": False, "depth": 2.0},
    {"shape": "notch", "notch": "t"},
])
def test_reopened_operation_keeps_every_field(plate, spec):
    doc, pid = plate
    s = _session(doc, pid, **spec)
    s.spec.apply_standard()
    s.set_anchor((1, -1))
    s.ref_u = "max"
    s.x, s.y = 22.0, 18.0
    doc.execute(C.AddOps(pid, s.build_ops()))
    volume = _volume(doc, pid)
    op = doc.assembly.part(pid).ops[0]
    again = MachiningSession.from_op(doc, pid, op.id)
    assert again.spec.to_dict() == s.spec.to_dict()
    assert (again.anchor, again.ref_u, again.ref_v) == ((1, -1), "max", "min")
    assert (again.x, again.y) == pytest.approx((22.0, 18.0), abs=1e-6)
    doc.execute(C.UpdateOp(pid, op.id, again.changes()))
    assert _volume(doc, pid) == pytest.approx(volume)


def test_operation_without_workshop_parameters_can_be_reopened(plate):
    from src.core.machining import hole_op

    doc, pid = plate
    top = doc.provider.topology(doc.assembly.part(pid)).face_info(_top(doc, pid))
    doc.execute(C.AddOp(pid, hole_op(tf.add(top.center, (10.0, 5.0, 0.0)), (0, 0, -1), diameter=6.0, thread="M5")))
    s = MachiningSession.from_op(doc, pid, doc.assembly.part(pid).ops[0].id)
    assert s.spec.diameter == 6.0 and s.spec.hole_mode == "tap" and s.spec.size == "M5"
    # le centre de gravité de la face bouge quand on la perce : on compare la position dans le repère de la pièce
    assert s.frame.to_local(*s.center()) == pytest.approx(tf.add(top.center, (10.0, 5.0, 0.0)), abs=1e-6)


def test_invalid_settings_are_refused_before_occ(plate):
    doc, pid = plate
    for spec in ({"shape": "rect", "width": 10.0, "height": 4.0, "corner_radius": 3.0}, {"shape": "hole", "diameter": 0.0},
                 {"shape": "notch", "notch": "custom", "points": [(0, 0), (10, 10), (10, 0), (0, 10)]},
                 {"shape": "hole", "diameter": 5.0, "countersink": True, "countersink_diameter": 4.0}):
        with pytest.raises(ValueError):
            _session(doc, pid, **spec).build_ops()
    assert doc.assembly.part(pid).ops == []


def test_failed_machining_is_not_recorded(plate):
    """Une découpe qui emporte toute la pièce est refusée et l'état est restauré."""
    doc, pid = plate
    s = _session(doc, pid, shape="rect", width=300.0, height=300.0)
    with pytest.raises(C.CommandError):
        doc.execute(C.AddOps(pid, s.build_ops()))
    assert doc.assembly.part(pid).ops == [] and doc.stack.can_undo  # seule l'insertion reste annulable


def test_presets_are_simple_polygons():
    for code, (_label, pts) in NOTCHES.items():
        if code != "custom":
            assert not self_intersects(pts), code