"""Références des alignements en 2 clics : axe d'un trou ou d'un cylindre, plan d'un bord ou d'une face latérale.

Tout est exprimé dans le repère local de la pièce cliquée ; aucune dépendance à l'affichage.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import transform as tf
from .geometry import ShapeTopology


@dataclass
class Reference:
    """Axe (``kind="axis"``) ou plan (``kind="plane"``) désigné par un clic."""

    kind: str
    origin: tf.Vec
    normal: tf.Vec  # axe : sortant de la matière ; plan : normale extérieure
    label: str
    radius: float = 0.0
    segments: list[tuple[tf.Vec, tf.Vec]] = field(default_factory=list)  # à surligner

    def in_frame(self, m: tf.Mat) -> tuple[tf.Vec, tf.Vec]:
        return tf.apply_point(m, self.origin), tf.normalize(tf.apply_vector(m, self.normal))


def _segment_distance(p: tf.Vec, a: tf.Vec, b: tf.Vec) -> float:
    ab = tf.sub(b, a)
    l2 = tf.dot(ab, ab)
    t = 0.0 if l2 < 1e-18 else max(0.0, min(1.0, tf.dot(tf.sub(p, a), ab) / l2))
    return tf.distance(p, tf.add(a, tf.scale(ab, t)))


def _circle_segments(center: tf.Vec, axis: tf.Vec, radius: float, n: int = 48) -> list[tuple[tf.Vec, tf.Vec]]:
    import math

    x = tf.any_perpendicular(axis)
    y = tf.cross(axis, x)
    pts = [tf.add(center, tf.add(tf.scale(x, radius * math.cos(2 * math.pi * i / n)), tf.scale(y, radius * math.sin(2 * math.pi * i / n))))
           for i in range(n)]
    return [(pts[i], pts[(i + 1) % n]) for i in range(n)]


def axis_reference(topo: ShapeTopology, face_index: int, point: tf.Vec, tolerance: float) -> Reference | None:
    """Axe du trou ou du cylindre sous le pointeur.

    Sur une paroi cylindrique ou conique : son axe, pris à l'ouverture la plus proche du clic. Sur une face plane :
    le perçage dont le bord passe à moins de ``tolerance``, ou dont le pointeur est à l'intérieur.
    """
    infos = topo.face_infos()
    if not 0 <= face_index < len(infos):
        return None
    info = infos[face_index]
    edges = topo.edge_infos()
    best, best_d = None, None
    if info.kind in ("cylinder", "cone") and info.axis_dir is not None:
        for ei in info.edges:
            e = edges[ei]
            if e.kind != "circle" or e.center is None:
                continue
            d = tf.distance(e.center, point)
            if best_d is None or d < best_d:
                normal = _opening_normal(topo, ei, face_index, info, edges)
                best, best_d = Reference("axis", e.center, normal, f"Axe Ø{2 * e.radius:.2f}", e.radius,
                                         _circle_segments(e.center, normal, e.radius)), d
        if best is None and info.axis_origin is not None:
            best = Reference("axis", info.axis_origin, tf.normalize(info.axis_dir), f"Axe Ø{2 * info.radius:.2f}", info.radius)
        return best
    if info.kind != "plane":
        return None
    for ei in info.edges:
        e = edges[ei]
        if e.kind != "circle" or e.center is None:
            continue
        from_center = tf.distance(point, e.center)
        d = 0.0 if from_center <= e.radius else from_center - e.radius
        # un grand arrondi de coin ne doit pas capter toute la face : seul un cercle complet attire par l'intérieur
        if not e.full_circle:
            d = abs(from_center - e.radius)
        if d <= tolerance and (best_d is None or d < best_d):
            best, best_d = Reference("axis", e.center, info.normal, f"Axe Ø{2 * e.radius:.2f}", e.radius,
                                     _circle_segments(e.center, info.normal, e.radius)), d
    return best


def _opening_normal(topo: ShapeTopology, edge_index: int, face_index: int, info, edges) -> tf.Vec:
    """Direction de l'axe sortant de la pièce à cette extrémité du trou ou de l'arbre."""
    for fi in topo.faces_of_edge(edge_index):
        if fi != face_index:
            other = topo.face_info(fi)
            if other.kind == "plane" and other.normal is not None and abs(tf.dot(other.normal, info.axis_dir)) > 0.999:
                return other.normal
    # pas de face plane adjacente (chanfrein, fraisage) : on s'éloigne du milieu de la surface
    away = tf.dot(tf.sub(edges[edge_index].center, info.center), info.axis_dir)
    axis = tf.normalize(info.axis_dir)
    return axis if away >= 0.0 else tf.scale(axis, -1.0)


def plane_reference(topo: ShapeTopology, face_index: int, point: tf.Vec, tolerance: float) -> Reference | None:
    """Plan d'affleurement désigné : le bord rectiligne proche du clic, sinon la face plane elle-même.

    Cliquer près d'un bord désigne la face *latérale* qui s'y raccorde : c'est elle qui doit affleurer. Sur une face
    déjà latérale (plus petite que sa voisine, comme le chant d'une platine), c'est la face cliquée qui compte.
    """
    infos = topo.face_infos()
    if not 0 <= face_index < len(infos):
        return None
    info = infos[face_index]
    edges = topo.edge_infos()
    near, near_d = None, None
    for ei in info.edges:
        e = edges[ei]
        if e.kind != "line":
            continue
        d = _segment_distance(point, e.start, e.end)
        if d <= tolerance and (near_d is None or d < near_d):
            near, near_d = ei, d
    if near is not None:
        e = edges[near]
        neighbours = [topo.face_info(fi) for fi in topo.faces_of_edge(near) if fi != face_index]
        side = next((f for f in neighbours if f.kind == "plane" and f.normal is not None
                     and (info.kind != "plane" or abs(tf.dot(f.normal, info.normal)) < 0.999)), None)
        if side is None and info.kind == "plane":  # bord raccordé à une surface courbe : sortant dans le plan de la face
            out = tf.normalize(tf.cross(tf.sub(e.end, e.start), info.normal))
            if tf.dot(out, tf.sub(e.midpoint, info.center)) < 0:
                out = tf.scale(out, -1.0)
            return Reference("plane", e.midpoint, out, "Bord", segments=[(e.start, e.end)])
        if side is not None and (info.kind != "plane" or info.area >= 0.999 * side.area):
            return Reference("plane", e.midpoint, tf.normalize(side.normal), "Bord", segments=[(e.start, e.end)])
    if info.kind == "plane":
        outline = [(edges[ei].start, edges[ei].end) for ei in info.edges if edges[ei].kind == "line"]
        return Reference("plane", info.center, tf.normalize(info.normal), "Face", segments=outline)
    return None
