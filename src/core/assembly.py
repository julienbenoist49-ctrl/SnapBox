"""Modèle d'assemblage : arbre de nœuds (pièces et sous-assemblages rigides), placements, usinages."""
from __future__ import annotations

import base64
import copy
import json
import uuid
import zlib
from dataclasses import dataclass, field
from typing import Any, Iterator

from . import transform as tf
from .constraints import Relation, relation_from_dict
from .fasteners import generator_key
from .machining import MachiningOp, ops_signature
from .bodies import SubBody
from .materials import RGBA, normalize_rgba


def new_id(prefix: str = "n") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _dim_refs(value) -> dict:
    """Réglages de cote d'un élément de sous-assemblage relus d'un projet (valeurs inconnues ignorées)."""
    if not isinstance(value, dict):
        return {}
    keys = {"ref_u": ("min", "max"), "ref_v": ("min", "max"), "mode_u": ("center", "edge"), "mode_v": ("center", "edge")}
    return {k: v for k, v in value.items() if k in keys and v in keys[k]}


@dataclass
class PartSource:
    kind: str = "library"  # "library" | "generated" | "imported"
    component_uuid: str = ""
    generator: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    shape_key: str = ""
    file_name: str = ""

    def base_key(self) -> str:
        if self.kind == "library":
            return f"lib:{self.component_uuid}"
        if self.kind == "generated":
            return generator_key(self.generator, self.params)
        return f"imp:{self.shape_key}"

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"kind": self.kind}
        if self.kind == "library":
            d["library_component_id"] = self.component_uuid
        elif self.kind == "generated":
            d["generator"] = self.generator
            d["params"] = self.params
        else:
            d["shape_key"] = self.shape_key
            d["file_name"] = self.file_name
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "PartSource":
        return cls(
            kind=d.get("kind", "library"),
            component_uuid=d.get("library_component_id", d.get("component_uuid", "")),
            generator=d.get("generator", ""),
            params=dict(d.get("params", {})),
            shape_key=d.get("shape_key", ""),
            file_name=d.get("file_name", ""),
        )


@dataclass
class Node:
    id: str
    name: str
    parent: str | None = None
    local: tf.Mat = field(default_factory=tf.identity)
    visible: bool = True
    constraint: Relation | None = None
    locked: bool = False  # figée (cadenas) : ni déplacement, ni décrochage, tant qu'elle n'est pas déverrouillée
    dim_refs: dict = field(default_factory=dict)  # élément de sous-assemblage : bord de référence et mode de ses cotes

    @property
    def is_group(self) -> bool:
        return False

    @property
    def is_part(self) -> bool:
        return False


@dataclass
class Group(Node):
    children: list[str] = field(default_factory=list)
    expanded: bool = True

    @property
    def is_group(self) -> bool:
        return True


@dataclass
class Part(Node):
    source: PartSource = field(default_factory=PartSource)
    color_override: RGBA | None = None
    material_override: str = ""
    meta_overrides: dict[str, str] = field(default_factory=dict)
    face_colors: dict[int, RGBA] = field(default_factory=dict)  # surcharges par face (index B-Rep de base)
    ops: list[MachiningOp] = field(default_factory=list)
    bodies: list[SubBody] = field(default_factory=list)  # arborescence d'un fichier importé (hors bibliothèque)
    body_visibility: dict[str, bool] = field(default_factory=dict)  # sous-corps affichés ou masqués dans cette instance
    block: bool = False  # figée en bloc : l'arborescence ne montre pas ses sous-corps
    no_auto_drill: bool = False  # l'utilisateur a supprimé sa découpe de pose : elle n'est plus refaite d'office
    #: sous-pièces plaquées derrière la paroi : translation de chacune dans le repère de la pièce. État dérivé, recalculé par
    #: ``Document.sync_rear_bodies`` ; enregistré pour que le processus d'export voie la même géométrie
    body_shift: dict[str, tf.Vec] = field(default_factory=dict)

    @property
    def is_part(self) -> bool:
        return True

    def base_key(self) -> str:
        """Géométrie avant usinage : la source, et la place de ses sous-pièces arrière s'il y en a."""
        base = self.source.base_key()
        if not self.body_shift:
            return base
        return base + "|shift:" + ";".join(f"{k}={v[0]:g},{v[1]:g},{v[2]:g}" for k, v in sorted(self.body_shift.items()))

    def geom_key(self) -> str:
        sig = ops_signature(self.ops)
        base = self.base_key()
        return f"{base}|ops:{sig}" if sig else base


