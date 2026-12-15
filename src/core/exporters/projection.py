"""Projection orthogonale 2D commune aux exports SVG, DXF et image.

Deux moteurs : ``HLRBRep_PolyAlgo`` (par défaut, sur le maillage : quelques dixièmes de seconde pour un modèle fournisseur) et
``HLRBRep_Algo`` (« haute précision », courbes exactes : jusqu'à cent fois plus lent). Avec le premier, les cercles vus de face
et les droites restent exacts : ils sont relus sur le B-Rep par :mod:`.linework` ; seules les ellipses et les splines sont
approchées, à ``LINEAR`` millimètre près.
"""
from __future__ import annotations

import math
from typing import Callable, Sequence

from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line, GeomAbs_Sphere
from OCP.HLRAlgo import HLRAlgo_Projector
from OCP.HLRBRep import HLRBRep_Algo, HLRBRep_HLRToShape, HLRBRep_PolyAlgo, HLRBRep_PolyHLRToShape
from OCP.TopExp import TopExp
from OCP.TopLoc import TopLoc_Location

from .. import geometry as geo
from .. import transform as tf
from ..occ import iter_shapes, unique_shapes
from .drawing import Arc2D, Circle2D, Drawing, Line2D, Poly2D, Text2D
from .linework import Linework
from .occlusion import Frame, Rect, Screen, Skin, buried, stacks

__all__ = ["VIEWS", "Arc2D", "Circle2D", "Drawing", "Line2D", "Poly2D", "Text2D", "add_axes", "add_dimensions", "project_document",
           "project_parts", "project_shapes", "view_for"]

#: finesse du maillage projeté par le moteur rapide
LINEAR = 0.05
ANGULAR = 0.5

Progress = Callable[[float, str], None]

SQ3 = 1.0 / math.sqrt(3.0)
SQ2 = 1.0 / math.sqrt(2.0)

#: direction vers l'observateur, axe x de la feuille
VIEWS: dict[str, tuple[tf.Vec, tf.Vec, str]] = {
    "front": ((0.0, -1.0, 0.0), (1.0, 0.0, 0.0), "Face avant"),
    "back": ((0.0, 1.0, 0.0), (-1.0, 0.0, 0.0), "Face arrière"),
    "top": ((0.0, 0.0, 1.0), (1.0, 0.0, 0.0), "Dessus"),
    "bottom": ((0.0, 0.0, -1.0), (1.0, 0.0, 0.0), "Dessous"),
    "left": ((-1.0, 0.0, 0.0), (0.0, -1.0, 0.0), "Gauche"),
    "right": ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), "Droite"),
    "iso": ((SQ3, -SQ3, SQ3), (SQ2, SQ2, 0.0), "Isométrique"),
}


def _edges(compound):
    if compound is None or compound.IsNull():
        return []
    return list(iter_shapes(compound, "edge"))


def _classify(edge, layer: str, out: list, circle_layer: str | None) -> None:
    c = BRepAdaptor_Curve(edge)
    f, l = c.FirstParameter(), c.LastParameter()
    t = c.GetType()
    if t == GeomAbs_Line:
        p0, p1 = c.Value(f), c.Value(l)
        if math.hypot(p1.X() - p0.X(), p1.Y() - p0.Y()) > 1e-6:
            out.append(Line2D(p0.X(), p0.Y(), p1.X(), p1.Y(), layer))
        return
    if t == GeomAbs_Circle:
        circ = c.Circle()
        center = circ.Location()
        r = circ.Radius()
        if abs((l - f) - 2 * math.pi) < 1e-6:
            out.append(Circle2D(center.X(), center.Y(), r, circle_layer or layer))
            return
        ps, pe = c.Value(f), c.Value(l)
        a0 = math.degrees(math.atan2(ps.Y() - center.Y(), ps.X() - center.X()))
        a1 = math.degrees(math.atan2(pe.Y() - center.Y(), pe.X() - center.X()))
        if circ.Axis().Direction().Z() < 0:
            a0, a1 = a1, a0
        out.append(Arc2D(center.X(), center.Y(), r, a0 % 360.0, a1 % 360.0, layer))
        return
    pts = geo.discretize_edge(edge, 0.02, 0.15)
    if len(pts) >= 2:
        out.append(Poly2D([(p[0], p[1]) for p in pts], layer))


def _quiet(_fraction: float, _text: str) -> None:
    pass


