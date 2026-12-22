"""Implantation automatique (v0.8) : goulottes, gabarit de platine, nomenclature collée -> modules clipsés sur les rails."""
from __future__ import annotations

import pytest

from src.core import commands as C
from src.core import geometry as geo
from src.core import layout_tools as lt
from src.core import transform as tf
from src.core.constraints import SupportRelation
from src.core.fasteners import generate

from conftest import find_uid


# ---------------------------------------------------------------------------------------------- goulotte
def test_wire_duct_generator():
    g = generate("wire_duct", {"width": 40, "height": 60, "length": 300})
    b = geo.bounds(g.shape, False)
    assert b[3] - b[0] == pytest.approx(300, abs=0.01) and b[4] - b[1] == pytest.approx(40, abs=0.01)
    assert b[2] == pytest.approx(0, abs=1e-6) and b[5] == pytest.approx(62, abs=0.01), "dos sur Z = 0, couvercle de 2 mm"
    assert g.category == "Goulotte" and g.reference == "GOU-40x60-300" and g.material == "Plastique gris"
    plain = generate("wire_duct", {"width": 40, "height": 60, "length": 300, "fingers": False, "cover": False})
    vol = geo.volume_and_centroid(plain.shape)[0]
    e = 2.0
    assert vol == pytest.approx(300 * (40 * 60 - (40 - 2 * e) * (60 - e)), rel=1e-6), "U de 2 mm d'épaisseur"
    combed = generate("wire_duct", {"width": 40, "height": 60, "length": 300, "cover": False})
    assert geo.volume_and_centroid(combed.shape)[0] < vol, "le peigne enlève de la matière"
    assert {a.name for a in g.anchors} >= {"Dos de la goulotte (montage)"}


# ---------------------------------------------------------------------------------------------- gabarit
def _plate(doc, w=600.0, h=800.0, world=None):
    cmd = C.InsertGenerated("plate", {"width": w, "height": h, "thickness": 3}, world=world or tf.identity())
    doc.execute(cmd)
    return cmd.created_id


def test_equip_plate_with_rails_and_ducts(document):
    doc = document
    plate = _plate(doc)
    plan = lt.equip_plan(doc, plate, rows=3, duct=(40, 60), margin=10, side_ducts=True)
    gens = [i["generator"] for i in plan.items]
    assert gens.count("wire_duct") == 4 + 2 and gens.count("din_rail") == 3
    assert plan.rail_length == pytest.approx(600 - 20 - 80) and plan.band == pytest.approx((800 - 20 - 4 * 40) / 3)
    cmd = C.InsertPlacedParts(plan.items, label="Équiper la platine")
    assert doc.execute(cmd)
    asm = doc.assembly
    assert len(cmd.created) == 9
    for pid in cmd.created:
        rel = asm.node(pid).constraint
        assert isinstance(rel, SupportRelation) and rel.target == plate, "tout est posé sur la platine (cotes aux bords)"
    boxes = {pid: doc.provider.node_world_bounds(asm, pid) for pid in cmd.created}
    for pid, b in boxes.items():
        assert b[2] == pytest.approx(3.0, abs=1e-6), "posé sur la face du dessus"
        assert -300 - 1e-6 <= b[0] and b[3] <= 300 + 1e-6 and -400 - 1e-6 <= b[1] and b[4] <= 400 + 1e-6
    ids = list(boxes)
    for i, a in enumerate(ids):  # rien ne se chevauche
        for b_id in ids[i + 1:]:
            a_, b_ = boxes[a], boxes[b_id]
            overlap = min(a_[3], b_[3]) - max(a_[0], b_[0]) > 1e-3 and min(a_[4], b_[4]) - max(a_[1], b_[1]) > 1e-3
            assert not overlap, (asm.node(a).name, asm.node(b_id).name)
    rails = [p for p in cmd.created if asm.node(p).source.generator == "din_rail"]
    ys = sorted(geo.bounds_center(boxes[r])[1] for r in rails)
    assert ys[1] - ys[0] == pytest.approx(ys[2] - ys[1]) == pytest.approx(plan.band + 40)
    doc.undo()
    assert all(p not in asm.nodes for p in cmd.created), "une seule annulation"


