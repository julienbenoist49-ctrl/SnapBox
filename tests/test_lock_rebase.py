"""Cadenas (pièces figées), quart de tour en un clic et recalage d'un modèle maître déjà posé dans le projet."""
from __future__ import annotations

import json

import pytest

from src.core import commands as C
from src.core import geometry as geo
from src.core import transform as tf
from src.core.assembly import Assembly
from src.core.constraints import SupportRelation
from src.core.machining import hole_op

from conftest import find_uid, top_face


def pos(doc, nid):
    return tf.get_translation(doc.assembly.world(nid))


# ====================================================================== cadenas
def test_locked_part_refuses_every_move_but_follows_its_support(assembled):
    doc, rj, plate, screw = assembled["doc"], assembled["rj"], assembled["plate"], assembled["screw"]
    assert doc.execute(C.SetLocked([rj, screw]))
    assert doc.assembly.node(rj).locked and doc.stack.undo_label == "Figer"
    p0, s0 = pos(doc, rj), pos(doc, screw)
    refused = [C.MoveBy([rj], tf.translation(5, 0, 0)), C.SetRelation(rj, {"du": 50.0}), C.Detach([rj]),
               C.CenterOnSupport(rj), C.QuarterTurn([rj]), C.MoveBy([screw], tf.translation(0, 0, 3)),
               C.SetPlacement(screw, (1.0, 2.0, 3.0), (0.0, 0.0, 0.0))]
    for cmd in refused:
        with pytest.raises(C.CommandError, match="figée"):
            doc.execute(cmd)
        assert pos(doc, rj) == pytest.approx(p0) and pos(doc, screw) == pytest.approx(s0), cmd
        assert isinstance(doc.assembly.node(rj).constraint, SupportRelation)
    assert doc.stack.undo_label == "Figer"  # rien d'enregistré
    # la platine bouge : le module figé reste posé dessus (il suit son support)
    doc.execute(C.MoveBy([plate], tf.translation(0, 0, 50)))
    assert pos(doc, rj)[2] == pytest.approx(p0[2] + 50.0)
    # une copie est libre, la suppression reste possible
    dup = C.Duplicate([screw])
    doc.execute(dup)
    copy = next(i for i in doc.assembly.nodes if i not in (rj, plate, screw, assembled["board"]))
    assert not doc.assembly.node(copy).locked
    doc.execute(C.MoveBy([copy], tf.translation(0, 10, 0)))
    # déverrouillé : tout redevient possible
    doc.execute(C.SetLocked([rj], False))
    doc.execute(C.SetRelation(rj, {"du": 50.0}))
    assert doc.assembly.node(rj).constraint.du == pytest.approx(50.0)
    doc.execute(C.DeleteNodes([screw]))
    assert screw not in doc.assembly.nodes


def test_locked_group_freezes_its_children_and_unlocking_a_child_frees_the_group(assembled):
    doc, rj, board = assembled["doc"], assembled["rj"], assembled["board"]
    cmd = C.GroupNodes([assembled["screw"], board])
    doc.execute(cmd)
    gid = doc.assembly.node(board).parent
    doc.execute(C.SetLocked([gid]))
    assert doc.assembly.is_frozen(board) and doc.assembly.frozen_in([gid]) == [gid, *doc.assembly.descendants(gid)]
    with pytest.raises(C.CommandError):
        doc.execute(C.MoveBy([board], tf.translation(1, 0, 0)))
    with pytest.raises(C.CommandError):
        doc.execute(C.MoveBy([gid], tf.translation(1, 0, 0)))
    doc.execute(C.SetLocked([board], False))
    assert not doc.assembly.node(gid).locked
    doc.execute(C.MoveBy([gid], tf.translation(1, 0, 0)))
    assert not doc.assembly.is_frozen(rj)


def test_lock_is_saved_in_the_project_and_ignored_when_absent(assembled):
    doc, rj = assembled["doc"], assembled["rj"]
    doc.execute(C.SetLocked([rj]))
    data = doc.assembly.to_dict(embedded=False)
    again = Assembly.from_dict(json.loads(json.dumps(data)))
    assert again.node(rj).locked and not again.node(assembled["plate"]).locked
    # projet d'une version antérieure : aucune clé « locked »
    raw = json.dumps(data).replace('"locked": true, ', "").replace(', "locked": true', "")
    assert "locked" not in raw
    assert not Assembly.from_dict(json.loads(raw)).node(rj).locked
    doc.undo()
    assert not doc.assembly.node(rj).locked


