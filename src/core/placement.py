"""Cotes de placement et centrage sur une paroi (sans Qt).

Un élément d'un sous-assemblage n'a pas de relation propre : c'est le groupe qui porte la pose sur la paroi
(``Document.lift_group_constraints``). Ses cotes aux bords sont pourtant utiles : elles sont calculées sur la même paroi,
dans une relation « virtuelle » jamais enregistrée, recentrée sur l'élément. Saisir une de ces cotes déplace l'élément
dans son groupe ; le bord de référence et le mode (centre / bord extérieur) choisis sont gardés sur l'élément
(``Node.dim_refs``).

Le centrage se fait sur la paroi support (la sienne ou celle de son groupe) ou sur une autre face plane choisie, axe par
axe : un élément posé ne quitte jamais sa paroi.
"""
from __future__ import annotations

import copy

from . import geometry as geo
from . import transform as tf
from .constraints import SupportRelation

#: réglages de cote gardés sur un élément de sous-assemblage
DIM_KEYS = ("ref_u", "ref_v", "mode_u", "mode_v")
#: une paroi « contient » un axe du monde quand son axe u ou v en est assez proche
AXIS_MATCH = 0.7


def carrier_support(asm, node_id: str) -> tuple[str, SupportRelation] | None:
    """(porteur, relation) de la pose sur paroi qui place le nœud : la sienne, sinon celle du sous-assemblage qui le
    contient. ``None`` si rien ne le pose sur une face (pièce libre, ou aimantée en 2 clics)."""
    rel = asm.node(node_id).constraint
    if isinstance(rel, SupportRelation):
        return (node_id, rel) if rel.target in asm.nodes else None
    if rel is not None:
        return None
    for anc in asm.ancestors(node_id):
        r = asm.node(anc).constraint
        if isinstance(r, SupportRelation) and r.target in asm.nodes:
            return anc, r
        if r is not None:
            return None
    return None


def placement_relation(doc, node_id: str) -> SupportRelation | None:
    """Relation qui donne les cotes aux bords du nœud : la sienne, ou une copie de celle de son sous-assemblage recentrée
    sur l'élément (``is_virtual`` dit lequel des deux)."""
    asm = doc.assembly
    if node_id not in asm.nodes:
        return None
    found = carrier_support(asm, node_id)
    if found is None:
        return None
    carrier, rel = found
    if carrier == node_id:
        return rel
    node = asm.node(node_id)
    bounds = doc.provider.node_world_bounds(asm, node_id)
    if not bounds:
        return None
    world = asm.world(node_id)
    seat = tf.mul(asm.world(carrier), rel.moving_frame())  # repère d'assise du groupe, dans le plan de la paroi
    o, z, x = tf.get_translation(seat), tf.axis_z(seat), tf.axis_x(seat)
    c = geo.bounds_center(bounds)
    c = tf.sub(c, tf.scale(z, tf.dot(tf.sub(c, o), z)))  # centre de l'élément ramené dans le plan d'assise
    to_node = tf.inverse(world)
    v = copy.deepcopy(rel)
    v.moving_origin = tf.apply_point(to_node, c)
    v.moving_normal = tf.normalize(tf.apply_vector(to_node, z))
    v.moving_xdir = tf.normalize(tf.apply_vector(to_node, x))
    for key, value in (node.dim_refs or {}).items():
        if key in DIM_KEYS and value in ("min", "max", "center", "edge"):
            setattr(v, key, value)
    if not v.update_from_world(world, asm.world(rel.target), lambda r: doc.node_extents(node, r)):
        return None
    return v


def is_virtual(doc, node_id: str) -> bool:
    found = carrier_support(doc.assembly, node_id) if node_id in doc.assembly.nodes else None
    return found is not None and found[0] != node_id


