"""Scène VTK d'un document SnapBox (sans Qt).

* Un seul ``vtkPolyData`` de surface et un seul d'arêtes par géométrie, partagés par toutes les instances identiques avec
  leur mapper ; un ``vtkActor`` de surface et un d'arêtes par instance, jamais un par sous-pièce ou par face. Les couleurs
  sont un tableau RVBA par triangle (``SetScalars`` + ``SetColorModeToDirectScalars``), comme ``face_id`` et ``subpart_id``.
* Niveaux de détail : la finesse suit la taille de la pièce à l'écran ; pendant un mouvement elle se règle aussi sur un
  budget de triangles. Les groupes de pièces identiques sont alors dessinés en un seul appel (``vtkGlyph3DMapper``).
* Rien n'est recalculé sans raison : une apparence (``Look``) se compare par identité, un survol ne touche que les pièces
  concernées, une matrice inchangée n'est pas renvoyée à VTK.
* Sélection par lancer de rayon dans le repère de chaque pièce, avec un arbre de recherche partagé par géométrie.
"""
from __future__ import annotations

import math
import time
from array import array
from dataclasses import dataclass, field

from vtkmodules.vtkCommonCore import reference, vtkPoints
from vtkmodules.vtkCommonDataModel import vtkPlane, vtkPolyData, vtkStaticCellLocator
from vtkmodules.vtkFiltersSources import vtkCubeSource
from vtkmodules.vtkRenderingCore import (
    vtkActor,
    vtkGlyph3DMapper,
    vtkMapper,
    vtkPolyDataMapper,
    vtkRenderer,
)

from ..core import meshing
from ..core import transform as tf
from ..core.assembly import Part
from .camera import world_per_pixel
from .vtk_utils import (
    color_array,
    edges_polydata,
    float_array,
    int_array,
    lines_polydata,
    mesh_polydata,
    to_vtk_matrix,
)

DISPLAY_MODES = {
    "shaded_edges": "Ombré + arêtes",
    "shaded": "Ombré",
    "wireframe": "Filaire",
    "xray": "Rayons X",
}

BACKGROUNDS = {
    "gradient_light": ((0.72, 0.77, 0.84), (0.96, 0.97, 0.99)),
    "dark": ((0.07, 0.08, 0.10), (0.22, 0.24, 0.28)),
    "studio_white": ((1.0, 1.0, 1.0), (1.0, 1.0, 1.0)),
}

SELECT_COLOR = (0.13, 0.55, 0.98)
HOVER_EDGE = (0.98, 0.62, 0.10)
EDGE_COLOR = (0.13, 0.14, 0.16)
EDGE_WIDTH = 1.2
COLLISION_COLOR = (0.92, 0.12, 0.12, 1.0)
KEEPOUT_COLOR = (1.0, 0.55, 0.0, 1.0)

#: mailles sur la plus grande dimension d'une pièce, du niveau 1 (fin) au niveau 3 (lointain) ; le niveau 0 est complet
DIVISIONS = (160, 80, 40)
#: taille d'une maille à l'écran : invisible à l'arrêt, encore discrète pendant un mouvement
STILL_PX, MOVING_PX, WORST_PX = 1.0, 1.6, 14.0
#: en dessous, une pièce n'a pas besoin de version allégée (vis, platines)
LIGHT_WEIGHT = 2500
#: nombre d'instances identiques à partir duquel elles sont dessinées d'un bloc
BATCH_MIN = 6
#: triangles et segments dessinés au plus pendant un mouvement (ajusté à la carte graphique en cours d'usage)
BUDGET, BUDGET_MIN, BUDGET_MAX = 2_000_000, 120_000, 8_000_000

vtkMapper.SetResolveCoincidentTopologyToPolygonOffset()
vtkMapper.SetResolveCoincidentTopologyPolygonOffsetParameters(1.0, 1.0)
vtkMapper.SetResolveCoincidentTopologyLineOffsetParameters(-1.0, -4.0)


