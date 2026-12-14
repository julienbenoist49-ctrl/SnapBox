"""ViewCube interactif (façon FreeCAD) dans le coin supérieur droit du viewport.

* cube chanfreiné à 26 zones cliquables : 6 faces libellées, 12 arêtes, 8 coins ;
* synchronisé en temps réel avec la caméra de la scène ;
* flèches de rotation à 90° autour du cube, deux flèches de roulis et bouton « maison » (isométrique).

Le cube vit dans son propre renderer VTK superposé. La détection sous le pointeur est une simple
projection orthographique calculée ici : elle ne dépend ni d'OpenGL ni d'un picker VTK.
"""
from __future__ import annotations

import math
from itertools import product

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPen
from vtkmodules.vtkCommonCore import vtkPoints
from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkImageData, vtkPolyData
from vtkmodules.vtkFiltersCore import vtkTriangleFilter
from vtkmodules.vtkRenderingCore import (
    vtkActor,
    vtkActor2D,
    vtkCoordinate,
    vtkPolyDataMapper,
    vtkPolyDataMapper2D,
    vtkRenderer,
    vtkTexture,
)

from ..core import transform as tf
from ..render.camera import STANDARD_VIEWS
from ..render.vtk_utils import float_array

SIZE_PX = 150.0  # côté de la zone (pixels logiques)
MARGIN_PX = 6.0
INSET = 0.66  # demi-côté des faces ; le reste forme les chanfreins (arêtes et coins)
HALF_VIEW = 2.25  # demi-hauteur visible en unités du cube
CONTROL_RADIUS = 0.14

FACE_LABELS = {"front": "AVANT", "back": "ARRIÈRE", "left": "GAUCHE", "right": "DROITE", "top": "DESSUS", "bottom": "DESSOUS"}

FACE_COLOR = (1.0, 1.0, 1.0)
EDGE_COLOR = (0.80, 0.84, 0.90)
CORNER_COLOR = (0.70, 0.75, 0.83)
HOVER_COLOR = (0.47, 0.70, 1.0)
LINE_COLOR = (0.38, 0.44, 0.54)
CONTROL_COLOR = (0.36, 0.43, 0.55)
CONTROL_HOVER = (0.10, 0.34, 0.86)

#: nom -> (position normalisée, info-bulle)
CONTROLS = {
    "up": ((0.0, 0.88), "Pivoter de 90° vers le haut"),
    "down": ((0.0, -0.88), "Pivoter de 90° vers le bas"),
    "left": ((-0.88, 0.0), "Pivoter de 90° vers la gauche"),
    "right": ((0.88, 0.0), "Pivoter de 90° vers la droite"),
    "home": ((-0.80, 0.80), "Vue isométrique (0)"),
    "ccw": ((-0.76, -0.76), "Tourner la vue de 90° (sens antihoraire)"),
    "cw": ((0.76, -0.76), "Tourner la vue de 90° (sens horaire)"),
}

Key = tuple[int, int, int]


# ---------------------------------------------------------------------- géométrie pure (testable sans OpenGL)
def element_polygon(key: Key) -> list[tf.Vec]:
    """Sommets de la zone ``key`` du cube chanfreiné, dans le sens trigonométrique vu de l'extérieur."""
    n = sum(1 for c in key if c)
    free = [i for i in range(3) if key[i] == 0]
    fixed = [i for i in range(3) if key[i] != 0]
    pts: list[list[float]] = []
    if n == 1:
        k = fixed[0]
        for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
            p = [0.0, 0.0, 0.0]
            p[k], p[free[0]], p[free[1]] = float(key[k]), a * INSET, b * INSET
            pts.append(p)
    elif n == 2:
        i, j = fixed
        f = free[0]
        for s, outer in ((-1, i), (1, i), (1, j), (-1, j)):
            p = [0.0, 0.0, 0.0]
            p[i] = key[i] * (1.0 if outer == i else INSET)
            p[j] = key[j] * (1.0 if outer == j else INSET)
            p[f] = s * INSET
            pts.append(p)
    else:
        for outer in range(3):
            pts.append([key[i] * (1.0 if i == outer else INSET) for i in range(3)])
    poly = [tuple(p) for p in pts]
    normal = tf.cross(tf.sub(poly[1], poly[0]), tf.sub(poly[2], poly[0]))
    return poly if tf.dot(normal, key) > 0 else poly[::-1]


ELEMENTS: dict[Key, list[tf.Vec]] = {
    k: element_polygon(k) for k in product((-1, 0, 1), repeat=3) if any(k)
}