# ====================================================================== quart de tour
def test_quarter_turn_keeps_a_seated_part_on_its_face_and_turns_a_free_part_about_z(assembled):
    doc, rj, board = assembled["doc"], assembled["rj"], assembled["board"]
    b0 = doc.provider.node_world_bounds(doc.assembly, rj)
    doc.execute(C.QuarterTurn([rj], 90.0))
    rel = doc.assembly.node(rj).constraint
    assert isinstance(rel, SupportRelation)
    b1 = doc.provider.node_world_bounds(doc.assembly, rj)
    assert (b1[3] - b1[0], b1[4] - b1[1]) == pytest.approx((b0[4] - b0[1], b0[3] - b0[0]), abs=1e-6)  # L et l échangées
    assert geo.bounds_center(b1)[:2] == pytest.approx(geo.bounds_center(b0)[:2], abs=1e-6)  # pivoté sur place
    assert b1[2] == pytest.approx(b0[2], abs=1e-6)  # toujours sur la platine
    x = tf.axis_x(doc.assembly.world(board))
    doc.execute(C.QuarterTurn([board], -90.0))
    assert doc.stack.undo_label == "Pivoter de -90°"
    assert tf.axis_x(doc.assembly.world(board)) == pytest.approx((x[1], -x[0], 0.0), abs=1e-9)  # sens horaire vu de dessus


# ====================================================================== recalage d'un modèle maître posé
def test_rebase_keeps_instances_relations_machining_and_dependents_in_place(assembled):
    doc, rj, plate = assembled["doc"], assembled["rj"], assembled["plate"]
    asm = doc.assembly
    uid = asm.part(rj).source.component_uuid
    # une deuxième instance libre, usinée, avec une vis aimantée dessus
    ins = C.InsertLibraryComponent(uid, world=tf.chain(tf.translation(200, 0, 0), tf.rot_z(30.0)))
    doc.execute(ins)
    free = ins.created_id
    op = hole_op((0.0, 0.0, 2.0), (0.0, 0.0, -1.0), diameter=3.0)
    asm.part(free).ops.append(op)
    top = top_face(doc, free)
    x = top.xdir or tf.any_perpendicular(top.normal)
    cmd = C.InsertGenerated("fastener", {"type": "iso4762", "size": "M3", "length": 10})
    doc.execute(cmd)
    screw = cmd.created_id
    doc.execute(C.MateNodes(screw, ((0, 0, 0), (0, 0, -1), (1, 0, 0)), free, (top.center, top.normal, x)))
    doc.execute(C.SetLocked([free]))
    before = {n: asm.world(n) for n in (rj, free, screw)}
    hole0 = tf.apply_point(asm.world(free), op.origin)
    m = tf.chain(tf.translation(3.0, -4.0, 5.0), tf.rot_x(90.0))  # recalage : origine et axes changent
    assert C.rebase_instances(asm, uid, m) == 2
    doc.provider.invalidate_components({uid})
    doc.solve()
    for n in (rj, free):  # géométrie recalée × nouvelle matrice = même place qu'avant
        assert tf.mul(asm.world(n), m) == pytest.approx(before[n], abs=1e-9)
    assert asm.world(screw) == pytest.approx(before[screw], abs=1e-9)
    assert tf.apply_point(asm.world(free), op.origin) == pytest.approx(hole0, abs=1e-9)
    rel = asm.node(rj).constraint
    assert isinstance(rel, SupportRelation) and rel.target == plate
    assert asm.node(free).locked  # le cadenas est gardé : l'instance n'a pas bougé


def test_history_is_rewritten_with_the_rebase(assembled):
    doc, rj = assembled["doc"], assembled["rj"]
    uid = doc.assembly.part(rj).source.component_uuid
    doc.execute(C.SetRelation(rj, {"du": 40.0}))
    m = tf.translation(0.0, 0.0, 7.0)
    C.rebase_instances(doc.assembly, uid, m)
    doc.stack.rewrite(lambda a: C.rebase_instances(a, uid, m))
    doc.solve()
    now = doc.assembly.world(rj)
    doc.undo()
    doc.solve()
    rel = doc.assembly.node(rj).constraint
    assert rel.du == pytest.approx(30.0)
    assert rel.moving_origin == pytest.approx((0.0, 0.0, 7.0), abs=1e-9)  # l'état annulé connaît le recalage
    doc.redo()
    doc.solve()
    assert doc.assembly.world(rj) == pytest.approx(now, abs=1e-9)


def test_rebase_without_change_does_nothing(assembled):
    doc = assembled["doc"]
    assert C.rebase_instances(doc.assembly, find_uid(doc.provider.library, "RJ45"), tf.identity()) == 0
