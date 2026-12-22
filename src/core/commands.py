"""Commandes du modèle (pattern Command) et historique Annuler/Rétablir (``CommandStack``).

Chaque commande modifie l'assemblage via ``apply(doc)`` ; la pile capture l'état avant/après
(instantané JSON léger, sans géométrie) ce qui rend chaque action réversible de façon fiable.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any, Sequence

from . import bodies as bd
from . import geometry as geo
from . import placement
from . import transform as tf
from .assembly import Assembly, Group, Node, Part, PartSource, new_id
from .constraints import MateRelation, SupportRelation, relation_from_dict
from .fasteners import generate
from .machining import MachiningOp, cutout_op, hole_op


class CommandError(RuntimeError):
    pass


class Command:
    label = "Modification"
    moves_frozen = False  # vrai seulement pour une commande qui garde les pièces figées à leur place (recalage)

    def apply(self, doc) -> None:  # pragma: no cover - interface
        raise NotImplementedError


class CommandStack:
    def __init__(self, doc, limit: int = 100):
        self.doc = doc
        self.limit = max(1, int(limit))
        self._undo: list[tuple[str, str, str]] = []
        self._redo: list[tuple[str, str, str]] = []
        self.last_command: Command | None = None  # dernière commande exécutée, tant que rien n'a été annulé

    def clear(self) -> None:
        self._undo.clear()
        self._redo.clear()
        self.last_command = None

    def execute(self, command: Command) -> bool:
        asm = self.doc.assembly
        before = asm.snapshot()
        guard = None
        if not getattr(command, "moves_frozen", False) and any(n.locked for n in asm.nodes.values()):
            guard = {nid: placement_key(asm, nid) for nid in asm.frozen_nodes()}
        try:
            command.apply(self.doc)
            self.doc.solve()
        except Exception:
            asm.restore(before)
            raise
        if guard:
            moved = frozen_moved(asm, guard)
            if moved:
                asm.restore(before)
                raise CommandError(f"« {asm.node(moved).name} » est figée : cliquez le cadenas (Figer, L) pour la libérer")
        after = asm.snapshot()
        if after == before:
            return False
        self._undo.append((command.label, before, after))
        del self._undo[:-self.limit]
        self._redo.clear()
        self.last_command = command
        self.doc.modified = True
        self.doc.notify("changed", command)
        return True

    def undo(self) -> bool:
        if not self._undo:
            return False
        self.last_command = None
        label, before, after = self._undo.pop()
        self.doc.assembly.restore(before)
        self.doc.sync_auto_drills()  # un modèle maître recompilé entre-temps : découpes de pose à jour
        self.doc.sync_rear_bodies()  # idem pour les sous-pièces derrière la paroi
        self._redo.append((label, before, after))
        self.doc.modified = True
        self.doc.notify("changed", None)
        return True

    def redo(self) -> bool:
        if not self._redo:
            return False
        self.last_command = None
        label, before, after = self._redo.pop()
        self.doc.assembly.restore(after)
        self.doc.sync_auto_drills()
        self.doc.sync_rear_bodies()
        self._undo.append((label, before, after))
        self.doc.modified = True
        self.doc.notify("changed", None)
        return True

    def rewrite(self, fn) -> None:
        """Applique ``fn(assemblage)`` à tous les états de l'historique : après le recalage d'un modèle maître, annuler ou
        rétablir ne fait pas sauter ses instances."""
        def conv(snap: str) -> str:
            a = Assembly.from_dict(json.loads(snap))
            fn(a)
            return a.snapshot()

        self._undo = [(label, conv(b), conv(a)) for label, b, a in self._undo]
        self._redo = [(label, conv(b), conv(a)) for label, b, a in self._redo]
        self.last_command = None

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    @property
    def undo_label(self) -> str:
        return self._undo[-1][0] if self._undo else ""

    @property
    def redo_label(self) -> str:
        return self._redo[-1][0] if self._redo else ""


# ====================================================================== pièces figées (cadenas)
def placement_key(asm, node_id: str) -> tuple:
    """Ce qui doit rester identique pour une pièce figée : sa relation (elle suit son support s'il bouge), ou sa position."""
    n = asm.node(node_id)
    rel = n.constraint
    if rel is not None and rel.target in asm.nodes:
        return ("rel", rel.target, json.dumps(rel.to_dict(), sort_keys=True))
    return ("world", tuple(round(v, 6) for v in asm.world(node_id)))


def frozen_moved(asm, guard: dict) -> str | None:
    """Première pièce figée que la commande a déplacée ou décrochée ; une pièce supprimée, ou dont le support a été supprimé,
    n'est pas un déplacement."""
    for nid, key in guard.items():
        if nid not in asm.nodes or (key[0] == "rel" and key[1] not in asm.nodes):
            continue
        if placement_key(asm, nid) != key:
            return nid
    return None


@dataclass
class SetLocked(Command):
    """Cadenas : figer la sélection en place, ou la libérer (avec le sous-assemblage qui la figeait)."""
    ids: list[str]
    locked: bool = True
    label: str = ""

    def __post_init__(self):
        self.label = self.label or ("Figer" if self.locked else "Déverrouiller")

    def apply(self, doc) -> None:
        asm = doc.assembly
        for nid in asm.top_level(self.ids):
            if self.locked:
                asm.node(nid).locked = True
            else:
                for j in (nid, *asm.ancestors(nid), *asm.descendants(nid)):
                    asm.node(j).locked = False


# ====================================================================== recalage d'un modèle maître
def _moved_point(m, p) -> tf.Vec:
    return tf.apply_point(m, p)


def _moved_dir(m, v) -> tf.Vec:
    return tf.normalize(tf.apply_vector(m, v))


def rebase_instances(asm, uid: str, m: tf.Mat) -> int:
    """Le modèle maître ``uid`` a été recalé (nouvelle géométrie = ``m`` · ancienne) : chaque instance reste exactement où
    elle est. Ce qui est exprimé dans le repère de la pièce suit ``m`` : repère d'accroche de sa relation, usinages, et repère
    de la face sur laquelle d'autres pièces sont posées ou aimantées. Retourne le nombre d'instances."""
    if tf.is_close(m, tf.identity()):
        return 0
    mi = tf.inverse(m)
    ids = {p.id for p in asm.parts() if p.source.kind == "library" and p.source.component_uuid == uid}
    worlds = {pid: asm.world(pid) for pid in ids}
    for pid in ids:
        part = asm.part(pid)
        rel = part.constraint
        if isinstance(rel, (SupportRelation, MateRelation)):
            rel.moving_origin = _moved_point(m, rel.moving_origin)
            rel.moving_normal = _moved_dir(m, rel.moving_normal)
            rel.moving_xdir = _moved_dir(m, rel.moving_xdir)
        for op in part.ops:
            op.origin = _moved_point(m, op.origin)
            op.direction = _moved_dir(m, op.direction)
            op.xdir = _moved_dir(m, op.xdir)
    for pid in ids:  # ancêtres d'abord inchangés : seule la matrice locale de l'instance compense
        asm.set_world(pid, tf.mul(worlds[pid], mi))
    for n in asm.nodes.values():
        rel = n.constraint
        if rel is None or rel.target not in ids:
            continue
        if isinstance(rel, SupportRelation):
            rel.plane_origin = _moved_point(m, rel.plane_origin)
            rel.plane_normal = _moved_dir(m, rel.plane_normal)
            rel.plane_u = _moved_dir(m, rel.plane_u)
        elif isinstance(rel, MateRelation):
            rel.target_origin = _moved_point(m, rel.target_origin)
            rel.target_normal = _moved_dir(m, rel.target_normal)
            rel.target_xdir = _moved_dir(m, rel.target_xdir)
    return len(ids)


# ====================================================================== utilitaires
def move_node_world(doc, node_id: str, new_world: tf.Mat) -> None:
    """Déplace un nœud ; une relation compatible est mise à jour, sinon la pièce est libérée."""
    asm = doc.assembly
    node = asm.node(node_id)
    rel = node.constraint
    if rel is not None:
        if rel.target in asm.nodes:
            ok = rel.update_from_world(new_world, asm.world(rel.target), lambda r: doc.node_extents(node, r))
            if not ok:
                node.constraint = None
        else:
            node.constraint = None
    asm.set_world(node_id, tf.orthonormalize(new_world))
    if rel is None:
        _keep_carrier_in_place(doc, node_id)


def _keep_carrier_in_place(doc, node_id: str) -> None:
    """Un élément déplacé dans son sous-assemblage change l'encombrement du groupe : la pose du groupe est relue à sa
    position actuelle, pour qu'une cote au bord extérieur ne le fasse pas sauter à la prochaine résolution."""
    asm = doc.assembly
    for anc in asm.ancestors(node_id):
        rel = asm.node(anc).constraint
        if rel is None:
            continue
        if isinstance(rel, SupportRelation) and rel.target in asm.nodes:
            group = asm.node(anc)
            rel.update_from_world(asm.world(anc), asm.world(rel.target), lambda r: doc.node_extents(group, r))
        return


def make_library_part(doc, uid: str, world: tf.Mat | None = None, name: str | None = None) -> Part:
    d = doc.library.definition(uid) if doc.library is not None else None
    if d is None:
        raise CommandError("Composant introuvable dans la bibliothèque active.")
    part = Part(new_id("p"), doc.assembly.unique_name(name or d.name), source=PartSource("library", component_uuid=uid))
    part.local = world or tf.identity()
    return part


def make_generated_part(doc, generator: str, params: dict[str, Any], world: tf.Mat | None = None, name: str | None = None) -> Part:
    g = generate(generator, params)
    short = name or g.name.split(" – ")[0]
    part = Part(new_id("p"), doc.assembly.unique_name(short), source=PartSource("generated", generator=generator, params=dict(params)))
    part.local = world or tf.identity()
    return part


# ====================================================================== insertion / suppression
@dataclass
class AddNode(Command):
    node: Node
    parent: str | None = None
    label: str = "Ajouter"

    def apply(self, doc) -> None:
        doc.assembly.add(self.node, self.parent)


@dataclass
class InsertLibraryComponent(Command):
    uid: str
    world: tf.Mat = field(default_factory=tf.identity)
    parent: str | None = None
    created_id: str = ""
    label: str = "Insérer un composant"
    relation: dict | None = None  # dépôt Snap & Slide : posé d'emblée sur son support (une seule étape d'annulation)

    def apply(self, doc) -> None:
        part = make_library_part(doc, self.uid, None)
        doc.assembly.add(part, self.parent)
        doc.assembly.set_world(part.id, self.world)
        rel = relation_from_dict(self.relation)
        if rel is not None and rel.target in doc.assembly.nodes:
            part.constraint = rel
            if not rel.update_from_world(self.world, doc.assembly.world(rel.target), lambda r: doc.node_extents(part, r)):
                part.constraint = None
        self.created_id = part.id


@dataclass
class InsertGenerated(Command):
    generator: str
    params: dict[str, Any]
    world: tf.Mat = field(default_factory=tf.identity)
    parent: str | None = None
    name: str | None = None
    created_id: str = ""
    label: str = "Insérer une pièce générée"

    def apply(self, doc) -> None:
        part = make_generated_part(doc, self.generator, self.params, None, self.name)
        doc.assembly.add(part, self.parent)
        doc.assembly.set_world(part.id, self.world)
        self.created_id = part.id


@dataclass
class InsertPlacedParts(Command):
    """Pièces créées et posées d'un coup (gabarit de platine, implantation d'une liste) : une seule annulation.
    ``items`` : dictionnaires de :func:`~.layout_tools.item` (source, générateur ou composant, repère monde, relation)."""

    items: list[dict]
    label: str = "Implantation"
    created: list[str] = field(default_factory=list)

    def apply(self, doc) -> None:
        asm = doc.assembly
        self.created = []
        for it in self.items:
            if it["source"] == "library":
                part = make_library_part(doc, it["uid"], None, it.get("name"))
            else:
                part = make_generated_part(doc, it["generator"], it["params"], None, it.get("name"))
            asm.add(part)
            asm.set_world(part.id, it["world"])
            rel = relation_from_dict(it.get("relation"))
            if rel is not None and rel.target in asm.nodes:
                part.constraint = rel
                if not rel.update_from_world(it["world"], asm.world(rel.target), lambda r, p=part: doc.node_extents(p, r)):
                    part.constraint = None
            self.created.append(part.id)
        if not self.created:
            raise CommandError("Rien à poser.")


@dataclass
class InsertImported(Command):
    key: str
    data: bytes
    name: str
    world: tf.Mat = field(default_factory=tf.identity)
    file_name: str = ""
    color: tuple | None = None
    face_colors: dict[int, tuple] = field(default_factory=dict)
    bodies: list = field(default_factory=list)
    created_id: str = ""
    label: str = "Importer une pièce"

    def apply(self, doc) -> None:
        doc.assembly.embedded[self.key] = self.data
        part = Part(new_id("p"), doc.assembly.unique_name(self.name),
                    source=PartSource("imported", shape_key=self.key, file_name=self.file_name))
        part.color_override = self.color
        part.face_colors = {f: tuple(c) for f, c in self.face_colors.items() if c != self.color}
        part.bodies = list(self.bodies)
        doc.assembly.add(part, None)
        doc.assembly.set_world(part.id, self.world)
        self.created_id = part.id


@dataclass
class DeleteNodes(Command):
    ids: list[str]
    label: str = "Supprimer"

    def apply(self, doc) -> None:
        for nid in doc.assembly.top_level(self.ids):
            if nid in doc.assembly.nodes:
                doc.assembly.remove(nid)


# ====================================================================== propriétés
@dataclass
class Rename(Command):
    node_id: str
    name: str
    label: str = "Renommer"

    def apply(self, doc) -> None:
        if not self.name.strip():
            raise CommandError("Nom vide")
        doc.assembly.node(self.node_id).name = self.name.strip()


@dataclass
class SetVisible(Command):
    ids: list[str]
    visible: bool
    label: str = "Afficher/Masquer"

    def apply(self, doc) -> None:
        for nid in self.ids:
            doc.assembly.node(nid).visible = self.visible


@dataclass
class SetBodiesVisible(Command):
    """Affiche ou masque des sous-corps dans une seule instance ; le modèle maître n'est pas modifié."""

    part_id: str
    body_ids: list[str]
    visible: bool
    label: str = "Afficher/Masquer un sous-corps"

    def apply(self, doc) -> None:
        part = doc.assembly.part(self.part_id)
        bodies = doc.provider.bodies(part)
        for body in (b for i in self.body_ids for b in bd.leaves(bodies, i)):
            if body.visible == self.visible:
                part.body_visibility.pop(body.id, None)
            else:
                part.body_visibility[body.id] = self.visible


@dataclass
class SetBlock(Command):
    """Réunit un composant composé en un seul bloc dans l'arborescence, ou rouvre ses sous-corps (sans rapport avec le
    cadenas *Figer*, qui verrouille la position : :class:`SetLocked`)."""

    ids: list[str]
    block: bool
    label: str = "Réunir en un bloc"

    def apply(self, doc) -> None:
        for p in _parts_of(doc, self.ids):
            p.block = self.block


@dataclass
class SetColor(Command):
    ids: list[str]
    rgba: tuple | None
    label: str = "Couleur"

    def apply(self, doc) -> None:
        for p in _parts_of(doc, self.ids):
            p.color_override = tuple(self.rgba) if self.rgba is not None else None


@dataclass
class SetMaterial(Command):
    ids: list[str]
    material: str
    label: str = "Matériau"

    def apply(self, doc) -> None:
        for p in _parts_of(doc, self.ids):
            p.material_override = self.material
            p.color_override = None


@dataclass
class SetMeta(Command):
    node_id: str
    key: str
    value: str
    label: str = "Métadonnée"

    def apply(self, doc) -> None:
        p = doc.assembly.part(self.node_id)
        if self.value == "" and self.key in p.meta_overrides:
            del p.meta_overrides[self.key]
        else:
            p.meta_overrides[self.key] = self.value


@dataclass
class ResetOverrides(Command):
    ids: list[str]
    label: str = "Réinitialiser les surcharges"

    def apply(self, doc) -> None:
        for p in _parts_of(doc, self.ids):
            p.color_override = None
            p.material_override = ""
            p.meta_overrides = {}


@dataclass
class ChangeParams(Command):
    part_id: str
    params: dict[str, Any]
    label: str = "Paramètres"

    def apply(self, doc) -> None:
        p = doc.assembly.part(self.part_id)
        if p.source.kind != "generated":
            raise CommandError("Pièce non paramétrique")
        old_name = generate(p.source.generator, p.source.params).name.split(" – ")[0]
        p.source.params = {**p.source.params, **self.params}
        new_name = generate(p.source.generator, p.source.params).name.split(" – ")[0]
        if p.name.startswith(old_name):
            p.name = doc.assembly.unique_name(new_name)
        refresh_supports(doc, p.id)


def refresh_supports(doc, target_id: str) -> None:
    """Après une modification paramétrique d'une pièce support (épaisseur, dimensions d'une platine), recale le
    plan d'appui et les bords de référence des pièces posées dessus : les cotes aux bords restent valables."""
    asm = doc.assembly
    planes = [f for f in doc.provider.topology(asm.part(target_id)).face_infos() if f.kind == "plane"]
    for node in asm.nodes.values():
        rel = node.constraint
        if not isinstance(rel, SupportRelation) or rel.target != target_id:
            continue
        same = [f for f in planes if tf.dot(f.normal, rel.plane_normal) > 1.0 - 1e-6]
        if not same:
            continue

        def offset(f, rel=rel):
            return abs(tf.dot(tf.sub(f.center, rel.plane_origin), rel.plane_normal))

        best = min(same, key=lambda f: (round(offset(f), 6), -f.area))
        rel.plane_origin = tuple(best.center)
        if best.xdir and best.uv_bounds:
            u0, u1, v0, v1 = best.uv_bounds
            d = tf.dot(tf.normalize(best.xdir), rel.plane_u)
            if d > 0.999:
                rel.bounds = (u0, u1, v0, v1)
            elif d < -0.999:
                rel.bounds = (-u1, -u0, -v1, -v0)


def _parts_of(doc, ids) -> list[Part]:
    out: list[Part] = []
    for nid in ids:
        if nid in doc.assembly.nodes:
            out.extend(doc.assembly.parts_under(nid))
    return out


# ====================================================================== placement
@dataclass
class SetWorld(Command):
    matrices: dict[str, tf.Mat]
    label: str = "Déplacer"

    def apply(self, doc) -> None:
        for nid, m in self.matrices.items():
            move_node_world(doc, nid, m)


def moved_block(asm, ids) -> set[str]:
    """Tous les nœuds qui bougent d'un bloc avec ``ids`` (descendance des sous-assemblages incluse)."""
    out: set[str] = set()
    for nid in asm.top_level(ids):
        out.add(nid)
        out.update(asm.descendants(nid))
    return out


@dataclass
class MoveBy(Command):
    """Déplace un bloc rigide : pièces, sous-assemblages ou sélection multiple gardent leurs positions relatives."""

    ids: list[str]
    delta: tf.Mat
    label: str = "Déplacer"

    def apply(self, doc) -> None:
        asm = doc.assembly
        block = moved_block(asm, self.ids)
        worlds = {nid: tf.mul(self.delta, asm.world(nid)) for nid in asm.top_level(self.ids)}
        for nid, world in worlds.items():
            rel = asm.node(nid).constraint
            if rel is not None and rel.target in block:
                # la pièce support se déplace aussi : la relation reste valable telle quelle
                asm.set_world(nid, tf.orthonormalize(world))
            else:
                move_node_world(doc, nid, world)


@dataclass
class SetPlacement(Command):
    node_id: str
    position: tf.Vec
    rotation: tf.Vec  # degrés (rx, ry, rz)
    label: str = "Placement"

    def apply(self, doc) -> None:
        move_node_world(doc, self.node_id, tf.from_euler_xyz(*self.rotation, self.position))


# ====================================================================== sous-assemblages
@dataclass
class GroupNodes(Command):
    ids: list[str]
    name: str = "Sous-assemblage"
    group_id: str = ""
    label: str = "Grouper"

    def apply(self, doc) -> None:
        asm = doc.assembly
        ids = asm.top_level(self.ids)
        if not ids:
            raise CommandError("Sélection vide")
        parent = asm.node(ids[0]).parent
        siblings = asm.children_of(parent)
        index = min((siblings.index(i) for i in ids if i in siblings), default=None)
        b = geo.bounds_union(filter(None, (doc.provider.node_world_bounds(asm, i) for i in ids)))
        center = geo.bounds_center(b) if b else (0.0, 0.0, 0.0)
        g = Group(self.group_id or new_id("g"), asm.unique_name(self.name))
        asm.add(g, parent, index)
        asm.set_world(g.id, tf.translation(center[0], center[1], b[2] if b else 0.0))
        for nid in ids:
            asm.reparent(nid, g.id, keep_world=True)
        self.group_id = g.id


@dataclass
class Ungroup(Command):
    group_id: str
    label: str = "Dissocier"

    def apply(self, doc) -> None:
        asm = doc.assembly
        g = asm.node(self.group_id)
        if not isinstance(g, Group):
            raise CommandError("Ce n'est pas un sous-assemblage")
        parent = g.parent
        index = asm.children_of(parent).index(g.id)
        for k, child in enumerate(list(g.children)):
            asm.reparent(child, parent, index + k, keep_world=True)
        # une relation portée par le groupe est perdue (démontage)
        asm.remove(g.id)


@dataclass
class Reparent(Command):
    """Glisser-déposer dans l'arborescence : déplace des nœuds dans un sous-assemblage (position conservée)."""

    ids: list[str]
    parent: str | None
    label: str = "Réorganiser"

    def apply(self, doc) -> None:
        asm = doc.assembly
        if self.parent is not None and not isinstance(asm.node(self.parent), Group):
            raise CommandError("La destination n'est pas un sous-assemblage")
        for nid in asm.top_level(self.ids):
            if nid == self.parent or (self.parent is not None and nid in asm.ancestors(self.parent)):
                raise CommandError("Impossible de placer un sous-assemblage dans lui-même")
            asm.reparent(nid, self.parent, keep_world=True)


# ====================================================================== relations
@dataclass
class Detach(Command):
    ids: list[str]
    label: str = "Libérer / Démonter"

    def apply(self, doc) -> None:
        for nid in self.ids:
            doc.assembly.node(nid).constraint = None


def _best_reference(rel: SupportRelation, ext) -> None:
    """Choisit pour chaque axe le bord de référence le plus proche."""
    for axis in ("u", "v"):
        candidates = []
        for ref in ("min", "max"):
            probe = SupportRelation.from_dict(rel.to_dict())
            probe.set_reference(axis, ref=ref, ext=ext)
            candidates.append((round(abs(probe.du if axis == "u" else probe.dv), 6), 0 if ref == "min" else 1, ref))
        rel.set_reference(axis, ref=min(candidates)[2], ext=ext)


@dataclass
class MateNodes(Command):
    """Aimantation en 2 clics : repère mobile -> repère cible (plaquage), avec pose sur face plane."""

    moving_id: str
    moving_frame: tuple  # (origine, normale, x) dans le repère du nœud mobile
    target_id: str
    target_frame: tuple  # (origine, normale, x) dans le repère de la pièce cible
    flip: bool = False
    angle: float = 0.0
    offset: float = 0.0
    support: tuple | None = None  # (origine, normale, u, bornes) de la face plane cible
    dim_mode: str = "center"
    label: str = "Aimanter"

    def apply(self, doc) -> None:
        asm = doc.assembly
        if self.moving_id == self.target_id:
            raise CommandError("Impossible d'aimanter une pièce sur elle-même")
        if doc.would_cycle(self.moving_id, self.target_id):
            raise CommandError("Relation circulaire : la cible dépend déjà de la pièce mobile")
        moving = asm.node(self.moving_id)
        mo, mn, mx = (tf.vec(v) for v in self.moving_frame)
        to, tn, tx = (tf.vec(v) for v in self.target_frame)
        mate = MateRelation(self.target_id, to, tf.normalize(tn), tf.normalize(tx), mo, tf.normalize(mn), tf.normalize(mx),
                            self.flip, self.angle, self.offset)
        target_world = asm.world(self.target_id)
        world = mate.world(target_world)
        relation = mate
        if self.support is not None:
            po, pn, pu, bounds = self.support
            rel = SupportRelation(self.target_id, tf.vec(po), tf.normalize(pn), tf.normalize(pu), tuple(bounds), mo,
                                  tf.normalize(mn), tf.normalize(mx), mode_u=self.dim_mode, mode_v=self.dim_mode, flip=self.flip)
            if rel.update_from_world(world, target_world, lambda r: doc.node_extents(moving, r)):
                _best_reference(rel, doc.node_extents(moving, rel))
                relation = rel
        moving.constraint = relation
        asm.set_world(self.moving_id, world)


@dataclass
class SlidePlace(Command):
    """Fin d'un glissement Snap & Slide : nouvelle pose (paroi, rail DIN, baie), ou pièce libre si elle a été décrochée.
    Une seule annulation, quelle que soit la longueur du geste."""

    node_id: str
    world: tf.Mat
    relation: dict | None = None
    label: str = "Glisser"

    def apply(self, doc) -> None:
        asm = doc.assembly
        node = asm.node(self.node_id)
        rel = relation_from_dict(self.relation)
        if rel is not None:
            if rel.target == self.node_id or rel.target not in asm.nodes:
                raise CommandError("Support introuvable")
            if doc.would_cycle(self.node_id, rel.target):
                raise CommandError("Relation circulaire : le support dépend déjà de la pièce déplacée")
            # cotes recalculées sur l'encombrement exact : position enregistrée = position affichée
            if not rel.update_from_world(self.world, asm.world(rel.target), lambda r: doc.node_extents(node, r)):
                rel = None
        node.constraint = rel
        asm.set_world(self.node_id, tf.orthonormalize(self.world))


@dataclass
class SetRelation(Command):
    node_id: str
    changes: dict[str, Any]
    label: str = "Modifier la relation"

    def apply(self, doc) -> None:
        node = doc.assembly.node(self.node_id)
        rel = node.constraint
        if rel is None:
            raise CommandError("Aucune relation sur cette pièce")
        for key, value in self.changes.items():
            if not hasattr(rel, key):
                raise CommandError(f"paramètre inconnu : {key}")
            setattr(rel, key, value)


@dataclass
class SetEdgeReference(Command):
    node_id: str
    axis: str  # "u" | "v"
    ref: str | None = None
    mode: str | None = None
    label: str = "Référence de cote"

    def apply(self, doc) -> None:
        node = doc.assembly.node(self.node_id)
        rel = node.constraint
        if not isinstance(rel, SupportRelation):
            raise CommandError("La pièce n'est pas posée sur une face")
        rel.set_reference(self.axis, self.ref, self.mode, doc.node_extents(node, rel))


@dataclass
class SetVirtualDims(Command):
    """Cotes d'un élément de sous-assemblage, dont la pose sur la paroi est portée par le groupe : saisir une cote
    déplace l'élément dans son groupe ; bord de référence et mode sont gardés sur l'élément (``Node.dim_refs``).
    Sur une pièce qui a sa propre relation de pose, se comporte comme la saisie habituelle."""

    node_id: str
    changes: dict
    label: str = "Cote au bord"

    def apply(self, doc) -> None:
        asm = doc.assembly
        node = asm.node(self.node_id)
        refs = {k: v for k, v in self.changes.items() if k in placement.DIM_KEYS}
        dims = {k: float(v) for k, v in self.changes.items() if k in ("du", "dv")}
        rel = node.constraint
        if isinstance(rel, SupportRelation):
            for axis in ("u", "v"):
                ref, mode = refs.get(f"ref_{axis}"), refs.get(f"mode_{axis}")
                if ref or mode:
                    rel.set_reference(axis, ref, mode, doc.node_extents(node, rel))
            for key, value in dims.items():
                setattr(rel, key, value)
            return
        if placement.placement_relation(doc, self.node_id) is None:
            raise CommandError("L'élément n'est posé sur aucune paroi (ni lui, ni son sous-assemblage)")
        if refs:
            node.dim_refs = {**node.dim_refs, **refs}
        if dims:
            v = placement.placement_relation(doc, self.node_id)
            for key, value in dims.items():
                setattr(v, key, value)
            move_node_world(doc, self.node_id, v.world(asm.world(v.target), lambda r: doc.node_extents(node, r)))


@dataclass
class CenterOnSupport(Command):
    node_id: str
    axes: str = "uv"
    label: str = "Centrer sur la paroi"

    def apply(self, doc) -> None:
        node = doc.assembly.node(self.node_id)
        rel = node.constraint
        if not isinstance(rel, SupportRelation):
            v = placement.placement_relation(doc, self.node_id) if rel is None else None
            if v is None:
                raise CommandError("La pièce n'est pas posée sur une face")
            umin, umax, vmin, vmax = v.bounds  # élément de sous-assemblage : centré sur la paroi de son groupe
            changes = {}
            if "u" in self.axes:
                changes.update(ref_u="min", mode_u="center", du=(umax - umin) / 2.0)
            if "v" in self.axes:
                changes.update(ref_v="min", mode_v="center", dv=(vmax - vmin) / 2.0)
            SetVirtualDims(self.node_id, changes).apply(doc)
            return
        umin, umax, vmin, vmax = rel.bounds
        if "u" in self.axes:
            rel.ref_u, rel.mode_u, rel.du = "min", "center", (umax - umin) / 2.0
        if "v" in self.axes:
            rel.ref_v, rel.mode_v, rel.dv = "min", "center", (vmax - vmin) / 2.0


@dataclass
class CenterOnFace(Command):
    """Centre la sélection sur une autre paroi (face plane d'une pièce), axe par axe : chaque élément reste sur sa propre
    paroi ; un axe perpendiculaire à celle-ci est ignoré."""

    ids: list[str]
    axes: str  # « u », « v » ou « uv » : axes de la face de référence
    face: tuple  # (pièce, origine, normale, axe x, (umin, umax, vmin, vmax)) dans le repère de la pièce
    label: str = "Centrer sur la paroi de référence"

    def apply(self, doc) -> None:
        asm = doc.assembly
        pid = self.face[0]
        if pid not in asm.nodes:
            raise CommandError("La paroi de référence n'existe plus : choisissez-en une autre")
        center, _n, u, v = placement.face_frame(asm, tuple(self.face))
        axes = [u if a == "u" else v for a in self.axes]
        ids = asm.top_level(self.ids)
        if not ids:
            raise CommandError("Sélection vide")
        for nid in ids:
            if nid == pid or pid in asm.descendants(nid):
                raise CommandError("La paroi de référence appartient à la pièce à centrer : choisissez la face d'une autre pièce")
            try:
                t = placement.centering_translation(doc, nid, center, axes)
            except ValueError:
                raise CommandError("Centrage impossible sur cet axe : la pièce quitterait sa paroi") from None
            move_node_world(doc, nid, tf.mul(tf.translation(*t), asm.world(nid)))


# ====================================================================== alignements mécaniques en 2 clics
def _rotation_between(a: tf.Vec, b: tf.Vec, center: tf.Vec) -> tf.Mat:
    """Plus petite rotation amenant la direction ``a`` sur ``b`` autour de ``center``."""
    a, b = tf.normalize(a), tf.normalize(b)
    d = max(-1.0, min(1.0, tf.dot(a, b)))
    if d > 1.0 - 1e-12:
        return tf.identity()
    axis = tf.any_perpendicular(a) if d < -1.0 + 1e-12 else tf.normalize(tf.cross(a, b))
    return tf.rotation(axis, math.degrees(math.acos(d)), center)


def _check_alignment(doc, moving_id: str, target_id: str) -> None:
    asm = doc.assembly
    if target_id == moving_id or target_id in asm.descendants(moving_id):
        raise CommandError("Choisissez la référence sur une autre pièce que celle à déplacer")
    for nid in doc.dependents_closure([moving_id]):
        if target_id == nid or target_id in asm.descendants(nid):
            raise CommandError("La référence est aimantée sur la pièce à déplacer : elle la suivrait. "
                               "Inversez les deux clics ou libérez-la d'abord.")


@dataclass
class AlignAxes(Command):
    """Trou sur trou (coaxialité) : l'axe de la pièce mobile vient sur l'axe de la cible, sans la déplacer plus que
    nécessaire (rotation minimale, position le long de l'axe conservée sauf plaquage face contre face)."""

    moving_id: str
    moving_axis: tuple  # (origine, normale extérieure) dans le repère du nœud mobile
    target_id: str
    target_axis: tuple  # (origine, normale extérieure) dans le repère de la pièce cible
    invert: bool = False
    face_to_face: bool = False
    offset: float = 0.0
    label: str = "Aligner trou sur trou"

    def apply(self, doc) -> None:
        asm = doc.assembly
        _check_alignment(doc, self.moving_id, self.target_id)
        node = asm.node(self.moving_id)
        mo, mn = tf.vec(self.moving_axis[0]), tf.normalize(self.moving_axis[1])
        to, tn = tf.vec(self.target_axis[0]), tf.normalize(self.target_axis[1])
        W, TW = asm.world(node.id), asm.world(self.target_id)
        o_m, d_m = tf.apply_point(W, mo), tf.normalize(tf.apply_vector(W, mn))
        o_t, d_t = tf.apply_point(TW, to), tf.normalize(tf.apply_vector(TW, tn))
        same = False if self.face_to_face else tf.dot(d_m, d_t) >= 0.0  # sens le plus proche de la pose actuelle
        if self.invert:
            same = not same
        turned = tf.mul(_rotation_between(d_m, d_t if same else tf.scale(d_t, -1.0), o_m), W)
        axial = self.offset if self.face_to_face else tf.dot(tf.sub(o_m, o_t), d_t) + self.offset
        goal = tf.add(o_t, tf.scale(d_t, axial))
        world = tf.mul(tf.translation(*tf.sub(goal, o_m)), turned)
        rel = MateRelation(self.target_id, to, tn, tf.any_perpendicular(tn), mo, mn, tf.any_perpendicular(mn),
                           flip=same, label="Coaxialité")
        if not rel.update_from_world(world, TW):
            raise CommandError("Alignement des axes impossible")
        node.constraint = rel
        asm.set_world(node.id, world)


@dataclass
class AlignPlanes(Command):
    """Bord sur bord (coplanarité / affleurement) : la face ou le bord mobile vient au niveau de la référence."""

    moving_id: str
    moving_plane: tuple  # (point, normale) dans le repère du nœud mobile
    target_id: str
    target_plane: tuple  # (point, normale) dans le repère de la pièce cible
    offset: float = 0.0  # mm, positif vers l'extérieur de la référence
    normal_world: tf.Vec = (0.0, 0.0, 0.0)  # résultat : direction de l'alignement
    rotated: bool = False  # résultat : la pièce a dû être redressée
    label: str = "Aligner bord sur bord"

    def apply(self, doc) -> None:
        asm = doc.assembly
        _check_alignment(doc, self.moving_id, self.target_id)
        W, TW = asm.world(self.moving_id), asm.world(self.target_id)
        p_m = tf.apply_point(W, self.moving_plane[0])
        n_m = tf.normalize(tf.apply_vector(W, self.moving_plane[1]))
        p_t = tf.apply_point(TW, self.target_plane[0])
        n_t = tf.normalize(tf.apply_vector(TW, self.target_plane[1]))
        self.normal_world = n_t
        world = W
        self.rotated = abs(tf.dot(n_m, n_t)) < 1.0 - 1e-9
        if self.rotated:
            world = tf.mul(_rotation_between(n_m, n_t if tf.dot(n_m, n_t) >= 0 else tf.scale(n_t, -1.0), p_m), world)
        shift = tf.dot(tf.sub(p_t, p_m), n_t) + self.offset
        world = tf.mul(tf.translation(*tf.scale(n_t, shift)), world)
        move_node_world(doc, self.moving_id, world)


# ====================================================================== usinage
@dataclass
class AddOps(Command):
    """Ajoute plusieurs opérations (répétition de perçages) en une seule étape d'historique."""

    part_id: str
    ops: list[MachiningOp]
    label: str = "Usinage"

    def apply(self, doc) -> None:
        part = doc.assembly.part(self.part_id)
        before = set(doc.provider.machining_errors(part))
        part.ops.extend(op.copy() for op in self.ops)
        _refuse_failed_machining(doc, part, before)


def _refuse_failed_machining(doc, part: Part, before: set[str]) -> None:
    """Un usinage que le moteur géométrique refuse n'entre pas dans l'historique (état restauré par la pile)."""
    new = [e for e in doc.provider.machining_errors(part) if e not in before]
    if new:
        doc.provider.invalidate(part.geom_key())  # un échec n'est pas mémorisé : la même opération reste retentable
        raise CommandError("Usinage impossible : " + " ; ".join(new))


@dataclass
class AddOp(Command):
    part_id: str
    op: MachiningOp
    label: str = "Perçage"

    def apply(self, doc) -> None:
        part = doc.assembly.part(self.part_id)
        before = set(doc.provider.machining_errors(part))
        part.ops.append(self.op.copy())
        _refuse_failed_machining(doc, part, before)


@dataclass
class RemoveOp(Command):
    part_id: str
    op_id: str
    label: str = "Supprimer l'usinage"

    def apply(self, doc) -> None:
        asm = doc.assembly
        p = asm.part(self.part_id)
        for op in p.ops:
            if op.id == self.op_id and op.auto and isinstance(asm.nodes.get(op.linked_instance), Part):
                asm.part(op.linked_instance).no_auto_drill = True  # sinon la découpe de pose reviendrait aussitôt
        p.ops = [op for op in p.ops if op.id != self.op_id]


@dataclass
class UpdateOp(Command):
    part_id: str
    op_id: str
    changes: dict[str, Any]
    label: str = "Modifier l'usinage"

    def apply(self, doc) -> None:
        p = doc.assembly.part(self.part_id)
        before = set(doc.provider.machining_errors(p))
        for i, op in enumerate(p.ops):
            if op.id == self.op_id:
                d = op.to_dict()
                d.update(self.changes)
                p.ops[i] = MachiningOp.from_dict(d)
                _refuse_failed_machining(doc, p, before)
                return
        raise CommandError("Opération introuvable")


def support_of(doc, node_id: str) -> str | None:
    """Pièce sur laquelle le nœud est posé : la sienne, ou celle du sous-assemblage qui le porte."""
    asm = doc.assembly
    for nid in (node_id, *asm.ancestors(node_id)):
        rel = asm.node(nid).constraint
        if rel is not None:
            return rel.target if isinstance(asm.nodes.get(rel.target), Part) else None
    return None


@dataclass
class DrillFootprint(Command):
    """Découpe d'empreinte associative du composant dans sa paroi support."""

    component_id: str
    support_id: str | None = None
    clearance: float = 0.2
    label: str = "Percer l'empreinte"

    def apply(self, doc) -> None:
        asm = doc.assembly
        comp = asm.part(self.component_id)
        info = doc.provider.info(comp)
        if info.cutout is None or not info.cutout.features:
            raise CommandError(f"« {info.name} » ne définit pas de contour d'empreinte.")
        support_id = self.support_id or support_of(doc, comp.id)
        if not support_id:
            raise CommandError("Aucune paroi support : aimantez d'abord le composant sur une face.")
        support = asm.part(support_id)
        frame = tf.chain(tf.inverse(asm.world(support.id)), asm.world(comp.id), info.cutout.frame())
        op = cutout_op(tf.get_translation(frame), tf.axis_z(frame), tf.axis_x(frame), info.cutout.features,
                       self.clearance, linked_instance=comp.id, label=f"Empreinte {comp.name}")
        op.auto = info.cutout.auto  # modèle « percé à la pose » : la découpe redevient automatique
        comp.no_auto_drill = False
        support.ops = [o for o in support.ops if o.linked_instance != comp.id]
        support.ops.append(op)


@dataclass
class DrillFastenerHoles(Command):
    """Perçage automatique associé à une vis : passage (ISO 273) et/ou taraudage dans les pièces traversées."""

    fastener_id: str
    mode: str = "clearance"  # "clearance" | "tap"
    fit: str = "medium"
    counterbore: bool = False
    label: str = "Percer pour la vis"

    def apply(self, doc) -> None:
        asm = doc.assembly
        f = asm.part(self.fastener_id)
        info = doc.provider.info(f)
        hole = info.hole
        if hole is None:
            raise CommandError("Cette pièce n'est pas un élément de visserie.")
        length = hole.length if hole.length > 0 else 0.0
        if length <= 0:
            raise CommandError("Cet élément ne traverse pas de pièce (pas de tige).")
        W = asm.world(f.id)
        origin = tf.apply_point(W, hole.origin)
        direction = tf.normalize(tf.apply_vector(W, hole.direction))
        seg_b = geo.bounds_union([
            (*[min(a, b) for a, b in zip(origin, tf.add(origin, tf.scale(direction, length)))],
             *[max(a, b) for a, b in zip(origin, tf.add(origin, tf.scale(direction, length)))])
        ])
        hits = []
        for p in asm.parts():
            if p.id == f.id or not asm.is_visible(p.id):
                continue
            pinfo = doc.provider.info(p)
            if pinfo.is_fastener:
                continue
            if not geo.bounds_overlap(doc.provider.world_bounds(asm, p), seg_b, hole.nominal):
                continue
            ts = [t for t in geo.line_intersections(doc.provider.world_shape(asm, p), origin, direction) if -0.05 <= t <= length + 0.05]
            if ts:
                hits.append((min(ts), p))
        if not hits:
            raise CommandError("Aucune pièce traversée par la tige de la vis.")
        hits.sort(key=lambda h: h[0])
        for i, (t, p) in enumerate(hits):
            inv = tf.inverse(asm.world(p.id))
            entry = tf.add(origin, tf.scale(direction, t))
            o_l = tf.apply_point(inv, entry)
            d_l = tf.normalize(tf.apply_vector(inv, direction))
            tapped = self.mode == "tap" and i == len(hits) - 1
            kwargs: dict[str, Any] = {}
            if tapped:
                diameter = hole.tap_drill
                kwargs["thread"] = hole.size
            else:
                diameter = hole.clearance.get(self.fit, hole.clearance.get("medium", hole.nominal * 1.1))
                if i == 0 and hole.countersink_diameter:
                    kwargs["countersink_diameter"] = hole.countersink_diameter
                if i == 0 and self.counterbore and hole.counterbore_diameter:
                    kwargs["counterbore_diameter"] = hole.counterbore_diameter
                    kwargs["counterbore_depth"] = hole.counterbore_depth
            label = f"{'Taraudage' if tapped else 'Passage'} {hole.size} ({f.name})"
            op = hole_op(o_l, d_l, tf.any_perpendicular(d_l), diameter=diameter, label=label, **kwargs)
            # évite les doublons coaxiaux
            p.ops = [o for o in p.ops if not (o.kind == "hole" and _coaxial(o, op))]
            p.ops.append(op)


def _coaxial(a: MachiningOp, b: MachiningOp, tol: float = 1e-3) -> bool:
    if abs(abs(tf.dot(a.direction, b.direction)) - 1.0) > 1e-6:
        return False
    d = tf.sub(a.origin, b.origin)
    perp = tf.sub(d, tf.scale(a.direction, tf.dot(d, a.direction)))
    return tf.norm(perp) < tol


# ====================================================================== duplication / réseaux / miroir
def _place_copy(doc, new_root: str, id_map: dict[str, str], world: tf.Mat) -> None:
    asm = doc.assembly
    node = asm.node(new_root)
    if node.constraint is not None and node.constraint.target not in id_map.values():
        if isinstance(node.constraint, SupportRelation):
            ok = node.constraint.update_from_world(world, asm.world(node.constraint.target), lambda r: doc.node_extents(node, r))
            if not ok:
                node.constraint = None
        else:
            node.constraint = None
    asm.set_world(new_root, world)


@dataclass
class Duplicate(Command):
    ids: list[str]
    offset: tf.Vec = (10.0, 10.0, 0.0)
    created: list[str] = field(default_factory=list)
    label: str = "Dupliquer"

    def apply(self, doc) -> None:
        asm = doc.assembly
        self.created = []
        for nid in asm.top_level(self.ids):
            world = asm.world(nid)
            root, id_map = asm.clone_subtree(nid)
            asm.node(root).name = asm.unique_name(asm.node(nid).name)
            _place_copy(doc, root, id_map, tf.mul(tf.translation(*self.offset), world))
            self.created.append(root)


@dataclass
class LinearPattern(Command):
    ids: list[str]
    count: int = 3
    step: tf.Vec = (20.0, 0.0, 0.0)
    created: list[str] = field(default_factory=list)
    label: str = "Répétition linéaire"

    def apply(self, doc) -> None:
        if self.count < 2:
            raise CommandError("Le nombre d'occurrences doit être ≥ 2")
        asm = doc.assembly
        self.created = []
        for nid in asm.top_level(self.ids):
            world = asm.world(nid)
            for i in range(1, self.count):
                root, id_map = asm.clone_subtree(nid)
                asm.node(root).name = asm.unique_name(asm.node(nid).name)
                _place_copy(doc, root, id_map, tf.mul(tf.translation(*tf.scale(self.step, i)), world))
                self.created.append(root)


@dataclass
class Mirror(Command):
    ids: list[str]
    point: tf.Vec
    normal: tf.Vec
    copy: bool = True
    created: list[str] = field(default_factory=list)
    label: str = "Symétrie / Miroir"

    def apply(self, doc) -> None:
        asm = doc.assembly
        self.created = []
        for nid in asm.top_level(self.ids):
            mirrored = tf.mirror_placement(asm.world(nid), self.point, self.normal)
            if self.copy:
                root, id_map = asm.clone_subtree(nid)
                asm.node(root).name = asm.unique_name(asm.node(nid).name + " (miroir)")
                _place_copy(doc, root, id_map, mirrored)
                self.created.append(root)
            else:
                move_node_world(doc, nid, mirrored)


# ====================================================================== alignement
AXES = {"x": 0, "y": 1, "z": 2}


@dataclass
class Align(Command):
    """Aligne les bords (min/max) ou les centres sur ceux du premier élément sélectionné."""

    ids: list[str]
    axis: str = "x"
    mode: str = "center"  # "min" | "center" | "max"
    label: str = "Aligner"

    def apply(self, doc) -> None:
        asm = doc.assembly
        ids = asm.top_level(self.ids)
        if len(ids) < 2:
            raise CommandError("Sélectionnez au moins deux éléments (Maj+clic)")
        k = AXES[self.axis]
        bounds = {i: doc.provider.node_world_bounds(asm, i) for i in ids}

        def value(b):
            if self.mode == "min":
                return b[k]
            if self.mode == "max":
                return b[k + 3]
            return (b[k] + b[k + 3]) / 2.0

        ref = value(bounds[ids[0]])
        for nid in ids[1:]:
            delta = ref - value(bounds[nid])
            if abs(delta) < 1e-9:
                continue
            t = [0.0, 0.0, 0.0]
            t[k] = delta
            move_node_world(doc, nid, tf.mul(tf.translation(*t), asm.world(nid)))


@dataclass
class Distribute(Command):
    ids: list[str]
    axis: str = "x"
    label: str = "Répartir"

    def apply(self, doc) -> None:
        asm = doc.assembly
        ids = asm.top_level(self.ids)
        if len(ids) < 3:
            raise CommandError("Sélectionnez au moins trois éléments")
        k = AXES[self.axis]
        centers = []
        for nid in ids:
            b = doc.provider.node_world_bounds(asm, nid)
            centers.append(((b[k] + b[k + 3]) / 2.0, nid))
        centers.sort()
        first, last = centers[0][0], centers[-1][0]
        step = (last - first) / (len(centers) - 1)
        for i, (c, nid) in enumerate(centers[1:-1], start=1):
            delta = first + i * step - c
            t = [0.0, 0.0, 0.0]
            t[k] = delta
            move_node_world(doc, nid, tf.mul(tf.translation(*t), asm.world(nid)))


@dataclass
class RotateAround(Command):
    ids: list[str]
    axis: tf.Vec
    angle: float
    center: tf.Vec | None = None
    label: str = "Pivoter"

    def apply(self, doc) -> None:
        asm = doc.assembly
        for nid in asm.top_level(self.ids):
            c = self.center
            if c is None:
                b = doc.provider.node_world_bounds(asm, nid)
                c = geo.bounds_center(b) if b else tf.get_translation(asm.world(nid))
            move_node_world(doc, nid, tf.mul(tf.rotation(self.axis, self.angle, c), asm.world(nid)))


@dataclass
class QuarterTurn(Command):
    """Quart de tour autour de la verticale, en un clic : la normale de sa paroi pour une pièce posée (elle y reste),
    l'axe de son aimant pour une pièce aimantée, Z sinon. Positif : sens trigonométrique vu de dessus."""
    ids: list[str]
    degrees: float = 90.0
    label: str = ""

    def __post_init__(self):
        self.label = self.label or f"Pivoter de {self.degrees:+.0f}°"

    def apply(self, doc) -> None:
        asm = doc.assembly
        for nid in asm.top_level(self.ids):
            rel = asm.node(nid).constraint
            if isinstance(rel, MateRelation) and rel.target in asm.nodes:
                rel.angle = (rel.angle + self.degrees) % 360.0
                continue
            b = doc.provider.node_world_bounds(asm, nid)
            c = geo.bounds_center(b) if b else tf.get_translation(asm.world(nid))
            axis = (0.0, 0.0, 1.0)
            if isinstance(rel, SupportRelation) and rel.target in asm.nodes:
                axis = tf.normalize(tf.apply_vector(asm.world(rel.target), rel.plane_normal))
            move_node_world(doc, nid, tf.mul(tf.rotation(axis, self.degrees, c), asm.world(nid)))


def angle_snap(value: float, step: float) -> float:
    if step <= 0:
        return value
    return round(value / step) * step


def distance_snap(value: float, step: float) -> float:
    if step <= 0:
        return value
    return round(value / step) * step
