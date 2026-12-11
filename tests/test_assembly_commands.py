"""Commandes (Ctrl+Z / Ctrl+Y), aimants, cotes aux bords persistantes, manipulation et démontage."""
from __future__ import annotations

import pytest

from src.core import commands as C
from src.core import geometry as geo
from src.core import transform as tf
from src.core.constraints import MateRelation, SupportRelation
from src.core.exploded import explosion_offsets

from conftest import top_face


def pos(doc, nid):
    return tf.get_translation(doc.assembly.world(nid))


def test_mate_places_component_on_face(assembled):
    doc, rj, plate = assembled["doc"], assembled["rj"], assembled["plate"]
    rel = doc.assembly.node(rj).constraint
    assert isinstance(rel, SupportRelation)
    top = top_face(doc, plate)
    world = doc.assembly.world(rj)
    # l'appui du RJ45 (origine, normale −Z locale) coïncide avec la face supérieure, normales opposées
    assert tf.apply_point(world, (0, 0, 0))[2] == pytest.approx(top.center[2], abs=1e-6)
    assert tf.apply_vector(world, (0, 0, -1)) == pytest.approx(tf.scale(top.normal, -1.0), abs=1e-9)


def test_edge_dimensions_are_editable_and_persistent(assembled):
    doc, rj = assembled["doc"], assembled["rj"]
    rel = doc.assembly.node(rj).constraint
    assert (rel.du, rel.dv) == pytest.approx((30.0, 25.0))
    lines = rel.dimension_lines(doc.assembly.world(rel.target), doc.node_extents(doc.assembly.node(rj), rel))
    assert {round(line["value"], 6) for line in lines} == {30.0, 25.0}
    x0 = pos(doc, rj)[0]
    doc.execute(C.SetRelation(rj, {"du": 45.5}))
    assert abs(pos(doc, rj)[0] - x0) == pytest.approx(15.5, abs=1e-6)
    doc.undo()
    assert pos(doc, rj)[0] == pytest.approx(x0)
    doc.redo()
    assert doc.assembly.node(rj).constraint.du == pytest.approx(45.5)


def test_edge_reference_and_mode_switch_keep_position(assembled):
    doc, rj = assembled["doc"], assembled["rj"]
    p0 = pos(doc, rj)
    doc.execute(C.SetEdgeReference(rj, "u", ref="max"))
    rel = doc.assembly.node(rj).constraint
    assert rel.ref_u == "max"
    assert pos(doc, rj) == pytest.approx(p0, abs=1e-6)
    doc.execute(C.SetEdgeReference(rj, "u", mode="edge"))
    assert doc.assembly.node(rj).constraint.mode_u == "edge"
    assert pos(doc, rj) == pytest.approx(p0, abs=1e-6)


def test_support_follows_when_plate_changes(assembled):
    doc, rj, plate = assembled["doc"], assembled["rj"], assembled["plate"]
    doc.execute(C.ChangeParams(plate, {"thickness": 5}))
    top = top_face(doc, plate)
    assert top.center[2] == pytest.approx(5.0, abs=1e-6)
    assert tf.apply_point(doc.assembly.world(rj), (0, 0, 0))[2] == pytest.approx(5.0, abs=1e-6)
    doc.execute(C.MoveBy([plate], tf.translation(0, 0, 100)))
    assert tf.apply_point(doc.assembly.world(rj), (0, 0, 0))[2] == pytest.approx(105.0, abs=1e-6)


def test_center_on_support(assembled):
    doc, rj, plate = assembled["doc"], assembled["rj"], assembled["plate"]
    doc.execute(C.CenterOnSupport(rj))
    o = tf.apply_point(doc.assembly.world(rj), (0, 0, 0))
    c = geo.bounds_center(doc.provider.world_bounds(doc.assembly, doc.assembly.part(plate)))
    assert o[0] == pytest.approx(c[0], abs=1e-6) and o[1] == pytest.approx(c[1], abs=1e-6)


def test_detach_keeps_position(assembled):
    doc, rj = assembled["doc"], assembled["rj"]
    p0 = pos(doc, rj)
    doc.execute(C.Detach([rj]))
    assert doc.assembly.node(rj).constraint is None
    assert pos(doc, rj) == pytest.approx(p0)
    doc.execute(C.MoveBy([rj], tf.translation(5, 0, 0)))
    assert pos(doc, rj)[0] == pytest.approx(p0[0] + 5)