def view_for(key: Key) -> tuple[tf.Vec, tf.Vec]:
    """(direction vers l'observateur, vecteur haut) de la vue ouverte par un clic sur une zone du cube."""
    for d, up, _label, _k in STANDARD_VIEWS.values():
        if sum(abs(c) for c in key) == 1 and tf.dot(d, key) > 0.999:
            return d, up
    return tf.normalize(tuple(float(c) for c in key)), (0.0, 0.0, 1.0)


def rotated_view(direction: tf.Vec, up: tf.Vec, control: str) -> tuple[tf.Vec, tf.Vec]:
    """Vue obtenue depuis la vue courante par une flèche de rotation à 90°."""
    d = tf.normalize(direction)
    u = tf.normalize(tf.sub(up, tf.scale(d, tf.dot(up, d))))
    right = tf.cross(u, d)
    axis, angle = {"right": (u, 90.0), "left": (u, -90.0), "up": (right, -90.0), "down": (right, 90.0),
                   "cw": (d, 90.0), "ccw": (d, -90.0)}[control]
    m = tf.rotation(axis, angle)

    def clean(v):
        return tuple(0.0 if abs(c) < 1e-9 else c for c in tf.normalize(tf.apply_vector(m, v)))

    return clean(d), clean(u)


def hit_test(nx: float, ny: float, direction: tf.Vec, up: tf.Vec):
    """Zone sous le point normalisé (``-1..1``) : ``("control", nom)``, ``("cube", clé)`` ou ``None``."""
    for name, ((cx, cy), _tip) in CONTROLS.items():
        if math.hypot(nx - cx, ny - cy) <= CONTROL_RADIUS:
            return "control", name
    d = tf.normalize(direction)
    u = tf.normalize(tf.sub(up, tf.scale(d, tf.dot(up, d))))
    right = tf.cross(u, d)
    x, y = nx * HALF_VIEW, ny * HALF_VIEW
    for key, poly in ELEMENTS.items():
        if tf.dot(tf.normalize(key), d) <= 0.05:
            continue
        if _inside([(tf.dot(p, right), tf.dot(p, u)) for p in poly], x, y):
            return "cube", key
    return None


def _inside(poly, x: float, y: float) -> bool:
    inside = False
    for i, (x1, y1) in enumerate(poly):
        x2, y2 = poly[(i + 1) % len(poly)]
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def describe(hit) -> str:
    if hit is None:
        return ""
    kind, value = hit
    if kind == "control":
        return CONTROLS[value][1]
    names = {(0, -1, 0): "avant", (0, 1, 0): "arrière", (-1, 0, 0): "gauche", (1, 0, 0): "droite", (0, 0, 1): "dessus", (0, 0, -1): "dessous"}
    parts = [names[tuple(value[i] if i == k else 0 for i in range(3))] for k in (1, 0, 2) if value[k]]
    return "Vue " + " / ".join(parts)


# ---------------------------------------------------------------------- construction VTK
def _polydata(polygons, tcoords=None) -> vtkPolyData:
    pts = vtkPoints()
    cells = vtkCellArray()
    for poly in polygons:
        cells.InsertNextCell(len(poly))
        for p in poly:
            cells.InsertCellPoint(pts.InsertNextPoint(*p))
    pd = vtkPolyData()
    pd.SetPoints(pts)
    pd.SetPolys(cells)
    if tcoords:
        pd.GetPointData().SetTCoords(float_array([c for t in tcoords for c in t], 2, "tcoords"))
    return pd


def _label_texture(text: str, size: int = 256) -> vtkTexture:
    """Texture d'une face : fond clair et libellé centré (accents compris)."""
    img = QImage(size, size, QImage.Format_RGBA8888)
    img.fill(QColor("#f4f7fc"))
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.TextAntialiasing)
    font = QFont("Segoe UI")
    font.setBold(True)
    px = 64
    font.setPixelSize(px)
    while px > 20 and QFontMetricsF(font).horizontalAdvance(text) > size * 0.90:
        px -= 2
        font.setPixelSize(px)
    p.setFont(font)
    p.setPen(QPen(QColor("#1f3b70")))
    p.drawText(QRectF(0, 0, size, size), Qt.AlignCenter, text)
    p.end()
    img = img.flipped(Qt.Vertical) if hasattr(img, "flipped") else img.mirrored(False, True)  # VTK : origine en bas
    data = vtkImageData()
    data.SetDimensions(size, size, 1)
    data.AllocateScalars(3, 4)  # VTK_UNSIGNED_CHAR, RVBA
    memoryview(data.GetPointData().GetScalars()).cast("B")[:] = bytes(img.constBits())
    tex = vtkTexture()
    tex.SetInputData(data)
    tex.InterpolateOn()
    tex.MipmapOn()
    return tex


