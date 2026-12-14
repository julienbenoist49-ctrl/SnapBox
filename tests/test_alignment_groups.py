"""Trou sur trou, bord sur bord et déplacement d'un bloc rigide (groupes), avec annulation."""
from __future__ import annotations

import pytest

from src.core import commands as C
from src.core import transform as tf
from src.core.alignment import axis_reference, plane_reference
from src.core.machining import hole_op


def wpt(doc, nid, p):
    return tf.apply_point(doc.assembly.world(nid), p)


def bounds(doc, nid):
    return doc.provider.node_world_bounds(doc.assembly, nid)


def insert_plate(doc, w, h, t, at=(0.0, 0.0, 0.0)):
    cmd = C.InsertGenerated("plate", {"width": w, "height": h, "thickness": t}, world=tf.translation(*at))
    doc.execute(cmd)
    return cmd.created_id


def face_of(doc, pid, normal):
    topo = doc.provider.topology(doc.assembly.part(pid))
    return max((f for f in topo.face_infos() if f.kind == "plane" and tf.dot(f.normal, normal) > 0.999), key=lambda f: f.area)


@pytest.fixture()
def two_plates(document):
    """Grande platine percée en (−30, 10) et petite platine percée en (5, 5), écartées l'une de l'autre."""
    doc = document
    big = insert_plate(doc, 120, 80, 4)
    small = insert_plate(doc, 50, 40, 6, (110.0, 25.0, 30.0))
    doc.execute(C.AddOp(big, hole_op((-30.0, 10.0, 4.0), (0, 0, -1), (1, 0, 0), diameter=12.0)))
    doc.execute(C.AddOp(small, hole_op((5.0, 5.0, 6.0), (0, 0, -1), (1, 0, 0), diameter=12.0)))
    return doc, big, small


def hole_axis(doc, pid, center, z):
    """Référence obtenue en cliquant la paroi du trou, près de l'ouverture à la cote ``z``."""
    topo = doc.provider.topology(doc.assembly.part(pid))
    wall = next(f for f in topo.face_infos() if f.kind == "cylinder")
    ref = axis_reference(topo, wall.index, (center[0] + 6.0, center[1], z), 1.0)
    return ref.origin, ref.normal


# ---------------------------------------------------------------------- références désignées par un clic
def test_hole_reference_from_wall_and_from_face(two_plates):
    doc, big, _small = two_plates
    topo = doc.provider.topology(doc.assembly.part(big))
    top = face_of(doc, big, (0, 0, 1))
    from_face = axis_reference(topo, top.index, (-30.0, 10.0 + 6.5, 4.0), 1.0)  # à 0,5 mm du bord du trou
    assert from_face.origin == pytest.approx((-30.0, 10.0, 4.0), abs=1e-6)
    assert from_face.radius == pytest.approx(6.0)
    assert axis_reference(topo, top.index, (40.0, -30.0, 4.0), 1.0) is None
    origin, normal = hole_axis(doc, big, (-30.0, 10.0), 0.2)  # près de l'ouverture du dessous
    assert origin == pytest.approx((-30.0, 10.0, 0.0), abs=1e-6)
    assert normal == pytest.approx((0.0, 0.0, -1.0), abs=1e-9)
    assert axis_reference(topo, 999, (0, 0, 0), 1.0) is None, "face disparue : pas d'exception"


def test_edge_reference_designates_the_side_face(two_plates):
    doc, big, _small = two_plates
    topo = doc.provider.topology(doc.assembly.part(big))
    top, side = face_of(doc, big, (0, 0, 1)), face_of(doc, big, (0, -1, 0))
    near_edge = plane_reference(topo, top.index, (0.0, -39.6, 4.0), 1.0)
    assert near_edge.normal == pytest.approx((0.0, -1.0, 0.0), abs=1e-9)
    # sur le chant, même tout près de l'arête, c'est le chant lui-même qui compte
    on_side = plane_reference(topo, side.index, (0.0, -40.0, 3.8), 1.0)
    assert on_side.normal == pytest.approx((0.0, -1.0, 0.0), abs=1e-9)
    middle = plane_reference(topo, top.index, (20.0, 0.0, 4.0), 1.0)
    assert middle.normal == pytest.approx((0.0, 0.0, 1.0), abs=1e-9)


