"""Visserie ISO M2–M10, platines, rail DIN et usinage non destructif (anti-TNP)."""
from __future__ import annotations

import math

import pytest

from src.core import geometry as geo
from src.core import transform as tf
from src.core.component import CutoutFeature
from src.core.fasteners import SIZES, fastener_types, generate, lengths_for, size_data, type_family
from src.core.machining import MachiningOp, apply_ops, cutout_op, hole_op, ops_signature


def test_sizes_and_types():
    assert SIZES == ["M2", "M2.5", "M3", "M4", "M5", "M6", "M8", "M10"]
    codes = [c for c, _ in fastener_types()]
    for code in ("iso4762", "iso10642", "iso7380", "iso4017", "iso4032", "iso7040", "iso7089", "din127",
                 "standoff_hex", "standoff_round"):
        assert code in codes
    d = size_data("M3")
    assert d["d"] == 3 and d["clearance"]["medium"] == pytest.approx(3.4) and d["tap_drill"] == pytest.approx(2.5)


@pytest.mark.parametrize("code", [c for c, _ in fastener_types()])
@pytest.mark.parametrize("size", ["M2", "M5", "M10"])
def test_every_fastener_is_a_valid_solid(code, size):
    lengths = lengths_for(code, size)
    params = {"type": code, "size": size, "length": lengths[len(lengths) // 2] if lengths else 10}
    part = generate("fastener", params)
    assert geo.is_valid(part.shape)
    vol, _ = geo.volume_and_centroid(part.shape)
    assert vol > 0
    assert part.anchors, "chaque élément généré a ses points d'aimantation"
    assert part.is_fastener and part.standard
    assert size in part.name
    if type_family(code) == "screw":
        assert part.hole is not None and part.hole.length > 0


def test_screw_dimensions():
    part = generate("fastener", {"type": "iso4762", "size": "M6", "length": 20})
    size = geo.bounds_size(geo.precise_bounds(part.shape))
    assert size[0] == pytest.approx(10.0, abs=0.3)  # dk CHC M6
    assert size[2] == pytest.approx(20 + 6, abs=0.3)  # L + k


def test_generation_is_cached_and_deterministic():
    a = generate("fastener", {"type": "iso4032", "size": "M4"})
    b = generate("fastener", {"type": "iso4032", "size": "M4"})
    assert a.shape.IsSame(b.shape)


def test_plate_and_din_rail():
    plate = generate("plate", {"width": 120, "height": 80, "thickness": 2, "corner_radius": 5})
    s = geo.bounds_size(geo.bounds(plate.shape, False))
    assert s == pytest.approx((120, 80, 2), abs=1e-3)
    rail = generate("din_rail", {"length": 200, "slotted": True})  # ancien projet : sans profil précisé, TH 35-7,5
    rs = geo.bounds_size(geo.bounds(rail.shape, False))
    assert max(rs) == pytest.approx(200, abs=1e-3)
    assert 35 - 1e-3 <= sorted(rs)[1] <= 35 + 1e-3
    assert geo.is_valid(rail.shape)


@pytest.mark.parametrize("code, height, sheet, bend", [("TH35-7.5", 7.5, 1.0, 0.8), ("TH35-15", 15.0, 1.5, 1.0)])
def test_din_rail_follows_en_60715(code, height, sheet, bend):
    """Cotes relevées sur le solide : 35 hors tout, canal intérieur 27, retours de 4, tôle pliée d'épaisseur constante."""
    rail = generate("din_rail", {"profile": code, "length": 100, "slotted": False}).shape
    assert geo.is_valid(rail) and geo.bounds_size(geo.precise_bounds(rail)) == pytest.approx((100, 35, height), abs=1e-3)

    def crossings(origin, direction):
        return [round(v, 4) for v in geo.line_intersections(rail, origin, direction)]

    walls = crossings((0, -50, height / 2), (0, 1, 0))  # à mi-hauteur : les deux âmes du profil
    assert walls == pytest.approx([50 - 13.5 - sheet, 50 - 13.5, 50 + 13.5, 50 + 13.5 + sheet], abs=1e-3)
    assert walls[2] - walls[1] == pytest.approx(27.0) and 17.5 - 13.5 == 4.0
    assert crossings((0, 0, -5), (0, 0, 1)) == pytest.approx([5, 5 + sheet], abs=1e-3), "fond"
    assert crossings((0, 17, -5), (0, 0, 1)) == pytest.approx([5 + height - sheet, 5 + height], abs=1e-3), "retour"
    radii = sorted({round(i.radius, 4) for i in geo.ShapeTopology(rail).face_infos() if i.kind == "cylinder"})
    assert radii == pytest.approx([bend, bend + sheet])


def test_din_rail_fixing_slots():
    plain = generate("din_rail", {"length": 200, "slotted": False}).shape
    slotted = generate("din_rail", {"length": 200, "slotted": True}).shape
    slot = 11.8 * 6.2 + math.pi * 3.1 ** 2  # oblong 6,2 × 18
    removed = (geo.volume_and_centroid(plain)[0] - geo.volume_and_centroid(slotted)[0]) / (slot * 1.0)
    assert removed == pytest.approx(7, rel=1e-4), "sept oblongs au pas de 25 mm"
    ends = [i for i in geo.ShapeTopology(slotted).face_infos() if i.kind == "cylinder" and abs(i.radius - 3.1) < 1e-6]
    assert sorted({round(i.axis_origin[0]) for i in ends}) == sorted(25 * k + s for k in range(-3, 4) for s in (-6, 6))


def test_hole_op_through_and_blind():
    plate = geo.box(60, 40, 4)
    through = hole_op((20, 20, 4), (0, 0, -1), diameter=3.4)
    blind = hole_op((40, 20, 4), (0, 0, -1), diameter=2.5, depth=2.0)
    res, errors = apply_ops(plate, [through, blind])
    assert not errors
    vol, _ = geo.volume_and_centroid(res)
    expected = 60 * 40 * 4 - math.pi * 1.7 ** 2 * 4 - math.pi * 1.25 ** 2 * 2
    assert vol == pytest.approx(expected, rel=2e-3)  # pointe de foret incluse dans la tolérance
    assert geo.line_intersections(res, (20, 20, -1), (0, 0, 1)) == []


def test_counterbore_and_countersink():
    plate = geo.box(40, 40, 6)
    cb = hole_op((10, 10, 6), (0, 0, -1), diameter=3.4, counterbore_diameter=6.5, counterbore_depth=3.3)
    cs = hole_op((30, 30, 6), (0, 0, -1), diameter=3.4, countersink_diameter=6.7, countersink_angle=90.0)
    res, errors = apply_ops(plate, [cb, cs])
    assert not errors and geo.is_valid(res)
    assert geo.volume_and_centroid(res)[0] < 40 * 40 * 6 - 2 * math.pi * 1.7 ** 2 * 6


def test_cutout_op_with_clearance():
    plate = geo.box(100, 60, 3)
    feats = [CutoutFeature("rect", 0, 0, 22, 23, corner_radius=0.5), CutoutFeature("circle", 0, 13.75, diameter=3.2)]
    op = cutout_op((50, 30, 3), (0, 0, -1), (1, 0, 0), feats, clearance=0.2)
    res, errors = apply_ops(plate, [op])
    assert not errors
    removed = 100 * 60 * 3 - geo.volume_and_centroid(res)[0]
    assert removed == pytest.approx((22.4 * 23.4) * 3, rel=0.02)


def test_ops_are_intrinsic_and_reorderable():
    """Anti-TNP : les opérations ne référencent aucun index de face ; supprimer l'une recalcule proprement."""
    plate = geo.box(60, 40, 4)
    a = hole_op((15, 20, 4), (0, 0, -1), diameter=5)
    b = hole_op((45, 20, 4), (0, 0, -1), diameter=5)
    res_ab, _ = apply_ops(plate, [a, b])
    res_b, _ = apply_ops(plate, [b])
    assert geo.count(res_ab, "face") == geo.count(res_b, "face") + 1
    back = MachiningOp.from_dict(a.to_dict())
    assert back.to_dict() == a.to_dict()
    assert ops_signature([a, b]) != ops_signature([b])
    disabled = MachiningOp.from_dict({**a.to_dict(), "enabled": False})
    res_dis, _ = apply_ops(plate, [disabled, b])
    assert geo.volume_and_centroid(res_dis)[0] == pytest.approx(geo.volume_and_centroid(res_b)[0])


def test_hole_in_transformed_frame():
    plate = geo.transformed_copy(geo.box(50, 50, 3), tf.rot_x(90))  # paroi verticale
    b = geo.bounds(plate, False)
    op = hole_op((25, b[1], 25), (0, 1, 0), diameter=4)
    res, errors = apply_ops(plate, [op])
    assert not errors
    assert geo.volume_and_centroid(res)[0] < geo.volume_and_centroid(plate)[0]
