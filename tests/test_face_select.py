"""Sélection de faces par continuité (éditeur de composants)."""
from __future__ import annotations

from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
from OCP.TopAbs import TopAbs_EDGE
from OCP.TopExp import TopExp_Explorer

from src.core import geometry as geo
from src.core.face_select import crease_angle, extend_smooth
from src.core.occ import as_edge


def _filleted_box():
    """Boîte 40 × 30 × 20 dont une seule arête verticale est arrondie (R 5) : flanc droit, congé et flanc arrière se suivent."""
    box = geo.box(40, 30, 20)
    mk = BRepFilletAPI_MakeFillet(box)
    ex = TopExp_Explorer(box, TopAbs_EDGE)
    while ex.More():
        e = as_edge(ex.Current())
        c = BRepAdaptor_Curve(e)
        p0, p1 = c.Value(c.FirstParameter()), c.Value(c.LastParameter())
        if abs(p0.X() - 40) < 1e-6 and abs(p1.X() - 40) < 1e-6 and abs(p0.Y() - 30) < 1e-6 and abs(p1.Y() - 30) < 1e-6:
            mk.Add(5.0, e)
            break
        ex.Next()
    return mk.Shape()


def test_tangent_chain_through_a_fillet():
    topo = geo.ShapeTopology(_filleted_box())
    infos = topo.face_infos()
    fillet = next(f.index for f in infos if f.kind == "cylinder")
    right = next(f.index for f in infos if f.kind == "plane" and f.normal[0] > 0.99)
    back = next(f.index for f in infos if f.kind == "plane" and f.normal[1] > 0.99)
    top = next(f.index for f in infos if f.kind == "plane" and f.normal[2] > 0.99)
    shared = set(infos[fillet].edges) & set(infos[right].edges)
    assert shared and crease_angle(topo, fillet, right, shared.pop()) < 1.0
    assert extend_smooth(topo, {right}, 0.0) == {right, fillet, back}, "flanc → congé → flanc, par continuité tangente"
    assert top not in extend_smooth(topo, {right}, 10.0)
    assert extend_smooth(topo, {right}, 90.0) == set(range(len(topo.faces))), "à 90°, tout le bloc"
