"""Sous-corps d'un composant composé : arborescence, noms, couleurs et visibilité des pièces d'un STEP fournisseur.

Un sous-corps désigne ses faces par leur index dans le B-Rep immuable (indexation déterministe). Seules les feuilles en
portent ; un nœud ``assembly`` ou ``part`` ne fait que regrouper. La visibilité appartient aussi aux feuilles : celle d'un
nœud se déduit de ses descendants.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from . import geometry as geo
from .materials import RGBA, normalize_rgba

KINDS = {"assembly": "Sous-ensemble", "part": "Pièce", "solid": "Solide", "surface": "Surface"}


@dataclass
class SubBody:
    id: str
    name: str
    parent: str | None = None
    kind: str = "solid"  # "assembly" | "part" (regroupements) | "solid" | "surface" (feuilles)
    faces: list[int] = field(default_factory=list)
    color: RGBA | None = None  # couleur d'origine du STEP
    visible: bool = True
    cutout: bool = False  # ce corps définit l'empreinte de découpe
    rear: bool = False  # rondelle, écrou… : se place contre la face arrière de la paroi (voir ``rear_mount``)

    @property
    def is_leaf(self) -> bool:
        return self.kind in ("solid", "surface")

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"id": self.id, "name": self.name, "kind": self.kind}
        if self.parent:
            d["parent"] = self.parent
        if self.faces:
            d["faces"] = pack_indices(self.faces)
        if self.color is not None:
            d["color"] = list(self.color)
        if not self.visible:
            d["visible"] = False
        if self.cutout:
            d["cutout"] = True
        if self.rear:
            d["rear"] = True  # clé ignorée par les versions antérieures
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "SubBody":
        color = d.get("color")
        return cls(str(d["id"]), str(d.get("name") or "Corps"), d.get("parent"), d.get("kind", "solid"),
                   unpack_indices(d.get("faces")), normalize_rgba(color) if color is not None else None,
                   bool(d.get("visible", True)), bool(d.get("cutout", False)), bool(d.get("rear", False)))


def pack_indices(values: Iterable[int]) -> str:
    """``[0, 1, 2, 7]`` -> ``"0-2,7"`` : un boîtier de mille faces reste lisible dans ``manifest.json``."""
    out: list[str] = []
    start = last = None
    for v in sorted(set(values)):
        if last is not None and v == last + 1:
            last = v
            continue
        if start is not None:
            out.append(f"{start}-{last}" if last > start else str(start))
        start = last = v
    if start is not None:
        out.append(f"{start}-{last}" if last > start else str(start))
    return ",".join(out)


def unpack_indices(text) -> list[int]:
    if not text:
        return []
    if isinstance(text, (list, tuple)):
        return [int(v) for v in text]
    out: list[int] = []
    for chunk in str(text).split(","):
        a, _sep, b = chunk.partition("-")
        out.extend(range(int(a), int(b or a) + 1))
    return out


# ---------------------------------------------------------------------- arborescence
def children(bodies: list[SubBody], parent: str | None) -> list[SubBody]:
    known = {b.id for b in bodies}
    return [b for b in bodies if b.parent == parent or (parent is None and b.parent not in known)]


def leaves(bodies: list[SubBody], body_id: str | None = None) -> list[SubBody]:
    """Feuilles sous ``body_id`` (lui compris) ; toutes les feuilles si ``None``."""
    if body_id is None:
        return [b for b in bodies if b.is_leaf]
    wanted, grew = {body_id}, True
    while grew:
        more = {b.id for b in bodies if b.parent in wanted} - wanted
        wanted |= more
        grew = bool(more)
    return [b for b in bodies if b.is_leaf and b.id in wanted]


def faces_of(bodies: list[SubBody], body_id: str) -> set[int]:
    return {f for b in leaves(bodies, body_id) for f in b.faces}


def body_of_face(bodies: list[SubBody], face: int) -> SubBody | None:
    return next((b for b in bodies if b.is_leaf and face in b.faces), None)


def hidden_faces(bodies: list[SubBody], overrides: dict[str, bool] | None = None) -> set[int]:
    """Faces non affichées ; ``overrides`` (par instance) l'emporte sur la visibilité du modèle maître."""
    overrides = overrides or {}
    return {f for b in bodies if b.is_leaf and not overrides.get(b.id, b.visible) for f in b.faces}


def is_composed(bodies: list[SubBody]) -> bool:
    """Vrai s'il y a quelque chose à déplier : au moins deux corps."""
    return len(leaves(bodies)) > 1


def from_shape(shape) -> list[SubBody]:
    """Arborescence déduite du B-Rep seul : anciens ``.scmp``, IGES et BREP n'ont ni noms ni hiérarchie."""
    fmap = geo.indexed_map(shape, "face")
    out: list[SubBody] = []
    taken: set[int] = set()
    for kind, what, label in (("solid", "solid", "Solide"), ("surface", "shell", "Surface")):
        for s in geo.unique_shapes(shape, what):
            faces = sorted({fmap.FindIndex(f) - 1 for f in geo.iter_shapes(s, "face")} - taken)
            if faces:
                taken |= set(faces)
                out.append(SubBody(f"b{len(out) + 1}", f"{label} {len(out) + 1}", None, kind, faces))
    rest = [i for i in range(fmap.Extent()) if i not in taken]
    if rest:
        out.append(SubBody(f"b{len(out) + 1}", "Faces isolées", None, "surface", rest))
    return out


# ---------------------------------------------------------------------- suppression
def remove(shape, bodies: list[SubBody], ids: Iterable[str]):
    """Retire des sous-corps de la géométrie. Retourne ``(forme, sous-corps, {ancienne face: nouvelle face})``.

    Les formes restantes sont celles d'origine (mêmes faces, mêmes positions), simplement regroupées sans les autres.
    """
    drop = {b.id for i in ids for b in leaves(bodies, i)}
    kept = [b for b in bodies if not b.is_leaf or b.id not in drop]
    if not leaves(kept):
        raise geo.GeometryError("impossible de supprimer tous les corps du composant")
    old = geo.indexed_map(shape, "face")
    gone = {f for b in bodies if b.id in drop for f in b.faces}
    parts, seen = [], set()
    for what in ("solid", "shell", "face"):
        for s in geo.unique_shapes(shape, what):
            faces = {old.FindIndex(f) - 1 for f in geo.iter_shapes(s, "face")}
            if faces <= seen or faces & gone:
                continue
            seen |= faces
            parts.append(s)
    result = parts[0] if len(parts) == 1 else geo.make_compound(parts)
    new = geo.indexed_map(result, "face")
    fmap = {}
    for i in range(old.Extent()):
        j = new.FindIndex(old.FindKey(i + 1))
        if j > 0:
            fmap[i] = j - 1
    out = [SubBody(b.id, b.name, b.parent, b.kind, sorted(fmap[f] for f in b.faces if f in fmap), b.color, b.visible, b.cutout, b.rear)
           for b in kept]
    while True:  # un regroupement vidé de ses corps disparaît aussi
        parents = {b.parent for b in out}
        empty = [b for b in out if not b.is_leaf and b.id not in parents]
        if not empty:
            return result, out, fmap
        out = [b for b in out if b not in empty]


def shape_of(shape, bodies: list[SubBody], ids: Iterable[str]):
    """Sous-forme réunissant les corps demandés (mesures, empreinte)."""
    wanted = {b.id for i in ids for b in leaves(bodies, i)}
    others = [b.id for b in leaves(bodies) if b.id not in wanted]
    return remove(shape, bodies, others)[0] if others else shape