def project_shapes(shapes: Sequence, view_dir: Sequence[float], xdir: Sequence[float], hidden: bool = True,
                   smooth: bool = False, title: str = "", exact: bool = False, progress: Progress | None = None) -> Drawing:
    """``exact`` : courbes analytiques du B-Rep, lent ; sinon projection du maillage, cercles et droites exacts."""
    progress = progress or _quiet
    drawing = Drawing(title)
    shapes = [s for s in shapes if s is not None and not s.IsNull()]
    if not shapes:
        return drawing
    x, y, z = tf.orthonormal_frame(view_dir, xdir)
    projector = HLRAlgo_Projector(geo.ax2((0.0, 0.0, 0.0), z, x))
    work = _project_exact(shapes, projector, hidden, smooth, progress) if exact else _project_mesh(shapes, projector, (x, y, z), hidden, smooth, progress)
    drawing.entities = work.entities(lambda f: progress(0.85 + 0.15 * f, "Mise au propre des traits"))
    progress(1.0, "Terminé")
    return drawing


def _project_exact(shapes: list, projector: HLRAlgo_Projector, hidden: bool, smooth: bool, progress: Progress) -> Linework:
    algo = HLRBRep_Algo()
    for s in shapes:
        algo.Add(s)
    algo.Projector(projector)
    progress(0.05, "Projection exacte des courbes, sans étape intermédiaire")
    algo.Update()
    algo.Hide()
    progress(0.6, "Extraction des traits")
    hlr = HLRBRep_HLRToShape(algo)
    work = Linework()
    for under, comps in ((False, [hlr.VCompound(), hlr.OutLineVCompound(), *([hlr.Rg1LineVCompound()] if smooth else [])]),
                         (True, [hlr.HCompound(), hlr.OutLineHCompound()] if hidden else [])):
        found: list = []
        for comp in comps:
            for e in _edges(comp):
                _classify(e, "aretes_cachees" if under else "contours", found, "aretes_cachees" if under else "percages")
        for e in found:
            work.add_entity(e, under)
    return work


def _project_mesh(shapes: list, projector: HLRAlgo_Projector, frame: Frame, hidden: bool, smooth: bool, progress: Progress) -> Linework:
    circles: list[tuple[float, float, float]] = []
    known: dict = {}
    sources: dict = {}
    shells: list[tuple[Rect, float, object]] = []
    screens: list[Screen] = []
    for i, s in enumerate(shapes):
        progress(0.35 * i / len(shapes), f"Maillage des pièces ({i + 1}/{len(shapes)})")
        geo.ensure_mesh(s, LINEAR, ANGULAR)
        circles += _round_edges(s, frame, known)
        skin = sources.get(s.TShape())
        if skin is None:
            skin = sources[s.TShape()] = Skin(s.Located(TopLoc_Location()), LINEAR, ANGULAR)
        boxes, panels = skin.placed(tf.from_gp_trsf(s.Location().Transformation()), frame)
        shells += [(rect, z, shell.Moved(s.Location())) for (rect, z), shell in zip(boxes, skin.shells)]
        screens += panels
    rects = [b[0] for b in shells]
    extent = math.hypot(max(r[2] for r in rects) - min(r[0] for r in rects), max(r[3] for r in rects) - min(r[1] for r in rects)) if rects else 0.0
    work = Linework(circles, ANGULAR, LINEAR, extent)
    if not hidden:
        progress(0.35, "Recherche des pièces entièrement cachées")
        shells = [s for s in shells if not buried(s[0], s[1], screens)]
    groups = stacks([s[0] for s in shells])
    total = sum(len(g) ** 2 for g in groups)
    done = 0
    for group in groups:
        progress(0.4 + 0.45 * done / total, "Projection et arêtes cachées")
        done += len(group) ** 2
        algo = HLRBRep_PolyAlgo()
        for i in group:
            algo.Load(shells[i][2])
        algo.Projector(projector)
        algo.Update()
        hlr = HLRBRep_PolyHLRToShape()
        hlr.Update(algo)
        for under, comps in ((False, [hlr.VCompound(), hlr.OutLineVCompound(), *([hlr.Rg1LineVCompound()] if smooth else [])]),
                             (True, [hlr.HCompound(), hlr.OutLineHCompound()] if hidden else [])):
            for comp in comps:
                for e in _edges(comp):
                    p, q = BRep_Tool.Pnt_s(TopExp.FirstVertex_s(e)), BRep_Tool.Pnt_s(TopExp.LastVertex_s(e))
                    work.add_segment((p.X(), p.Y(), q.X(), q.Y()), under)
    return work


def _round_edges(shape, frame: Frame, known: dict) -> list[tuple[float, float, float]]:
    """Cercles du modèle vus de face, et silhouettes des sphères : ``(cx, cy, r)`` sur la feuille."""
    x, y, z = frame
    key = shape.TShape()
    local = known.get(key)
    if local is None:  # relevé une seule fois par géométrie, les instances ne diffèrent que par leur position
        local = known[key] = []
        bare = shape.Located(TopLoc_Location())
        for e in unique_shapes(bare, "edge"):
            if BRep_Tool.Degenerated_s(e):
                continue
            c = BRepAdaptor_Curve(e)
            if c.GetType() == GeomAbs_Circle:
                circ = c.Circle()
                o, d = circ.Location(), circ.Axis().Direction()
                local.append(((o.X(), o.Y(), o.Z()), (d.X(), d.Y(), d.Z()), circ.Radius()))
        for f in unique_shapes(bare, "face"):
            s = BRepAdaptor_Surface(f, False)
            if s.GetType() == GeomAbs_Sphere:
                o = s.Sphere().Location()
                local.append(((o.X(), o.Y(), o.Z()), None, s.Sphere().Radius()))
    M = tf.from_gp_trsf(shape.Location().Transformation())
    out = []
    for o, d, r in local:
        if d is None or abs(abs(tf.dot(tf.apply_vector(M, d), z)) - 1.0) < 1e-7:
            c = tf.apply_point(M, o)
            out.append((tf.dot(c, x), tf.dot(c, y), r))
    return out


