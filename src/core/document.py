"""Document SnapBox : assemblage + fournisseur de géométrie + solveur de relations + historique."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from OCP.TopoDS import TopoDS_Shape

from . import bodies as bd
from . import crashlog
from . import geometry as geo
from . import transform as tf
from .assembly import Assembly, Group, Node, Part
from .component import Anchor, CutoutProfile, KeepOutZone
from .constraints import Extents, SupportRelation
from .fasteners import HoleSpec, generate
from .library import Library
from .machining import apply_ops_with_history
from .materials import DEFAULT_COLOR, RGBA, material_or_default
from .settings import Settings

SOURCE_LABELS = {"library": "Bibliothèque", "generated": "Générée", "imported": "Importée"}


@dataclass
class PartInfo:
    name: str
    reference: str = ""
    category: str = ""
    manufacturer: str = ""
    supplier: str = ""
    url: str = ""
    description: str = ""
    material: str = ""
    density: float = 1.0
    body_color: RGBA = DEFAULT_COLOR
    face_colors: dict[int, RGBA] = field(default_factory=dict)
    anchors: list[Anchor] = field(default_factory=list)
    cutout: CutoutProfile | None = None
    keepout: KeepOutZone | None = None
    is_fastener: bool = False
    hole: HoleSpec | None = None
    source_label: str = ""
    standard: str = ""
    missing: bool = False
    revision: int = 0

    def face_color(self, index: int) -> RGBA:
        return self.face_colors.get(index, self.body_color)


class GeometryProvider:
    """Résout et met en cache la géométrie : B-Rep de base partagé, solides usinés, topologie, maillages."""

    def __init__(self, library: Library | None = None):
        self.library = library
        self.assembly: Assembly | None = None
        self._base: dict[str, TopoDS_Shape] = {}
        self._machined: dict[str, tuple[TopoDS_Shape, list[str], dict[int, int]]] = {}
        self._topology: dict[str, geo.ShapeTopology] = {}
        self._volume: dict[str, tuple[float, tf.Vec]] = {}
        self._bounds: dict[str, geo.Bounds] = {}
        self._meshes: dict[tuple[str, float, float], geo.MeshData] = {}
        self._extents: dict[tuple, Extents] = {}
        self._bodies: dict[str, list[bd.SubBody]] = {}  # arborescences déduites du B-Rep (composants sans hiérarchie)

    # ---------------------------------------------------------------- caches
    def invalidate(self, prefix: str | None = None) -> None:
        if prefix is None:
            for c in (self._base, self._machined, self._topology, self._volume, self._bounds, self._extents, self._bodies):
                c.clear()
            self._meshes.clear()
            return
        for cache in (self._base, self._machined, self._topology, self._volume, self._bounds, self._bodies):
            for k in [k for k in cache if k.startswith(prefix)]:
                del cache[k]
        for k in [k for k in self._meshes if k[0].startswith(prefix)]:
            del self._meshes[k]
        for k in [k for k in self._extents if str(k[0]).startswith(prefix)]:
            del self._extents[k]

    def invalidate_components(self, uuids) -> None:
        for uid in uuids:
            self.invalidate(f"lib:{uid}")

    # ---------------------------------------------------------------- géométrie
    def base_shape(self, part: Part) -> TopoDS_Shape:
        key = part.source.base_key()
        shape = self._base.get(key)
        if shape is not None:
            return shape
        src = part.source
        if src.kind == "library":
            if self.library is not None and src.component_uuid in self.library:
                shape = self.library.shape(src.component_uuid)
            else:
                shape = geo.box_centered(10.0, 10.0, 10.0)  # composant introuvable : marqueur
        elif src.kind == "generated":
            shape = generate(src.generator, src.params).shape
        else:
            data = self.assembly.embedded.get(src.shape_key) if self.assembly is not None else None
            if data is None:
                shape = geo.box_centered(10.0, 10.0, 10.0)
            else:
                shape = geo.shape_from_bytes(data)
        self._base[key] = shape
        return shape

    def shape(self, part: Part) -> TopoDS_Shape:
        key = part.geom_key()
        hit = self._machined.get(key)
        if hit is not None:
            return hit[0]
        base = self.base_shape(part)
        shape, errors, fmap = apply_ops_with_history(base, part.ops)
        self._machined[key] = (shape, errors, fmap)
        return shape

    def machining_errors(self, part: Part) -> list[str]:
        self.shape(part)
        return list(self._machined.get(part.geom_key(), (None, [], {}))[1])

    def face_map(self, part: Part) -> dict[int, int]:
        """Faces du solide usiné -> faces du B-Rep de base (indexation déterministe)."""
        self.shape(part)
        return self._machined[part.geom_key()][2]

    def display_colors(self, part: Part, info: "PartInfo | None" = None) -> tuple[RGBA, dict[int, RGBA]]:
        """Couleur de corps + couleurs par face exprimées sur le solide usiné."""
        info = info or self.info(part)
        base_colors = dict(info.face_colors)
        base_colors.update(part.face_colors)
        if not base_colors:
            return info.body_color, {}
        fmap = self.face_map(part)
        return info.body_color, {r: base_colors[b] for r, b in fmap.items() if b in base_colors}

    def bodies(self, part: Part) -> list[bd.SubBody]:
        """Sous-corps du composant (index de faces du B-Rep de base) ; liste vide pour une pièce d'un seul tenant."""
        src = part.source
        known = part.bodies
        if src.kind == "library" and self.library is not None:
            d = self.library.definition(src.component_uuid)
            known = d.bodies if d is not None else []
        if not known and src.kind != "generated":
            key = src.base_key()
            if key not in self._bodies:
                shape = self.base_shape(part)
                self._bodies[key] = bd.from_shape(shape) if geo.count(shape, "solid") > 1 else []
            known = self._bodies[key]
        return known if bd.is_composed(known) else []

    def hidden_faces(self, part: Part) -> frozenset[int]:
        """Faces masquées, exprimées sur le solide usiné."""
        hidden = bd.hidden_faces(self.bodies(part), part.body_visibility)
        if not hidden:
            return frozenset()
        return frozenset(r for r, b in self.face_map(part).items() if b in hidden)

    def body_faces(self, part: Part, body_id: str) -> frozenset[int]:
        """Faces d'un sous-corps sur le solide usiné (surbrillance)."""
        wanted = bd.faces_of(self.bodies(part), body_id)
        return frozenset(r for r, b in self.face_map(part).items() if b in wanted)

    def body_shape(self, part: Part, body_id: str) -> TopoDS_Shape:
        return bd.shape_of(self.base_shape(part), self.bodies(part), [body_id])

    def visible_mesh(self, part: Part, linear: float = 0.1, angular: float = 0.5) -> geo.MeshData:
        mesh = self.mesh(part, linear, angular)
        hidden = self.hidden_faces(part)
        return mesh.without_faces(hidden, [i.edges for i in self.topology(part).face_infos()]) if hidden else mesh

    def topology(self, part: Part) -> geo.ShapeTopology:
        key = part.geom_key()
        topo = self._topology.get(key)
        if topo is None:
            topo = geo.ShapeTopology(self.shape(part))
            self._topology[key] = topo
        return topo

    def base_topology(self, part: Part) -> geo.ShapeTopology:
        key = part.source.base_key() + "|base"
        topo = self._topology.get(key)
        if topo is None:
            topo = geo.ShapeTopology(self.base_shape(part))
            self._topology[key] = topo
        return topo

    def volume(self, part: Part) -> tuple[float, tf.Vec]:
        key = part.geom_key()
        v = self._volume.get(key)
        if v is None:
            v = geo.volume_and_centroid(self.shape(part))
            self._volume[key] = v
        return v

    def local_bounds(self, part: Part) -> geo.Bounds:
        key = part.geom_key()
        b = self._bounds.get(key)
        if b is None:
            b = geo.bounds(self.shape(part), False)
            self._bounds[key] = b
        return b

    def mesh(self, part: Part, linear: float = 0.1, angular: float = 0.5) -> geo.MeshData:
        k = (part.geom_key(), round(linear, 4), round(angular, 4))
        m = self._meshes.get(k)
        if m is None:
            m = geo.tessellate(self.shape(part), linear, angular)
            self._meshes[k] = m
        return m

    # ---------------------------------------------------------------- informations métier
    def info(self, part: Part) -> PartInfo:
        src = part.source
        if src.kind == "library":
            d = self.library.definition(src.component_uuid) if self.library is not None else None
            if d is None:
                info = PartInfo(part.name, source_label="Bibliothèque (introuvable)", missing=True)
            else:
                info = PartInfo(
                    d.name, d.reference, d.category, d.manufacturer, d.supplier, d.url, d.description, d.material,
                    d.density, d.body_color, dict(d.face_colors), list(d.anchors), d.cutout, d.keepout,
                    source_label="Bibliothèque", revision=d.revision,
                )
        elif src.kind == "generated":
            g = generate(src.generator, src.params)
            info = PartInfo(
                g.name, g.reference, g.category, "", "", "", "", g.material, g.density, g.body_color,
                dict(g.face_colors), list(g.anchors), None, None, g.is_fastener, g.hole,
                "Visserie" if g.is_fastener else "Générée", g.standard,
            )
        else:
            info = PartInfo(part.name, category="Import", source_label="Importée", material="")
        if part.material_override:
            mat = material_or_default(part.material_override)
            info.material = mat.name
            info.density = mat.density
            info.body_color = mat.rgba
            info.face_colors = {}
        if part.color_override is not None:
            info.body_color = tuple(part.color_override)
            info.face_colors = {}
        for key, value in part.meta_overrides.items():
            if hasattr(info, key) and isinstance(getattr(info, key), str):
                setattr(info, key, value)
        return info

    def mass_grams(self, part: Part) -> float:
        vol, _c = self.volume(part)
        return geo.mass_grams(vol, self.info(part).density)

    # ---------------------------------------------------------------- placement
    def world_shape(self, assembly: Assembly, part: Part) -> TopoDS_Shape:
        return geo.moved(self.shape(part), assembly.world(part.id))

    def world_bounds(self, assembly: Assembly, part: Part) -> geo.Bounds:
        return tf.transform_bounds(assembly.world(part.id), self.local_bounds(part))

    def node_world_bounds(self, assembly: Assembly, node_id: str) -> geo.Bounds | None:
        return geo.bounds_union(self.world_bounds(assembly, p) for p in assembly.parts_under(node_id))

    def node_local_bounds(self, assembly: Assembly, node: Node) -> geo.Bounds:
        """Boîte englobante d'un nœud dans son propre repère."""
        if isinstance(node, Part):
            return self.local_bounds(node)
        inv = tf.inverse(assembly.world(node.id))
        b = geo.bounds_union(
            tf.transform_bounds(tf.mul(inv, assembly.world(p.id)), self.local_bounds(p)) for p in assembly.parts_under(node.id)
        )
        return b or (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    def extents(self, assembly: Assembly, node: Node, relation: SupportRelation) -> Extents:
        """Empreinte (min/max u, v) d'un nœud dans le repère d'assise d'une relation de pose."""
        key = (node.geom_key() if isinstance(node, Part) else node.id, round(relation.angle, 6), relation.flip,
               tuple(round(v, 6) for v in relation.moving_origin + relation.moving_normal + relation.moving_xdir))
        if isinstance(node, Part) and key in self._extents:
            return self._extents[key]
        m = relation.footprint_matrix()
        if isinstance(node, Part):
            b = geo.bounds(geo.moved(self.shape(node), m), True)
        else:
            b = tf.transform_bounds(m, self.node_local_bounds(assembly, node))
        ext = (b[0], b[3], b[1], b[4])
        if isinstance(node, Part):
            self._extents[key] = ext
        return ext


class Document:
    """Projet ouvert : modèle, géométrie, historique et notifications (indépendant de Qt)."""

    def __init__(self, library: Library | None = None, settings: Settings | None = None):
        from .commands import CommandStack

        self.settings = settings or Settings()
        self.library = library
        self.assembly = Assembly()
        self.provider = GeometryProvider(library)
        self.provider.assembly = self.assembly
        self.stack = CommandStack(self, self.settings.fabrication.undo_limit)
        self.path: Path | None = None
        self.modified = False
        self.listeners: list[Callable[[str, Any], None]] = []
        self.warnings: list[str] = []

    # ---------------------------------------------------------------- notifications
    def notify(self, event: str, payload: Any = None) -> None:
        for cb in list(self.listeners):
            try:
                cb(event, payload)
            except Exception as exc:  # une vue défaillante ne doit ni annuler la commande ni bloquer les autres vues
                crashlog.log_exception("Rafraîchissement de l'interface", exc)

    def set_assembly(self, assembly: Assembly, path: Path | None = None) -> None:
        self.assembly = assembly
        self.provider.assembly = assembly
        self.provider.invalidate("imp:")
        self.stack.clear()
        self.path = path
        self.modified = False
        self.solve()
        self.notify("reset")

    def new(self) -> None:
        self.set_assembly(Assembly())

    # ---------------------------------------------------------------- commandes
    def execute(self, command) -> bool:
        return self.stack.execute(command)

    def undo(self) -> bool:
        return self.stack.undo()

    def redo(self) -> bool:
        return self.stack.redo()

    # ---------------------------------------------------------------- solveur
    def node_extents(self, node: Node, relation: SupportRelation) -> Extents:
        return self.provider.extents(self.assembly, node, relation)

    def relation_world(self, node: Node) -> tf.Mat | None:
        rel = node.constraint
        if rel is None or rel.target not in self.assembly.nodes:
            return None
        target_world = self.assembly.world(rel.target)
        return rel.world(target_world, lambda r: self.node_extents(node, r))

    def would_cycle(self, moving_id: str, target_id: str) -> bool:
        asm = self.assembly
        if target_id == moving_id or target_id in asm.descendants(moving_id):
            return True
        seen = set()
        current = target_id
        while current is not None and current not in seen:
            seen.add(current)
            if current == moving_id or moving_id in asm.ancestors(current):
                return True
            chain = [current] + asm.ancestors(current)
            nxt = None
            for nid in chain:
                n = asm.nodes[nid]
                if n.constraint is not None:
                    nxt = n.constraint.target
                    break
            current = nxt
        return False

    def solve(self) -> list[str]:
        """Réévalue toutes les relations dans l'ordre des dépendances ; retourne les nœuds libérés."""
        asm = self.assembly
        self.lift_group_constraints()
        constrained = {n.id: n for n in asm.constrained_nodes()}
        broken: list[str] = []
        order: list[str] = []
        state: dict[str, int] = {}

        def deps(nid: str) -> list[str]:
            n = constrained[nid]
            target = n.constraint.target
            out = []
            for cand in [target] + (asm.ancestors(target) if target in asm.nodes else []):
                if cand in constrained:
                    out.append(cand)
            return out

        def visit(nid: str) -> None:
            if state.get(nid) == 2:
                return
            if state.get(nid) == 1:
                broken.append(nid)
                return
            state[nid] = 1
            for d in deps(nid):
                visit(d)
            state[nid] = 2
            order.append(nid)

        for nid in constrained:
            visit(nid)
        for nid in broken:
            if nid in asm.nodes:
                asm.nodes[nid].constraint = None
        for nid in order:
            node = asm.nodes.get(nid)
            if node is None or node.constraint is None:
                continue
            if node.constraint.target not in asm.nodes:
                node.constraint = None
                broken.append(nid)
                continue
            world = self.relation_world(node)
            if world is not None:
                asm.set_world(nid, world)
        self.refresh_linked_ops()
        return broken

    def lift_group_constraints(self) -> None:
        """Rigidité des sous-assemblages : une pièce groupée ne peut pas rester accrochée à une cible extérieure au
        groupe (elle s'en détacherait au premier déplacement). Sa relation est reportée sur le groupe entier, ou
        abandonnée si le groupe en porte déjà une."""
        asm = self.assembly
        for node in asm.constrained_nodes():
            rel = node.constraint
            if node.parent is None or rel.target not in asm.nodes:
                continue
            inside = set(asm.ancestors(rel.target)) | {rel.target}
            carrier = node.id
            for anc in asm.ancestors(node.id):
                if anc in inside:
                    break
                carrier = anc
            if carrier == node.id:
                continue
            node.constraint = None
            group = asm.nodes[carrier]
            if group.constraint is not None or self.would_cycle(carrier, rel.target):
                continue
            world, target_world = asm.world(carrier), asm.world(rel.target)
            to_group = tf.mul(tf.inverse(world), asm.world(node.id))
            rel.moving_origin = tf.apply_point(to_group, rel.moving_origin)
            rel.moving_normal = tf.normalize(tf.apply_vector(to_group, rel.moving_normal))
            rel.moving_xdir = tf.normalize(tf.apply_vector(to_group, rel.moving_xdir))
            if rel.update_from_world(world, target_world, lambda r, g=group: self.node_extents(g, r)):
                group.constraint = rel

    def dependents_closure(self, ids) -> list[str]:
        """Pièces entraînées (directement ou non) par le déplacement de ``ids`` : elles sont aimantées dessus."""
        asm = self.assembly
        from .commands import moved_block

        moved = moved_block(asm, ids)
        extra: list[str] = []
        changed = True
        while changed:
            changed = False
            for n in asm.constrained_nodes():
                if n.id not in moved and n.constraint.target in moved:
                    sub = {n.id, *asm.descendants(n.id)}
                    moved |= sub
                    extra.append(n.id)
                    changed = True
        return extra

    def refresh_linked_ops(self) -> None:
        """Empreintes associatives : suivent la position et le profil du composant source."""
        asm = self.assembly
        for part in asm.parts():
            for op in part.ops:
                if not op.linked_instance or op.kind != "cutout":
                    continue
                src = asm.nodes.get(op.linked_instance)
                if not isinstance(src, Part):
                    op.linked_instance = None
                    continue
                cutout = self.provider.info(src).cutout
                if cutout is None:
                    continue
                to_part = tf.mul(tf.inverse(asm.world(part.id)), asm.world(src.id))
                frame = tf.mul(to_part, cutout.frame())
                op.origin = tuple(round(v, 9) for v in tf.get_translation(frame))
                op.direction = tf.normalize(tf.axis_z(frame))
                op.xdir = tf.normalize(tf.axis_x(frame))
                op.features = [f for f in cutout.features]

    # ---------------------------------------------------------------- statistiques
    def total_mass(self) -> tuple[float, tf.Vec]:
        total, cx, cy, cz = 0.0, 0.0, 0.0, 0.0
        for part in self.assembly.parts():
            if not self.assembly.is_visible(part.id):
                continue
            vol, c = self.provider.volume(part)
            m = geo.mass_grams(vol, self.provider.info(part).density)
            wc = tf.apply_point(self.assembly.world(part.id), c)
            total += m
            cx += m * wc[0]
            cy += m * wc[1]
            cz += m * wc[2]
        if total <= 0:
            return 0.0, (0.0, 0.0, 0.0)
        return total, (cx / total, cy / total, cz / total)

    def scene_bounds(self, visible_only: bool = True) -> geo.Bounds | None:
        return geo.bounds_union(
            self.provider.world_bounds(self.assembly, p)
            for p in self.assembly.parts()
            if not visible_only or self.assembly.is_visible(p.id)
        )

    def group_of(self, node_id: str) -> Group | None:
        p = self.assembly.node(node_id).parent
        return self.assembly.nodes[p] if p is not None else None
