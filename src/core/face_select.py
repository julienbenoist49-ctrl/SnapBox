"""Sélection de faces par continuité (éditeur de composants) : à partir des faces choisies, ajoute les faces voisines dont la normale,
de part et d'autre de l'arête commune, ne tourne pas de plus d'un angle donné. 0° suit les raccords tangents (congés, perçages
lisses) ; 30° prend aussi un chanfrein léger ; 90° s'étend à tout un bloc. Sans Qt."""
from __future__ import annotations

import math
from collections import deque

from . import transform as tf


def _normal_at(face, point) -> tf.Vec | None:
    """Normale extérieure de ``face`` au point le plus proche de ``point``."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepLProp import BRepLProp_SLProps
    from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_REVERSED

    proj = GeomAPI_ProjectPointOnSurf(gp_Pnt(*point), BRep_Tool.Surface_s(face))
    if proj.NbPoints() == 0:
        return None
    u, v = proj.LowerDistanceParameters()
    props = BRepLProp_SLProps(BRepAdaptor_Surface(face), u, v, 1, 1e-7)
    if not props.IsNormalDefined():
        return None
    n = props.Normal()
    out = (n.X(), n.Y(), n.Z())
    if face.Orientation() == TopAbs_REVERSED:
        out = (-out[0], -out[1], -out[2])
    return out


def crease_angle(topo, f: int, g: int, edge: int, cache: dict | None = None) -> float:
    """Angle (degrés) entre les normales des faces ``f`` et ``g`` au milieu de leur arête commune ``edge``."""
    key = (min(f, g), max(f, g), edge)
    if cache is not None and key in cache:
        return cache[key]
    p = topo.edge_infos()[edge].midpoint
    a, b = _normal_at(topo.faces[f], p), _normal_at(topo.faces[g], p)
    angle = 180.0 if a is None or b is None else math.degrees(math.acos(max(-1.0, min(1.0, tf.dot(tf.normalize(a), tf.normalize(b))))))
    if cache is not None:
        cache[key] = angle
    return angle


def extend_smooth(topo, seeds, max_angle: float = 0.0, cache: dict | None = None, limit: int = 20000) -> set[int]:
    """Faces atteintes depuis ``seeds`` en ne franchissant que des arêtes dont le pli est au plus ``max_angle`` degrés (plus 1° de
    tolérance : un raccord tangent mesure rarement 0 exactement)."""
    out = set(seeds)
    queue = deque(out)
    infos = topo.face_infos()
    edge_faces: dict[int, list[int]] = {}
    for fi in infos:
        for e in fi.edges:
            edge_faces.setdefault(e, []).append(fi.index)
    while queue and len(out) < limit:
        f = queue.popleft()
        for e in infos[f].edges:
            for g in edge_faces.get(e, ()):
                if g in out or g == f:
                    continue
                if crease_angle(topo, f, g, e, cache) <= max_angle + 1.0:
                    out.add(g)
                    queue.append(g)
    return out
