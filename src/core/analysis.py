"""Analyses : masse et centre de gravité, collisions en deux passes, zones Keep-Out, pied à coulisse."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from itertools import combinations

from OCP.TopoDS import TopoDS_Shape

from . import geometry as geo
from . import transform as tf

COLLISION_TOLERANCE_MM3 = 1e-3


@dataclass
class Collision:
    a: str
    b: str
    volume: float
    kind: str  # "solid" (rouge) | "keepout" (orange) | "thread" (taraudage, informatif)
    label: str = ""


def keepout_shape(info) -> TopoDS_Shape | None:
    ko = info.keepout
    if ko is None:
        return None
    lo, hi = ko.min, ko.max
    size = (hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2])
    if min(size) <= 0:
        return None
    return geo.box(size[0], size[1], size[2], lo)


def _thread_engagement(doc, fastener, other) -> bool:
    """Vis engagée dans un taraudage coaxial : pas une collision."""
    info = doc.provider.info(fastener)
    if not info.is_fastener or info.hole is None:
        return False
    asm = doc.assembly
    W = asm.world(fastener.id)
    o = tf.apply_point(W, info.hole.origin)
    d = tf.normalize(tf.apply_vector(W, info.hole.direction))
    Wo = asm.world(other.id)
    for op in other.ops:
        if op.kind != "hole" or not op.thread:
            continue
        oo = tf.apply_point(Wo, op.origin)
        od = tf.normalize(tf.apply_vector(Wo, op.direction))
        if abs(abs(tf.dot(od, d)) - 1.0) > 1e-4:
            continue
        v = tf.sub(oo, o)
        perp = tf.sub(v, tf.scale(d, tf.dot(v, d)))
        if tf.norm(perp) < 0.05:
            return True
    return False


def find_collisions(doc, ids: list[str] | None = None, include_keepout: bool = True) -> list[Collision]:
    """Passe 1 : boîtes englobantes ; passe 2 : booléen exact ``BRepAlgoAPI_Common``."""
    asm = doc.assembly
    prov = doc.provider
    parts = [p for p in asm.parts() if asm.is_visible(p.id) and (ids is None or p.id in ids)]
    boxes = {p.id: prov.world_bounds(asm, p) for p in parts}
    shapes: dict[str, TopoDS_Shape] = {}

    def wshape(p):
        s = shapes.get(p.id)
        if s is None:
            s = prov.world_shape(asm, p)
            shapes[p.id] = s
        return s

    out: list[Collision] = []
    for a, b in combinations(parts, 2):
        if not geo.bounds_overlap(boxes[a.id], boxes[b.id], -1e-6):
            continue
        vol = geo.common_volume(wshape(a), wshape(b))
        if vol <= COLLISION_TOLERANCE_MM3:
            continue
        kind = "solid"
        if _thread_engagement(doc, a, b) or _thread_engagement(doc, b, a):
            kind = "thread"
        out.append(Collision(a.id, b.id, vol, kind, f"{a.name} ↔ {b.name}"))
    if include_keepout:
        for p in parts:
            ko = keepout_shape(prov.info(p))
            if ko is None:
                continue
            W = asm.world(p.id)
            ko_w = geo.moved(ko, W)
            ko_box = tf.transform_bounds(W, geo.bounds(ko, False))
            for q in parts:
                if q.id == p.id or not geo.bounds_overlap(ko_box, boxes[q.id], -1e-6):
                    continue
                vol = geo.common_volume(ko_w, wshape(q))
                if vol > COLLISION_TOLERANCE_MM3:
                    out.append(Collision(p.id, q.id, vol, "keepout", f"Zone Keep-Out de {p.name} ↔ {q.name}"))
    return out


@dataclass
class Measurement:
    distance: float
    point_a: tf.Vec
    point_b: tf.Vec
    delta: tf.Vec
    center_distance: float | None = None
    diameter_a: float | None = None
    diameter_b: float | None = None
    notes: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = [f"Distance minimale : {self.distance:.3f} mm",
               f"ΔX = {self.delta[0]:.3f}   ΔY = {self.delta[1]:.3f}   ΔZ = {self.delta[2]:.3f} mm"]
        if self.diameter_a:
            out.append(f"Diamètre A : Ø{self.diameter_a:.3f} mm")
        if self.diameter_b:
            out.append(f"Diamètre B : Ø{self.diameter_b:.3f} mm")
        if self.center_distance is not None:
            out.append(f"Entraxe : {self.center_distance:.3f} mm")
        return out + self.notes


def circle_of(shape) -> tuple[tf.Vec, float] | None:
    """Centre et rayon si l'entité est un cercle ou une face cylindrique."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Cylinder
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE

    from .occ import as_edge, as_face

    t = shape.ShapeType()
    if t == TopAbs_EDGE:
        c = BRepAdaptor_Curve(as_edge(shape))
        if c.GetType() == GeomAbs_Circle:
            circ = c.Circle()
            return geo.xyz(circ.Location()), circ.Radius()
    elif t == TopAbs_FACE:
        s = BRepAdaptor_Surface(as_face(shape))
        if s.GetType() == GeomAbs_Cylinder:
            info = geo.ShapeTopology(shape).face_info(0)
            return info.axis_origin or geo.xyz(s.Cylinder().Location()), s.Cylinder().Radius()
    return None


def measure(shape_a: TopoDS_Shape, shape_b: TopoDS_Shape) -> Measurement:
    d, pa, pb = geo.min_distance(shape_a, shape_b)
    m = Measurement(d, pa, pb, tf.sub(pb, pa))
    ca, cb = circle_of(shape_a), circle_of(shape_b)
    if ca:
        m.diameter_a = 2 * ca[1]
    if cb:
        m.diameter_b = 2 * cb[1]
    if ca and cb:
        m.center_distance = tf.distance(ca[0], cb[0])
        m.delta = tf.sub(cb[0], ca[0])
    return m


def format_mass(grams: float) -> str:
    if grams >= 1000:
        return f"{grams / 1000.0:.3f} kg"
    return f"{grams:.2f} g"


def angle_between(a: tf.Vec, b: tf.Vec) -> float:
    c = max(-1.0, min(1.0, tf.dot(tf.normalize(a), tf.normalize(b))))
    return math.degrees(math.acos(c))