def support_face(doc, node_id: str) -> tuple | None:
    """Paroi support du nœud au format d'une face de référence : (pièce, origine, normale, axe x, bornes uv)."""
    rel = placement_relation(doc, node_id)
    if rel is None:
        return None
    return rel.target, rel.plane_origin, rel.plane_normal, rel.plane_u, tuple(rel.bounds)


def face_frame(asm, face: tuple) -> tuple[tf.Vec, tf.Vec, tf.Vec, tf.Vec]:
    """(centre, normale, axe u, axe v) d'une face de référence, dans le repère du monde."""
    pid, origin, normal, xdir, bounds = face
    W = asm.world(pid)
    o = tf.apply_point(W, origin)
    n = tf.normalize(tf.apply_vector(W, normal))
    u = tf.normalize(tf.apply_vector(W, xdir))
    v = tf.normalize(tf.cross(n, u))
    umin, umax, vmin, vmax = bounds
    center = tf.add(o, tf.add(tf.scale(u, (umin + umax) / 2.0), tf.scale(v, (vmin + vmax) / 2.0)))
    return center, n, u, v


def axis_letter(vec: tf.Vec) -> str:
    """Axe du monde le plus proche d'une direction : « X », « Y » ou « Z »."""
    k = max(range(3), key=lambda i: abs(vec[i]))
    return "XYZ"[k]


def face_axis_for(asm, face: tuple, letter: str) -> str | None:
    """Axe de la face (« u » ou « v ») qui porte l'axe du monde ``letter`` ; ``None`` si la face lui est perpendiculaire."""
    _c, _n, u, v = face_frame(asm, face)
    k = "XYZ".index(letter.upper())
    best = max((("u", abs(u[k])), ("v", abs(v[k]))), key=lambda p: p[1])
    return best[0] if best[1] >= AXIS_MATCH else None


def face_axis_names(asm, face: tuple) -> tuple[str, str]:
    """Noms des deux axes de la face pour les boutons (« X », « Y »…), distincts même sur une paroi en biais."""
    _c, _n, u, v = face_frame(asm, face)
    a, b = axis_letter(u), axis_letter(v)
    return (a, b) if a != b else (f"{a} (H)", f"{b} (V)")


def centering_translation(doc, node_id: str, center: tf.Vec, axes: list[tf.Vec]) -> tf.Vec:
    """Translation qui amène le centre du nœud sur ``center`` le long de ``axes``, sans le décoller de sa paroi.

    Lève ``ValueError`` si aucun des axes demandés n'est possible (paroi perpendiculaire)."""
    asm = doc.assembly
    b = doc.provider.node_world_bounds(asm, node_id)
    if not b:
        raise ValueError("pièce sans géométrie")
    c = geo.bounds_center(b)
    rel = placement_relation(doc, node_id)
    normal = tf.normalize(tf.apply_vector(asm.world(rel.target), rel.plane_normal)) if rel is not None else None

    def allowed(vec):
        return tf.sub(vec, tf.scale(normal, tf.dot(vec, normal))) if normal is not None else vec

    rows = []
    for A in axes:
        a = allowed(tf.normalize(A))
        if tf.norm(a) >= 0.2:  # au-delà, le centrage demanderait de traverser la paroi
            rows.append((a, tf.dot(tf.sub(center, c), A)))
    if not rows:
        raise ValueError("axe perpendiculaire à la paroi de la pièce")
    if len(rows) == 2:
        (a1, d1), (a2, d2) = rows
        g11, g12, g22 = tf.dot(a1, a1), tf.dot(a1, a2), tf.dot(a2, a2)
        det = g11 * g22 - g12 * g12
        if abs(det) > 1e-9:
            l1 = (d1 * g22 - d2 * g12) / det
            l2 = (d2 * g11 - d1 * g12) / det
            return tf.add(tf.scale(a1, l1), tf.scale(a2, l2))
        rows = rows[:1]
    a, d = rows[0]
    return tf.scale(a, d / tf.dot(a, a))
