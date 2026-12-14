"""Scène VTK d'un document SnapBox (sans Qt).

* Instanciation partagée : un seul ``vtkPolyData`` + mapper par géométrie (clé ``geom_key``), un
  ``vtkActor`` par instance positionné par sa matrice monde (``UserMatrix``).
* Modes d'affichage : ombré + arêtes, ombré, filaire, rayons X.
* Surbrillance (survol, sélection, collisions), plan de coupe, vue éclatée, zones Keep-Out.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from vtkmodules.vtkCommonDataModel import vtkPlane
from vtkmodules.vtkFiltersSources import vtkCubeSource
from vtkmodules.vtkRenderingCore import (
    vtkActor,
    vtkMapper,
    vtkPolyDataMapper,
    vtkRenderer,
)

from ..core import transform as tf
from ..core.assembly import Part
from .vtk_utils import edges_polydata, face_color_array, mesh_polydata, to_vtk_matrix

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
COLLISION_COLOR = (0.92, 0.12, 0.12, 1.0)
KEEPOUT_COLOR = (1.0, 0.55, 0.0, 1.0)

vtkMapper.SetResolveCoincidentTopologyToPolygonOffset()
vtkMapper.SetResolveCoincidentTopologyPolygonOffsetParameters(1.0, 1.0)
vtkMapper.SetResolveCoincidentTopologyLineOffsetParameters(-1.0, -4.0)


@dataclass
class _Geometry:
    surface: vtkPolyDataMapper
    edges: vtkPolyDataMapper
    colored: dict = field(default_factory=dict)  # signature couleurs -> mapper avec scalaires
    mesh: object = None
    polydata: object = None


@dataclass
class PartActors:
    part_id: str
    surface: vtkActor
    edges: vtkActor
    key: tuple  # géométrie partagée : (clé B-Rep, faces masquées)
    color_sig: tuple
    body: tuple
    face_colors: dict
    keepout: vtkActor | None = None


def apply_background(renderer: vtkRenderer, theme: str, transparent: bool = False) -> None:
    bottom, top = BACKGROUNDS.get(theme, BACKGROUNDS["gradient_light"])
    renderer.SetBackground(*bottom)
    renderer.SetBackground2(*top)
    renderer.SetGradientBackground(top != bottom and not transparent)
    renderer.SetBackgroundAlpha(0.0 if transparent else 1.0)


class SceneView:
    """Synchronise les acteurs VTK d'un renderer avec l'assemblage d'un document."""

    def __init__(self, renderer: vtkRenderer):
        self.renderer = renderer
        self.geometries: dict[tuple, _Geometry] = {}
        self.parts: dict[str, PartActors] = {}
        self.actor_part: dict[vtkActor, str] = {}
        self.mode = "shaded_edges"
        self.selection: set[str] = set()
        self.hover: set[str] = set()  # pièces du bloc sous le pointeur
        self.tints: dict[str, tuple] = {}
        self.offsets: dict[str, tf.Vec] = {}
        self.show_keepout = False
        self.section_plane: vtkPlane | None = None
        self.linear = 0.1
        self.angular = 0.5
        self.ghosted: set[str] = set()
        self.focus: tuple[str, frozenset[int]] | None = None  # sous-corps mis en évidence : (pièce, faces)

    # ---------------------------------------------------------------- géométrie partagée
    def _geometry(self, document, part: Part, key: tuple) -> _Geometry:
        g = self.geometries.get(key)
        if g is not None:
            return g
        mesh = document.provider.visible_mesh(part, self.linear, self.angular)
        pd = mesh_polydata(mesh)
        sm = vtkPolyDataMapper()
        sm.SetInputData(pd)
        sm.ScalarVisibilityOff()
        em = vtkPolyDataMapper()
        em.SetInputData(edges_polydata(mesh))
        em.ScalarVisibilityOff()
        g = _Geometry(sm, em, {}, mesh, pd)
        if self.section_plane is not None:
            sm.AddClippingPlane(self.section_plane)
            em.AddClippingPlane(self.section_plane)
        self.geometries[key] = g
        return g

    def _colored_mapper(self, g: _Geometry, body: tuple, face_colors: dict) -> vtkPolyDataMapper:
        sig = (tuple(round(v, 4) for v in body), tuple(sorted((k, tuple(round(x, 4) for x in v)) for k, v in face_colors.items())))
        m = g.colored.get(sig)
        if m is not None:
            return m
        from vtkmodules.vtkCommonDataModel import vtkPolyData

        pd = vtkPolyData()
        pd.ShallowCopy(g.polydata)
        pd.GetCellData().SetScalars(face_color_array(g.mesh, body, face_colors))
        m = vtkPolyDataMapper()
        m.SetInputData(pd)
        m.SetScalarModeToUseCellData()
        m.SetColorModeToDirectScalars()
        m.ScalarVisibilityOn()
        if self.section_plane is not None:
            m.AddClippingPlane(self.section_plane)
        g.colored[sig] = m
        return m

    # ---------------------------------------------------------------- synchronisation
    def sync(self, document) -> None:
        asm = document.assembly
        alive: set[str] = set()
        for part in asm.parts():
            alive.add(part.id)
            info = document.provider.info(part)
            body, face_colors = document.provider.display_colors(part, info)
            key = (part.geom_key(), document.provider.hidden_faces(part))
            sig = (tuple(body), tuple(sorted(face_colors.items())))
            pa = self.parts.get(part.id)
            if pa is None or pa.color_sig != sig or pa.key != key:
                if pa is not None:
                    self._remove_actors(pa)
                pa = self._create_actors(document, part, key, body, face_colors, sig)
                self.parts[part.id] = pa
            self._update_keepout(document, part, pa, info)
        for pid in [p for p in self.parts if p not in alive]:
            self._remove_actors(self.parts.pop(pid))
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

    def _create_actors(self, document, part: Part, key: tuple, body, face_colors, sig) -> PartActors:
        g = self._geometry(document, part, key)
        surf = vtkActor()
        edges = vtkActor()
        edges.SetMapper(g.edges)
        edges.PickableOff()
        ep = edges.GetProperty()
        ep.SetColor(*EDGE_COLOR)
        ep.SetLineWidth(1.3)
        ep.LightingOff()
        pa = PartActors(part.id, surf, edges, key, sig, tuple(body), dict(face_colors))
        self.renderer.AddActor(surf)
        self.renderer.AddActor(edges)
        self.actor_part[surf] = part.id
        return pa

    def _remove_actors(self, pa: PartActors) -> None:
        for a in (pa.surface, pa.edges, pa.keepout):
            if a is not None:
                self.renderer.RemoveActor(a)
        self.actor_part.pop(pa.surface, None)

    def _purge_geometries(self) -> None:
        used = {pa.key for pa in self.parts.values()}
        for k in [k for k in self.geometries if k not in used]:
            del self.geometries[k]

    def _update_keepout(self, document, part: Part, pa: PartActors, info) -> None:
        ko = info.keepout
        if ko is None:
            if pa.keepout is not None:
                self.renderer.RemoveActor(pa.keepout)
                pa.keepout = None
            return
        if pa.keepout is None:
            cube = vtkCubeSource()
            a = vtkActor()
            m = vtkPolyDataMapper()
            m.SetInputConnection(cube.GetOutputPort())
            a.SetMapper(m)
            a._cube = cube  # garde la source en vie
            p = a.GetProperty()
            p.SetColor(*KEEPOUT_COLOR[:3])
            p.SetOpacity(0.18)
            p.SetEdgeVisibility(True)
            p.SetEdgeColor(*KEEPOUT_COLOR[:3])
            p.SetLineWidth(1.5)
            a.PickableOff()
            self.renderer.AddActor(a)
            pa.keepout = a
        cube = pa.keepout._cube
        (x0, y0, z0), (x1, y1, z1) = ko.min, ko.max
        cube.SetBounds(min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1), min(z0, z1), max(z0, z1))
        cube.Update()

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
            vm = to_vtk_matrix(m)
            pa.surface.SetUserMatrix(vm)
            pa.edges.SetUserMatrix(vm)
            if pa.keepout is not None:
                pa.keepout.SetUserMatrix(vm)
            visible = asm.is_visible(pid)
            pa.surface.SetVisibility(visible)  # filaire : surface quasi invisible mais sélectionnable
            pa.edges.SetVisibility(visible and self.mode != "shaded")
            if pa.keepout is not None:
                pa.keepout.SetVisibility(visible and self.show_keepout)

    def set_offsets(self, document, offsets: dict[str, tf.Vec]) -> None:
        self.offsets = dict(offsets)
        self.update_matrices(document)

    def set_part_matrix(self, part_id: str, m: tf.Mat) -> None:
        """Mise à jour rapide pendant un glissement (aperçu, sans modifier le modèle)."""
        pa = self.parts.get(part_id)
        if pa is None:
            return
        vm = to_vtk_matrix(m)
        pa.surface.SetUserMatrix(vm)
        pa.edges.SetUserMatrix(vm)
        if pa.keepout is not None:
            pa.keepout.SetUserMatrix(vm)

    # ---------------------------------------------------------------- styles
    def set_mode(self, mode: str, document=None) -> None:
        if mode not in DISPLAY_MODES:
            return
        self.mode = mode
        if document is not None:
            self.update_matrices(document)
        self.apply_styles()

    def apply_styles(self) -> None:
        xray = self.mode == "xray"
        for pid, pa in self.parts.items():
            g = self.geometries.get(pa.key)
            if g is None:
                continue
            tint = self.tints.get(pid)
            selected = pid in self.selection
            prop = pa.surface.GetProperty()
            if self.focus is not None and self.focus[0] == pid:  # seul le sous-corps inspecté prend la couleur de sélection
                colors = {**pa.face_colors, **{f: (*SELECT_COLOR, 1.0) for f in self.focus[1]}}
                pa.surface.SetMapper(self._colored_mapper(g, pa.body, colors))
                opacity = pa.body[3] if len(pa.body) > 3 else 1.0
            elif selected or tint is not None:
                pa.surface.SetMapper(g.surface)
                col = SELECT_COLOR if selected else tint[:3]
                if selected and tint is not None:
                    col = tuple(0.5 * a + 0.5 * b for a, b in zip(SELECT_COLOR, tint[:3]))
                prop.SetColor(*col)
                opacity = 1.0
            elif pa.face_colors:
                pa.surface.SetMapper(self._colored_mapper(g, pa.body, pa.face_colors))
                opacity = pa.body[3] if len(pa.body) > 3 else 1.0
            else:
                pa.surface.SetMapper(g.surface)
                prop.SetColor(*pa.body[:3])
                opacity = pa.body[3] if len(pa.body) > 3 else 1.0
            if xray:
                opacity = min(opacity, 0.22)
            elif self.mode == "wireframe":
                opacity = 0.03
            if pid in self.ghosted:
                opacity = min(opacity, 0.12)
            prop.SetOpacity(opacity)
            prop.SetAmbient(0.35 if pid in self.hover else 0.12)
            prop.SetDiffuse(0.85)
            prop.SetSpecular(0.25)
            prop.SetSpecularPower(30.0)
            ep = pa.edges.GetProperty()
            if pid in self.hover:
                ep.SetColor(*HOVER_EDGE)
                ep.SetLineWidth(2.2)
            elif selected:
                ep.SetColor(0.05, 0.30, 0.75)
                ep.SetLineWidth(1.8)
            else:
                ep.SetColor(*(EDGE_COLOR if not xray else (0.25, 0.30, 0.40)))
                ep.SetLineWidth(1.2)
            ep.SetOpacity(0.35 if pid in self.ghosted else 1.0)

    def set_selection(self, ids) -> None:
        self.selection = set(ids) & set(self.parts)
        self.apply_styles()

    def set_focus(self, part_id: str | None, faces=()) -> None:
        """Met un sous-corps en évidence dans sa pièce (``None`` : retour à la surbrillance normale)."""
        focus = (part_id, frozenset(faces)) if part_id in self.parts and faces else None
        if focus != self.focus:
            self.focus = focus
            self.apply_styles()

    def set_hover(self, part_ids) -> bool:
        ids = set(part_ids or ())
        if ids == self.hover:
            return False
        self.hover = ids
        self.apply_styles()
        return True

    def set_tints(self, tints: dict[str, tuple]) -> None:
        self.tints = dict(tints)
        self.apply_styles()

    def set_ghosted(self, ids) -> None:
        self.ghosted = set(ids)
        self.apply_styles()

    def set_keepout_visible(self, document, visible: bool) -> None:
        self.show_keepout = visible
        self.update_matrices(document)

    def set_tessellation(self, linear: float, angular: float) -> None:
        if (linear, angular) == (self.linear, self.angular):
            return
        self.linear, self.angular = linear, angular
        for pa in list(self.parts.values()):
            self._remove_actors(pa)
        self.parts.clear()
        self.geometries.clear()

    # ---------------------------------------------------------------- coupe
    def set_section(self, enabled: bool, origin=(0.0, 0.0, 0.0), normal=(1.0, 0.0, 0.0)) -> None:
        mappers = []
        for g in self.geometries.values():
            mappers += [g.surface, g.edges, *g.colored.values()]
        if self.section_plane is not None:
            for m in mappers:
                m.RemoveClippingPlane(self.section_plane)
        if not enabled:
            self.section_plane = None
            return
        plane = vtkPlane()
        plane.SetOrigin(*origin)
        plane.SetNormal(*normal)
        self.section_plane = plane
        for m in mappers:
            m.AddClippingPlane(plane)

    # ---------------------------------------------------------------- utilitaires
    def visible_bounds(self) -> tuple | None:
        b = None
        for pa in self.parts.values():
            if not (pa.surface.GetVisibility() or pa.edges.GetVisibility()):
                continue
            ab = pa.surface.GetBounds()
            if ab is None or ab[0] > ab[1]:
                continue
            if b is None:
                b = list(ab)
            else:
                b = [min(b[0], ab[0]), max(b[1], ab[1]), min(b[2], ab[2]), max(b[3], ab[3]), min(b[4], ab[4]), max(b[5], ab[5])]
        return tuple(b) if b else None

    def part_of_actor(self, actor) -> str | None:
        return self.actor_part.get(actor)

    def mesh_of(self, part_id: str):
        pa = self.parts.get(part_id)
        if pa is None:
            return None
        g = self.geometries.get(pa.key)
        return g.mesh if g is not None else None

    def surface_actors(self) -> list[vtkActor]:
        return [pa.surface for pa in self.parts.values() if pa.surface.GetVisibility()]
