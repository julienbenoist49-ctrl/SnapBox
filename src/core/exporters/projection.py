"""Projection orthogonale 2D exacte (``HLRBRep_Algo``) commune aux exports SVG et DXF."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Sequence

from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line
from OCP.HLRAlgo import HLRAlgo_Projector
from OCP.HLRBRep import HLRBRep_Algo, HLRBRep_HLRToShape

from .. import geometry as geo
from .. import transform as tf
from ..occ import iter_shapes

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


@dataclass
class Line2D:
    x1: float
    y1: float
    x2: float
    y2: float
    layer: str


@dataclass
class Circle2D:
    cx: float
    cy: float
    r: float
    layer: str


@dataclass
class Arc2D:
    cx: float
    cy: float
    r: float
    a0: float  # degrés, sens trigonométrique
    a1: float
    layer: str


@dataclass
class Poly2D:
    points: list[tuple[float, float]]
    layer: str


@dataclass
class Text2D:
    x: float
    y: float
    text: str
    height: float
    layer: str
    anchor: str = "middle"


@dataclass
class Drawing:
    title: str = ""
    entities: list = field(default_factory=list)

    def bounds(self, annotations: bool = True) -> tuple[float, float, float, float]:
        """Étendue du dessin ; sans ``annotations``, celle des pièces seules (ni croix d'axes, ni cotes)."""
        xs: list[float] = []
        ys: list[float] = []
        for e in self.entities:
            if not annotations and e.layer in ("axes", "cotes"):
                continue
            if isinstance(e, Line2D):
                xs += [e.x1, e.x2]
                ys += [e.y1, e.y2]
            elif isinstance(e, Circle2D):
                xs += [e.cx - e.r, e.cx + e.r]
                ys += [e.cy - e.r, e.cy + e.r]
            elif isinstance(e, Arc2D):  # seulement la portion tracée : un arc rentrant ne déborde pas de la pièce
                sweep = (e.a1 - e.a0) % 360.0
                angles = [e.a0, e.a1] + [q for q in (0.0, 90.0, 180.0, 270.0) if (q - e.a0) % 360.0 < sweep]
                xs += [e.cx + e.r * math.cos(math.radians(a)) for a in angles]
                ys += [e.cy + e.r * math.sin(math.radians(a)) for a in angles]
            elif isinstance(e, Poly2D):
                xs += [p[0] for p in e.points]
                ys += [p[1] for p in e.points]
            elif isinstance(e, Text2D):  # largeur estimée : une cote ne doit pas sortir de la feuille
                w = 0.6 * e.height * len(e.text)
                left = e.x - {"start": 0.0, "middle": 0.5, "end": 1.0}[e.anchor] * w
                xs += [left, left + w]
                ys += [e.y, e.y + e.height]
        if not xs:
            return (0.0, 0.0, 0.0, 0.0)
        return (min(xs), min(ys), max(xs), max(ys))

    def layer(self, name: str) -> list:
        return [e for e in self.entities if e.layer == name]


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


def project_shapes(shapes: Sequence, view_dir: Sequence[float], xdir: Sequence[float], hidden: bool = True,
                   smooth: bool = False, title: str = "") -> Drawing:
    algo = HLRBRep_Algo()
    count = 0
    for s in shapes:
        if s is not None and not s.IsNull():
            algo.Add(s)
            count += 1
    drawing = Drawing(title)
    if count == 0:
        return drawing
    x, _y, z = tf.orthonormal_frame(view_dir, xdir)
    algo.Projector(HLRAlgo_Projector(geo.ax2((0.0, 0.0, 0.0), z, x)))
    algo.Update()
    algo.Hide()
    hlr = HLRBRep_HLRToShape(algo)
    visible = [hlr.VCompound(), hlr.OutLineVCompound()]
    if smooth:
        visible.append(hlr.Rg1LineVCompound())
    for comp in visible:
        for e in _edges(comp):
            _classify(e, "contours", drawing.entities, "percages")
    if hidden:
        for comp in (hlr.HCompound(), hlr.OutLineHCompound()):
            for e in _edges(comp):
                _classify(e, "aretes_cachees", drawing.entities, "aretes_cachees")
    drawing.entities = _without_duplicates(drawing.entities)
    return drawing


def _without_duplicates(entities: list) -> list:
    """Un trait n'est tracé qu'une fois : une arête cachée exactement sous une arête visible disparaît (découpe laser,
    Visio). Les arêtes visibles sont listées en premier et l'emportent."""
    seen, out = set(), []
    for e in entities:
        if isinstance(e, Line2D):
            key = ("l", *sorted(((round(e.x1, 3), round(e.y1, 3)), (round(e.x2, 3), round(e.y2, 3)))))
        elif isinstance(e, Circle2D):
            key = ("c", round(e.cx, 3), round(e.cy, 3), round(e.r, 3))
        elif isinstance(e, Arc2D):
            key = ("a", round(e.cx, 3), round(e.cy, 3), round(e.r, 3), round(e.a0, 2), round(e.a1, 2))
        else:
            key = None
        if key is None or key not in seen:
            out.append(e)
        seen.add(key)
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


def project_parts(document, part_ids: Sequence[str], view_dir, xdir, hidden: bool = True, title: str = "") -> Drawing:
    """Projette exactement les pièces demandées (même masquées dans la vue 3D), sans axes ni cotes."""
    asm = document.assembly
    shapes = [document.provider.world_shape(asm, asm.part(pid)) for pid in part_ids]
    return project_shapes(shapes, view_dir, xdir, hidden, title=title)


def project_document(document, view: str = "front", ids: list[str] | None = None, hidden: bool = True,
                     axes: bool = True, dimensions: bool = False, view_dir=None, xdir=None, title: str = "") -> Drawing:
    """Projette les pièces visibles (ou sélectionnées) du document selon une vue."""
    from .mesh_export import export_parts_list

    asm = document.assembly
    parts = export_parts_list(document, ids)
    shapes = [document.provider.world_shape(asm, p) for p in parts]
    if view_dir is None:
        view_dir, xdir, label = view_for(view)
    else:
        label = title or "Vue personnalisée"
    drawing = project_shapes(shapes, view_dir, xdir, hidden, title=title or label)
    if axes:
        add_axes(drawing)
    if dimensions:
        add_dimensions(drawing)
    return drawing
