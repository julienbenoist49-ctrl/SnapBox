"""Perçage à la pose (v0.8) : le modèle maître coche « Percer automatiquement la paroi à la pose » ; la découpe est faite
d'office, suit la pièce, change de paroi avec elle, disparaît avec elle, et l'utilisateur peut l'en dispenser."""
from __future__ import annotations

import pytest

from src.core import commands as C
from src.core import transform as tf
from src.core.assembly import Assembly

from conftest import find_uid, top_face


def _auto(doc, uid: str, on: bool = True) -> None:
    lib = doc.provider.library
    d = lib.definition(uid).copy()
    d.cutout.auto = on
    lib.update_definition(d, keep_thumbnail=True)
    doc.provider.invalidate_components({uid})
    doc.solve()


def _plate(doc, x: float = 0.0) -> str:
    cmd = C.InsertGenerated("plate", {"width": 160, "height": 100, "thickness": 3}, world=tf.translation(x, 0, 0))
    doc.execute(cmd)
    return cmd.created_id


def _pose(doc, comp: str, plate: str, du: float = 30.0) -> None:
    top = top_face(doc, plate)
    anchor = next(a for a in doc.provider.info(doc.assembly.part(comp)).anchors if a.kind == "mount")
    x = top.xdir or tf.any_perpendicular(top.normal)
    doc.execute(C.MateNodes(comp, (anchor.origin, anchor.normal, anchor.xdir), plate, (top.center, top.normal, x),
                            support=(top.center, top.normal, x, top.uv_bounds)))
    doc.execute(C.SetRelation(comp, {"du": du, "dv": 25.0}))


def _cuts(doc, part_id: str):
    return [op for op in doc.assembly.part(part_id).ops if op.kind == "cutout"]


def test_cutout_auto_flag_round_trips(document):
    uid = find_uid(document.provider.library, "RJ45")
    d = document.provider.library.definition(uid)
    assert d.cutout is not None and not d.cutout.auto and "auto" not in d.cutout.to_dict()
    _auto(document, uid)
    again = document.provider.library.definition(uid)
    assert again.cutout.auto and again.cutout.to_dict()["auto"] is True


def test_component_is_drilled_on_placement_and_follows(document):
    doc = document
    uid = find_uid(doc.provider.library, "RJ45")
    _auto(doc, uid)
    plate = _plate(doc)
    v0 = doc.provider.volume(doc.assembly.part(plate))[0]
    cmd = C.InsertLibraryComponent(uid, world=tf.translation(0, 0, 40))
    doc.execute(cmd)
    rj = cmd.created_id
    assert _cuts(doc, plate) == [], "pas encore posé : rien à percer"
    _pose(doc, rj, plate)
    cuts = _cuts(doc, plate)
    assert len(cuts) == 1 and cuts[0].auto and cuts[0].linked_instance == rj
    assert doc.provider.volume(doc.assembly.part(plate))[0] < v0 - 500, "la découpe enlève bien de la matière"
    # la découpe suit la pièce
    o0 = cuts[0].origin
    doc.execute(C.SetRelation(rj, {"du": 70.0}))
    assert _cuts(doc, plate)[0].origin != pytest.approx(o0)
    # une seule annulation suffit à revenir avant la pose : la découpe part avec elle
    doc.undo()
    doc.undo()
    doc.undo()
    assert _cuts(doc, plate) == []
    doc.redo()
    assert len(_cuts(doc, plate)) == 1
    # le projet relu garde la découpe et son statut
    again = Assembly.from_dict(doc.assembly.to_dict())
    assert again.part(plate).ops[0].auto and again.part(plate).ops[0].linked_instance == rj


def test_drill_changes_wall_and_leaves_with_the_part(document):
    doc = document
    uid = find_uid(doc.provider.library, "RJ45")
    _auto(doc, uid)
    a, b = _plate(doc), _plate(doc, 400.0)
    cmd = C.InsertLibraryComponent(uid)
    doc.execute(cmd)
    rj = cmd.created_id
    _pose(doc, rj, a)
    assert len(_cuts(doc, a)) == 1 and _cuts(doc, b) == []
    _pose(doc, rj, b)
    assert _cuts(doc, a) == [] and len(_cuts(doc, b)) == 1, "la découpe change de paroi avec la pièce"
    doc.execute(C.DeleteNodes([rj]))
    assert _cuts(doc, b) == [], "la pièce supprimée emporte sa découpe de pose"


def test_removed_auto_cut_is_not_redone_until_asked(document):
    doc = document
    uid = find_uid(doc.provider.library, "RJ45")
    _auto(doc, uid)
    plate = _plate(doc)
    cmd = C.InsertLibraryComponent(uid)
    doc.execute(cmd)
    rj = cmd.created_id
    _pose(doc, rj, plate)
    op = _cuts(doc, plate)[0]
    doc.execute(C.RemoveOp(plate, op.id))
    assert _cuts(doc, plate) == [] and doc.assembly.part(rj).no_auto_drill
    doc.execute(C.SetRelation(rj, {"du": 50.0}))
    assert _cuts(doc, plate) == [], "dispensée : déplacer la pièce ne la reperce pas"
    doc.execute(C.DrillFootprint(rj, None, 0.2))
    cuts = _cuts(doc, plate)
    assert len(cuts) == 1 and cuts[0].auto and not doc.assembly.part(rj).no_auto_drill


def test_master_unchecked_removes_auto_cuts(document):
    doc = document
    uid = find_uid(doc.provider.library, "RJ45")
    _auto(doc, uid)
    plate = _plate(doc)
    cmd = C.InsertLibraryComponent(uid)
    doc.execute(cmd)
    _pose(doc, cmd.created_id, plate)
    assert len(_cuts(doc, plate)) == 1
    _auto(doc, uid, False)
    assert _cuts(doc, plate) == []


def test_grouped_component_drills_the_group_support(document):
    doc = document
    uid = find_uid(doc.provider.library, "RJ45")
    _auto(doc, uid)
    plate = _plate(doc)
    cmd = C.InsertLibraryComponent(uid)
    doc.execute(cmd)
    rj = cmd.created_id
    _pose(doc, rj, plate)
    s = C.InsertGenerated("fastener", {"type": "iso4762", "size": "M3", "length": 10}, world=tf.translation(60, 0, 20))
    doc.execute(s)
    g = C.GroupNodes([rj, s.created_id], "Connecteur et vis")
    doc.execute(g)
    assert C.support_of(doc, rj) == plate
    assert len(_cuts(doc, plate)) == 1, "dans un sous-assemblage posé, la pièce perce toujours la paroi du groupe"
