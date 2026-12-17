"""Pied à coulisse : désignation d'un point remarquable, d'une arête ou d'une face sous le pointeur, et mesure entre deux entités.

Sans Qt. La vue fournit la face touchée, le point d'impact dans le repère de la pièce, la tolérance d'accroche en mm (rayon
magnétique converti à la distance de la pièce) et la matrice monde de la pièce. Priorité : point (sommet, milieu d'arête, centre de
cercle ou de perçage) > arête > face, comme un pied à coulisse qui « accroche » d'abord les coins.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from . import transform as tf
from .connectors import face_connectors

POINT_LABELS = {"vertex": "Sommet", "edge_mid": "Milieu d'arête", "circle_center": "Centre"}
EDGE_SHARE = 0.6  # une arête accroche à 60 % du rayon d'un point : un coin reste un coin
PARALLEL = 1e-3  # sinus d'angle sous lequel deux droites ou deux plans sont parallèles


@dataclass
class Entity:
    """Entité désignée, en coordonnées monde."""

    kind: str  # "point" | "edge" | "face"
    label: str
    part_id: str
    part_name: str
    point: tf.Vec  # point désigné : le point lui-même, ou l'impact sur l'arête ou la face
    matrix: tuple = field(default_factory=tf.identity)
    face: int | None = None
    edge: int | None = None
    edge_kind: str = ""  # "line" | "circle" | "other"
    start: tf.Vec | None = None
    end: tf.Vec | None = None
    center: tf.Vec | None = None  # cercle ou arc ; centre de perçage pour un point
    radius: float = 0.0
    axis: tf.Vec | None = None
    length: float = 0.0
    face_kind: str = ""
    normal: tf.Vec | None = None  # face plane
    full_circle: bool = False

    @property
    def describe(self) -> str:
        return f"{self.label} — {self.part_name}"

    @property
    def direction(self) -> tf.Vec | None:
        if self.kind == "edge" and self.edge_kind == "line" and self.start is not None and self.end is not None:
            v = tf.sub(self.end, self.start)
            return tf.normalize(v) if tf.norm(v) > 1e-9 else None
        return None


@dataclass
class Result:
    distance: float
    point_a: tf.Vec
    point_b: tf.Vec
    delta: tf.Vec
    lines: list[str]
    label: str  # étiquette 3D
    key: str = "d"  # grandeur principale : d (distance), L (longueur), Ø ou R (cercle, arc)
    value: float | None = None  # sa valeur quand ce n'est pas ``distance`` (diamètre, rayon)
    has_delta: bool = True  # ΔX / ΔY / ΔZ ont un sens (pas pour un cercle)

    @property
    def segment(self) -> tuple[tf.Vec, tf.Vec]:
        return self.point_a, self.point_b


AXIS_NAMES = ("ΔX", "ΔY", "ΔZ")


def projections(a: tf.Vec, b: tf.Vec, eps: float = 1e-6) -> list[tuple[int, tuple[tf.Vec, tf.Vec]]]:
    """Lignes de projection de ``a`` à ``b`` : escalier selon X, puis Y, puis Z ; (indice d'axe, segment) par écart non nul."""
    out, p = [], tuple(a)
    for k in range(3):
        if abs(b[k] - p[k]) <= eps:
            continue
        q = tuple(b[k] if i == k else p[i] for i in range(3))
        out.append((k, (p, q)))
        p = q
    return out


def readout(res: Result) -> tuple[str, str, str]:
    """(étiquette 3D, bandeau d'une ligne, texte copié une valeur par ligne) : grandeur principale puis ΔX, ΔY, ΔZ.
    ΔX / ΔY / ΔZ ne sont plus dans l'étiquette principale : chacun s'écrit sur sa ligne de projection, dans la couleur de
    son axe (:func:`delta_labels`)."""
    v = res.distance if res.value is None else res.value
    deltas = list(zip(AXIS_NAMES, res.delta)) if res.has_delta else []
    head = f"{res.key} = " if res.key in ("d", "L") else f"{res.key} "
    banner = "   ".join([f"{head}{v:.2f}"] + [f"{k} = {x:.2f}" for k, x in deltas]) + " mm"
    copied = "\n".join([f"{head}{v:.3f} mm"] + [f"{k} = {x:.3f} mm" for k, x in deltas])
    return res.label, banner, copied


def delta_labels(res: Result | None) -> list[tuple[int, str]]:
    """Étiquettes ΔX / ΔY / ΔZ posées au milieu de leur ligne de projection (indice d'axe, texte) ; aucune quand la mesure
    est parallèle à un axe (l'écart unique est alors la grandeur principale)."""
    if res is None or not res.has_delta:
        return []
    deltas = [(k, x) for k, x in enumerate(res.delta) if abs(x) > 1e-6]
    return [(k, f"{AXIS_NAMES[k]} {x:.2f}") for k, x in deltas] if len(deltas) >= 2 else []


# ---------------------------------------------------------------- géométrie élémentaire
def _segment_distance(p: tf.Vec, a: tf.Vec, b: tf.Vec) -> float:
    ab = tf.sub(b, a)
    L2 = tf.dot(ab, ab)
    t = 0.0 if L2 < 1e-18 else max(0.0, min(1.0, tf.dot(tf.sub(p, a), ab) / L2))
    return tf.distance(p, tf.add(a, tf.scale(ab, t)))


def _circle_distance(p: tf.Vec, center: tf.Vec, axis: tf.Vec, radius: float) -> float:
    n = tf.normalize(axis)
    v = tf.sub(p, center)
    h = tf.dot(v, n)
    rho = tf.norm(tf.sub(v, tf.scale(n, h)))
    return math.hypot(h, rho - radius)


def _edge_distance(p: tf.Vec, e) -> float:
    if e.kind == "line":
        return _segment_distance(p, e.start, e.end)
    if e.kind == "circle" and e.center is not None and e.axis is not None:
        return _circle_distance(p, e.center, e.axis, e.radius)  # arc : le cercle complet suffit, l'impact est sur une face qu'il borde
    return min(_segment_distance(p, e.start, e.midpoint), _segment_distance(p, e.midpoint, e.end))


def _w(m, p) -> tf.Vec | None:
    return None if p is None else tf.apply_point(m, p)


def _wv(m, v) -> tf.Vec | None:
    return None if v is None else tf.normalize(tf.apply_vector(m, v))


# ---------------------------------------------------------------- désignation
def pick(topo, face_index: int, local: tf.Vec, tol: float, matrix, part_id: str, part_name: str) -> Entity | None:
    """Entité sous le pointeur : point remarquable à moins de ``tol`` mm, sinon arête de la face à moins de 60 % de ``tol``,
    sinon la face elle-même."""
    infos = topo.face_infos()
    if not 0 <= face_index < len(infos):
        return None
    info = infos[face_index]
    edges = topo.edge_infos()
    m = matrix
    best = None
    for c in face_connectors(topo, face_index):
        if c.kind not in POINT_LABELS:
            continue
        d = tf.distance(c.origin, local)
        if d <= tol and (best is None or d < best[0] - 1e-9 or (abs(d - best[0]) < 1e-9 and c.kind == "circle_center")):
            best = (d, c)
    if best is not None:
        c = best[1]
        label = f"Centre Ø{2 * c.radius:.2f}" if c.kind == "circle_center" else POINT_LABELS[c.kind]
        e = Entity("point", label, part_id, part_name, _w(m, c.origin), m, face=face_index, edge=c.edge)
        if c.kind == "circle_center":
            ei = edges[c.edge]
            e.center, e.radius, e.axis = e.point, ei.radius, _wv(m, ei.axis)
        return e
    near = None
    for ei in info.edges:
        ed = edges[ei]
        d = _edge_distance(local, ed)
        if d <= EDGE_SHARE * tol and (near is None or d < near[0]):
            near = (d, ed)
    if near is not None:
        ed = near[1]
        if ed.kind == "line":
            label = f"Arête droite {ed.length:.2f} mm"
        elif ed.kind == "circle":
            label = f"Cercle Ø{2 * ed.radius:.2f}" if ed.full_circle else f"Arc R{ed.radius:.2f}"
        else:
            label = f"Arête {ed.length:.2f} mm"
        return Entity("edge", label, part_id, part_name, _w(m, local), m, face=face_index, edge=ed.index, edge_kind=ed.kind,
                      start=_w(m, ed.start), end=_w(m, ed.end), center=_w(m, ed.center), radius=ed.radius, axis=_wv(m, ed.axis),
                      length=ed.length, full_circle=ed.full_circle)
    if info.kind == "plane":
        label = "Face plane"
    elif info.kind == "cylinder":
        label = f"Face cylindrique Ø{2 * info.radius:.2f}"
    else:
        label = "Face"
    e = Entity("face", label, part_id, part_name, _w(m, local), m, face=face_index, face_kind=info.kind, normal=_wv(m, info.normal),
               center=_w(m, info.axis_origin) if info.kind == "cylinder" else _w(m, info.center), radius=info.radius,
               axis=_wv(m, info.axis_dir))
    return e


def polyline(topo, e: Entity, n: int = 48) -> list[tuple[tf.Vec, tf.Vec]]:
    """Segments (monde) pour surligner l'arête désignée."""
    if e.kind != "edge" or e.edge is None:
        return []
    if e.edge_kind == "line":
        return [(e.start, e.end)]
    from OCP.BRepAdaptor import BRepAdaptor_Curve

    from .geometry import xyz

    c = BRepAdaptor_Curve(topo.edges[e.edge])
    f, l = c.FirstParameter(), c.LastParameter()
    pts = [tf.apply_point(e.matrix, xyz(c.Value(f + (l - f) * i / n))) for i in range(n + 1)]
    return list(zip(pts[:-1], pts[1:]))


def shape_of(topo, e: Entity):
    """Forme OCC en coordonnées monde (pour la distance minimale exacte)."""
    from . import geometry as geo

    if e.kind == "point":
        from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
        from OCP.gp import gp_Pnt

        return BRepBuilderAPI_MakeVertex(gp_Pnt(*e.point)).Vertex()
    if e.kind == "edge":
        return geo.moved(topo.edges[e.edge], e.matrix)
    return geo.moved(topo.faces[e.face], e.matrix)


# ---------------------------------------------------------------- mesures
def _fmt_delta(d: tf.Vec) -> str:
    return f"ΔX = {d[0]:.3f}   ΔY = {d[1]:.3f}   ΔZ = {d[2]:.3f} mm"


def single(e: Entity) -> Result | None:
    """Ce qu'une seule entité dit d'elle-même : longueur d'une arête, diamètre d'un cercle."""
    if e.kind != "edge":
        return None
    lines = [f"A : {e.describe}"]
    if e.edge_kind == "circle":
        lines.append(f"Diamètre : Ø{2 * e.radius:.3f} mm")
        if not e.full_circle:
            lines.append(f"Longueur de l'arc : {e.length:.3f} mm")
        label = f"Ø {2 * e.radius:.2f} mm" if e.full_circle else f"R {e.radius:.2f} mm"
        key, value = ("Ø", 2 * e.radius) if e.full_circle else ("R", e.radius)
    else:
        lines.append(f"Longueur : {e.length:.3f} mm")
        label = f"L = {e.length:.2f} mm"
        key, value = "L", None
    a, b = (e.start, e.end) if e.start is not None and e.end is not None else (e.point, e.point)
    delta = tf.sub(b, a)
    if e.edge_kind == "line":
        lines.append(_fmt_delta(delta))
    lines.append("Cliquez une seconde entité pour mesurer la distance.")
    return Result(e.length, a, b, delta, lines, label, key, value, e.edge_kind == "line")


def _anchor_point(e: Entity) -> tf.Vec | None:
    """Point qui représente l'entité pour un entraxe : centre d'un cercle ou d'un perçage, le point lui-même."""
    if e.kind == "point":
        return e.point
    if e.kind == "edge" and e.edge_kind == "circle":
        return e.center
    if e.kind == "face" and e.face_kind == "cylinder":
        return None
    return None


def between(a: Entity, b: Entity, min_distance=None) -> Result:
    """Distance entre deux entités. ``min_distance(a, b) -> (d, pa, pb)`` : distance minimale exacte (OCC), seulement pour ce qui
    n'est pas un point ; deux points se mesurent directement."""
    lines = [f"A : {a.describe}", f"B : {b.describe}"]
    pa, pb = _anchor_point(a), _anchor_point(b)
    if pa is not None and pb is not None:  # point à point, centre à centre
        d = tf.distance(pa, pb)
        delta = tf.sub(pb, pa)
        kind = "Entraxe" if (a.center is not None and b.center is not None) else "Distance"
        lines += [f"{kind} : {d:.3f} mm", _fmt_delta(delta)]
        return Result(d, pa, pb, delta, lines, f"d = {d:.2f} mm")
    d, qa, qb = min_distance(a, b)
    delta = tf.sub(qb, qa)
    main, label_d = d, d
    notes: list[str] = []
    # deux faces planes parallèles : distance normale (celle qu'on cherche entre deux parois, même décalées)
    if a.kind == b.kind == "face" and a.normal is not None and b.normal is not None:
        if tf.norm(tf.cross(a.normal, b.normal)) < PARALLEL:
            dn = tf.dot(tf.sub(b.point, a.point), a.normal)
            main = label_d = abs(dn)
            qa = a.point
            qb = tf.add(a.point, tf.scale(a.normal, dn))
            delta = tf.sub(qb, qa)
            lines.append(f"Distance normale (faces parallèles) : {abs(dn):.3f} mm")
            if abs(d - abs(dn)) > 1e-3:
                notes.append(f"Distance minimale : {d:.3f} mm")
        else:
            notes.append(f"Angle entre les faces : {_angle(a.normal, b.normal):.2f}°")
            lines.append(f"Distance minimale : {d:.3f} mm")
    elif a.direction is not None and b.direction is not None:
        da, db = a.direction, b.direction
        if tf.norm(tf.cross(da, db)) < PARALLEL:
            v = tf.sub(b.start, a.start)
            perp = tf.sub(v, tf.scale(da, tf.dot(v, da)))
            dp = tf.norm(perp)
            main = label_d = dp
            qa = a.point
            qb = tf.add(a.point, perp)
            delta = perp
            lines.append(f"Écart entre arêtes parallèles : {dp:.3f} mm")
            if abs(d - dp) > 1e-3:
                notes.append(f"Distance minimale : {d:.3f} mm")
        else:
            lines.append(f"Distance minimale : {d:.3f} mm")
            notes.append(f"Angle entre les arêtes : {_angle(da, db):.2f}°")
    else:
        lines.append(f"Distance minimale : {d:.3f} mm")
    lines.append(_fmt_delta(delta))
    for e, tag in ((a, "A"), (b, "B")):
        if e.radius > 0.0 and (e.edge_kind == "circle" or e.face_kind == "cylinder" or e.center is not None):
            lines.append(f"Diamètre {tag} : Ø{2 * e.radius:.3f} mm")
    return Result(main, qa, qb, delta, lines + notes, f"d = {label_d:.2f} mm")


def _angle(u: tf.Vec, v: tf.Vec) -> float:
    c = max(-1.0, min(1.0, abs(tf.dot(tf.normalize(u), tf.normalize(v)))))
    return math.degrees(math.acos(c))
