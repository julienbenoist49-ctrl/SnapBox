"""Vue éclatée temporaire : décalages d'affichage selon les normales de montage (sans modifier le modèle)."""
from __future__ import annotations

from . import geometry as geo
from . import transform as tf
from .constraints import MateRelation, SupportRelation


def _depth(asm, node_id: str, cache: dict[str, int]) -> int:
    if node_id in cache:
        return cache[node_id]
    cache[node_id] = 0
    node = asm.nodes[node_id]
    chain = [node_id] + asm.ancestors(node_id)
    for nid in chain:
        rel = asm.nodes[nid].constraint
        if rel is not None and rel.target in asm.nodes:
            cache[node_id] = 1 + _depth(asm, rel.target, cache)
            break
    return cache[node_id]


def explosion_offsets(doc, factor: float) -> dict[str, tf.Vec]:
    """Retourne, pour chaque pièce, la translation monde à appliquer (facteur 0..1)."""
    asm = doc.assembly
    if factor <= 0:
        return {}
    b = doc.scene_bounds()
    if b is None:
        return {}
    size = max(geo.bounds_size(b)) or 1.0
    center = geo.bounds_center(b)
    step = 0.35 * size * factor
    cache: dict[str, int] = {}
    out: dict[str, tf.Vec] = {}
    for part in asm.parts():
        chain = [part.id] + asm.ancestors(part.id)
        direction = None
        for nid in chain:
            rel = asm.nodes[nid].constraint
            if rel is None or rel.target not in asm.nodes:
                continue
            tw = asm.world(rel.target)
            if isinstance(rel, SupportRelation):
                direction = tf.apply_vector(tw, rel.plane_normal)
            elif isinstance(rel, MateRelation):
                n = rel.target_normal if not rel.flip else tf.scale(rel.target_normal, -1.0)
                direction = tf.apply_vector(tw, n)
            break
        depth = _depth(asm, part.id, cache)
        if direction is None:
            pb = doc.provider.world_bounds(asm, part)
            c = geo.bounds_center(pb)
            radial = tf.sub(c, center)
            if tf.norm(radial) < 1e-6:
                continue
            out[part.id] = tf.scale(tf.normalize(radial), step * 0.5)
        else:
            out[part.id] = tf.scale(tf.normalize(direction), step * max(1, depth))
    return out
