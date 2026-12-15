"""Projection 2D rapide : mêmes plans que le calcul exact, primitives nettes, sous-pièces choisies."""
from __future__ import annotations

import math

import pytest
from step_factory import import_into, write_nested_step, write_rack_step

from src.core import bodies as bd
from src.core import commands as C
from src.core import geometry as geo
from src.core import profile2d as p2
from src.core import transform as tf
from src.core.document import Document
from src.core.exporters.drawing import Arc2D, Circle2D, Line2D, Poly2D
from src.core.exporters.projection import VIEWS, project_parts, project_shapes
from src.core.exporters.step_export import export_parts
from src.core.exporters.subset import restrict, visible_keep
from src.core.machining import cutout_op, hole_op
from src.core.step_io import import_cad


def lengths(drawing) -> dict[str, float]:
    out: dict[str, float] = {}
    for e in drawing.entities:
        if isinstance(e, Line2D):
            n = math.dist((e.x1, e.y1), (e.x2, e.y2))
        elif isinstance(e, Circle2D):
            n = 2.0 * math.pi * e.r
        elif isinstance(e, Arc2D):
            n = e.r * math.radians((e.a1 - e.a0) % 360.0)
        elif isinstance(e, Poly2D):
            n = sum(math.dist(a, b) for a, b in zip(e.points, e.points[1:]))
        else:
            continue
        out[e.layer] = out.get(e.layer, 0.0) + n
    return out


@pytest.fixture(scope="module")
def rack_doc(tmp_path_factory):
    from src.core.library import Library

    folder = tmp_path_factory.mktemp("plans")
    (folder / "lib").mkdir()
    library = Library(folder / "lib")
    d = import_into(library, write_rack_step(folder / "rack.step", 4))
    doc = Document(library)
    ids = []
    for x in (0.0, 120.0):
        cmd = C.InsertLibraryComponent(d.uuid, tf.translation(x))
        doc.execute(cmd)
        ids.append(cmd.created_id)
    return doc, ids


@pytest.mark.parametrize("view", ["top", "front", "right", "iso"])
def test_fast_projection_matches_the_exact_one(rack_doc, view):
    doc, ids = rack_doc
    z, x, _title = VIEWS[view]
    fast, exact = (project_parts(doc, ids, z, x, hidden=False, exact=e) for e in (False, True))
    assert fast.bounds(False) == pytest.approx(exact.bounds(False), abs=0.12)
    a, b = lengths(fast), lengths(exact)
    assert sum(a.values()) == pytest.approx(sum(b.values()), rel=0.02), (a, b)


def test_buried_parts_do_not_change_the_visible_lines(rack_doc):
    """Sans arêtes cachées, les solides entièrement masqués ne sont pas calculés : les traits visibles restent les mêmes."""
    doc, ids = rack_doc
    z, x, _title = VIEWS["bottom"]
    quick, full = (project_parts(doc, ids, z, x, hidden=h) for h in (False, True))
    a, b = lengths(quick), lengths(full)
    assert b.pop("aretes_cachees") > 0.0 and "aretes_cachees" not in a
    assert sum(a.values()) == pytest.approx(sum(b.values()), rel=2e-3)