def _arc_arrow(cx: float, cy: float, clockwise: bool) -> list[list[tuple[float, float, float]]]:
    """Flèche courbe (ruban + pointe) centrée en ``(cx, cy)``."""
    r0, r1 = 0.055, 0.092
    start, span = (200.0, -230.0) if clockwise else (-20.0, 230.0)
    quads = []
    steps = 14
    for i in range(steps):
        a0, a1 = (math.radians(start + span * t / steps) for t in (i, i + 1))
        quads.append([(cx + r * math.cos(a), cy + r * math.sin(a), 0.0) for r, a in ((r0, a0), (r1, a0), (r1, a1), (r0, a1))])
    end = math.radians(start + span)
    tangent = end + (math.pi / 2 if span > 0 else -math.pi / 2)
    mid = ((r0 + r1) / 2 * math.cos(end) + cx, (r0 + r1) / 2 * math.sin(end) + cy)
    tip = (mid[0] + 0.085 * math.cos(tangent), mid[1] + 0.085 * math.sin(tangent), 0.0)
    b = 0.055
    quads.append([(mid[0] + b * math.cos(end), mid[1] + b * math.sin(end), 0.0), tip,
                  (mid[0] - b * math.cos(end), mid[1] - b * math.sin(end), 0.0)])
    return quads


def _control_shape(name: str) -> list[list[tuple[float, float, float]]]:
    (cx, cy), _tip = CONTROLS[name]
    if name in ("cw", "ccw"):
        return _arc_arrow(cx, cy, name == "cw")
    if name == "home":
        roof = [(cx - 0.12, cy, 0.0), (cx + 0.12, cy, 0.0), (cx, cy + 0.11, 0.0)]
        left = [(cx - 0.08, cy - 0.10, 0.0), (cx - 0.025, cy - 0.10, 0.0), (cx - 0.025, cy, 0.0), (cx - 0.08, cy, 0.0)]
        right = [(cx + 0.025, cy - 0.10, 0.0), (cx + 0.08, cy - 0.10, 0.0), (cx + 0.08, cy, 0.0), (cx + 0.025, cy, 0.0)]
        lintel = [(cx - 0.025, cy - 0.035, 0.0), (cx + 0.025, cy - 0.035, 0.0), (cx + 0.025, cy, 0.0), (cx - 0.025, cy, 0.0)]
        return [roof, left, right, lintel]
    ux, uy = {"up": (0, 1), "down": (0, -1), "left": (-1, 0), "right": (1, 0)}[name]
    return [[(cx + 0.075 * ux, cy + 0.075 * uy, 0.0),
             (cx - 0.05 * ux - 0.11 * uy, cy - 0.05 * uy - 0.11 * ux, 0.0),
             (cx - 0.05 * ux + 0.11 * uy, cy - 0.05 * uy + 0.11 * ux, 0.0)]]


