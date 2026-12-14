"""Empreinte déduite de la géométrie : contour de ce qui traverse la paroi, vu dans le plan de découpe.

La forme est exprimée dans le repère de l'ancre de plaquage (z = sens de pénétration). Elle est coupée à plusieurs
profondeurs ; le plus grand contour n'est retenu que s'il laisse passer tous les autres. Sinon (pièce évasée, inclinée,
en plusieurs étages décalés), ou si le contour est trop découpé pour être usiné tel quel (ailettes d'un dissipateur), on
revient au rectangle d'encombrement, qui laisse toujours passer la pièce.
"""
from __future__ import annotations

import math
from typing import Iterable

from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line
from OCP.gp import gp_Dir, gp_Pln, gp_Pnt

from . import geometry as geo
from . import profile2d as p2
from .component import CutoutFeature

SAMPLES = 9
SKIN = 0.05  # mm : on évite les faces exactement confondues avec le plan de coupe
TOLERANCE = 0.05
MAX_SEGMENTS = 64


def section(shape, depth: float) -> list[p2.Contour]:
    """Contours extérieurs de la coupe par le plan ``z = depth``, solide par solide."""
    out: list[p2.Contour] = []
    parts = list(geo.unique_shapes(shape, "solid")) or [shape]
    for part in parts:
        op = BRepAlgoAPI_Section(part, gp_Pln(gp_Pnt(0.0, 0.0, depth), gp_Dir(0.0, 0.0, 1.0)), False)
        op.Approximation(False)
        op.Build()
        if op.IsDone() and not op.Shape().IsNull():
            pieces = [p for p in (_piece(e) for e in geo.iter_shapes(op.Shape(), "edge")) if p]
            whole = [p for p in pieces if p2.as_circle(p) is not None]
            out += whole + p2.chain([p for p in pieces if p not in whole], 0.02)[0]
    out = [c for c in out if abs(p2.area(c)) > 1e-3]
    return [c for c, outer in zip(out, p2.outermost(out)) if outer]


def _piece(edge) -> p2.Contour | None:
    curve = BRepAdaptor_Curve(edge)
    u0, u1 = curve.FirstParameter(), curve.LastParameter()
    a, m, b = ((p.X(), p.Y()) for p in (curve.Value(u0), curve.Value((u0 + u1) / 2.0), curve.Value(u1)))
    kind = curve.GetType()
    if kind == GeomAbs_Circle:
        if abs(abs(u1 - u0) - 2.0 * math.pi) < 1e-6:
            return p2.circle((a[0] + m[0]) / 2.0, (a[1] + m[1]) / 2.0, math.dist(a, m))
        return [(*a, p2.bulge_through(a, b, m)), (*b, 0.0)]
    if kind == GeomAbs_Line:
        return [(*a, 0.0), (*b, 0.0)] if math.dist(a, b) > 1e-7 else None
    return [(p[0], p[1], 0.0) for p in geo.discretize_edge(edge, 0.02, 0.2)]


def through_contours(shape) -> list[p2.Contour]:
    """Contours de passage d'un corps ; liste vide s'il ne traverse pas le plan d'appui (``z > 0``)."""
    b = geo.bounds(shape, False)
    if b[5] <= 2.0 * SKIN:
        return []
    big = 4.0 * max(geo.bounds_size(b)) + 10.0
    cx, cy = (b[0] + b[3]) / 2.0, (b[1] + b[4]) / 2.0
    behind = geo.safe_common(shape, geo.box(big, big, b[5] + 1.0, (cx - big / 2.0, cy - big / 2.0, SKIN)))
    if behind is not None and not behind.IsNull() and geo.count(behind, "face"):
        b = geo.precise_bounds(behind)
    box = (b[0], b[3], b[1], b[4])
    low, high = max(b[2], 0.0) + SKIN, b[5] - SKIN
    cuts = [section(shape, low + (high - low) * i / (SAMPLES - 1)) for i in range(SAMPLES)] if high > low else []
    best = max(cuts, key=lambda cs: sum(abs(p2.area(c)) for c in cs), default=[])
    if best and max(len(c) for c in best) <= MAX_SEGMENTS and all(abs(u - v) <= 2.0 * TOLERANCE for u, v in zip(p2.bounds(best), box)):
        openings = [p2.outline(c, 4.0) for c in best]
        if all(_fits(c, openings) for cs in cuts if cs is not best for c in cs):
            return best
    return [p2.rectangle(box[1] - box[0], box[3] - box[2], 0.0, (box[0] + box[1]) / 2.0, (box[2] + box[3]) / 2.0)]


def _fits(contour: p2.Contour, openings: list[list[p2.Vec2]]) -> bool:
    """Vrai si le contour passe dans les ouvertures (polygones), à ``TOLERANCE`` près."""
    pts = p2.outline(contour, 15.0)
    pts = pts[::max(1, len(pts) // 120)]
    return all(any(p2.inside(o, p) or _gap(p, o) <= TOLERANCE for o in openings) for p in pts)


def _gap(point, pts: list[p2.Vec2]) -> float:
    best = math.inf
    for a, b in zip(pts, pts[1:] + pts[:1]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        u = max(0.0, min(1.0, ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / max(dx * dx + dy * dy, 1e-18)))
        best = min(best, math.hypot(a[0] + u * dx - point[0], a[1] + u * dy - point[1]))
    return best


def footprint(shapes: Iterable) -> list[CutoutFeature]:
    """Éléments de découpe laissant passer tous les corps donnés ; un contour englobé par un autre est inutile."""
    contours = [c for s in shapes for c in through_contours(s)]
    return [as_feature(c) for c, outer in zip(contours, p2.outermost(contours)) if outer]


def as_feature(contour: p2.Contour) -> CutoutFeature:
    """Cercle ou rectangle (congés compris) quand c'en est un : ses cotes restent modifiables dans le tableau."""
    x0, x1, y0, y1 = p2.bounds([contour])
    w, h = x1 - x0, y1 - y0
    arcs = [p2.arc_geometry(a, b, a[2])[2] for a, b in p2.edges(contour) if abs(a[2]) > p2.EPS]
    if p2.as_circle(contour) is None and len(contour) in (4, 8) and len(arcs) == len(contour) - 4:
        model = p2.rectangle(w, h, arcs[0] if arcs else 0.0, (x0 + x1) / 2.0, (y0 + y1) / 2.0)
        if len(model) == len(contour) and all(min(math.dist(v[:2], m[:2]) for m in model) < 1e-3 for v in contour):
            return CutoutFeature("rect", round((x0 + x1) / 2.0, 4), round((y0 + y1) / 2.0, 4), round(w, 4), round(h, 4),
                                 corner_radius=round(arcs[0], 4) if arcs else 0.0)
    return p2.to_features([contour])[0]