class _Level:
    """Un niveau de détail : surface et arêtes, avec un mapper par jeu de couleurs (le plus souvent un seul)."""

    def __init__(self, mesh: meshing.MeshData, subparts: array | None, plane: vtkPlane | None):
        self.mesh = mesh
        self.plane = plane
        self.polydata = mesh_polydata(mesh)
        if subparts is not None:
            values = array("i")
            for f, _start, n in mesh.face_runs():
                values.extend(array("i", [subparts[f]]) * n)
            self.polydata.GetCellData().AddArray(int_array(values, "subpart_id"))
        self.edge_data = edges_polydata(mesh)
        self.weight = mesh.n_triangles + len(mesh.edge_points) // 3
        self.plain = self._mapper(self.polydata)
        self.plain.ScalarVisibilityOff()
        self.edges = self._mapper(self.edge_data)
        self.edges.ScalarVisibilityOff()
        self.colored: dict[int, tuple] = {}  # id(apparence) -> (apparence, polydata coloré, mapper)
        self.focused: tuple | None = None  # dernier sous-corps mis en évidence

    def _mapper(self, pd) -> vtkPolyDataMapper:
        m = vtkPolyDataMapper()
        m.SetInputData(pd)
        if self.plane is not None:
            m.AddClippingPlane(self.plane)
        return m

    def _colored(self, body, face_colors: dict) -> tuple[vtkPolyData, vtkPolyDataMapper]:
        pd = vtkPolyData()
        pd.ShallowCopy(self.polydata)  # points, normales et triangles restent communs
        pd.GetCellData().SetScalars(color_array(meshing.cell_colors(self.mesh, body, face_colors)))
        m = self._mapper(pd)
        m.SetScalarModeToUseCellData()
        m.SetColorModeToDirectScalars()
        m.ScalarVisibilityOn()
        return pd, m

    def look(self, look) -> tuple[vtkPolyData, vtkPolyDataMapper]:
        """Source et mapper de l'apparence normale d'une pièce."""
        if not look.face_colors:
            return self.polydata, self.plain
        hit = self.colored.get(id(look))
        if hit is None:
            hit = self.colored[id(look)] = (look, *self._colored(look.body, look.face_colors))
        return hit[1], hit[2]

    def focus(self, look, faces: frozenset[int]) -> vtkPolyDataMapper:
        if self.focused is None or self.focused[0] is not look or self.focused[1] != faces:
            colors = {**look.face_colors, **{f: (*SELECT_COLOR, 1.0) for f in faces}}
            self.focused = (look, faces, self._colored(look.body, colors)[1])
        return self.focused[2]

    def mappers(self) -> list:
        return [self.plain, self.edges, *(v[2] for v in self.colored.values()), *([self.focused[2]] if self.focused else [])]


class _Geometry:
    """Géométrie affichée partagée : niveaux de détail, encombrement local et arbre de recherche pour la sélection."""

    def __init__(self, key: tuple, mesh: meshing.MeshData, subparts: array | None, plane: vtkPlane | None):
        self.key = key
        self.mesh = mesh
        self.subparts = subparts
        self.levels: list[_Level | None] = [_Level(mesh, subparts, plane), None, None, None]
        self.level = 0
        b = self.levels[0].polydata.GetBounds()
        self.bounds = (b[0], b[2], b[4], b[1], b[3], b[5]) if b[0] <= b[1] else (0.0,) * 6
        b = self.bounds
        self.size = max(b[3] - b[0], b[4] - b[1], b[5] - b[2], 1e-6)
        self.radius = 0.5 * math.sqrt((b[3] - b[0]) ** 2 + (b[4] - b[1]) ** 2 + (b[5] - b[2]) ** 2)
        self.center = ((b[0] + b[3]) / 2.0, (b[1] + b[4]) / 2.0, (b[2] + b[5]) / 2.0)
        self.light = self.levels[0].weight <= LIGHT_WEIGHT
        self._locator: vtkStaticCellLocator | None = None

    def wanted(self, pixels: float, cell_px: float) -> int:
        """Niveau le plus léger dont les mailles ne dépassent pas ``cell_px`` pixels."""
        if self.light:
            return 0
        for k in range(len(DIVISIONS), 0, -1):
            if pixels / DIVISIONS[k - 1] <= cell_px:
                return k
        return 0

    def build(self, level: int, plane) -> None:
        if self.levels[level] is None:
            self.levels[level] = _Level(meshing.simplified(self.mesh, DIVISIONS[level - 1]), self.subparts, plane)

    def available(self, level: int) -> int:
        """Niveau demandé, ou à défaut le plus proche déjà calculé (plus fin de préférence)."""
        return next((k for k in (*range(level, -1, -1),) if self.levels[k] is not None), 0)

    def weight(self, level: int) -> int:
        lv = self.levels[level]
        return lv.weight if lv is not None else self.levels[0].weight

    def locator(self) -> vtkStaticCellLocator:
        if self._locator is None:
            self._locator = vtkStaticCellLocator()
            self._locator.SetDataSet(self.levels[0].polydata)
            self._locator.BuildLocator()
        return self._locator


