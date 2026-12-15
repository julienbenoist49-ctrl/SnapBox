"""Contours 2D (segments et arcs), import DXF / SVG à l'échelle 1:1 et formes de découpe normalisées."""
from __future__ import annotations

import math

import pytest

from src.core import geometry as geo
from src.core import profile2d as p2
from src.core import transform as tf
from src.core.contour_import import ContourImportError, import_contours
from src.core.standard_shapes import SHAPES


def size(contours) -> tuple[float, float]:
    x0, x1, y0, y1 = p2.bounds(contours)
    return x1 - x0, y1 - y0


# ---------------------------------------------------------------------- géométrie
def test_area_length_and_bounds_include_arcs():
    c = p2.circle(3.0, -2.0, 10.0)
    assert p2.area(c) == pytest.approx(math.pi * 25.0) and p2.length(c) == pytest.approx(math.pi * 10.0)
    assert p2.bounds([c]) == pytest.approx((-2.0, 8.0, -7.0, 3.0))
    assert p2.as_circle(c) == pytest.approx((3.0, -2.0, 10.0))
    slot = p2.rectangle(20.0, 6.0, 3.0)
    assert p2.area(slot) == pytest.approx(14.0 * 6.0 + math.pi * 9.0) and p2.as_circle(slot) is None
    assert size([slot]) == pytest.approx((20.0, 6.0))


def test_fillet_and_chamfer_have_exact_areas_and_refuse_impossible_values():
    square = p2.polygon([(0, 0), (10, 0), (10, 10), (0, 10)])
    assert p2.area(p2.fillet(square, 1, 2.0)) == pytest.approx(100.0 - (4.0 - math.pi))
    assert p2.area(p2.chamfer(square, 2, 3.0)) == pytest.approx(100.0 - 4.5)
    clockwise = p2.polygon([(0, 0), (0, 10), (10, 10), (10, 0)])
    assert p2.area(p2.fillet(clockwise, 1, 2.0)) == pytest.approx(-(100.0 - (4.0 - math.pi)))
    with pytest.raises(ValueError, match="maximum"):
        p2.fillet(square, 0, 11.0)
    with pytest.raises(ValueError, match="segments droits"):
        p2.fillet(p2.fillet(square, 1, 2.0), 1, 1.0)


def test_arc_through_three_points_and_by_radius():
    b = p2.bulge_through((0, 0), (10, 0), (5, -5))
    assert b == pytest.approx(1.0), "demi-cercle passant dessous : sens trigonométrique"
    assert p2.bulge_through((0, 0), (10, 0), (5, 5)) == pytest.approx(-1.0)
    assert p2.bulge_through((0, 0), (10, 0), (5, 0)) == 0.0
    b = p2.bulge_for_radius((0, 0), (10, 0), 13.0)
    assert p2.arc_geometry((0, 0), (10, 0), b)[2] == pytest.approx(13.0) and b > 0
    with pytest.raises(ValueError, match="5.00 mm"):
        p2.bulge_for_radius((0, 0), (10, 0), 4.0)


def test_errors_name_the_faulty_contour():
    assert p2.errors([p2.rectangle(10, 5)]) == []
    assert p2.errors([]) == ["aucun contour fermé"]
    assert "recoupe" in p2.errors([p2.polygon([(0, 0), (10, 10), (10, 0), (0, 10)])])[0]


def test_path_face_is_exact_and_supports_clearance():
    d = SHAPES["d_hole"].contours()[0]
    face = geo.path_face(d)
    assert geo.surface_area(face) == pytest.approx(p2.area(d), rel=1e-6)
    grown = geo.bounds_size(geo.precise_bounds(geo.path_face(p2.rectangle(10.0, 6.0), clearance=0.5)))
    assert grown[:2] == pytest.approx((11.0, 7.0), abs=1e-3)
    tilted = geo.path_face(d, tf.from_frame((5, 5, 5), (0, 1, 0), (1, 0, 0)))
    assert geo.surface_area(tilted) == pytest.approx(p2.area(d), rel=1e-6)