def add_axes(drawing: Drawing, overshoot: float = 1.5) -> None:
    """Croix d'axes sur les perçages (cercles complets visibles)."""
    for c in [e for e in drawing.entities if isinstance(e, Circle2D) and e.layer == "percages"]:
        ext = c.r + overshoot
        drawing.entities.append(Line2D(c.cx - ext, c.cy, c.cx + ext, c.cy, "axes"))
        drawing.entities.append(Line2D(c.cx, c.cy - ext, c.cx, c.cy + ext, "axes"))


def add_dimensions(drawing: Drawing, text_height: float | None = None) -> None:
    """Cotations automatiques : encombrement global et diamètres de perçage (texte de 3 mm, plus grand sur un grand plan)."""
    x0, y0, x1, y1 = drawing.bounds(annotations=False)  # les croix d'axes dépassent du contour
    if text_height is None:
        text_height = max(3.0, 0.015 * max(x1 - x0, y1 - y0))
    if x1 - x0 < 1e-6 or y1 - y0 < 1e-6:
        return
    gap = max(6.0, 0.06 * max(x1 - x0, y1 - y0))
    yd = y0 - gap
    drawing.entities += [
        Line2D(x0, yd, x1, yd, "cotes"),
        Line2D(x0, y0 - 1.0, x0, yd - 1.5, "cotes"),
        Line2D(x1, y0 - 1.0, x1, yd - 1.5, "cotes"),
        Text2D((x0 + x1) / 2.0, yd - text_height * 1.4, f"{x1 - x0:.2f}", text_height, "cotes"),
    ]
    xd = x0 - gap
    drawing.entities += [
        Line2D(xd, y0, xd, y1, "cotes"),
        Line2D(x0 - 1.0, y0, xd - 1.5, y0, "cotes"),
        Line2D(x0 - 1.0, y1, xd - 1.5, y1, "cotes"),
        Text2D(xd - text_height * 0.6, (y0 + y1) / 2.0, f"{y1 - y0:.2f}", text_height, "cotes", "end"),
    ]
    seen = set()
    for c in [e for e in drawing.entities if isinstance(e, Circle2D) and e.layer == "percages"]:
        key = (round(c.cx, 3), round(c.cy, 3))
        if key in seen:
            continue
        seen.add(key)
        drawing.entities.append(Text2D(c.cx + c.r * 0.8, c.cy + c.r + text_height * 0.4, f"Ø{2 * c.r:.2f}", text_height * 0.8, "cotes", "start"))


def view_for(name: str) -> tuple[tf.Vec, tf.Vec, str]:
    try:
        return VIEWS[name]
    except KeyError as exc:
        raise ValueError(f"vue inconnue : {name}") from exc


def project_parts(document, part_ids: Sequence[str], view_dir, xdir, hidden: bool = True, title: str = "", exact: bool = False,
                  progress: Progress | None = None) -> Drawing:
    """Projette les pièces demandées (même masquées dans la vue 3D), sans axes ni cotes."""
    asm = document.assembly
    shapes = []
    for i, pid in enumerate(part_ids):
        if progress is not None:
            progress(0.0, f"Lecture des pièces ({i + 1}/{len(part_ids)})")
        shapes.append(document.provider.world_shape(asm, asm.part(pid)))
    return project_shapes(shapes, view_dir, xdir, hidden, title=title, exact=exact, progress=progress)


def project_document(document, view: str = "front", ids: list[str] | None = None, hidden: bool = True,
                     axes: bool = True, dimensions: bool = False, view_dir=None, xdir=None, title: str = "", exact: bool = False) -> Drawing:
    """Projette les pièces visibles (ou sélectionnées) du document selon une vue."""
    from .mesh_export import export_parts_list

    asm = document.assembly
    parts = export_parts_list(document, ids)
    shapes = [document.provider.world_shape(asm, p) for p in parts]
    if view_dir is None:
        view_dir, xdir, label = view_for(view)
    else:
        label = title or "Vue personnalisée"
    drawing = project_shapes(shapes, view_dir, xdir, hidden, title=title or label, exact=exact)
    if axes:
        add_axes(drawing)
    if dimensions:
        add_dimensions(drawing)
    return drawing