@dataclass
class PartActors:
    part_id: str
    surface: vtkActor
    edges: vtkActor
    geometry: _Geometry
    look: object
    matrix: tuple = ()
    center: tuple = (0.0, 0.0, 0.0)  # centre de la boîte englobante dans la scène
    quat: tuple | None = None  # orientation ; ``None`` pour une pièce en miroir (non instanciable)
    visible: bool = True
    style: tuple = ()
    plain: bool = True  # aspect ordinaire : ni survolée, ni sélectionnée, ni estompée
    batched: bool = False
    keepout: vtkActor | None = None
    _inverse: tuple | None = field(default=None, repr=False)

    @property
    def inverse(self) -> tuple:
        if self._inverse is None:
            self._inverse = tf.inverse(self.matrix)
        return self._inverse


class _Batch:
    """Instances identiques dessinées en un seul appel : une surface, un jeu d'arêtes, une liste de positions."""

    def __init__(self, renderer: vtkRenderer):
        self.renderer = renderer
        self.input = vtkPolyData()
        self.surface = self._actor()
        self.primer = self._line_width_primer()
        self.edges = self._actor()
        for a in (self.primer, self.edges):
            a.GetProperty().SetColor(*EDGE_COLOR)
            a.GetProperty().LightingOff()
            a.GetProperty().SetLineWidth(EDGE_WIDTH)
        self.source: tuple = ()

    def _line_width_primer(self) -> vtkActor:
        """``vtkGlyph3DMapper`` ne règle pas l'épaisseur des traits : il garde celle du dernier objet dessiné (Gizmo, pièce
        survolée). Ce trait de longueur nulle, dessiné juste avant, la remet à sa valeur."""
        m = vtkPolyDataMapper()
        m.SetInputData(lines_polydata([((0.0, 0.0, 0.0), (0.0, 0.0, 0.0))]))
        a = vtkActor()
        a.SetMapper(m)
        a.PickableOff()
        a.UseBoundsOff()
        self.renderer.AddActor(a)
        return a

    def _actor(self) -> vtkActor:
        m = vtkGlyph3DMapper()
        m.SetInputData(self.input)
        m.ScalingOff()
        m.OrientOn()
        m.SetOrientationArray("orientation")
        m.SetOrientationModeToQuaternion()
        m.ScalarVisibilityOff()  # les couleurs par triangle de la source restent actives
        a = vtkActor()
        a.SetMapper(m)
        a.PickableOff()
        self.renderer.AddActor(a)
        return a

    def update(self, parts: list[PartActors], level: int, edges: bool) -> None:
        first = parts[0]
        lv = first.geometry.levels[level]
        pd, _m = lv.look(first.look)
        if self.source != (id(pd), id(lv)):
            self.source = (id(pd), id(lv))
            self.surface.GetMapper().SetSourceData(pd)
            self.edges.GetMapper().SetSourceData(lv.edge_data)
            _shading(self.surface.GetProperty(), first.look.body)
        points, quats = array("f"), array("f")
        for pa in parts:
            m = pa.matrix
            points.extend((m[3], m[7], m[11]))
            quats.extend(pa.quat)
        pts = vtkPoints()
        pts.SetData(float_array(points, 3))
        self.input.SetPoints(pts)
        self.input.GetPointData().AddArray(float_array(quats, 4, "orientation"))
        self.input.Modified()
        self.primer.SetPosition(*points[:3])
        self.surface.SetVisibility(True)
        for a in (self.primer, self.edges):
            a.SetVisibility(edges and lv.mesh.n_edges > 0)

    def remove(self) -> None:
        for a in (self.surface, self.primer, self.edges):
            self.renderer.RemoveActor(a)


def _shading(prop, color, ambient: float = 0.12, opacity: float = 1.0) -> None:
    prop.SetColor(*color[:3])
    prop.SetOpacity(opacity)
    prop.SetAmbient(ambient)
    prop.SetDiffuse(0.85)
    prop.SetSpecular(0.25)
    prop.SetSpecularPower(30.0)


def _quaternion(m: tf.Mat) -> tuple | None:
    """(w, x, y, z) d'une matrice de déplacement ; ``None`` si elle contient une symétrie ou une échelle."""
    a, b, c, d, e, f, g, h, i = m[0], m[1], m[2], m[4], m[5], m[6], m[8], m[9], m[10]
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    if abs(det - 1.0) > 1e-4:
        return None
    tr = a + e + i
    if tr > 0.0:
        s = 2.0 * math.sqrt(tr + 1.0)
        return (0.25 * s, (h - f) / s, (c - g) / s, (d - b) / s)
    if a > e and a > i:
        s = 2.0 * math.sqrt(1.0 + a - e - i)
        return ((h - f) / s, 0.25 * s, (b + d) / s, (c + g) / s)
    if e > i:
        s = 2.0 * math.sqrt(1.0 + e - a - i)
        return ((c - g) / s, (b + d) / s, 0.25 * s, (f + h) / s)
    s = 2.0 * math.sqrt(1.0 + i - a - e)
    return ((d - b) / s, (c + g) / s, (f + h) / s, 0.25 * s)


