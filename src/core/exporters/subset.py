"""Sous-ensemble d'un projet à exporter : pièces cochées et, pour un composant composé, sous-pièces cochées.

Tous les exporteurs travaillent sur un :class:`Document`. Plutôt que de leur apprendre à filtrer, on leur donne un document
réduit : mêmes groupes, mêmes positions, mêmes usinages, sans ce qui n'est pas coché.
"""
from __future__ import annotations

import copy
from typing import Iterable

from .. import bodies as bd
from ..assembly import Assembly, Group, Part, PartSource
from ..document import Document, GeometryProvider

#: pièce -> sous-corps retenus (feuilles) ; ``None`` = pièce entière
Keep = dict[str, "list[str] | None"]


def visible_keep(document, ids: Iterable[str] | None = None) -> Keep:
    """Ce que montre la vue 3D : pièces visibles (ou celles de ``ids``), sans leurs sous-corps masqués."""
    asm = document.assembly
    if ids is None:
        parts = [p for p in asm.parts() if asm.is_visible(p.id)]
    else:
        parts = [p for nid in asm.top_level(ids) for p in asm.parts_under(nid)]
    out: Keep = {}
    for p in parts:
        leaves = bd.leaves(document.provider.bodies(p))
        shown = [b.id for b in leaves if p.body_visibility.get(b.id, b.visible)]
        if leaves and not shown:
            continue
        out[p.id] = None if len(shown) == len(leaves) else shown
    return out


def _kept_leaves(document, part: Part, wanted: Iterable[str]) -> tuple[list, set[str]]:
    bodies = document.provider.bodies(part)
    return bodies, {b.id for i in wanted for b in bd.leaves(bodies, i)}


def restrict(document, keep: Keep, solid: bool = True) -> Document:
    """Document réduit à ``keep``, où tout est visible. ``solid`` : les sous-corps écartés sont retirés de la géométrie (exports CAO,
    maillages, plans) ; sinon ils sont seulement masqués, ce qui suffit à une image et réutilise les maillages existants."""
    source = document.assembly
    asm = Assembly(source.name)
    asm.metadata = dict(source.metadata)
    asm.embedded = source.embedded
    out = Document(document.library, document.settings)
    out.assembly = asm
    prov = out.provider = _shared(document.provider)
    prov.assembly = asm
    out.path = document.path

    def add(nid: str, parent: str | None) -> None:
        node = source.nodes[nid]
        if isinstance(node, Group):
            if any(p.id in keep for p in source.parts_under(nid)):
                asm.add(Group(node.id, node.name, None, node.local), parent)
                for c in node.children:
                    add(c, node.id)
            return
        if nid not in keep:
            return
        part = copy.copy(node)
        part.visible, part.constraint = True, None
        wanted = keep[nid]
        if wanted is None:
            if any(not part.body_visibility.get(b.id, b.visible) for b in bd.leaves(document.provider.bodies(node))):
                part.body_visibility = {b.id: True for b in bd.leaves(document.provider.bodies(node))}
        else:
            bodies, leaves = _kept_leaves(document, node, wanted)
            if not leaves:
                return
            if not solid:
                part.body_visibility = {b.id: b.id in leaves for b in bd.leaves(bodies)}
            elif len(leaves) < len(bd.leaves(bodies)):
                part = _reduced(document, prov, node, bodies, leaves)
            alone = next((b for b in bodies if {f.id for f in bd.leaves(bodies, b.id)} == leaves), None)
            if alone is not None:  # une seule sous-pièce : elle garde son nom dans le fichier exporté
                part.name = alone.name
        asm.add(part, parent)

    for nid in source.roots:
        add(nid, None)
    return out


def _shared(provider: GeometryProvider) -> GeometryProvider:
    """Même géométrie et mêmes caches : leurs clés décrivent le contenu, pas le document."""
    return copy.copy(provider)


def _reduced(document, provider: GeometryProvider, part: Part, bodies: list[bd.SubBody], leaves: set[str]) -> Part:
    """Pièce dont la géométrie, usinages compris, ne contient plus que ``leaves``."""
    prov = document.provider
    shape = prov.shape(part)
    on_result = [bd.SubBody(b.id, b.name, b.parent, b.kind, sorted(prov.body_faces(part, b.id)) if b.is_leaf else [], b.color, True)
                 for b in bodies]
    result, rest, fmap = bd.remove(shape, on_result, [b.id for b in bd.leaves(bodies) if b.id not in leaves])
    info = prov.info(part)
    body, colors = prov.display_colors(part, info)
    key = "sub_" + "_".join([part.geom_key(), *sorted(leaves)])
    provider._base[f"imp:{key}"] = result
    out = Part(part.id, part.name, None, part.local, source=PartSource("imported", shape_key=key), color_override=tuple(body),
               meta_overrides=dict(part.meta_overrides), bodies=rest)
    # l'apparence est figée telle qu'affichée : la pièce réduite n'a plus de définition dans la bibliothèque
    out.face_colors = {new: tuple(colors[old]) for old, new in fmap.items() if old in colors and tuple(colors[old]) != tuple(body)}
    out.material_override = info.material if info.material else ""
    return out