# ---------------------------------------------------------------------- trou sur trou
def test_align_axes_is_coaxial_then_flips_and_presses(two_plates):
    doc, big, small = two_plates
    moving, target = hole_axis(doc, small, (5.0, 5.0), 5.8), hole_axis(doc, big, (-30.0, 10.0), 3.8)
    before = doc.assembly.world(small)
    doc.execute(C.AlignAxes(small, moving, big, target))
    assert wpt(doc, small, (5.0, 5.0, 0.0))[:2] == pytest.approx((-30.0, 10.0), abs=1e-6)
    assert bounds(doc, small)[2] == pytest.approx(30.0, abs=1e-6), "la hauteur est conservée"
    doc.undo()
    assert tf.is_close(doc.assembly.world(small), before)

    doc.execute(C.AlignAxes(small, moving, big, target, face_to_face=True))
    b = bounds(doc, small)
    assert b[2] == pytest.approx(4.0, abs=1e-6), "plaqué sur la face supérieure, sans interpénétration"
    assert wpt(doc, small, (5.0, 5.0, 0.0))[:2] == pytest.approx((-30.0, 10.0), abs=1e-6)
    doc.undo()
    doc.execute(C.AlignAxes(small, moving, big, target, face_to_face=True, offset=2.0))
    assert bounds(doc, small)[2] == pytest.approx(6.0, abs=1e-6)
    doc.undo()

    doc.execute(C.AlignAxes(small, moving, big, target, invert=True))
    up = tf.apply_vector(doc.assembly.world(small), (0.0, 0.0, 1.0))
    assert up == pytest.approx((0.0, 0.0, -1.0), abs=1e-9)


def test_aligned_hole_follows_its_support(two_plates):
    doc, big, small = two_plates
    doc.execute(C.AlignAxes(small, hole_axis(doc, small, (5.0, 5.0), 5.8), big, hole_axis(doc, big, (-30.0, 10.0), 3.8)))
    doc.execute(C.MoveBy([big], tf.translation(7.0, -3.0, 2.0)))
    assert wpt(doc, small, (5.0, 5.0, 0.0))[:2] == pytest.approx((-23.0, 7.0), abs=1e-6)


def test_alignment_refuses_own_group_and_dependents(two_plates):
    doc, big, small = two_plates
    axis_small, axis_big = hole_axis(doc, small, (5.0, 5.0), 5.8), hole_axis(doc, big, (-30.0, 10.0), 3.8)
    with pytest.raises(C.CommandError):
        doc.execute(C.AlignAxes(small, axis_small, small, axis_small))
    doc.execute(C.AlignAxes(small, axis_small, big, axis_big))
    world = doc.assembly.world(big)
    with pytest.raises(C.CommandError):  # la petite est aimantée sur la grande : elle la suivrait sans fin
        doc.execute(C.AlignAxes(big, axis_big, small, axis_small))
    assert tf.is_close(doc.assembly.world(big), world), "un refus ne modifie rien"


# ---------------------------------------------------------------------- bord sur bord
def test_align_planes_flush_then_offset(two_plates):
    doc, big, small = two_plates
    side_s, side_b = face_of(doc, small, (0, -1, 0)), face_of(doc, big, (0, -1, 0))
    moving, target = (side_s.center, side_s.normal), (side_b.center, side_b.normal)
    x0 = bounds(doc, small)[0]
    cmd = C.AlignPlanes(small, moving, big, target)
    doc.execute(cmd)
    assert bounds(doc, small)[1] == pytest.approx(bounds(doc, big)[1], abs=1e-6)
    assert bounds(doc, small)[0] == pytest.approx(x0, abs=1e-9), "seul l'axe de l'alignement bouge"
    assert not cmd.rotated
    doc.undo()
    doc.execute(C.AlignPlanes(small, moving, big, target, offset=2.5))
    assert bounds(doc, small)[1] == pytest.approx(bounds(doc, big)[1] - 2.5, abs=1e-6)