def test_equip_refuses_a_too_small_plate(document):
    plate = _plate(document, 300, 200)
    with pytest.raises(lt.LayoutError, match="hauteur"):
        lt.equip_plan(document, plate, rows=3)
    with pytest.raises(lt.LayoutError, match="Sélectionnez"):
        lt.equip_plan(document, "absent", rows=1)


def test_equip_a_turned_plate(document):
    """Platine debout (façade arrière d'une armoire) : la face équipée est celle qui regarde l'observateur."""
    doc = document
    plate = _plate(doc, 400, 500, tf.rotation((1, 0, 0), 90))
    plan = lt.equip_plan(doc, plate, rows=2, duct=(25, 40), side_ducts=False)
    cmd = C.InsertPlacedParts(plan.items)
    doc.execute(cmd)
    for pid in cmd.created:
        assert doc.assembly.node(pid).constraint.target == plate


# ---------------------------------------------------------------------------------------------- nomenclature
def test_parse_bom_from_excel_with_header():
    text = "Repère\tRéférence\tQté\tDésignation\nK1, K2\t48.52.7.024.0050SPA\t2\tRelais\n\nF1\tS201-C10\t1\tDisjoncteur\n"
    lines = lt.parse_bom(text)
    assert [(ln.reference, ln.quantity, ln.tag, ln.designation) for ln in lines] == [
        ("48.52.7.024.0050SPA", 2, "K1, K2", "Relais"), ("S201-C10", 1, "F1", "Disjoncteur")]
    assert lines[0].tags() == ["K1", "K2"] and lines[1].row == 4


def test_parse_bom_csv_without_header():
    lines = lt.parse_bom("2;48.52.7.024.0050SPA\n1;ABC-12\n")
    assert [(ln.reference, ln.quantity) for ln in lines] == [("48.52.7.024.0050SPA", 2), ("ABC-12", 1)]
    lines = lt.parse_bom("1169323,3\n4211,1\n")
    assert [(ln.reference, ln.quantity) for ln in lines] == [("1169323", 3), ("4211", 1)], "une référence numérique reste une référence"
    assert [ln.reference for ln in lt.parse_bom("RJ45\nEntretoise\n")] == ["RJ45", "Entretoise"]
    assert lt.parse_bom("") == []


def test_match_lines_by_reference_name_and_unique_prefix(library):
    defs = [e.definition for e in library.entries()]
    rj = next(d for d in defs if "RJ45" in d.name)
    lines = [lt.BomLine(rj.reference.lower().replace("-", " ")), lt.BomLine(rj.name.upper()), lt.BomLine("introuvable-999")]
    got = lt.match_lines(lines, defs)
    assert got[0][1] == rj.uuid and got[1][1] == rj.uuid and got[2][1] is None
    assert lt.norm_ref("48.52.7.024.0050 SPA") == lt.norm_ref("485270240050spa")


def _din_module(doc, text="contrôleur"):
    """Composant d'exemple déclaré module DIN pour l'essai."""
    lib = doc.provider.library
    uid = find_uid(lib, text)
    d = lib.definition(uid).copy()
    d.mount_rules = ["rail"]
    d.reference = "MOD-DIN-60"
    lib.update_definition(d, keep_thumbnail=True)
    doc.provider.invalidate_components({uid})
    return uid, lib.definition(uid)


def _rail(doc, length, y):
    cmd = C.InsertGenerated("din_rail", {"profile": "TH35-7.5", "length": length}, world=tf.translation(0, y, 0))
    doc.execute(cmd)
    return cmd.created_id


