"""Document SnapBox : assemblage + fournisseur de géométrie + solveur de relations + historique."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from OCP.TopoDS import TopoDS_Shape

from . import bodies as bd
from . import crashlog
from . import geometry as geo
from . import meshing
from . import transform as tf
from .assembly import Assembly, Group, Node, Part
from .component import Anchor, CutoutProfile, KeepOutZone
from .constraints import Extents, SupportRelation
from .fasteners import HoleSpec, generate
from .library import Library
from .machining import machine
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
    mount_behavior: str = "surface_2d"
    guide: tuple | None = None  # rail DIN généré : face d'accrochage connue exactement
    mount_rules: tuple = ("face", "holes")  # Snap & Slide : règles cumulables (face, trous, arêtes, rail, baie)
    properties: dict = field(default_factory=dict)  # propriétés personnalisées du modèle maître
    subcategory: str = ""
    supplier_ref: str = ""  # référence chez le fournisseur

    def face_color(self, index: int) -> RGBA:
        return self.face_colors.get(index, self.body_color)


@dataclass(frozen=True)
class Look:
    """Apparence d'une pièce, partagée par toutes les instances identiques : se compare par identité (``is``)."""

    body: RGBA
    face_colors: dict[int, RGBA]
    hidden: frozenset[int]
    opaque: bool


class _Recent(dict):
    """Cache borné : au-delà de ``limit`` entrées, la moins récemment ajoutée est oubliée."""

    def __init__(self, limit: int):
        super().__init__()
        self.limit = limit

    def __setitem__(self, key, value) -> None:
        super().pop(key, None)
        super().__setitem__(key, value)
        while len(self) > self.limit:
            super().__delitem__(next(iter(self)))