def test_align_planes_straightens_a_tilted_part(two_plates):
    doc, big, small = two_plates
    doc.execute(C.MoveBy([small], tf.rotation((0, 0, 1), 20.0, wpt(doc, small, (0, 0, 0)))))
    side_s, side_b = face_of(doc, small, (0, -1, 0)), face_of(doc, big, (0, -1, 0))
    cmd = C.AlignPlanes(small, (side_s.center, side_s.normal), big, (side_b.center, side_b.normal))
    doc.execute(cmd)
    assert cmd.rotated
    assert bounds(doc, small)[1] == pytest.approx(bounds(doc, big)[1], abs=1e-6)


# ---------------------------------------------------------------------- groupes
def relative(doc, a, b):
    return tf.mul(tf.inverse(doc.assembly.world(a)), doc.assembly.world(b))


def test_group_moves_as_one_block(assembled):
    doc, rj, plate, screw = assembled["doc"], assembled["rj"], assembled["plate"], assembled["screw"]
    cmd = C.GroupNodes([plate, rj, screw])
    doc.execute(cmd)
    group = cmd.group_id
    before = {n: relative(doc, plate, n) for n in (rj, screw)}
    dims = (doc.assembly.node(rj).constraint.du, doc.assembly.node(rj).constraint.dv)
    worlds = {n: doc.assembly.world(n) for n in (plate, rj, screw)}
    delta = tf.mul(tf.translation(12.5, -40.0, 8.0), tf.rotation((0, 0, 1), 90.0, (0, 0, 0)))
    doc.execute(C.MoveBy([group], delta))
    for n, m in before.items():
        assert tf.is_close(relative(doc, plate, n), m, 1e-6), "positions relatives préservées"
    for n, w in worlds.items():
        assert tf.is_close(doc.assembly.world(n), tf.mul(delta, w), 1e-6)
    rel = doc.assembly.node(rj).constraint
    assert (rel.du, rel.dv) == pytest.approx(dims), "les cotes aux bords internes restent valables"
    doc.undo()
    for n, w in worlds.items():
        assert tf.is_close(doc.assembly.world(n), w, 1e-9)


def test_multi_selection_keeps_internal_mates(assembled):
    doc, rj, plate = assembled["doc"], assembled["rj"], assembled["plate"]
    before = relative(doc, plate, rj)
    doc.execute(C.MoveBy([plate, rj], tf.translation(5.0, 6.0, 7.0)))
    assert tf.is_close(relative(doc, plate, rj), before, 1e-9)
    assert doc.assembly.node(rj).constraint is not None


def test_group_holding_a_mated_part_stays_rigid(assembled):
    """RJ45 aimanté sur la platine puis groupé avec une vis : le groupe entier glisse sur la platine, sans se disloquer."""
    doc, rj, plate, screw = assembled["doc"], assembled["rj"], assembled["plate"], assembled["screw"]
    cmd = C.GroupNodes([rj, screw])
    doc.execute(cmd)
    before = relative(doc, rj, screw)
    doc.execute(C.MoveBy([cmd.group_id], tf.translation(10.0, 0.0, 0.0)))
    assert tf.is_close(relative(doc, rj, screw), before, 1e-6)
    doc.execute(C.MoveBy([plate], tf.translation(0.0, 0.0, 25.0)))
    assert tf.is_close(relative(doc, rj, screw), before, 1e-6), "la platine entraîne le groupe, pas une seule pièce"


def test_alignment_moves_the_whole_group(two_plates):
    doc, big, small = two_plates
    extra = insert_plate(doc, 10, 10, 10, (200.0, 0.0, 0.0))
    cmd = C.GroupNodes([small, extra])
    doc.execute(cmd)
    before = relative(doc, small, extra)
    to_group = relative(doc, cmd.group_id, small)
    o, n = hole_axis(doc, small, (5.0, 5.0), 5.8)
    axis = (tf.apply_point(to_group, o), tf.apply_vector(to_group, n))
    doc.execute(C.AlignAxes(cmd.group_id, axis, big, hole_axis(doc, big, (-30.0, 10.0), 3.8)))
    assert wpt(doc, small, (5.0, 5.0, 0.0))[:2] == pytest.approx((-30.0, 10.0), abs=1e-6)
    assert tf.is_close(relative(doc, small, extra), before, 1e-6)