def test_mate_two_clicks_flip_rotate_offset(document):
    doc = document
    a = C.InsertGenerated("plate", {"width": 50, "height": 50, "thickness": 2})
    doc.execute(a)
    b = C.InsertGenerated("fastener", {"type": "standoff_hex", "size": "M3", "length": 10, "variant": "ff"})
    doc.execute(b)
    top = top_face(doc, a.created_id)
    info = doc.provider.info(doc.assembly.part(b.created_id))
    anc = info.anchors[0]
    cmd = C.MateNodes(b.created_id, (anc.origin, anc.normal, anc.xdir), a.created_id, (top.center, top.normal, top.xdir),
                      offset=2.0, angle=90.0)
    doc.execute(cmd)
    rel = doc.assembly.node(b.created_id).constraint
    assert isinstance(rel, MateRelation)
    o = tf.apply_point(doc.assembly.world(b.created_id), anc.origin)
    assert o == pytest.approx(tf.add(top.center, tf.scale(top.normal, 2.0)), abs=1e-6)
    with pytest.raises(C.CommandError):
        doc.execute(C.MateNodes(a.created_id, ((0, 0, 0), (0, 0, 1), (1, 0, 0)), b.created_id, ((0, 0, 0), (0, 0, 1), (1, 0, 0))))


def test_undo_redo_insert_delete(document):
    doc = document
    cmd = C.InsertGenerated("plate", {"width": 10, "height": 10, "thickness": 1})
    doc.execute(cmd)
    pid = cmd.created_id
    doc.execute(C.DeleteNodes([pid]))
    assert pid not in doc.assembly.nodes
    doc.undo()
    assert pid in doc.assembly.nodes
    doc.undo()
    assert pid not in doc.assembly.nodes
    doc.redo()
    assert pid in doc.assembly.nodes
    assert doc.stack.can_redo
    assert doc.stack.undo_label


def test_undo_limit(document):
    doc = document
    doc.stack.limit = 3
    cmd = C.InsertGenerated("plate", {"width": 10, "height": 10, "thickness": 1})
    doc.execute(cmd)
    for i in range(6):
        doc.execute(C.MoveBy([cmd.created_id], tf.translation(1, 0, 0)))
    n = 0
    while doc.stack.can_undo:
        doc.undo()
        n += 1
    assert n == 3


def test_group_ungroup_reparent(assembled):
    doc = assembled["doc"]
    ids = [assembled["screw"], assembled["board"]]
    w0 = {i: doc.assembly.world(i) for i in ids}
    cmd = C.GroupNodes(ids, "Carte + vis")
    doc.execute(cmd)
    g = cmd.group_id
    assert set(doc.assembly.node(g).children) == set(ids)
    doc.execute(C.MoveBy([g], tf.translation(0, 10, 0)))
    for i in ids:
        assert tf.get_translation(doc.assembly.world(i))[1] == pytest.approx(tf.get_translation(w0[i])[1] + 10)
    doc.execute(C.Ungroup(g))
    assert g not in doc.assembly.nodes
    assert all(doc.assembly.node(i).parent is None for i in ids)
    cmd = C.GroupNodes([assembled["screw"]], "G")
    doc.execute(cmd)
    doc.execute(C.Reparent([assembled["board"]], cmd.group_id))
    assert doc.assembly.node(assembled["board"]).parent == cmd.group_id
    with pytest.raises(C.CommandError):
        doc.execute(C.Reparent([cmd.group_id], cmd.group_id))


def test_duplicate_pattern_mirror(assembled):
    doc, screw = assembled["doc"], assembled["screw"]
    n0 = len(list(doc.assembly.parts()))
    cmd = C.Duplicate([screw], (10, 0, 0))
    doc.execute(cmd)
    assert len(cmd.created) == 1
    assert pos(doc, cmd.created[0])[0] == pytest.approx(pos(doc, screw)[0] + 10)
    cmd = C.LinearPattern([screw], 4, (0, 15, 0))
    doc.execute(cmd)
    assert len(cmd.created) == 3
    assert pos(doc, cmd.created[-1])[1] == pytest.approx(pos(doc, screw)[1] + 45)
    cmd = C.Mirror([screw], (0, 0, 0), (1, 0, 0), copy=True)
    doc.execute(cmd)
    assert pos(doc, cmd.created[0])[0] == pytest.approx(-pos(doc, screw)[0])
    assert len(list(doc.assembly.parts())) == n0 + 5
    # un miroir de placement reste une transformation rigide (pas de solide retourné)
    m = doc.assembly.world(cmd.created[0])
    assert tf.dot(tf.cross(tf.apply_vector(m, (1, 0, 0)), tf.apply_vector(m, (0, 1, 0))), tf.apply_vector(m, (0, 0, 1))) > 0


