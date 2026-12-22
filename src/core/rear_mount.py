"""Montage « derrière la paroi » : rondelle, écrou, contre-écrou livrés dans le même modèle qu'une douille ou un voyant.

Le modèle maître coche ces sous-pièces (``SubBody.rear``). Dès que le composant est posé sur une paroi, l'épaisseur de celle-ci
est mesurée à l'endroit de la pose, et les sous-pièces sont plaquées contre sa face arrière, empilées dans leur ordre d'origine.
Rien n'est à saisir : c'est un état dérivé (``Part.body_shift``), recalculé à chaque résolution de l'assemblage, donc à jour si
la pièce change de paroi ou si l'épaisseur change. Pièce libre : les sous-pièces restent où le fichier STEP les a mises.
"""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from typing import Callable, Iterable

from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
from OCP.gp import gp_Lin

from . import bodies as bd
from . import geometry as geo
from . import transform as tf
from .assembly import Part
from .constraints import SupportRelation

REACH = 1.0e4  # portée d'une mesure d'épaisseur (mm)
TOUCH = 1.0e-2  # la face avant doit être là où la relation la situe


@dataclass(frozen=True)
class Seat:
    """Sous-pièce à placer, mesurée le long de la direction de pénétration (repère du composant)."""

    id: str
    seat: float  # cote de sa face d'appui, tournée vers la paroi
    back: float  # cote de sa face arrière, où s'appuie la suivante
    points: tuple[tf.Vec, ...]  # points de sa face d'appui, autour de l'axe
    lateral: tuple[float, float, float, float]  # encombrement en travers (umin, umax, vmin, vmax)


# ---------------------------------------------------------------------- sous-pièces
def seats(shape, bodies: list[bd.SubBody], ids: Iterable[str], direction: tf.Vec) -> list[Seat]:
    """Faces d'appui des sous-pièces ``ids``. La plus grande face plane tournée vers la paroi fait foi : le téton d'une
    rondelle épaulée entre dans le trou, c'est sa collerette qui porte. Sans face plane (rondelle éventail), l'encombrement."""
    d = tf.normalize(direction)
    u = tf.any_perpendicular(d)
    v = tf.cross(d, u)
    frame = tf.from_frame((0.0, 0.0, 0.0), u, d)
    out = []
    for body_id in ids:
        sub = bd.shape_of(shape, bodies, [body_id])
        b = geo.bounds(geo.moved(sub, tf.inverse(frame)), False)
        topo = geo.ShapeTopology(sub)
        planes = [f for f in topo.face_infos() if f.kind == "plane"]
        front = max((f for f in planes if tf.dot(f.normal, d) < -0.999), key=lambda f: f.area, default=None)
        rear = max((f for f in planes if tf.dot(f.normal, d) > 0.999), key=lambda f: f.area, default=None)
        if front is not None:
            seat, center = tf.dot(front.center, d), front.center
            face = topo.faces[front.index]
            spread = [tf.distance(p, center) for e in geo.iter_shapes(face, "edge") for p in geo._sample_edge(e)]
            outer = max(spread, default=0.0)
            inner = min(spread, default=0.0) if len(geo.unique_shapes(face, "wire")) > 1 else 0.0
        else:
            seat = b[2]
            center = tf.apply_point(frame, ((b[0] + b[3]) / 2.0, (b[1] + b[4]) / 2.0, b[2]))
            outer, inner = 0.45 * min(b[3] - b[0], b[4] - b[1]), 0.0
        back = tf.dot(rear.center, d) if rear is not None else b[5]
        if back <= seat + 1e-6:
            back = b[5]
        radii = (0.5 * (inner + outer), 0.92 * outer)
        points = tuple(tf.add(center, tf.add(tf.scale(u, r * math.cos(a)), tf.scale(v, r * math.sin(a))))
                       for r in radii for a in (2.0 * math.pi * (k + 0.5) / 8.0 for k in range(8)))
        out.append(Seat(body_id, seat, back, points, (b[0], b[3], b[1], b[4])))
    return out


def _above(a: Seat, b: Seat) -> bool:
    """Vrai si les deux sous-pièces se recouvrent vues dans l'axe : l'une s'appuie sur l'autre."""
    gap = 0.05
    (a0, a1, a2, a3), (b0, b1, b2, b3) = a.lateral, b.lateral
    return a0 < b1 - gap and b0 < a1 - gap and a2 < b3 - gap and b2 < a3 - gap