def test_sketch_draws_closes_edits_and_undoes():
    s = p2.Sketch()
    for x, y in ((0, 0), (20, 0), (20, 10)):
        s.add_point(x, y)
    assert len(s.closed()) == 1 and not s.contours, "tracé ouvert : refermé à la validation seulement"
    s.add_point(0, 10)
    assert s.close() and not s.path and p2.area(s.contours[0]) == pytest.approx(200.0)
    s.round_corner(0, 1, 2.0)
    s.round_corner(0, 0, 3.0, bevel=True)
    assert p2.area(s.contours[0]) == pytest.approx(200.0 - (4.0 - math.pi) - 4.5)
    before = [list(c) for c in s.contours]
    with pytest.raises(ValueError):
        s.round_corner(0, 4, 50.0)
    assert s.contours == before, "valeur refusée : rien ne change"
    s.undo(), s.undo()
    assert p2.area(s.contours[0]) == pytest.approx(200.0) and s.redo()
    s.undo()
    s.set_radius(0, 1, 5.0)  # côté droit de 10 mm : demi-cercle
    assert s.radius(0, 1) == pytest.approx(5.0) and p2.area(s.contours[0]) == pytest.approx(200.0 + math.pi * 12.5)
    i = s.insert(0, 1)
    assert s.contours[0][i][:2] == pytest.approx((25.0, 5.0)) and p2.area(s.contours[0]) == pytest.approx(200.0 + math.pi * 12.5)
    s.delete(0, i)
    assert p2.area(s.contours[0]) == pytest.approx(200.0)
    s.delete(0)
    assert s.contours == []


def test_sketch_arc_segment_passes_through_the_clicked_point():
    s = p2.Sketch()
    s.add_point(0, 0)
    s.add_point(10, 0, through=(5, -5))
    assert s.close(through=(5, 5)) and p2.as_circle(s.contours[0]) == pytest.approx((5.0, 0.0, 10.0))


def test_pasted_coordinates():
    assert p2.parse_points("0 0\n12,5; 3\n(4.5,-2)\n1\t2\n\n") == [(0, 0), (12.5, 3), (4.5, -2), (1, 2)]
    with pytest.raises(ValueError, match="ligne 2"):
        p2.parse_points("0 0\nabc")


# ---------------------------------------------------------------------- formes normalisées
def test_standard_shapes_match_their_nominal_dimensions():
    for shape in SHAPES.values():
        contours = shape.contours()
        assert p2.errors(contours) == [], shape.key
        for label, values in shape.variants:
            assert p2.errors(shape.contours(values)) == [], (shape.key, label)
    for key, pitch in (("de9", 24.99), ("da15", 33.32), ("db25", 47.04), ("dc37", 63.50), ("dd50", 61.11), ("hd15", 24.99), ("hd78", 61.11)):
        for values in ({}, SHAPES[key].variants[1][1]):
            body, left, right = SHAPES[key].contours(values)
            assert p2.as_circle(right)[0] - p2.as_circle(left)[0] == pytest.approx(pitch)
            assert p2.as_circle(left)[2] == pytest.approx(3.05)
            x0, x1, *_ = p2.bounds([body])
            assert x1 - x0 < pitch - 3.05
    for key, pitch, count in (("fan40", 32.0, 5), ("fan60", 50.0, 5), ("fan80", 71.5, 5)):
        contours = SHAPES[key].contours()
        holes = [p2.as_circle(c) for c in contours[1:]]
        assert len(contours) == count and {(round(abs(h[0]), 3), round(abs(h[1]), 3)) for h in holes} == {(pitch / 2, pitch / 2)}
    w, h = size(SHAPES["d_hole"].contours({"diameter": 12.0, "flat": 10.5}))
    assert (w, h) == pytest.approx((12.0, 10.5)), "cote sur méplat"
    assert len(SHAPES["rj45"].contours()) == 1 and len(SHAPES["rj45"].contours({"pitch": 27.5})) == 3
    with pytest.raises(ValueError):
        SHAPES["fan40"].contours({"opening": 45.0})