class ViewCube:
    def __init__(self, renwin, layer: int):
        self.renwin = renwin
        self.renderer = vtkRenderer()
        self.renderer.SetLayer(layer)
        self.renderer.InteractiveOff()
        cam = self.renderer.GetActiveCamera()
        cam.SetParallelProjection(True)
        cam.SetParallelScale(HALF_VIEW)
        renwin.AddRenderer(self.renderer)
        self.direction: tf.Vec = STANDARD_VIEWS["iso"][0]
        self.up: tf.Vec = (0.0, 0.0, 1.0)
        self.hover = None
        self._zone = (0.0, 0.0, 1.0)  # x0, y0, côté en pixels écran
        self._cube_actors: dict[Key, vtkActor] = {}
        self._controls: dict[str, vtkActor2D] = {}
        self._build()
        self.sync(None)

    # ---------------------------------------------------------------- construction
    def _build(self) -> None:
        faces = {tuple(int(round(c)) for c in d): name for name, (d, _u, _l, _k) in STANDARD_VIEWS.items() if name in FACE_LABELS}
        for key, poly in ELEMENTS.items():
            actor = vtkActor()
            mapper = vtkPolyDataMapper()
            name = faces.get(key)
            tcoords = None
            if name is not None:
                d, up = view_for(key)
                right = tf.cross(up, d)
                tcoords = [((tf.dot(p, right) / INSET + 1.0) / 2.0, (tf.dot(p, up) / INSET + 1.0) / 2.0) for p in poly]
                actor.SetTexture(_label_texture(FACE_LABELS[name]))
            mapper.SetInputData(_polydata([poly], tcoords))
            actor.SetMapper(mapper)
            pr = actor.GetProperty()
            pr.SetColor(*self._base_color(key))
            pr.SetAmbient(0.62)
            pr.SetDiffuse(0.42)
            pr.SetEdgeVisibility(True)
            pr.SetEdgeColor(*LINE_COLOR)
            pr.SetLineWidth(1.0)
            pr.BackfaceCullingOn()
            actor.PickableOff()
            self._cube_actors[key] = actor
            self.renderer.AddActor(actor)
        for name in CONTROLS:
            tri = vtkTriangleFilter()
            tri.SetInputData(_polydata([[((x + 1) / 2, (y + 1) / 2, 0.0) for x, y, _z in poly] for poly in _control_shape(name)]))
            tri.Update()
            coord = vtkCoordinate()
            coord.SetCoordinateSystemToNormalizedViewport()
            m = vtkPolyDataMapper2D()
            m.SetInputData(tri.GetOutput())
            m.SetTransformCoordinate(coord)
            a = vtkActor2D()
            a.SetMapper(m)
            a.GetProperty().SetColor(*CONTROL_COLOR)
            a.GetProperty().SetOpacity(0.85)
            self._controls[name] = a
            self.renderer.AddActor2D(a)

    @staticmethod
    def _base_color(key: Key):
        return {1: FACE_COLOR, 2: EDGE_COLOR, 3: CORNER_COLOR}[sum(1 for c in key if c)]

    # ---------------------------------------------------------------- synchronisation
    def layout(self, width: float, height: float, ratio: float) -> None:
        """Garde une taille constante en pixels quel que soit le redimensionnement du viewport."""
        side = min(SIZE_PX * ratio, width * 0.45, height * 0.45)
        x0 = max(0.0, width - side - MARGIN_PX * ratio)
        y0 = max(0.0, height - side - MARGIN_PX * ratio)
        if (x0, y0, side) == self._zone or width < 2 or height < 2:
            return
        self._zone = (x0, y0, side)
        self.renderer.SetViewport(x0 / width, y0 / height, (x0 + side) / width, (y0 + side) / height)

    def sync(self, camera) -> None:
        """Aligne le cube sur la caméra de la scène."""
        if camera is not None:
            self.direction = tf.normalize(tf.sub(camera.GetPosition(), camera.GetFocalPoint()))
            self.up = tf.normalize(camera.GetViewUp())
        cam = self.renderer.GetActiveCamera()
        cam.SetFocalPoint(0.0, 0.0, 0.0)
        cam.SetPosition(*tf.scale(self.direction, 10.0))
        cam.SetViewUp(*self.up)
        cam.SetClippingRange(1.0, 20.0)

    # ---------------------------------------------------------------- pointeur
    def contains(self, x: float, y: float) -> bool:
        x0, y0, side = self._zone
        return x0 <= x <= x0 + side and y0 <= y <= y0 + side

    def hit(self, x: float, y: float):
        """Zone sous le pointeur (coordonnées écran VTK) ; ``None`` sur le fond du cadre."""
        x0, y0, side = self._zone
        if not self.contains(x, y):
            return None
        return hit_test(2.0 * (x - x0) / side - 1.0, 2.0 * (y - y0) / side - 1.0, self.direction, self.up)

    def display_position(self, hit) -> tuple[float, float] | None:
        """Position écran d'une zone (tests automatiques) ; ``None`` si elle n'est pas visible."""
        kind, value = hit
        x0, y0, side = self._zone
        if kind == "control":
            nx, ny = CONTROLS[value][0]
        else:
            if tf.dot(tf.normalize(value), self.direction) <= 0.05:
                return None
            poly = ELEMENTS[value]
            c = tuple(sum(p[i] for p in poly) / len(poly) for i in range(3))
            right = tf.cross(self.up, self.direction)
            nx, ny = tf.dot(c, right) / HALF_VIEW, tf.dot(c, self.up) / HALF_VIEW
        return x0 + (nx + 1.0) * side / 2.0, y0 + (ny + 1.0) * side / 2.0

    def set_hover(self, hit) -> bool:
        if hit == self.hover:
            return False
        for target, on in ((self.hover, False), (hit, True)):
            if target is None:
                continue
            kind, value = target
            if kind == "control":
                self._controls[value].GetProperty().SetColor(*(CONTROL_HOVER if on else CONTROL_COLOR))
            else:
                self._cube_actors[value].GetProperty().SetColor(*(HOVER_COLOR if on else self._base_color(value)))
        self.hover = hit
        return True
