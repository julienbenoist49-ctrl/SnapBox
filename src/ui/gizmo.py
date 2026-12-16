"""Gizmo 3D épuré : 3 flèches d'axes par défaut ; 3 arcs de rotation sur demande (R, bouton « Rotation ») et 3 poignées
planaires (XY, XZ, YZ) en option (Paramètres ▸ Assemblage).

Rendu dans un calque VTK superposé (toujours visible) ; la détection des poignées se fait en
coordonnées écran (projection), ce qui la rend robuste et indépendante de la taille du modèle.
"""
from __future__ import annotations

import math

from vtkmodules.vtkFiltersCore import vtkAppendPolyData
from vtkmodules.vtkFiltersSources import vtkConeSource, vtkCylinderSource, vtkPlaneSource
from vtkmodules.vtkRenderingCore import vtkActor, vtkPolyDataMapper

from ..core import transform as tf
from ..render.camera import world_per_pixel, world_to_display
from ..render.vtk_utils import lines_polydata, to_vtk_matrix

AXIS_COLORS = {0: (0.89, 0.20, 0.20), 1: (0.18, 0.68, 0.25), 2: (0.17, 0.42, 0.93)}
HIGHLIGHT = (1.0, 0.78, 0.10)
SCREEN_SIZE_PX = 95.0
RING_SEGMENTS = 64
AXES = [(1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)]


def _arrow_polydata():
    """Flèche unitaire le long de +X (tige + cône)."""
    shaft = vtkCylinderSource()
    shaft.SetRadius(0.018)
    shaft.SetHeight(0.78)
    shaft.SetResolution(16)
    shaft.SetCenter(0.0, 0.39, 0.0)
    cone = vtkConeSource()
    cone.SetRadius(0.065)
    cone.SetHeight(0.22)
    cone.SetResolution(24)
    cone.SetCenter(0.0, 0.89, 0.0)
    cone.SetDirection(0.0, 1.0, 0.0)
    app = vtkAppendPolyData()
    app.AddInputConnection(shaft.GetOutputPort())
    app.AddInputConnection(cone.GetOutputPort())
    app.Update()
    return app.GetOutput()


def _axis_rotation(k: int) -> tf.Mat:
    """Oriente la direction +Y des sources VTK vers l'axe k."""
    if k == 0:
        return tf.rot_z(-90.0)
    if k == 1:
        return tf.identity()
    return tf.rot_x(90.0)