class AssemblyError(RuntimeError):
    pass


class Assembly:
    def __init__(self, name: str = "Nouveau projet"):
        self.name = name
        self.nodes: dict[str, Node] = {}
        self.roots: list[str] = []
        self.embedded: dict[str, bytes] = {}  # géométries importées localement (BRep)
        self.metadata: dict[str, Any] = {}

    # ---------------------------------------------------------------- accès
    def __contains__(self, node_id: str) -> bool:
        return node_id in self.nodes

    def node(self, node_id: str) -> Node:
        try:
            return self.nodes[node_id]
        except KeyError as exc:
            raise AssemblyError(f"nœud inconnu : {node_id}") from exc

    def part(self, node_id: str) -> Part:
        n = self.node(node_id)
        if not isinstance(n, Part):
            raise AssemblyError(f"{node_id} n'est pas une pièce")
        return n

    def children_of(self, parent_id: str | None) -> list[str]:
        if parent_id is None:
            return self.roots
        n = self.nodes.get(parent_id)
        return n.children if isinstance(n, Group) else []

    def parts(self) -> Iterator[Part]:
        for nid in self.walk():
            n = self.nodes[nid]
            if isinstance(n, Part):
                yield n

    def walk(self, start: str | None = None) -> Iterator[str]:
        stack = list(reversed(self.children_of(start)))
        while stack:
            nid = stack.pop()
            yield nid
            stack.extend(reversed(self.children_of(nid)))

    def descendants(self, node_id: str) -> list[str]:
        return list(self.walk(node_id))

    def parts_under(self, node_id: str) -> list[Part]:
        n = self.node(node_id)
        if isinstance(n, Part):
            return [n]
        return [self.nodes[i] for i in self.walk(node_id) if isinstance(self.nodes[i], Part)]

    def ancestors(self, node_id: str) -> list[str]:
        out = []
        p = self.node(node_id).parent
        while p is not None:
            out.append(p)
            p = self.nodes[p].parent
        return out

    def is_visible(self, node_id: str) -> bool:
        n = self.node(node_id)
        if not n.visible:
            return False
        return all(self.nodes[a].visible for a in self.ancestors(node_id))

    # ---------------------------------------------------------------- placements
    def world(self, node_id: str) -> tf.Mat:
        n = self.node(node_id)
        m = n.local
        p = n.parent
        while p is not None:
            pn = self.nodes[p]
            m = tf.mul(pn.local, m)
            p = pn.parent
        return m

    def parent_world(self, node_id: str) -> tf.Mat:
        p = self.node(node_id).parent
        return self.world(p) if p is not None else tf.identity()

    def set_world(self, node_id: str, matrix: tf.Mat) -> None:
        n = self.node(node_id)
        n.local = tf.mul(tf.inverse(self.parent_world(node_id)), matrix)

    # ---------------------------------------------------------------- édition
    def add(self, node: Node, parent_id: str | None = None, index: int | None = None) -> Node:
        if node.id in self.nodes:
            raise AssemblyError(f"identifiant déjà utilisé : {node.id}")
        if parent_id is not None and not isinstance(self.nodes.get(parent_id), Group):
            raise AssemblyError("le parent doit être un sous-assemblage")
        node.parent = parent_id
        self.nodes[node.id] = node
        siblings = self.children_of(parent_id)
        siblings.insert(len(siblings) if index is None else index, node.id)
        return node

    def remove(self, node_id: str) -> list[str]:
        """Supprime un nœud et sa descendance ; libère les relations qui le visaient."""
        n = self.node(node_id)
        removed = [node_id] + self.descendants(node_id)
        siblings = self.children_of(n.parent)
        if node_id in siblings:
            siblings.remove(node_id)
        for rid in removed:
            self.nodes.pop(rid, None)
        released = []
        for n in self.nodes.values():
            if n.constraint is not None and n.constraint.target in removed:
                n.constraint = None
                released.append(n.id)
            if isinstance(n, Part):
                for op in n.ops:
                    if op.linked_instance in removed:
                        op.linked_instance = None
        return released

    def reparent(self, node_id: str, new_parent: str | None, index: int | None = None, keep_world: bool = True) -> None:
        n = self.node(node_id)
        if new_parent is not None:
            if new_parent == node_id or new_parent in self.descendants(node_id):
                raise AssemblyError("déplacement cyclique interdit")
            if not isinstance(self.nodes.get(new_parent), Group):
                raise AssemblyError("le parent doit être un sous-assemblage")
        world = self.world(node_id)
        self.children_of(n.parent).remove(node_id)
        n.parent = new_parent
        siblings = self.children_of(new_parent)
        siblings.insert(len(siblings) if index is None else index, node_id)
        if keep_world:
            self.set_world(node_id, world)

    def clone_subtree(self, node_id: str, parent_id: str | None = None, suffix: str = "") -> tuple[str, dict[str, str]]:
        """Duplique un nœud (et ses enfants) ; retourne (nouvel id racine, table ancien -> nouveau)."""
        id_map: dict[str, str] = {}

        def clone(nid: str, parent: str | None) -> str:
            src = self.nodes[nid]
            dst = copy.deepcopy(src)
            dst.id = new_id("g" if isinstance(src, Group) else "p")
            id_map[nid] = dst.id
            if suffix and nid == node_id:
                dst.name = src.name + suffix
            dst.locked = False  # une copie est faite pour être placée ailleurs
            if isinstance(dst, Group):
                kids = list(dst.children)
                dst.children = []
                self.add(dst, parent)
                for k in kids:
                    clone(k, dst.id)
            else:
                assert isinstance(dst, Part)
                dst.ops = [op.copy(new_id=True) for op in dst.ops]
                self.add(dst, parent)
            return dst.id

        root = clone(node_id, parent_id if parent_id is not None else self.nodes[node_id].parent)
        # relations internes au sous-arbre : on les redirige vers les copies
        for old, new in id_map.items():
            n = self.nodes[new]
            if n.constraint is not None and n.constraint.target in id_map:
                n.constraint.target = id_map[n.constraint.target]
            if isinstance(n, Part):
                for op in n.ops:
                    if op.linked_instance in id_map:
                        op.linked_instance = id_map[op.linked_instance]
        return root, id_map

    def is_frozen(self, node_id: str) -> bool:
        """Figée elle-même ou par un sous-assemblage figé qui la contient."""
        return any(self.nodes[i].locked for i in (node_id, *self.ancestors(node_id)) if i in self.nodes)

    def frozen_nodes(self) -> list[str]:
        return [i for i in self.nodes if self.is_frozen(i)]

    def frozen_in(self, ids) -> list[str]:
        """Nœuds figés qu'un déplacement d'un bloc de ``ids`` emporterait (eux, leurs ancêtres ou leurs enfants)."""
        out: list[str] = []
        for i in ids:
            if i not in self.nodes:
                continue
            for j in (i, *self.descendants(i)):
                if self.is_frozen(j) and j not in out:
                    out.append(j)
        return out

    def constrained_nodes(self) -> list[Node]:
        return [self.nodes[i] for i in self.walk() if self.nodes[i].constraint is not None]

    def dependents_of(self, node_id: str) -> list[str]:
        return [n.id for n in self.constrained_nodes() if n.constraint.target == node_id]

    def top_level(self, ids) -> list[str]:
        """Filtre une sélection : retire les nœuds dont un ancêtre est déjà sélectionné."""
        ids = [i for i in ids if i in self.nodes]
        chosen = set(ids)
        return [i for i in ids if not any(a in chosen for a in self.ancestors(i))]

    def rigid_root(self, node_id: str) -> str:
        """Sous-assemblage rigide le plus haut contenant le nœud (déplacé d'un bloc)."""
        anc = self.ancestors(node_id)
        return anc[-1] if anc else node_id

    def unique_name(self, base: str) -> str:
        names = {n.name for n in self.nodes.values()}
        if base not in names:
            return base
        i = 2
        while f"{base} ({i})" in names:
            i += 1
        return f"{base} ({i})"

    # ---------------------------------------------------------------- sérialisation
    def node_to_dict(self, node_id: str) -> dict[str, Any]:
        n = self.nodes[node_id]
        d: dict[str, Any] = {"id": n.id, "name": n.name, "transform": tf.to_list(n.local), "visible": n.visible}
        d["constraint"] = n.constraint.to_dict() if n.constraint is not None else None
        if n.locked:
            d["locked"] = True  # clé ignorée par les versions antérieures : le projet reste lisible (schema_version 1)
        if n.dim_refs:
            d["dim_refs"] = dict(n.dim_refs)  # idem : cotes d'un élément de sous-assemblage
        if isinstance(n, Group):
            d["type"] = "group"
            d["expanded"] = n.expanded
            d["children"] = [self.node_to_dict(c) for c in n.children]
        else:
            assert isinstance(n, Part)
            d["type"] = "part"
            d["source"] = n.source.to_dict()
            if n.color_override is not None:
                d["color_override"] = list(n.color_override)
            if n.material_override:
                d["material_override"] = n.material_override
            if n.meta_overrides:
                d["meta_overrides"] = dict(n.meta_overrides)
            if n.face_colors:
                d["face_colors"] = {str(k): list(v) for k, v in sorted(n.face_colors.items())}
            if n.bodies:
                d["bodies"] = [b.to_dict() for b in n.bodies]
            if n.body_visibility:
                d["body_visibility"] = dict(n.body_visibility)
            if n.block:
                d["block"] = True
            if n.no_auto_drill:
                d["no_auto_drill"] = True  # ignorée par les versions antérieures
            if n.body_shift:
                d["body_shift"] = {k: list(v) for k, v in n.body_shift.items()}  # idem
            d["machining"] = [op.to_dict() for op in n.ops]
        return d

    def to_dict(self, embedded: bool = True) -> dict[str, Any]:
        return {
            "name": self.name,
            "metadata": dict(self.metadata),
            "nodes": [self.node_to_dict(r) for r in self.roots],
            "embedded_shapes": {k: base64.b64encode(zlib.compress(v, 6)).decode("ascii") for k, v in self.embedded.items()} if embedded else {},
        }

    def _load_node(self, d: dict[str, Any], parent: str | None) -> None:
        local = tf.from_list(d.get("transform"))
        if d.get("type") == "group":
            g = Group(d["id"], d.get("name", "Sous-assemblage"), None, local, bool(d.get("visible", True)),
                      constraint=relation_from_dict(d.get("constraint")), children=[],
                      expanded=bool(d.get("expanded", True)), locked=bool(d.get("locked", False)),
                      dim_refs=_dim_refs(d.get("dim_refs")))
            self.add(g, parent)
            for c in d.get("children", []):
                self._load_node(c, g.id)
        else:
            color = d.get("color_override")
            p = Part(
                d["id"], d.get("name", "Pièce"), None, local, bool(d.get("visible", True)),
                source=PartSource.from_dict(d.get("source", {})),
                color_override=normalize_rgba(color) if color is not None else None,
                material_override=d.get("material_override", ""),
                meta_overrides=dict(d.get("meta_overrides", {})),
                face_colors={int(k): normalize_rgba(v) for k, v in (d.get("face_colors") or {}).items()},
                ops=[MachiningOp.from_dict(o) for o in d.get("machining", [])],
                bodies=[SubBody.from_dict(b) for b in d.get("bodies") or []],
                body_visibility={str(k): bool(v) for k, v in (d.get("body_visibility") or {}).items()},
                block=bool(d.get("block", False)),
                no_auto_drill=bool(d.get("no_auto_drill", False)),
                body_shift={str(k): tf.vec(v) for k, v in (d.get("body_shift") or {}).items()},
                constraint=relation_from_dict(d.get("constraint")),
                locked=bool(d.get("locked", False)),
                dim_refs=_dim_refs(d.get("dim_refs")),
            )
            self.add(p, parent)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Assembly":
        a = cls(data.get("name", "Projet"))
        a.metadata = dict(data.get("metadata", {}))
        for d in data.get("nodes", []):
            a._load_node(d, None)
        for k, v in (data.get("embedded_shapes") or {}).items():
            a.embedded[k] = zlib.decompress(base64.b64decode(v))
        return a

    def snapshot(self) -> str:
        """État complet (sans géométrie) pour l'historique Annuler/Rétablir."""
        return json.dumps(self.to_dict(embedded=False), sort_keys=True)

    def restore(self, snap: str) -> None:
        data = json.loads(snap)
        embedded = self.embedded
        fresh = Assembly.from_dict(data)
        self.name = fresh.name
        self.metadata = fresh.metadata
        self.nodes = fresh.nodes
        self.roots = fresh.roots
        self.embedded = embedded