def test_implant_list_fills_rails_in_order_and_overflows(document):
    doc = document
    uid, d = _din_module(doc)
    width = d.bbox[3] - d.bbox[0]
    top, bottom = _rail(doc, 3 * width + 25, 100.0), _rail(doc, 400.0, -100.0)
    lines = lt.parse_bom("Repère;Réf;Qté\nA1 A2 A3 A4;MOD-DIN-60;4\nX9;inconnu;1\n")
    matches = lt.match_lines(lines, [e.definition for e in doc.library.entries()])
    rails = lt.find_rails(doc)
    assert [r.id for r in rails] == [top, bottom], "de haut en bas"
    items, skipped = lt.implant_items(doc, matches, rails, gap=0.0, margin=10.0)
    assert len(items) == 4 and len(skipped) == 1 and "inconnu" in skipped[0]
    cmd = C.InsertPlacedParts(items)
    doc.execute(cmd)
    asm = doc.assembly
    names = [asm.node(p).name for p in cmd.created]
    assert names[0].startswith("A1 – ") and names[3].startswith("A4 – ")
    targets = [asm.node(p).constraint.target for p in cmd.created]
    assert targets == [top, top, top, bottom], "trois tiennent sur le premier rail, le quatrième passe au suivant"
    xs = [geo.bounds_center(doc.provider.node_world_bounds(asm, p))[0] for p in cmd.created[:3]]
    assert xs[0] < xs[1] < xs[2], "de gauche à droite"
    assert xs[1] - xs[0] == pytest.approx(width, abs=1e-6), "bord à bord"
    first = doc.provider.node_world_bounds(asm, cmd.created[0])
    rail_b = doc.provider.node_world_bounds(asm, top)
    assert first[0] - rail_b[0] == pytest.approx(10.0, abs=1e-6), "marge des butées au début du rail"
    # une deuxième implantation continue après les modules déjà posés
    rails = lt.find_rails(doc)
    more, skipped = lt.implant_items(doc, lt.match_lines(lt.parse_bom("MOD-DIN-60"), [d]), rails)
    again = C.InsertPlacedParts(more)
    doc.execute(again)
    last = doc.assembly.node(again.created[0])
    assert last.constraint.target == bottom
    room, free = lt.rail_room(doc, lt.find_rails(doc, [bottom])[0])
    assert room == pytest.approx(400.0) and free == pytest.approx(400.0 - 2 * width)


def test_implant_fills_from_the_left_on_a_turned_rail(document):
    doc = document
    uid, d = _din_module(doc)
    cmd = C.InsertGenerated("din_rail", {"profile": "TH35-7.5", "length": 300}, world=tf.rot_z(180))
    doc.execute(cmd)
    rail = cmd.created_id
    items, _ = lt.implant_items(doc, [(lt.BomLine("MOD-DIN-60", 2), uid)], lt.find_rails(doc))
    put = C.InsertPlacedParts(items)
    doc.execute(put)
    xs = [geo.bounds_center(doc.provider.node_world_bounds(doc.assembly, p))[0] for p in put.created]
    assert xs[0] < xs[1] and xs[0] < 0, "le premier module est à gauche dans la vue, même rail retourné"
    assert doc.provider.node_world_bounds(doc.assembly, put.created[0])[0] == pytest.approx(-150 + 10, abs=1e-6)
    assert all(doc.assembly.node(p).constraint.target == rail for p in put.created)


def test_implant_skips_modules_that_do_not_clip_on_a_rail(document):
    doc = document
    _rail(doc, 300.0, 0.0)
    uid = find_uid(doc.library, "RJ45")
    items, skipped = lt.implant_items(doc, [(lt.BomLine("RJ45", 1), uid)], lt.find_rails(doc))
    assert items == [] and "rail DIN" in skipped[0]
    with pytest.raises(lt.LayoutError):
        lt.implant_items(doc, [(lt.BomLine("RJ45", 1), uid)], [])