def test_align_and_distribute(document):
    doc = document
    ids = []
    for x, y in ((0, 0), (30, 7), (100, -4)):
        c = C.InsertGenerated("plate", {"width": 10, "height": 10, "thickness": 2}, world=tf.translation(x, y, 0))
        doc.execute(c)
        ids.append(c.created_id)
    doc.execute(C.Align(ids, "y", "center"))
    centers = [geo.bounds_center(doc.provider.node_world_bounds(doc.assembly, i))[1] for i in ids]
    assert max(centers) - min(centers) == pytest.approx(0, abs=1e-6)
    doc.execute(C.Distribute(ids, "x"))
    xs = sorted(geo.bounds_center(doc.provider.node_world_bounds(doc.assembly, i))[0] for i in ids)
    assert xs[1] - xs[0] == pytest.approx(xs[2] - xs[1], abs=1e-6)


def test_fastener_params_change(assembled):
    doc, screw = assembled["doc"], assembled["screw"]
    m3 = doc.provider.mass_grams(doc.assembly.part(screw))
    doc.execute(C.ChangeParams(screw, {"size": "M5", "length": 16}))
    part = doc.assembly.part(screw)
    assert part.source.params["size"] == "M5"
    assert doc.provider.mass_grams(part) > m3
    assert "M5" in doc.provider.info(part).name or "M5" in part.name


def test_drill_footprint_and_fastener_holes(assembled):
    doc, rj, plate = assembled["doc"], assembled["rj"], assembled["plate"]
    v0 = doc.provider.volume(doc.assembly.part(plate))[0]
    doc.execute(C.DrillFootprint(rj, plate, 0.2))
    p = doc.assembly.part(plate)
    assert len(p.ops) == 1 and p.ops[0].kind == "cutout" and p.ops[0].linked_instance == rj
    v1 = doc.provider.volume(p)[0]
    assert v0 - v1 == pytest.approx(22.4 * 23.4 * 3 + 2 * 3.1416 * 1.8 ** 2 * 3, rel=0.03)
    # la découpe suit le composant lorsqu'on modifie sa cote
    c0 = p.ops[0].origin
    doc.execute(C.SetRelation(rj, {"du": 60.0}))
    assert doc.assembly.part(plate).ops[0].origin != pytest.approx(c0)
    # vis aimantée sur la platine -> trou de passage
    s = C.InsertGenerated("fastener", {"type": "iso4762", "size": "M4", "length": 12})
    doc.execute(s)
    info = doc.provider.info(doc.assembly.part(s.created_id))
    anc = next(a for a in info.anchors if a.kind == "mount")
    top = top_face(doc, plate)
    doc.execute(C.MateNodes(s.created_id, (anc.origin, anc.normal, anc.xdir), plate,
                            ((top.center[0] + 50, top.center[1], top.center[2]), top.normal, top.xdir)))
    doc.execute(C.DrillFastenerHoles(s.created_id, "clearance", "medium", False))
    ops = doc.assembly.part(plate).ops
    hole = next(o for o in ops if o.kind == "hole")
    assert hole.diameter == pytest.approx(4.5)


def test_exploded_offsets(assembled):
    doc = assembled["doc"]
    assert not any(any(abs(c) > 1e-9 for c in v) for v in explosion_offsets(doc, 0.0).values())
    off = explosion_offsets(doc, 1.0)
    assert any(tf.norm(v) > 1.0 for v in off.values())


def test_visibility_and_rename(assembled):
    doc, screw = assembled["doc"], assembled["screw"]
    doc.execute(C.SetVisible([screw], False))
    assert not doc.assembly.is_visible(screw)
    doc.execute(C.Rename(screw, "Vis de fixation"))
    assert doc.assembly.node(screw).name == "Vis de fixation"