def stack(items: list[Seat], front: float, wall: Callable[[Seat], float | None],
          overlap: Callable[[str, str], bool] = lambda a, b: False) -> dict[str, float]:
    """Déplacement de chaque sous-pièce le long de la pénétration. ``front`` : cote de la face avant de la paroi ;
    ``wall`` : épaisseur de la paroi sous une sous-pièce. Les jeux du modèle sont refermés, un emboîtement est conservé."""
    placed: list[tuple[Seat, float]] = []
    out: dict[str, float] = {}
    for s in sorted(items, key=lambda s: (s.seat, s.back)):
        if s.back <= front + 1e-6:
            continue  # elle est du côté avant : composant posé à l'envers, on n'y touche pas
        under = [(p, at) for p, at in placed if _above(p, s)]
        if under:
            new = max(at + (p.back - p.seat if s.seat - p.seat < 1e-3 and overlap(p.id, s.id) else min(s.seat - p.seat, p.back - p.seat))
                      for p, at in under)
        else:
            thickness = wall(s)
            if thickness is None:
                continue  # épaisseur inconnue ici : elle reste comme modélisée
            new = front + thickness
        placed.append((s, new))
        out[s.id] = new - s.seat
    return out


# ---------------------------------------------------------------------- paroi
def ray_caster(shape) -> IntCurvesFace_ShapeIntersector:
    caster = IntCurvesFace_ShapeIntersector()
    caster.Load(shape, 1e-6)
    return caster


def thickness(caster: IntCurvesFace_ShapeIntersector, points: Iterable[tf.Vec], origin: tf.Vec, normal: tf.Vec) -> float | None:
    """Épaisseur de matière derrière une face plane, mesurée sous ``points`` ; la plus fréquente l'emporte (une nervure ou un
    retour de tôle effleuré par un seul point ne compte pas). ``None`` si aucun point n'est au-dessus de la matière."""
    n = tf.normalize(normal)
    d = tf.scale(n, -1.0)
    found: Counter = Counter()
    for p in points:
        on_plane = tf.sub(p, tf.scale(n, tf.dot(tf.sub(p, origin), n)))
        caster.Perform(gp_Lin(geo.pnt(on_plane), geo.gdir(d)), -TOUCH, REACH)
        if not caster.IsDone():
            continue
        hits = sorted(caster.WParameter(i) for i in range(1, caster.NbPnt() + 1))
        exits = [t for t in hits if t > TOUCH]
        if exits and hits[0] <= TOUCH:  # la face avant est bien là : le point n'est ni hors de la paroi, ni dans un trou
            found[round(exits[0], 4)] += 1
    return min(found, key=lambda t: (-found[t], t)) if found else None


# ---------------------------------------------------------------------- composant posé
def contact_plane(doc, part: Part) -> tuple[Part, tf.Vec, tf.Vec] | None:
    """``(paroi, origine, normale sortante)`` de la face sur laquelle le composant, ou le sous-assemblage qui le porte, est posé."""
    asm = doc.assembly
    for nid in (part.id, *asm.ancestors(part.id)):
        rel = asm.node(nid).constraint
        if rel is None:
            continue
        target = asm.nodes.get(rel.target)
        if not isinstance(target, Part) or target.id == part.id:
            return None
        if isinstance(rel, SupportRelation):
            return target, rel.plane_origin, rel.plane_normal
        return target, rel.target_origin, rel.target_normal
    return None


def shifts(doc, part: Part, ids: list[str]) -> dict[str, tf.Vec]:
    """Translation de chaque sous-pièce arrière dans le repère du composant ; vide s'il n'est posé sur aucune paroi."""
    contact = contact_plane(doc, part)
    if contact is None:
        return {}
    target, origin, normal = contact
    prov = doc.provider
    to_part = tf.mul(tf.inverse(doc.assembly.world(part.id)), doc.assembly.world(target.id))
    to_target = tf.inverse(to_part)
    d = tuple(round(v, 6) + 0.0 for v in tf.normalize(tf.apply_vector(to_part, tf.scale(normal, -1.0))))
    front = tf.dot(tf.apply_point(to_part, origin), d)
    items = prov.rear_seats(part, tuple(ids), d)

    def wall(s: Seat) -> float | None:
        return prov.wall_thickness(target, [tf.apply_point(to_target, p) for p in s.points], origin, normal)

    def overlap(a: str, b: str) -> bool:
        return prov.bodies_overlap(part, a, b)

    out = {}
    for body_id, move in stack(items, front, wall, overlap).items():
        vec = tuple(round(v, 5) + 0.0 for v in tf.scale(d, move))
        if any(vec):
            out[body_id] = vec
    return out