def apply_background(renderer: vtkRenderer, theme: str, transparent: bool = False) -> None:
    bottom, top = BACKGROUNDS.get(theme, BACKGROUNDS["gradient_light"])
    renderer.SetBackground(*bottom)
    renderer.SetBackground2(*top)
    renderer.SetGradientBackground(top != bottom and not transparent)
    renderer.SetBackgroundAlpha(0.0 if transparent else 1.0)


class SceneView:
    """Synchronise les acteurs VTK d'un renderer avec l'assemblage d'un document.

    ``detail=False`` : toujours la finesse complète (image exportée), sans niveaux de détail ni dessin par lots.
    """

    def __init__(self, renderer: vtkRenderer, detail: bool = True):
        self.renderer = renderer
        self.detail = detail
        self.geometries: dict[tuple, _Geometry] = {}
        self.parts: dict[str, PartActors] = {}
        self.mode = "shaded_edges"
        self.selection: set[str] = set()
        self.hover: set[str] = set()  # pièces du bloc sous le pointeur
        self.tints: dict[str, tuple] = {}
        self.offsets: dict[str, tf.Vec] = {}
        self.show_keepout = False
        self.section_plane: vtkPlane | None = None
        self.linear = meshing.DISPLAY_LINEAR
        self.angular = meshing.DISPLAY_ANGULAR
        self.ghosted: set[str] = set()
        self.focus: tuple[str, frozenset[int]] | None = None  # sous-corps mis en évidence : (pièce, faces)
        self.budget = BUDGET
        self.batches: dict[tuple, _Batch] = {}
        self._dirty = True  # composition des lots à revoir (aspect, position, visibilité)
        self._drawn: tuple | None = None  # dernier réglage appliqué : niveaux et arêtes

    # ---------------------------------------------------------------- synchronisation
    def _geometry(self, document, part: Part, look) -> _Geometry:
        key = (part.geom_key(), look.hidden)
        g = self.geometries.get(key)
        if g is None:
            prov = document.provider
            mesh = prov.display_mesh(part, self.linear, self.angular)
            subparts = _subparts(prov, part, mesh.face_count)
            if look.hidden:
                mesh = mesh.without_faces(look.hidden)
            g = self.geometries[key] = _Geometry(key, mesh, subparts, self.section_plane)
        return g

    def sync(self, document) -> None:
        asm, prov = document.assembly, document.provider
        alive: set[str] = set()
        for part in asm.parts():
            alive.add(part.id)
            look = prov.look(part)
            pa = self.parts.get(part.id)
            if pa is None or pa.look is not look or pa.geometry.key[0] != part.geom_key():
                g = self._geometry(document, part, look)
                if pa is None:
                    pa = self.parts[part.id] = self._create_actors(part, g, look)
                pa.geometry, pa.look, pa.matrix = g, look, ()
                self._dirty = True
            self._update_keepout(pa, prov.info(part).keepout)
        for pid in [p for p in self.parts if p not in alive]:
            self._remove_actors(self.parts.pop(pid))
            self._dirty = True
        self.selection &= alive
        self.ghosted &= alive
        self.hover &= alive
        self.offsets = {k: v for k, v in self.offsets.items() if k in alive}
        self.tints = {k: v for k, v in self.tints.items() if k in alive}
        if self.focus is not None and self.focus[0] not in alive:
            self.focus = None
        self.update_matrices(document)
        self.apply_styles()
        self._purge_geometries()

    def _create_actors(self, part: Part, g: _Geometry, look) -> PartActors:
        surf, edges = vtkActor(), vtkActor()
        edges.PickableOff()
        edges.GetProperty().LightingOff()
        self.renderer.AddActor(surf)
        self.renderer.AddActor(edges)
        return PartActors(part.id, surf, edges, g, look)

    def _remove_actors(self, pa: PartActors) -> None:
        for a in (pa.surface, pa.edges, pa.keepout):
            if a is not None:
                self.renderer.RemoveActor(a)

    def _purge_geometries(self) -> None:
        used = {id(pa.geometry) for pa in self.parts.values()}
        looks = {id(pa.look) for pa in self.parts.values()}
        for k in [k for k, g in self.geometries.items() if id(g) not in used]:
            del self.geometries[k]
        for g in self.geometries.values():
            for lv in g.levels:
                if lv is not None:
                    for k in [k for k in lv.colored if k not in looks]:
                        del lv.colored[k]

    def _update_keepout(self, pa: PartActors, ko) -> None:
        if ko is None:
            if pa.keepout is not None:
                self.renderer.RemoveActor(pa.keepout)
                pa.keepout = None
            return
        bounds = tuple(v for lo, hi in zip(ko.min, ko.max) for v in (min(lo, hi), max(lo, hi)))
        if pa.keepout is None:
            cube = vtkCubeSource()
            a = vtkActor()
            m = vtkPolyDataMapper()
            m.SetInputConnection(cube.GetOutputPort())
            a.SetMapper(m)
            a._cube, a._bounds = cube, None  # garde la source en vie
            p = a.GetProperty()
            p.SetColor(*KEEPOUT_COLOR[:3])
            p.SetOpacity(0.18)
            p.SetEdgeVisibility(True)
            p.SetEdgeColor(*KEEPOUT_COLOR[:3])
            p.SetLineWidth(1.5)
            a.PickableOff()
            a.SetVisibility(self.show_keepout)
            self.renderer.AddActor(a)
            pa.keepout = a
            pa.matrix = ()  # à placer comme la pièce
        if pa.keepout._bounds != bounds:
            pa.keepout._bounds = bounds
            pa.keepout._cube.SetBounds(*bounds)
            pa.keepout._cube.Update()

    # ---------------------------------------------------------------- placement
    def update_matrices(self, document) -> None:
        asm = document.assembly
        for pid, pa in self.parts.items():
            if pid not in asm.nodes:
                continue
            m = asm.world(pid)
            off = self.offsets.get(pid)
            if off is not None:
                m = tf.mul(tf.translation(*off), m)
            self._place(pa, m)
            visible = asm.is_visible(pid)
            if visible != pa.visible:
                pa.visible = visible
                self._dirty = True
            if not pa.batched:
                self._show(pa)
            if pa.keepout is not None:
                pa.keepout.SetVisibility(visible and self.show_keepout)

    def _show(self, pa: PartActors, edges: bool = True) -> None:
        pa.surface.SetVisibility(pa.visible)  # filaire : surface quasi invisible mais sélectionnable
        pa.edges.SetVisibility(pa.visible and edges and self.mode != "shaded")

    def _place(self, pa: PartActors, m: tf.Mat) -> None:
        if m == pa.matrix:
            return
        pa.matrix, pa._inverse = m, None
        pa.center = tf.apply_point(m, pa.geometry.center)
        pa.quat = _quaternion(m)
        vm = to_vtk_matrix(m)
        pa.surface.SetUserMatrix(vm)
        pa.edges.SetUserMatrix(vm)
        if pa.keepout is not None:
            pa.keepout.SetUserMatrix(vm)
        self._dirty = self._dirty or pa.batched

    def hide_part(self, part_id: str) -> None:
        """Retire une pièce de l'image (export d'une partie de l'assemblage)."""
        pa = self.parts.pop(part_id, None)
        if pa is not None:
            self._remove_actors(pa)

    def set_offsets(self, document, offsets: dict[str, tf.Vec]) -> None:
        self.offsets = dict(offsets)
        self.update_matrices(document)

    def set_part_matrix(self, part_id: str, m: tf.Mat) -> None:
        """Mise à jour rapide pendant un glissement (aperçu, sans modifier le modèle)."""
        pa = self.parts.get(part_id)
        if pa is not None:
            self._place(pa, m)

    # ---------------------------------------------------------------- styles
    def set_mode(self, mode: str, document=None) -> None:
        if mode not in DISPLAY_MODES:
            return
        self.mode = mode
        self._dirty = True
        for pa in self.parts.values():
            if not pa.batched:
                self._show(pa)
        self.apply_styles()

    def _style_of(self, pa: PartActors) -> tuple:
        pid = pa.part_id
        focus = self.focus[1] if self.focus is not None and self.focus[0] == pid else None
        return (self.mode, pid in self.selection, pid in self.hover, self.tints.get(pid), pid in self.ghosted, focus,
                id(pa.look), id(pa.geometry))

    def apply_styles(self, ids=None) -> None:
        """Met à jour l'aspect des pièces de ``ids`` (toutes par défaut) dont l'état a réellement changé."""
        targets = self.parts.values() if ids is None else [self.parts[i] for i in ids if i in self.parts]
        for pa in targets:
            style = self._style_of(pa)
            if style != pa.style:
                pa.style = style
                self._restyle(pa)

    def _restyle(self, pa: PartActors) -> None:
        mode, selected, hovered, tint, ghost, focus, _l, _g = pa.style
        xray = mode == "xray"
        plain = not (selected or hovered or tint or ghost or focus is not None) and mode in ("shaded", "shaded_edges") and pa.look.opaque
        if plain != pa.plain or pa.batched:
            self._dirty = True
        pa.plain = plain
        body = pa.look.body
        opacity = body[3] if len(body) > 3 else 1.0
        color = body
        if focus is None and (selected or tint is not None):
            color = SELECT_COLOR if selected else tint[:3]
            if selected and tint is not None:
                color = tuple(0.5 * a + 0.5 * b for a, b in zip(SELECT_COLOR, tint[:3]))
            opacity = 1.0
        if xray:
            opacity = min(opacity, 0.22)
        elif mode == "wireframe":
            opacity = 0.03
        if ghost:
            opacity = min(opacity, 0.12)
        _shading(pa.surface.GetProperty(), color, 0.35 if hovered else 0.12, opacity)
        ep = pa.edges.GetProperty()
        if hovered:
            ep.SetColor(*HOVER_EDGE)
            ep.SetLineWidth(2.2)
        elif selected:
            ep.SetColor(0.05, 0.30, 0.75)
            ep.SetLineWidth(1.8)
        else:
            ep.SetColor(*(EDGE_COLOR if not xray else (0.25, 0.30, 0.40)))
            ep.SetLineWidth(EDGE_WIDTH)
        ep.SetOpacity(0.35 if ghost else 1.0)
        self._set_level(pa, pa.geometry.level)

    def _set_level(self, pa: PartActors, level: int) -> None:
        lv = pa.geometry.levels[level]
        _mode, selected, _hover, tint, _ghost, focus, _l, _g = pa.style
        if focus is not None:
            m = lv.focus(pa.look, focus)
        elif selected or tint is not None:
            m = lv.plain
        else:
            m = lv.look(pa.look)[1]
        if pa.surface.GetMapper() is not m:
            pa.surface.SetMapper(m)
        if pa.edges.GetMapper() is not lv.edges:
            pa.edges.SetMapper(lv.edges)

    def set_selection(self, ids) -> None:
        new = set(ids) & set(self.parts)
        changed, self.selection = new ^ self.selection, new
        self.apply_styles(changed)

    def set_focus(self, part_id: str | None, faces=()) -> None:
        """Met un sous-corps en évidence dans sa pièce (``None`` : retour à la surbrillance normale)."""
        focus = (part_id, frozenset(faces)) if part_id in self.parts and faces else None
        if focus != self.focus:
            old, self.focus = self.focus, focus
            self.apply_styles({f[0] for f in (old, focus) if f is not None})

    def set_hover(self, part_ids) -> bool:
        ids = set(part_ids or ())
        if ids == self.hover:
            return False
        changed, self.hover = ids ^ self.hover, ids
        self.apply_styles(changed)
        return True

    def set_tints(self, tints: dict[str, tuple]) -> None:
        changed = set(self.tints) | set(tints)
        self.tints = dict(tints)
        self.apply_styles(changed)

    def set_ghosted(self, ids) -> None:
        new = set(ids)
        changed, self.ghosted = new ^ self.ghosted, new
        self.apply_styles(changed)

    def set_keepout_visible(self, document, visible: bool) -> None:
        self.show_keepout = visible
        self.update_matrices(document)

    def set_tessellation(self, linear: float, angular: float) -> None:
        if (linear, angular) == (self.linear, self.angular):
            return
        self.linear, self.angular = linear, angular
        for pa in self.parts.values():
            self._remove_actors(pa)
        self.parts.clear()
        self.geometries.clear()
        self._dirty = True

    # ---------------------------------------------------------------- niveaux de détail et lots
    def prepare(self, moving: bool = False) -> bool:
        """À appeler avant chaque rendu : choisit la finesse de chaque géométrie et répartit les pièces entre lots et
        acteurs. ``moving`` : image intermédiaire (navigation, glissement, survol), limitée au budget. Vrai si une image
        plus fine est possible à l'arrêt."""
        if not self.detail:
            for pa in self.parts.values():
                self._set_level(pa, 0)
            return False
        wpp = world_per_pixel(self.renderer) or 1.0
        still = {k: g.wanted(g.size / wpp, STILL_PX) for k, g in self.geometries.items()}
        levels, edges = still, True
        if moving:
            levels, edges = self._within_budget(wpp, still)
        levels = {k: self.geometries[k].available(v) for k, v in levels.items()}
        drawn = (tuple(levels.values()), edges, self.mode)
        if self._dirty or drawn != self._drawn:
            self._apply_levels(levels, edges)
            self._drawn, self._dirty = drawn, False
        return moving and (levels != still or not edges)

    def _within_budget(self, wpp: float, still: dict) -> tuple[dict, bool]:
        """Niveaux les plus fins qui tiennent dans le budget, compte tenu des pièces réellement dans le cadre."""
        total = sum(pa.geometry.weight(still[pa.geometry.key]) for pa in self.parts.values() if pa.visible)
        if total <= self.budget and len(self.parts) < 120:
            return still, True
        seen = self._in_frame()
        cell = STILL_PX
        while True:
            levels = {k: g.wanted(g.size / wpp, cell) for k, g in self.geometries.items()}
            total = sum(n * self.geometries[k].weight(levels[k]) for k, n in seen.items())
            if total <= self.budget or cell >= WORST_PX:
                break
            cell = max(MOVING_PX, cell * 1.6)
        loose = sum(1 for pa in self.parts.values() if pa.visible and not pa.batched)
        return levels, total <= self.budget and loose <= 150

    def _in_frame(self) -> dict[tuple, int]:
        """Nombre de pièces visibles dans le cadre, par géométrie."""
        cam = self.renderer.GetActiveCamera()
        w, h = self.renderer.GetSize()
        out: dict[tuple, int] = {}
        if not cam.GetParallelProjection() or not h:
            for pa in self.parts.values():
                if pa.visible:
                    out[pa.geometry.key] = out.get(pa.geometry.key, 0) + 1
            return out
        half_h = cam.GetParallelScale()
        half_w = half_h * w / h
        fx, fy, fz = cam.GetFocalPoint()
        ux, uy, uz = tf.normalize(cam.GetViewUp())
        rx, ry, rz = tf.normalize(tf.cross(cam.GetDirectionOfProjection(), (ux, uy, uz)))
        for pa in self.parts.values():
            if pa.visible:
                x, y, z = pa.center
                x, y, z, r = x - fx, y - fy, z - fz, pa.geometry.radius
                if abs(x * rx + y * ry + z * rz) <= half_w + r and abs(x * ux + y * uy + z * uz) <= half_h + r:
                    out[pa.geometry.key] = out.get(pa.geometry.key, 0) + 1
        return out

    def _apply_levels(self, levels: dict, edges: bool) -> None:
        groups: dict[tuple, list[PartActors]] = {}
        single: list[PartActors] = []
        for pa in self.parts.values():
            g = pa.geometry
            g.level = levels[g.key]
            # au niveau complet, peu de pièces tiennent à l'écran : VTK écarte lui-même les autres acteurs
            if pa.visible and pa.plain and pa.quat is not None and self.section_plane is None and (g.light or g.level):
                groups.setdefault((id(g), id(pa.look)), []).append(pa)
            else:
                single.append(pa)
        for key, parts in groups.items():
            if len(parts) < BATCH_MIN:
                single += parts
                continue
            batch = self.batches.get(key)
            if batch is None:
                batch = self.batches[key] = _Batch(self.renderer)
            batch.update(parts, parts[0].geometry.level, edges and self.mode != "shaded")
            for pa in parts:
                if not pa.batched:
                    pa.batched = True
                    pa.surface.SetVisibility(False)
                    pa.edges.SetVisibility(False)
        for key in [k for k in self.batches if len(groups.get(k, ())) < BATCH_MIN]:
            self.batches.pop(key).remove()
        for pa in single:
            pa.batched = False
            self._show(pa, edges)
            self._set_level(pa, pa.geometry.level)

    def build_details(self, seconds: float = 0.02) -> bool:
        """Prépare les versions allégées manquantes, par petites tranches de temps. Vrai s'il en reste."""
        end = time.perf_counter() + seconds
        for level in (2, 1, 3):
            for g in self.geometries.values():
                if not g.light and g.levels[level] is None:
                    if time.perf_counter() > end:
                        return True
                    g.build(level, self.section_plane)
                    self._drawn = None
        return False

    def frame_took(self, ms: float) -> None:
        """Ajuste le budget à la carte graphique : réduit dès qu'une image dépasse 60 par seconde, relâché avec prudence."""
        if ms > 18.0:
            self.budget = max(BUDGET_MIN, int(self.budget * 0.8))
        elif ms < 8.0:
            self.budget = min(BUDGET_MAX, int(self.budget * 1.03))

    # ---------------------------------------------------------------- coupe
    def set_section(self, enabled: bool, origin=(0.0, 0.0, 0.0), normal=(1.0, 0.0, 0.0)) -> None:
        if not enabled and self.section_plane is None:
            return
        self._dirty = True
        if enabled and self.section_plane is not None:  # glissement du curseur : le plan est déjà connu des mappers
            self.section_plane.SetOrigin(*origin)
            self.section_plane.SetNormal(*normal)
            return
        plane = None
        if enabled:
            plane = vtkPlane()
            plane.SetOrigin(*origin)
            plane.SetNormal(*normal)
        for g in self.geometries.values():
            for lv in g.levels:
                if lv is not None:
                    for m in lv.mappers():
                        m.AddClippingPlane(plane) if enabled else m.RemoveClippingPlane(self.section_plane)
                    lv.plane = plane
        self.section_plane = plane

    # ---------------------------------------------------------------- utilitaires
    def visible_bounds(self) -> tuple | None:
        b = None
        for pa in self.parts.values():
            if not pa.visible or not pa.geometry.mesh.n_triangles:
                continue
            w = tf.transform_bounds(pa.matrix, pa.geometry.bounds)
            if b is None:
                b = list(w)
            else:
                b = [min(b[0], w[0]), min(b[1], w[1]), min(b[2], w[2]), max(b[3], w[3]), max(b[4], w[4]), max(b[5], w[5])]
        return (b[0], b[3], b[1], b[4], b[2], b[5]) if b else None

    def pick(self, p0: tf.Vec, p1: tf.Vec, ghosts: bool = False, exclude=()) -> dict | None:
        """Première pièce rencontrée par le segment ``p0``-``p1`` : pièce, face, sous-pièce et point d'impact.
        ``exclude`` : pièces transparentes au rayon (celles que l'on est en train de glisser)."""
        if self.section_plane is not None:  # la matière coupée ne se sélectionne pas
            d0, d1 = self.section_plane.EvaluateFunction(p0), self.section_plane.EvaluateFunction(p1)
            if d0 < 0.0 and d1 < 0.0:
                return None
            if d0 * d1 < 0.0:
                cut = tf.add(p0, tf.scale(tf.sub(p1, p0), d0 / (d0 - d1)))
                p0, p1 = (cut, p1) if d0 < 0.0 else (p0, cut)
        candidates = []
        direction = tf.sub(p1, p0)
        length2 = tf.dot(direction, direction) or 1.0
        for pid, pa in self.parts.items():
            if not pa.visible or (pid in self.ghosted and not ghosts) or pid in exclude:
                continue
            v = tf.sub(pa.center, p0)  # tri grossier : sphère englobante
            along = tf.dot(v, direction) / length2
            r = pa.geometry.radius
            if tf.dot(v, v) - along * along * length2 > r * r * 1.0001 + 1e-9:
                continue
            q0, q1 = tf.apply_point(pa.inverse, p0), tf.apply_point(pa.inverse, p1)
            enter = _enters(pa.geometry.bounds, q0, q1)
            if enter is not None:
                candidates.append((enter, pid, q0, q1))
        candidates.sort(key=lambda c: c[0])
        best, best_t = None, 2.0
        for enter, pid, q0, q1 in candidates:
            if enter > best_t:
                break
            g = self.parts[pid].geometry
            t, x, pc, sub, cell = reference(0.0), [0.0] * 3, [0.0] * 3, reference(0), reference(0)
            if g.mesh.n_triangles and g.locator().IntersectWithLine(q0, q1, 1e-6, t, x, pc, sub, cell) and t.get() < best_t:
                best_t = t.get()
                best = (pid, g, tuple(x), cell.get())
        if best is None:
            return None
        pid, g, local, cell = best
        m = self.parts[pid].matrix
        face = g.mesh.tri_faces[cell]
        return {"part_id": pid, "face": face, "subpart": g.subparts[face] if g.subparts is not None else -1,
                "world": tf.apply_point(m, local), "local": local, "matrix": m}

    def mesh_of(self, part_id: str):
        pa = self.parts.get(part_id)
        return pa.geometry.mesh if pa is not None else None


def _subparts(provider, part: Part, face_count: int) -> array | None:
    """Rang du sous-corps de chaque face (dans l'ordre des feuilles de l'arborescence) ; ``None`` pour une pièce simple."""
    bodies = [b for b in provider.bodies(part) if b.is_leaf]
    if not bodies:
        return None
    owner = {f: i for i, b in enumerate(bodies) for f in b.faces}
    fmap = provider.face_map(part) if provider.is_machined(part) else None
    return array("i", [owner.get(f if fmap is None else fmap.get(f, -1), -1) for f in range(face_count)])


def _enters(b: tuple, p: tf.Vec, q: tf.Vec) -> float | None:
    """Paramètre d'entrée du segment dans une boîte alignée, ``None`` s'il la manque."""
    lo, hi = 0.0, 1.0
    for k in range(3):
        d = q[k] - p[k]
        a, c = b[k] - 1e-4 - p[k], b[k + 3] + 1e-4 - p[k]
        if abs(d) < 1e-12:
            if a > 0.0 or c < 0.0:
                return None
            continue
        a, c = a / d, c / d
        if a > c:
            a, c = c, a
        lo, hi = max(lo, a), min(hi, c)
        if lo > hi:
            return None
    return lo