def test_panel_cutouts_of_the_catalogue():
    def holes(key, values=None):
        return [p2.as_circle(c) for c in SHAPES[key].contours(values)[1:]]

    for key, dims, pitch in (("iec_c14", (27.5, 20.0), 40.0), ("iec_c20", (34.5, 26.5), 50.0)):
        body = SHAPES[key].contours()[0]
        assert size([body]) == pytest.approx(dims)
        (a, b) = holes(key)
        assert b[0] - a[0] == pytest.approx(pitch) and a[2] == pytest.approx(3.4), "passage M3"
    glands = {k: size(s.contours()) for k, s in SHAPES.items() if k.startswith("gland_")}
    assert [round(w, 1) for w, _h in glands.values()] == [12.8, 15.5, 18.9, 20.7, 22.8, 28.6, 12.5, 16.5, 20.5, 25.5, 32.5]
    assert size(SHAPES["gland_m20"].contours({"flat": 19.0})) == pytest.approx((20.5, 19.0)), "méplat anti-rotation"
    for key, d, total, width in (("button_16", 16.2, 17.9, 1.7), ("button_22", 22.5, 24.3, 3.2), ("button_30", 30.5, 33.0, 4.8)):
        (c,) = SHAPES[key].contours()
        x0, x1, y0, y1 = p2.bounds([c])
        assert x1 - x0 == pytest.approx(d, abs=1e-6) and y1 - y0 == pytest.approx(total, abs=1e-6) and y0 == pytest.approx(-d / 2)
        assert max(v[0] for v in c) - min(v[0] for v in c) == pytest.approx(width), "largeur de l'ergot"
        assert abs(p2.area(c)) > math.pi * d * d / 4
        assert len(SHAPES[key].contours({"key_width": 0.0})) == 1 and size(SHAPES[key].contours({"key_width": 0.0})) == pytest.approx((d, d))
    for key, pitch in (("lcd_16x2", (75.0, 31.0)), ("lcd_20x4", (93.0, 55.0)), ("oled_096", (23.5, 23.8)), ("oled_130", (30.4, 28.5))):
        pts = holes(key)
        assert len(pts) == 4 and {(round(abs(h[0]), 3), round(abs(h[1]), 3)) for h in pts} == {(pitch[0] / 2, pitch[1] / 2)}
    for key in ("xlr", "speakon"):
        (a, b) = holes(key)
        assert p2.as_circle(SHAPES[key].contours()[0])[2] == pytest.approx(24.0) and (b[0] - a[0], a[1] - b[1]) == pytest.approx((19.0, 24.0))
    for key, values in (("button_22", {"key_total": 20.0}), ("lcd_16x2", {"width": 79.0, "height": 33.0}), ("xlr", {"pitch_h": 5.0, "pitch_v": 5.0})):
        with pytest.raises(ValueError):
            SHAPES[key].contours(values)


# ---------------------------------------------------------------------- DXF
DXF = """0
SECTION
2
HEADER
9
$INSUNITS
70
{unit}
0
ENDSEC
0
SECTION
2
BLOCKS
0
BLOCK
2
TROU
10
1.0
20
0.0
0
CIRCLE
8
0
10
1.0
20
0.0
40
1.5
0
ENDBLK
0
ENDSEC
0
SECTION
2
ENTITIES
0
LINE
8
CONTOURS
10
0.0
20
0.0
11
20.0
21
0.0
0
ARC
8
CONTOURS
10
20.0
20
5.0
40
5.0
50
270.0
51
90.0
0
LINE
8
CONTOURS
10
0.0
20
10.0
11
20.0
21
10.0
0
LINE
8
CONTOURS
10
0.0
20
10.0
11
0.0
21
0.0
0
LINE
8
AXES
10
-5.0
20
5.0
11
30.0
21
5.0
0
INSERT
2
TROU
10
10.0
20
30.0
41
2.0
42
2.0
0
LWPOLYLINE
90
4
70
1
10
40.0
20
0.0
10
50.0
20
0.0
42
1.0
10
50.0
20
8.0
10
40.0
20
8.0
0
ENDSEC
0
EOF
"""


def test_dxf_contour_is_closed_from_loose_entities_at_scale(tmp_path):
    f = tmp_path / "piece.dxf"
    f.write_text(DXF.format(unit=4), encoding="ascii")
    res = import_contours(f)
    assert res.notes == ["1 tronçon(s) ouvert(s) ignoré(s)"], "l'axe n'est pas un contour"
    assert len(res.contours) == 3
    body = res.contours[0]
    assert abs(p2.area(body)) == pytest.approx(200.0 + math.pi * 25.0 / 2.0), "l'arc reste exact"
    assert p2.bounds([body]) == pytest.approx((0.0, 25.0, 0.0, 10.0))
    hole = next(p2.as_circle(c) for c in res.contours if p2.as_circle(c))
    assert hole == pytest.approx((10.0, 30.0, 6.0)), "bloc inséré à l'échelle 2"
    f.write_text(DXF.format(unit=1), encoding="ascii")
    inches = import_contours(f)
    assert size([inches.contours[0]]) == pytest.approx((25.0 * 25.4, 254.0)) and "mm" in inches.notes[0]


def test_dxf_written_by_snapbox_and_ezdxf_is_read_back(tmp_path):
    ezdxf = pytest.importorskip("ezdxf")
    doc = ezdxf.new("R2000", units=4)
    msp = doc.modelspace()
    msp.add_ellipse((0, 0), major_axis=(10, 0), ratio=0.5)
    msp.add_spline([(30, 0), (40, 8), (50, 0), (40, -8), (30, 0)])
    msp.add_polyline2d([(0, 20, 0), (10, 20, 0.5), (10, 30, 0), (0, 30, 0)], format="xyb", close=True)
    path = tmp_path / "e.dxf"
    doc.saveas(path)
    contours = import_contours(path).contours
    assert len(contours) == 3
    assert any(abs(p2.area(c)) == pytest.approx(math.pi * 50.0, rel=2e-3) for c in contours)