class GeometryProvider:
    """Résout et met en cache la géométrie : B-Rep de base partagé, solides usinés, topologie, maillages.

    Une pièce de bibliothèque non usinée s'affiche sans lire son B-Rep : maillage, encombrement et volume viennent du
    ``.scmp``. Le B-Rep n'est chargé que pour mesurer, usiner, aimanter ou exporter.
    """

    def __init__(self, library: Library | None = None, store: meshing.MeshStore | None = None):
        self.library = library
        self.store = store  # maillages calculés sur ce poste (fichiers importés, anciens composants)
        self.assembly: Assembly | None = None
        self._base: dict[str, TopoDS_Shape] = {}
        self._machined: dict[str, tuple[geo.CutResult, list[str]]] = _Recent(400)
        self._topology: dict[str, geo.ShapeTopology] = {}
        self._volume: dict[str, tuple[float, tf.Vec]] = {}
        self._bounds: dict[str, geo.Bounds] = {}
        self._meshes: dict[tuple[str, float, float], geo.MeshData] = _Recent(600)
        self._looks: dict[tuple, Look] = _Recent(2000)
        self._infos: dict[tuple, PartInfo] = _Recent(2000)
        self._extents: dict[tuple, Extents] = {}
        self._bodies: dict[str, list[bd.SubBody]] = {}  # arborescences déduites du B-Rep (composants sans hiérarchie)
        self._rear: dict[str, dict] = {}  # sous-pièces arrière : faces d'appui par direction, contacts entre elles
        self._walls: dict[str, dict] = {}  # parois : lanceur de rayons et épaisseurs déjà mesurées

    # ---------------------------------------------------------------- caches
    def invalidate(self, prefix: str | None = None) -> None:
        if prefix is None:
            for c in (self._base, self._machined, self._topology, self._volume, self._bounds, self._extents, self._bodies,
                      self._meshes, self._looks, self._infos, self._rear, self._walls):
                c.clear()
            return
        self._looks.clear()
        self._infos.clear()
        for cache in (self._base, self._machined, self._topology, self._volume, self._bounds, self._bodies, self._rear, self._walls):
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
    @staticmethod
    def _as_modelled(part: Part) -> Part:
        """La même source, ni usinée, ni sous-pièces déplacées."""
        return Part("", "", source=part.source)

    def _face_moves(self, part: Part) -> dict[int, tf.Vec]:
        """Face du B-Rep de base -> translation de la sous-pièce arrière qui la porte."""
        return {f: v for b in bd.leaves(self.bodies(part)) if (v := part.body_shift.get(b.id)) is not None for f in b.faces}

    def base_shape(self, part: Part) -> TopoDS_Shape:
        key = part.base_key()
        shape = self._base.get(key)
        if shape is not None:
            return shape
        if part.body_shift:
            plain = self.base_shape(self._as_modelled(part))
            shape = self._base[key] = geo.shift_bodies(plain, self._face_moves(part)) or plain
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
            return hit[0].shape
        result, errors = machine(self.base_shape(part), part.ops)
        self._machined[key] = (result, errors)
        return result.shape

    @staticmethod
    def is_machined(part: Part) -> bool:
        return any(op.enabled for op in part.ops)

    def machining_errors(self, part: Part) -> list[str]:
        if not self.is_machined(part):
            return []
        self.shape(part)
        return list(self._machined[part.geom_key()][1])

    def face_map(self, part: Part) -> dict[int, int]:
        """Faces du solide usiné -> faces du B-Rep de base (indexation déterministe)."""
        self.shape(part)
        return self._machined[part.geom_key()][0].face_map

    def _on_result(self, part: Part, faces) -> frozenset[int]:
        """Faces du B-Rep de base exprimées sur la pièce usinée."""
        if not faces or not self.is_machined(part):
            return frozenset(faces)
        return frozenset(r for r, b in self.face_map(part).items() if b in faces)

    def _source_stamp(self, part: Part) -> tuple:
        """Identité de la source, version du fichier comprise : sert de clé aux caches d'apparence et d'informations."""
        src = part.source
        return (src.base_key(), self.library.stamp(src.component_uuid) if src.kind == "library" and self.library is not None else ())

    def display_colors(self, part: Part, info: "PartInfo | None" = None) -> tuple[RGBA, dict[int, RGBA]]:
        """Couleur de corps + couleurs par face exprimées sur le solide usiné."""
        info = info or self.info(part)
        base_colors = {**info.face_colors, **part.face_colors} if part.face_colors else info.face_colors
        if not base_colors or not self.is_machined(part):
            return info.body_color, base_colors
        fmap = self.face_map(part)
        return info.body_color, {r: base_colors[b] for r, b in fmap.items() if b in base_colors}

    def look(self, part: Part) -> Look:
        """Couleurs et faces masquées de l'instance. Le même objet est rendu tant que rien ne change : 300 instances
        identiques se comparent donc en 300 tests d'identité, sans relire leurs milliers de couleurs."""
        key = (self._source_stamp(part), part.geom_key() if part.ops else "", part.material_override, part.color_override,
               tuple(sorted(part.face_colors.items())) if part.face_colors else (),
               tuple(sorted(part.body_visibility.items())) if part.body_visibility else (), len(part.bodies))
        look = self._looks.get(key)
        if look is None:
            body, colors = self.display_colors(part)
            alpha = [c[3] for c in (body, *colors.values()) if len(c) > 3]
            look = self._looks[key] = Look(tuple(body), colors, self.hidden_faces(part), min(alpha, default=1.0) > 0.999)
        return look

    def bodies(self, part: Part) -> list[bd.SubBody]:
        """Sous-corps du composant (index de faces du B-Rep de base) ; liste vide pour une pièce d'un seul tenant."""
        src = part.source
        known, complete = part.bodies, src.kind == "generated"
        if src.kind == "library" and self.library is not None:
            d = self.library.definition(src.component_uuid)
            known = d.bodies if d is not None else []
            complete = d is not None and d.volume > 0.0  # manifeste récent : sa liste de corps fait foi
        if not known and not complete:
            key = src.base_key()
            if key not in self._bodies:
                shape = self.base_shape(self._as_modelled(part))
                self._bodies[key] = bd.from_shape(shape) if geo.count(shape, "solid") > 1 else []
            known = self._bodies[key]
        return known if bd.is_composed(known) else []

    def hidden_faces(self, part: Part) -> frozenset[int]:
        """Faces masquées, exprimées sur le solide usiné."""
        return self._on_result(part, bd.hidden_faces(self.bodies(part), part.body_visibility))

    def body_faces(self, part: Part, body_id: str) -> frozenset[int]:
        """Faces d'un sous-corps sur le solide usiné (surbrillance)."""
        return self._on_result(part, bd.faces_of(self.bodies(part), body_id))

    def body_of_face(self, part: Part, face: int) -> bd.SubBody | None:
        """Sous-corps auquel appartient une face de la pièce (usinée ou non)."""
        base = self.face_map(part).get(face, -1) if self.is_machined(part) else face
        return bd.body_of_face(self.bodies(part), base)

    def body_shape(self, part: Part, body_id: str) -> TopoDS_Shape:
        return bd.shape_of(self.base_shape(part), self.bodies(part), [body_id])

    def visible_mesh(self, part: Part, linear: float = 0.1, angular: float = 0.5) -> geo.MeshData:
        mesh = self.display_mesh(part, linear, angular)
        hidden = self.hidden_faces(part)
        return mesh.without_faces(hidden) if hidden else mesh

    def topology(self, part: Part) -> geo.ShapeTopology:
        key = part.geom_key()
        topo = self._topology.get(key)
        if topo is None:
            topo = geo.ShapeTopology(self.shape(part))
            self._topology[key] = topo
        return topo

    def base_topology(self, part: Part) -> geo.ShapeTopology:
        key = part.base_key() + "|base"
        topo = self._topology.get(key)
        if topo is None:
            topo = geo.ShapeTopology(self.base_shape(part))
            self._topology[key] = topo
        return topo

    def volume(self, part: Part) -> tuple[float, tf.Vec]:
        key = part.geom_key()
        v = self._volume.get(key)
        if v is None:
            d = self._master(part)
            if d is not None and d.volume > 0.0:
                v = (d.volume, d.centroid)
            elif self.is_machined(part):
                v = self._machined_volume(part)
            else:
                v = geo.volume_and_centroid(self.shape(part))
            self._volume[key] = v
        return v

    def _machined_volume(self, part: Part) -> tuple[float, tf.Vec]:
        """Volume de la pièce brute, corrigé des seuls corps recalculés par l'usinage."""
        self.shape(part)
        result = self._machined[part.geom_key()][0]
        total, c = self.volume(Part("", "", source=part.source, body_shift=part.body_shift))
        moment = tf.scale(c, total)
        for sign, pieces in ((-1.0, result.replaced), (1.0, result.fresh)):
            for piece in pieces:
                v, pc = geo.volume_and_centroid(piece)
                total += sign * v
                moment = tf.add(moment, tf.scale(pc, sign * v))
        if total <= 1e-9:
            return geo.volume_and_centroid(result.shape)
        return total, tf.scale(moment, 1.0 / total)

    def _master(self, part: Part):
        """Définition de bibliothèque d'une pièce non usinée : son manifeste décrit exactement la géométrie affichée."""
        if part.source.kind != "library" or self.library is None or self.is_machined(part) or part.body_shift:
            return None
        return self.library.definition(part.source.component_uuid)

    def local_bounds(self, part: Part) -> geo.Bounds:
        key = part.geom_key()
        b = self._bounds.get(key)
        if b is None:
            d = self._master(part)
            known = d is not None and any(d.bbox)
            b = tuple(d.bbox) if known else geo.bounds(self.shape(part), False)
            self._bounds[key] = b
        return b

    def display_mesh(self, part: Part, linear: float = meshing.DISPLAY_LINEAR, angular: float = meshing.DISPLAY_ANGULAR) -> geo.MeshData:
        """Maillage de la vue 3D : lu dans le ``.scmp`` ou le cache local, calculé en dernier recours."""
        machined = self.is_machined(part)
        key = part.geom_key() if machined else part.base_key()
        k = (key, "display", round(linear, 4), round(angular, 4))
        m = self._meshes.get(k)
        if m is not None:
            return m
        if machined:
            shape = self.shape(part)
            result = self._machined[key][0]
            base = self.base_shape(part)
            blank = Part("", "", source=part.source, body_shift=part.body_shift)
            m = self.display_mesh(blank, linear, angular)
            if result.fresh:
                flech = meshing.adaptive_deflection(geo.diagonal(self.local_bounds(blank)), linear)
                m = meshing.patch_mesh(shape, base, m, result.kept, result.fresh, flech, angular)
        elif part.body_shift:
            m = self.display_mesh(self._as_modelled(part), linear, angular).shifted(self._face_moves(part))
        else:
            m = self._stored_mesh(part, linear, angular)
        self._meshes[k] = m
        return m

    def _stored_mesh(self, part: Part, linear: float, angular: float) -> geo.MeshData:
        src = part.source
        reference = abs(linear - meshing.DISPLAY_LINEAR) < 1e-9 and abs(angular - meshing.DISPLAY_ANGULAR) < 1e-9
        if src.kind == "library" and reference and self.library is not None:
            found = self.library.mesh(src.component_uuid)
            if found is not None:
                return found[0]
        store_key = ""
        if self.store is not None and src.kind != "generated":
            stamp = self._source_stamp(part)
            if src.kind == "imported" or stamp[1]:
                store_key = repr((stamp, round(linear, 4), round(angular, 4), meshing.MESH_FORMAT))
                m = self.store.load(store_key)
                if m is not None:
                    return m
        m = geo.tessellate(self.base_shape(part), meshing.adaptive_deflection(geo.diagonal(self.local_bounds(part)), linear), angular)
        if store_key and m.n_triangles > 3000:
            self.store.save(store_key, m, linear, angular)
        return m

    def mesh(self, part: Part, linear: float = 0.1, angular: float = 0.5) -> geo.MeshData:
        k = (part.geom_key(), round(linear, 4), round(angular, 4))
        m = self._meshes.get(k)
        if m is None:
            m = geo.tessellate(self.shape(part), linear, angular)
            self._meshes[k] = m
        return m

    # ---------------------------------------------------------------- montage derrière la paroi
    def rear_bodies(self, part: Part) -> list[bd.SubBody]:
        """Sous-pièces du modèle maître à plaquer derrière la paroi (corps entiers seulement)."""
        if part.source.kind != "library":
            return []
        entry = self._rear.setdefault(part.source.base_key(), {})
        if "bodies" not in entry:
            found = [b for b in bd.leaves(self.bodies(part)) if b.rear and b.faces]
            if found and geo.shift_bodies(self.base_shape(self._as_modelled(part)), {f: (0.0, 0.0, 0.0) for b in found for f in b.faces}) is None:
                found = []
            entry["bodies"] = found
        return entry["bodies"]

    def rear_seats(self, part: Part, ids: tuple[str, ...], direction: tf.Vec) -> list:
        from .rear_mount import seats

        entry = self._rear.setdefault(part.source.base_key(), {})
        key = ("seats", ids, direction)
        if key not in entry:
            entry[key] = seats(self.base_shape(self._as_modelled(part)), self.bodies(part), ids, direction)
        return entry[key]

    def bodies_overlap(self, part: Part, a: str, b: str) -> bool:
        """Deux sous-pièces modélisées au même endroit (fichier fournisseur non assemblé)."""
        entry = self._rear.setdefault(part.source.base_key(), {})
        key = ("overlap", a, b)
        if key not in entry:
            plain = self._as_modelled(part)
            entry[key] = geo.common_volume(self.body_shape(plain, a), self.body_shape(plain, b)) > 1e-3
        return entry[key]

    def wall_thickness(self, wall: Part, points: list[tf.Vec], origin: tf.Vec, normal: tf.Vec) -> float | None:
        """Épaisseur de la paroi brute (avant perçage) sous ``points``, exprimés dans son repère."""
        from .rear_mount import ray_caster, thickness

        entry = self._walls.setdefault(wall.base_key(), {})
        key = tuple(round(v, 4) for p in (*points, origin, normal) for v in p)
        if key not in entry:
            if "caster" not in entry:
                entry["caster"] = ray_caster(self.base_shape(wall))
            if len(entry) > 2000:  # une pièce déplacée des centaines de fois : les anciennes positions sont oubliées
                self._walls[wall.base_key()] = entry = {"caster": entry["caster"]}
            entry[key] = thickness(entry["caster"], points, origin, normal)
        return entry[key]

    # ---------------------------------------------------------------- informations métier
    def info(self, part: Part) -> PartInfo:
        """Informations affichées d'une pièce. L'objet est partagé entre instances : à lire, jamais à modifier."""
        key = (self._source_stamp(part), part.name, part.material_override, part.color_override,
               tuple(sorted(part.meta_overrides.items())) if part.meta_overrides else ())
        info = self._infos.get(key)
        if info is None:
            info = self._infos[key] = self._build_info(part)
        return info

    def _build_info(self, part: Part) -> PartInfo:
        src = part.source
        if src.kind == "library":
            d = self.library.definition(src.component_uuid) if self.library is not None else None
            if d is None:
                info = PartInfo(part.name, source_label="Bibliothèque (introuvable)", missing=True)
            else:
                info = PartInfo(
                    d.name, d.reference, d.category, d.manufacturer, d.supplier, d.url, d.description, d.material,
                    d.density, d.body_color, dict(d.face_colors), list(d.anchors), d.cutout, d.keepout,
                    source_label="Bibliothèque", revision=d.revision, mount_behavior=d.mount_behavior,
                    mount_rules=tuple(d.mount_rules), properties=dict(d.properties),
                    subcategory=d.subcategory, supplier_ref=d.supplier_ref,
                )
        elif src.kind == "generated":
            g = generate(src.generator, src.params)
            info = PartInfo(
                g.name, g.reference, g.category, "", "", "", "", g.material, g.density, g.body_color,
                dict(g.face_colors), list(g.anchors), None, None, g.is_fastener, g.hole,
                "Visserie" if g.is_fastener else "Générée", g.standard, mount_behavior=g.mount_behavior, guide=g.guide,
                mount_rules=tuple(g.mount_rules),
            )
        else:  # boîtier ou châssis importé : la base de l'assemblage, jamais glissée par mégarde
            info = PartInfo(part.name, category="Import", source_label="Importée", material="", mount_behavior="free", mount_rules=())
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

    def __init__(self, library: Library | None = None, settings: Settings | None = None, store: meshing.MeshStore | None = None):
        from .commands import CommandStack

        self.settings = settings or Settings()
        self.library = library
        self.assembly = Assembly()
        self.provider = GeometryProvider(library, store)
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
        self.sync_auto_drills()
        self.refresh_linked_ops()
        self.sync_rear_bodies()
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

    def sync_auto_drills(self) -> None:
        """Perçage à la pose : un composant dont le modèle maître coche « Percer automatiquement la paroi à la pose » a
        toujours sa découpe dans sa paroi support actuelle. Elle change de paroi avec lui et disparaît avec lui ;
        l'instance dont l'utilisateur a supprimé la découpe (``no_auto_drill``) n'est plus percée d'office."""
        from .commands import support_of
        from .machining import cutout_op

        asm = self.assembly
        parts = list(asm.parts())
        wanted: dict[str, str] = {}  # composant -> paroi support à percer
        for p in parts:
            if p.no_auto_drill or p.source.kind != "library":
                continue
            cutout = self.provider.info(p).cutout
            if cutout is None or not cutout.auto or not cutout.features:
                continue
            sup = support_of(self, p.id)
            if sup is not None and sup != p.id:
                wanted[p.id] = sup
        for part in parts:
            if any(op.auto and wanted.get(op.linked_instance) != part.id for op in part.ops):
                part.ops = [op for op in part.ops if not (op.auto and wanted.get(op.linked_instance) != part.id)]
        clearance = self.settings.fabrication.cutout_clearance
        for cid, sid in wanted.items():
            support = asm.part(sid)
            if any(op.linked_instance == cid for op in support.ops):
                continue  # déjà percée (d'office, ou par « Percer l'empreinte »)
            comp = asm.part(cid)
            cutout = self.provider.info(comp).cutout
            frame = tf.chain(tf.inverse(asm.world(sid)), asm.world(cid), cutout.frame())
            op = cutout_op(tf.get_translation(frame), tf.axis_z(frame), tf.axis_x(frame), cutout.features, clearance,
                           linked_instance=cid, label=f"Empreinte à la pose : {comp.name}")
            op.auto = True
            support.ops.append(op)

    def sync_rear_bodies(self) -> None:
        """Sous-pièces cochées « Derrière la paroi » (rondelle, écrou…) : contre la face arrière de la paroi support actuelle,
        dans leur ordre ; à leur place d'origine si la pièce n'est posée sur rien."""
        from .rear_mount import shifts

        for part in self.assembly.parts():
            new: dict[str, tf.Vec] = {}
            try:
                ids = [b.id for b in self.provider.rear_bodies(part)]
                if ids:
                    new = shifts(self, part, ids)
            except Exception as exc:  # une géométrie retorse ne bloque pas la commande : tout reste comme modélisé
                crashlog.log_exception("Placement derrière la paroi", exc)
            if new != part.body_shift:
                part.body_shift = new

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
    def scene_bounds(self, visible_only: bool = True) -> geo.Bounds | None:
        return geo.bounds_union(
            self.provider.world_bounds(self.assembly, p)
            for p in self.assembly.parts()
            if not visible_only or self.assembly.is_visible(p.id)
        )

    def group_of(self, node_id: str) -> Group | None:
        p = self.assembly.node(node_id).parent
        return self.assembly.nodes[p] if p is not None else None