class Gizmo:
    def __init__(self, renderer):
        self.renderer = renderer  # calque superposé (même caméra que la scène)
        self.center: tf.Vec = (0.0, 0.0, 0.0)
        self.size = 10.0
        self.visible = False
        self.active: tuple[str, int] | None = None
        self.hover: tuple[str, int] | None = None
        self.show_rotation = False  # arcs de rotation : seulement sur demande
        self.show_planes = False  # poignées planaires : option
        self.actors: dict[tuple[str, int], vtkActor] = {}
        self._base: dict[tuple[str, int], tf.Mat] = {}
        arrow = _arrow_polydata()
        for k in range(3):
            a = self._make_actor(arrow, AXIS_COLORS[k])
            self.actors[("axis", k)] = a
            self._base[("axis", k)] = _axis_rotation(k)
        # poignées planaires : plan normal à l'axe k
        for k in range(3):
            plane = vtkPlaneSource()
            i, j = [a for a in range(3) if a != k]
            o = [0.0, 0.0, 0.0]
            p1 = [0.0, 0.0, 0.0]
            p2 = [0.0, 0.0, 0.0]
            o[i], o[j] = 0.22, 0.22
            p1[i], p1[j] = 0.42, 0.22
            p2[i], p2[j] = 0.22, 0.42
            plane.SetOrigin(*o)
            plane.SetPoint1(*p1)
            plane.SetPoint2(*p2)
            plane.Update()
            a = self._make_actor(plane.GetOutput(), AXIS_COLORS[k], opacity=0.55)
            self.actors[("plane", k)] = a
            self._base[("plane", k)] = tf.identity()
        # arcs de rotation : cercle dans le plan normal à l'axe k
        for k in range(3):
            pts = self.ring_points_local(k, 0.72)
            segs = [(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))]
            a = self._make_actor(lines_polydata(segs), AXIS_COLORS[k])
            a.GetProperty().SetLineWidth(3.0)
            a.GetProperty().LightingOff()
            self.actors[("ring", k)] = a
            self._base[("ring", k)] = tf.identity()
        for a in self.actors.values():
            a.SetVisibility(False)
            renderer.AddActor(a)

    def _make_actor(self, polydata, color, opacity: float = 1.0) -> vtkActor:
        m = vtkPolyDataMapper()
        m.SetInputData(polydata)
        a = vtkActor()
        a.SetMapper(m)
        p = a.GetProperty()
        p.SetColor(*color)
        p.SetOpacity(opacity)
        p.SetAmbient(0.45)
        p.SetDiffuse(0.7)
        a.PickableOff()
        return a

    @staticmethod
    def ring_points_local(k: int, radius: float) -> list[tf.Vec]:
        i, j = [a for a in range(3) if a != k]
        pts = []
        for s in range(RING_SEGMENTS):
            t = 2 * math.pi * s / RING_SEGMENTS
            p = [0.0, 0.0, 0.0]
            p[i] = radius * math.cos(t)
            p[j] = radius * math.sin(t)
            pts.append(tuple(p))
        return pts

    # ---------------------------------------------------------------- affichage
    def shown(self, kind: str) -> bool:
        """La poignée de ce genre fait partie du Gizmo affiché (flèches toujours, arcs et carrés sur option)."""
        return kind == "axis" or (kind == "ring" and self.show_rotation) or (kind == "plane" and self.show_planes)

    def show(self, center: tf.Vec | None) -> None:
        self.visible = center is not None
        if center is not None:
            self.center = tuple(center)
        for (kind, _k), a in self.actors.items():
            a.SetVisibility(self.visible and self.shown(kind))
        self.update_scale(None)

    def update_scale(self, scene_renderer) -> None:
        if not self.visible:
            return
        if scene_renderer is not None:
            self.size = SCREEN_SIZE_PX * world_per_pixel(scene_renderer, self.center)
        m = tf.mul(tf.translation(*self.center), _scale(self.size))
        for key, a in self.actors.items():
            a.SetUserMatrix(to_vtk_matrix(tf.mul(m, self._base[key])))
        self._restyle()

    def _restyle(self) -> None:
        for (kind, k), a in self.actors.items():
            hot = (kind, k) == self.hover or (kind, k) == self.active
            a.GetProperty().SetColor(*(HIGHLIGHT if hot else AXIS_COLORS[k]))
            if kind == "ring":
                a.GetProperty().SetLineWidth(5.0 if hot else 3.0)

    def set_hover(self, handle) -> bool:
        if handle == self.hover:
            return False
        self.hover = handle
        self._restyle()
        return True

    # ---------------------------------------------------------------- détection écran
    def hit(self, renderer, x: float, y: float, tol: float = 9.0):
        """Poignée sous le pointeur (coordonnées d'affichage VTK) ou ``None``."""
        if not self.visible:
            return None
        c = self.center
        s = self.size
        best = None
        best_d = tol
        # plans d'abord (zones pleines)
        for k in range(3 if self.show_planes else 0):
            i, j = [a for a in range(3) if a != k]
            corners = []
            for u, v in ((0.22, 0.22), (0.42, 0.22), (0.42, 0.42), (0.22, 0.42)):
                p = [c[0], c[1], c[2]]
                p[i] += u * s
                p[j] += v * s
                d = world_to_display(renderer, p)
                corners.append((d[0], d[1]))
            if _point_in_quad((x, y), corners):
                return ("plane", k)
        for k in range(3):
            p0 = world_to_display(renderer, tf.add(c, tf.scale(AXES[k], 0.12 * s)))
            p1 = world_to_display(renderer, tf.add(c, tf.scale(AXES[k], 1.0 * s)))
            if abs(p1[0] - p0[0]) + abs(p1[1] - p0[1]) < 10.0:
                continue  # flèche pointée vers l'observateur : rien à glisser, le clic va à la pièce
            d = _seg_dist((x, y), (p0[0], p0[1]), (p1[0], p1[1]))
            if d < best_d:
                best, best_d = ("axis", k), d
        for k in range(3 if self.show_rotation else 0):
            pts = [world_to_display(renderer, tf.add(c, tf.scale(p, s))) for p in self.ring_points_local(k, 0.72)]
            o = world_to_display(renderer, c)
            area = abs(sum(pts[n][0] * pts[n - 1][1] - pts[n - 1][0] * pts[n][1] for n in range(len(pts)))) / 2.0
            radius = max(math.hypot(p[0] - o[0], p[1] - o[1]) for p in pts)
            if area < 0.15 * math.pi * radius * radius:
                continue  # anneau vu par la tranche : une ligne qui traverse la pièce, sans rotation pilotable
            for n in range(len(pts)):
                a, b = pts[n], pts[(n + 1) % len(pts)]
                d = _seg_dist((x, y), (a[0], a[1]), (b[0], b[1]))
                if d < best_d:
                    best, best_d = ("ring", k), d
        return best


def _scale(s: float) -> tf.Mat:
    return (s, 0.0, 0.0, 0.0, 0.0, s, 0.0, 0.0, 0.0, 0.0, s, 0.0, 0.0, 0.0, 0.0, 1.0)


def _seg_dist(p, a, b) -> float:
    ax, ay = a
    bx, by = b
    px, py = p
    dx, dy = bx - ax, by - ay
    l2 = dx * dx + dy * dy
    if l2 < 1e-12:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / l2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _point_in_quad(p, quad) -> bool:
    x, y = p
    inside = False
    n = len(quad)
    for i in range(n):
        x1, y1 = quad[i]
        x2, y2 = quad[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            xi = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < xi:
                inside = not inside
    return inside