def test_unreadable_files_give_a_clear_message(tmp_path):
    for name, text, message in (("a.dxf", "ceci n'est pas\nun dxf\n", "illisible"), ("b.svg", "<svg><path", "illisible"),
                                ("c.svg", '<svg xmlns="http://www.w3.org/2000/svg"><line x1="0" y1="0" x2="5" y2="5"/></svg>', "aucun contour"),
                                ("d.png", "x", "non pris en charge"),
                                ("e.svg", '<!DOCTYPE svg [<!ENTITY a "b">]><svg/>', "entités")):
        f = tmp_path / name
        f.write_text(text, encoding="utf-8")
        with pytest.raises(ContourImportError, match=message):
            import_contours(f)


# ---------------------------------------------------------------------- SVG
def svg(tmp_path, body: str, head: str = 'width="100mm" height="50mm" viewBox="0 0 100 50"'):
    f = tmp_path / "d.svg"
    f.write_text(f'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg" {head}>{body}</svg>', encoding="utf-8")
    return import_contours(f)


def test_svg_shapes_are_millimetres_with_y_up(tmp_path):
    res = svg(tmp_path, '<rect x="10" y="10" width="30" height="20" rx="2"/>')
    assert p2.bounds(res.contours) == pytest.approx((10.0, 40.0, -30.0, -10.0))
    assert abs(p2.area(res.contours[0])) == pytest.approx(600.0 - (16.0 - 4.0 * math.pi))
    res = svg(tmp_path, '<g transform="translate(5 5) rotate(90)"><circle cx="10" cy="0" r="4"/></g>')
    assert p2.as_circle(res.contours[0]) == pytest.approx((5.0, -15.0, 8.0))
    res = svg(tmp_path, '<rect width="96" height="192"/>', 'width="1in" height="2in" viewBox="0 0 96 192"')
    assert size(res.contours) == pytest.approx((25.4, 50.8))
    res = svg(tmp_path, '<rect width="12" height="7"/>', 'viewBox="0 0 100 50"')
    assert size(res.contours) == pytest.approx((12.0, 7.0)) and "1 unité = 1 mm" in res.notes[0]


def test_svg_paths_with_arcs_and_curves(tmp_path):
    # rectangle 20×10 terminé par un demi-cercle, en relatif, drapeaux d'arc collés
    res = svg(tmp_path, '<path d="M10,10h20a5 5 0 0110 0v0a5,5,0,0,1-10,0z m0 20 l10 0 0 10 -10 0z"/>')
    assert len(res.contours) == 2
    res = svg(tmp_path, '<path d="M0 10H20A5 5 0 0 1 20 20H0Z"/>')
    assert abs(p2.area(res.contours[0])) == pytest.approx(200.0 + math.pi * 12.5)
    k = 0.5522847498 * 10
    res = svg(tmp_path, f'<path d="M10 0C10 {k} {k} 10 0 10S-10 {k} -10 0S-{k} -10 0 -10S10 -{k} 10 0Z"/>')
    assert abs(p2.area(res.contours[0])) == pytest.approx(math.pi * 100.0, rel=3e-3), "cercle en courbes de Bézier"
    res = svg(tmp_path, '<path d="M0 0Q10 20 20 0T40 0L40 -5L0 -5Z" style="fill:none"/><path style="display: none" d="M0 0H5V5Z"/>')
    assert len(res.contours) == 1


def test_contours_round_trip_through_cutout_features():
    contours = SHAPES["de9"].contours()
    features = p2.to_features(contours)
    assert [f.shape for f in features] == ["path", "circle", "circle"]
    back = [p2.from_feature(f) for f in features]
    assert [abs(p2.area(c)) for c in back] == pytest.approx([abs(p2.area(c)) for c in contours], rel=1e-5)
    mirrored = p2.from_feature(p2.to_features(contours, mirror_y=True)[0])
    assert p2.bounds([mirrored])[2:] == pytest.approx(tuple(-v for v in reversed(p2.bounds([contours[0]])[2:])), abs=1e-5)
    assert p2.outermost([p2.rectangle(20, 20), p2.circle(0, 0, 5), p2.circle(30, 0, 5)]) == [True, False, True]