def test_holes_become_true_circles_and_flats_stay_flat(document):
    """Trou en D : un arc et un segment, pas un cercle ni une suite de petits segments."""
    cmd = C.InsertGenerated("plate", {"width": 60, "height": 40, "thickness": 3})
    document.execute(cmd)
    (d_hole,) = p2.to_features([p2.rectangle(10.0, 6.0, 1.0)])
    from src.core.standard_shapes import SHAPES

    feature = p2.to_features(SHAPES["d_hole"].contours({"diameter": 12.0, "flat": 10.5}), mirror_y=True)
    document.execute(C.AddOp(cmd.created_id, hole_op((-18.0, 0.0, 3.0), (0, 0, -1), (1, 0, 0), diameter=8.0)))
    document.execute(C.AddOp(cmd.created_id, cutout_op((12.0, 0.0, 3.0), (0, 0, -1), (1, 0, 0), feature)))
    assert not document.provider.machining_errors(document.assembly.part(cmd.created_id))
    z, x, _t = VIEWS["top"]
    drawing = project_parts(document, [cmd.created_id], z, x)
    circles = [e for e in drawing.entities if isinstance(e, Circle2D)]
    arcs = [e for e in drawing.entities if isinstance(e, Arc2D)]
    assert [round(c.r, 3) for c in circles] == [4.0]
    assert len(arcs) == 1 and arcs[0].r == pytest.approx(6.0, abs=0.01)
    flats = [e for e in drawing.entities if isinstance(e, Line2D) and math.dist((e.x1, e.y1), (e.x2, e.y2)) < 20.0]
    assert len(flats) == 1 and math.dist((flats[0].x1, flats[0].y1), (flats[0].x2, flats[0].y2)) == pytest.approx(7.937, abs=0.02)
    assert d_hole.shape in ("path", "rect")


def test_progress_is_reported_and_can_interrupt():
    class Stop(Exception):
        pass

    seen = []

    def progress(fraction, text):
        seen.append(fraction)
        if len(seen) >= 2:
            raise Stop

    with pytest.raises(Stop):
        project_shapes([geo.moved(geo.box(5, 5, 5), tf.translation(10.0 * i)) for i in range(20)], (0, -1, 0), (1, 0, 0), progress=progress)
    assert all(0.0 <= f <= 1.0 for f in seen)


# ---------------------------------------------------------------------- sous-pièces
@pytest.fixture
def nested(library, tmp_path):
    d = import_into(library, write_nested_step(tmp_path / "coffret.step"))
    doc = Document(library)
    cmd = C.InsertLibraryComponent(d.uuid, tf.translation(100.0))
    doc.execute(cmd)
    part = doc.assembly.part(cmd.created_id)
    return doc, part, {b.name: b for b in doc.provider.bodies(part)}


def test_one_sub_part_is_exported_with_its_name_color_and_place(nested, tmp_path):
    doc, part, _bodies = nested
    cover = next(b for b in bd.leaves(doc.provider.bodies(part)) if b.name.startswith("Capot"))
    alone = restrict(doc, {part.id: [cover.id]})
    (only,) = alone.assembly.parts()
    path = export_parts(alone, [only.id], tmp_path / "capot.step", "step")
    back = import_cad(path if path else tmp_path / "capot.step")
    assert geo.volume_and_centroid(back.shape)[0] == pytest.approx(40 * 30 * 2, rel=1e-4)
    # une pièce seule s'exporte dans son propre repère, comme toute pièce destinée à la fabrication
    assert geo.bounds(back.shape, False)[:3] == pytest.approx(geo.bounds(doc.provider.body_shape(part, cover.id), False)[:3], abs=1e-3)
    tint = back.dominant_color or next(iter(back.face_colors.values()))
    assert tint[0] > 0.8 and tint[2] < 0.2, "couleur rouge du capot conservée"
    assert len(doc.provider.bodies(part)) > 1, "le projet d'origine n'est pas modifié"


def test_hidden_bodies_are_left_out_by_default(nested):
    doc, part, _bodies = nested
    leaves = bd.leaves(doc.provider.bodies(part))
    assert visible_keep(doc) == {part.id: None}
    doc.execute(C.SetBodiesVisible(part.id, [leaves[0].id], False))
    assert visible_keep(doc) == {part.id: [b.id for b in leaves[1:]]}
    z, x, _t = VIEWS["top"]
    kept = restrict(doc, visible_keep(doc))
    drawing = project_parts(kept, [p.id for p in kept.assembly.parts()], z, x)
    x0, y0, x1, y1 = drawing.bounds(False)
    assert x1 - x0 == pytest.approx(13.0, abs=0.1) and y1 - y0 == pytest.approx(3.0, abs=0.1), "les deux broches seules"
