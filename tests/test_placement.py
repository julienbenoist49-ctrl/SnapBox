"""Cotes de placement d'un élément de sous-assemblage, centrage axe par axe et sur une autre paroi."""
from __future__ import annotations

import pytest

from src.core import commands as C
from src.core import geometry as geo
from src.core import placement as pl
from src.core import transform as tf
from src.core.assembly import Assembly
from src.core.constraints import SupportRelation

from conftest import find_uid, top_face


def center(doc, nid):
    return geo.bounds_center(doc.provider.node_world_bounds(doc.assembly, nid))


def pose_on(doc, nid, plate, du, dv):
    top = top_face(doc, plate)
    anchor = next(a for a in doc.provider.info(doc.assembly.part(nid)).anchors if a.kind == "mount")
    x = top.xdir or tf.any_perpendicular(top.normal)
    doc.execute(C.MateNodes(nid, (anchor.origin, anchor.normal, anchor.xdir), plate, (top.center, top.normal, x),
                            support=(top.center, top.normal, x, top.uv_bounds)))
    doc.execute(C.SetRelation(nid, {"du": du, "dv": dv}))


@pytest.fixture()
def grouped(assembled):
    """RJ45 + second RJ45 posés sur la platine (160 × 100, bord gauche à x = -80), puis réunis en sous-assemblage."""
    doc, plate, rj = assembled["doc"], assembled["plate"], assembled["rj"]
    cmd = C.InsertLibraryComponent(find_uid(doc.provider.library, "RJ45"))
    doc.execute(cmd)
    rj2 = cmd.created_id
    pose_on(doc, rj2, plate, 90.0, 25.0)
    group = C.GroupNodes([rj, rj2])
    doc.execute(group)
    return {**assembled, "rj2": rj2, "group": group.group_id}


def test_element_of_a_posed_subassembly_gets_its_own_edge_dims(grouped):
    doc, rj, rj2, gid = grouped["doc"], grouped["rj"], grouped["rj2"], grouped["group"]
    asm = doc.assembly
    assert asm.node(rj).constraint is None and isinstance(asm.node(gid).constraint, SupportRelation), "la pose est portée par le groupe"
    v = pl.placement_relation(doc, rj)
    assert v is not None and pl.is_virtual(doc, rj) and v is not asm.node(gid).constraint
    c = center(doc, rj)
    assert v.du == pytest.approx(c[0] + 80.0, abs=1e-6) and v.dv == pytest.approx(c[1] + 50.0, abs=1e-6), "cotes au centre de l'élément"
    assert len(v.dimension_lines(asm.world(v.target), doc.node_extents(asm.node(rj), v))) == 2
    # saisir une cote déplace l'élément dans son groupe, sans bouger le groupe ni l'autre élément
    other, gw = center(doc, rj2), asm.world(gid)
    assert doc.execute(C.SetVirtualDims(rj, {"du": 40.0}))
    assert center(doc, rj)[0] == pytest.approx(-40.0, abs=1e-6) and center(doc, rj)[1] == pytest.approx(c[1], abs=1e-6)
    assert center(doc, rj2) == pytest.approx(other) and tf.is_close(asm.world(gid), gw)
    assert asm.node(rj).constraint is None and pl.placement_relation(doc, rj).du == pytest.approx(40.0)
    # bord de référence : la cote change, la pièce ne bouge pas
    before = center(doc, rj)
    doc.execute(C.SetVirtualDims(rj, {"ref_u": "max"}, label="Référence de cote"))
    assert asm.node(rj).dim_refs == {"ref_u": "max"} and center(doc, rj) == pytest.approx(before)
    assert pl.placement_relation(doc, rj).du == pytest.approx(80.0 + 40.0, abs=1e-6)
    doc.execute(C.SetVirtualDims(rj, {"mode_u": "edge"}))
    half = (doc.provider.node_world_bounds(asm, rj)[3] - doc.provider.node_world_bounds(asm, rj)[0]) / 2.0
    assert pl.placement_relation(doc, rj).du == pytest.approx(120.0 - half, abs=1e-6), "bord extérieur de l'élément"
    # annuler : la cote précédente revient
    doc.undo(); doc.undo(); doc.undo()
    assert center(doc, rj) == pytest.approx(c) and asm.node(rj).dim_refs == {}


