"""Détection des connecteurs magnétiques (Mate Connectors) sur la géométrie B-Rep.

Candidats : ancres (Snap Anchors) des composants, centres de faces planes, centres de trous et
d'arcs, milieux d'arêtes rectilignes, sommets. Toutes les normales sont des normales extérieures
de la surface de contact ; l'aimantation plaque deux normales opposées.
"""
from __future__ import annotations

from dataclasses import dataclass

from . import transform as tf
from .component import Anchor
from .geometry import ShapeTopology

PRIORITY = {"anchor": 0, "circle_center": 1, "face_center": 2, "edge_mid": 3, "vertex": 4, "axis": 1}


@dataclass
class Connector:
    kind: str
    origin: tf.Vec
    normal: tf.Vec
    xdir: tf.Vec
    label: str = ""
    face: int | None = None
    edge: int | None = None
    radius: float = 0.0

    def frame(self) -> tf.Mat:
        return tf.from_frame(self.origin, self.xdir, self.normal)

    def transformed(self, m: tf.Mat) -> "Connector":
        return Connector(
            self.kind,
            tf.apply_point(m, self.origin),
            tf.normalize(tf.apply_vector(m, self.normal)),
            tf.normalize(tf.apply_vector(m, self.xdir)),
            self.label,
            self.face,
            self.edge,
            self.radius,
        )

    @property
    def priority(self) -> int:
        return PRIORITY.get(self.kind, 9)


def anchor_connectors(anchors: list[Anchor]) -> list[Connector]:
    return [Connector("anchor", a.origin, tf.normalize(a.normal), a.xdir, a.name) for a in anchors]


def face_connectors(topo: ShapeTopology, face_index: int) -> list[Connector]:
    """Connecteurs d'une face (dans le repère local de la pièce)."""
    infos = topo.face_infos()
    if face_index < 0 or face_index >= len(infos):
        return []
    info = infos[face_index]
    edges = topo.edge_infos()
    out: list[Connector] = []
    if info.kind == "plane":
        n, x = info.normal, info.xdir
        out.append(Connector("face_center", info.center, n, x, "Centre de face", face_index))
        seen_vertices = set()
        for ei in info.edges:
            e = edges[ei]
            if e.kind == "circle" and e.center is not None:
                out.append(Connector("circle_center", e.center, n, x, f"Centre Ø{2 * e.radius:.2f}", face_index, ei, e.radius))
            elif e.kind == "line":
                d = tf.normalize(tf.sub(e.end, e.start))
                out.append(Connector("edge_mid", e.midpoint, n, d, "Milieu d'arête", face_index, ei))
                for p in (e.start, e.end):
                    key = tuple(round(c, 6) for c in p)
                    if key not in seen_vertices:
                        seen_vertices.add(key)
                        out.append(Connector("vertex", p, n, x, "Sommet", face_index, ei))
            else:
                out.append(Connector("edge_mid", e.midpoint, n, x, "Milieu d'arête", face_index, ei))
    elif info.kind in ("cylinder", "cone") and info.axis_dir is not None:
        axis = info.axis_dir
        for ei in info.edges:
            e = edges[ei]
            if e.kind == "circle" and e.center is not None:
                normal = _outward_for_circle(topo, ei, face_index, axis)
                out.append(Connector("circle_center", e.center, normal, tf.any_perpendicular(normal),
                                     f"Axe Ø{2 * e.radius:.2f}", face_index, ei, e.radius))
        if info.axis_origin is not None:
            out.append(Connector("axis", info.axis_origin, axis, tf.any_perpendicular(axis), "Axe", face_index, radius=info.radius))
    else:
        for ei in info.edges:
            e = edges[ei]
            out.append(Connector("edge_mid", e.midpoint, (0.0, 0.0, 1.0), (1.0, 0.0, 0.0), "Milieu d'arête", face_index, ei))
    return out


def _outward_for_circle(topo: ShapeTopology, edge_index: int, face_index: int, axis: tf.Vec) -> tf.Vec:
    """Normale d'un cercle de trou : celle de la face plane adjacente (côté extérieur)."""
    for fi in topo.faces_of_edge(edge_index):
        if fi == face_index:
            continue
        info = topo.face_info(fi)
        if info.kind == "plane" and info.normal is not None:
            return info.normal
    return axis


def all_connectors(topo: ShapeTopology, anchors: list[Anchor] | None = None) -> list[Connector]:
    out = anchor_connectors(anchors or [])
    for i in range(len(topo.faces)):
        out.extend(face_connectors(topo, i))
    return out


def nearest(connectors: list[Connector], point: tf.Vec, max_distance: float | None = None) -> Connector | None:
    best, best_d = None, None
    for c in connectors:
        d = tf.distance(c.origin, point) + 1e-3 * c.priority
        if max_distance is not None and d > max_distance:
            continue
        if best_d is None or d < best_d:
            best, best_d = c, d
    return best