def test_centering_an_element_of_a_subassembly_axis_by_axis(grouped):
    doc, rj, rj2, gid = grouped["doc"], grouped["rj"], grouped["rj2"], grouped["group"]
    c0 = center(doc, rj)
    doc.execute(C.CenterOnSupport(rj, "u"))
    c = center(doc, rj)
    assert c[0] == pytest.approx(0.0, abs=1e-6) and c[1] == pytest.approx(c0[1], abs=1e-6), "centré en X seulement"
    doc.execute(C.CenterOnSupport(rj2, "v"))
    assert center(doc, rj2)[1] == pytest.approx(0.0, abs=1e-6)
    # le groupe entier se centre comme avant (relation réelle)
    doc.execute(C.CenterOnSupport(gid))
    assert doc.assembly.node(gid).constraint.du == pytest.approx(80.0)


def test_centering_on_another_wall_keeps_each_part_on_its_own_wall(grouped):
    doc, rj, plate = grouped["doc"], grouped["rj"], grouped["plate"]
    cmd = C.InsertGenerated("plate", {"width": 60, "height": 40, "thickness": 3}, world=tf.translation(200, 30, -20))
    doc.execute(cmd)
    other = cmd.created_id
    top = top_face(doc, other)
    face = (other, top.center, top.normal, top.xdir or tf.any_perpendicular(top.normal), top.uv_bounds)
    fc = pl.face_frame(doc.assembly, face)[0]
    assert pl.face_axis_names(doc.assembly, face) == ("X", "Y") and pl.face_axis_for(doc.assembly, face, "Z") is None
    z0 = center(doc, rj)[2]
    doc.execute(C.CenterOnFace([rj], "u", face))
    c = center(doc, rj)
    assert c[0] == pytest.approx(fc[0], abs=1e-6) and c[2] == pytest.approx(z0, abs=1e-6), "toujours sur sa paroi"
    doc.execute(C.CenterOnFace([rj], "uv", face))
    assert center(doc, rj)[:2] == pytest.approx(fc[:2], abs=1e-6)
    # une face verticale : son axe Z (perpendiculaire à la platine) est ignoré, son axe X est appliqué
    side = next(f for f in doc.provider.topology(doc.assembly.part(other)).face_infos()
                if f.kind == "plane" and abs(f.normal[1]) > 0.99)
    vface = (other, side.center, side.normal, side.xdir or tf.any_perpendicular(side.normal), side.uv_bounds)
    zaxis = pl.face_axis_for(doc.assembly, vface, "Z")
    assert zaxis is not None
    with pytest.raises(C.CommandError, match="quitterait sa paroi"):
        doc.execute(C.CenterOnFace([rj], zaxis, vface))
    with pytest.raises(C.CommandError, match="autre pièce"):
        doc.execute(C.CenterOnFace([plate], "u", (plate, *face[1:])))


def test_dim_refs_are_saved_with_the_project(grouped):
    doc, rj = grouped["doc"], grouped["rj"]
    doc.execute(C.SetVirtualDims(rj, {"ref_v": "max", "mode_v": "edge"}))
    data = doc.assembly.to_dict()
    again = Assembly.from_dict(data)
    assert again.node(rj).dim_refs == {"ref_v": "max", "mode_v": "edge"}
    data["nodes"][0]["dim_refs"] = {"ref_u": "milieu", "autre": 1}  # valeurs inconnues ignorées
    assert all(n.dim_refs in ({}, {"ref_v": "max", "mode_v": "edge"}) for n in Assembly.from_dict(data).nodes.values())


def test_moving_an_element_does_not_make_an_edge_dimensioned_group_jump(grouped):
    doc, rj, rj2, gid = grouped["doc"], grouped["rj"], grouped["rj2"], grouped["group"]
    doc.execute(C.SetEdgeReference(gid, "u", mode="edge"))
    w2 = doc.assembly.world(rj2)
    doc.execute(C.MoveBy([rj], tf.translation(-20, 0, 0)))  # l'élément gauche élargit le groupe vers la gauche
    assert tf.is_close(doc.assembly.world(rj2), w2), "l'autre élément reste en place"
