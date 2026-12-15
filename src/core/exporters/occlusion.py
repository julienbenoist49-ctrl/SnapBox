"""Allègement du calcul des arêtes cachées : écarte d'avance ce qui est entièrement caché derrière un panneau, et sépare ce qui ne
se superpose pas sur la feuille.

Le moteur polyédrique compare toutes les arêtes à toutes les faces chargées ensemble : son coût suit le carré de leur nombre.
Un découpage de la feuille en carreaux a été essayé puis abandonné : il recalcule les grandes faces dans chaque carreau et
revient trois fois plus cher.
"""
from __future__ import annotations

from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.GeomAbs import GeomAbs_Plane
from OCP.TopAbs import TopAbs_FACE, TopAbs_SHELL
from OCP.TopExp import TopExp_Explorer

from .. import geometry as geo
from .. import transform as tf
from ..occ import iter_shapes

Rect = tuple[float, float, float, float]
Frame = tuple[tf.Vec, tf.Vec, tf.Vec]  # axe horizontal et axe vertical de la feuille, direction vers l'observateur

#: nombre de faces planes retenues comme écrans, par géométrie
PANELS = 24
#: recul de sécurité : les contours sont approchés par des cordes (mm)
MARGIN = 0.1


class Skin:
    """Coques d'une géométrie et ses grandes faces planes, relevées une fois pour toutes ses instances."""

    def __init__(self, shape, linear: float, angular: float):
        self.shells: list = list(iter_shapes(shape, "shell"))
        loose = []
        exp = TopExp_Explorer(shape, TopAbs_FACE, TopAbs_SHELL)
        while exp.More():
            loose.append(exp.Current())
            exp.Next()
        if loose:
            self.shells.append(geo.make_compound(loose))
        self._corners = [tf.bbox_corners(geo.bounds(s)) for s in self.shells]
        self._linear, self._angular = linear, angular
        self._panels: list[tuple[list, tf.Vec, tf.Vec]] | None = None
        self._flat: dict[tuple, tuple[list, list]] = {}

    def placed(self, M: tf.Mat, frame: Frame) -> tuple[list[tuple[Rect, float]], list["Screen"]]:
        """Emprise et profondeur la plus proche de chaque coque, et écrans, pour une instance posée en ``M``."""
        inv = tf.inverse(tf.rotation_part(M))
        axes = [tf.apply_vector(inv, a) for a in frame]
        u, v, w = (tf.dot(tf.get_translation(M), a) for a in frame)
        key = tuple(round(c, 9) for a in axes for c in a)
        if key not in self._flat:
            self._flat[key] = (self._boxes(axes), self._screens(axes))
        boxes, screens = self._flat[key]
        return ([((r[0] + u, r[1] + v, r[2] + u, r[3] + v), z + w) for r, z in boxes],
                [Screen(outline, box, plane, (u, v, w)) for outline, box, plane in screens])

    def _boxes(self, axes: list[tf.Vec]) -> list[tuple[Rect, float]]:
        out = []
        for corners in self._corners:
            us, vs, ws = ([tf.dot(c, a) for c in corners] for a in axes)
            out.append(((min(us), min(vs), max(us), max(vs)), max(ws)))
        return out

    def _screens(self, axes: list[tf.Vec]) -> list[tuple]:
        ax, ay, az = axes
        out = []
        for lines, o, n in self._flat_faces():
            nz = tf.dot(n, az)
            if abs(nz) < 0.1:  # face vue par la tranche
                continue
            a, b = -tf.dot(n, ax) / nz, -tf.dot(n, ay) / nz
            segs = []
            for line in lines:
                pts = [(tf.dot(p, ax), tf.dot(p, ay)) for p in line]
                segs += [(*p, *q) for p, q in zip(pts, pts[1:])]
            if segs:
                box = (min(min(s[0], s[2]) for s in segs), min(min(s[1], s[3]) for s in segs),
                       max(max(s[0], s[2]) for s in segs), max(max(s[1], s[3]) for s in segs))
                out.append((segs, box, (a, b, tf.dot(o, az) - a * tf.dot(o, ax) - b * tf.dot(o, ay))))
        return out

    def _flat_faces(self) -> list[tuple[list, tf.Vec, tf.Vec]]:
        """Plus grandes faces planes : contours, point et normale du plan."""
        if self._panels is None:
            def area(face) -> float:
                _x, y, z = sorted(geo.bounds_size(geo.bounds(face)))
                return y * z

            self._panels = []
            sized = sorted(((area(f), i, f) for i, f in enumerate(f for s in self.shells for f in iter_shapes(s, "face"))), key=lambda t: (-t[0], t[1]))
            for size, _i, face in sized:
                if len(self._panels) >= PANELS or size < 25.0:
                    break
                surf = BRepAdaptor_Surface(face, False)
                if surf.GetType() != GeomAbs_Plane:
                    continue
                o, n = surf.Plane().Location(), surf.Plane().Axis().Direction()
                lines = [geo.discretize_edge(e, self._linear, self._angular) for e in iter_shapes(face, "edge") if not BRep_Tool.Degenerated_s(e)]
                self._panels.append((lines, (o.X(), o.Y(), o.Z()), (n.X(), n.Y(), n.Z())))
        return self._panels


class Screen:
    """Face plane qui cache l'arrière-plan : contour (partagé entre instances) et profondeur ``a·u + b·v + c``."""

    __slots__ = ("outline", "box", "shift", "plane")

    def __init__(self, outline: list[tuple], box: Rect, plane: tuple[float, float, float], shift: tuple[float, float, float]):
        self.outline, self.shift = outline, shift
        self.box = (box[0] + shift[0], box[1] + shift[1], box[2] + shift[0], box[3] + shift[1])
        self.plane = (plane[0], plane[1], plane[2] + shift[2] - plane[0] * shift[0] - plane[1] * shift[1])

    def depth(self, r: Rect) -> float:
        a, b, c = self.plane
        return min(a * x + b * y + c for x in (r[0], r[2]) for y in (r[1], r[3]))

    def covers(self, r: Rect) -> bool:
        b = self.box
        if b[0] > r[0] or b[1] > r[1] or b[2] < r[2] or b[3] < r[3]:
            return False
        x0, y0, x1, y1 = r[0] - self.shift[0], r[1] - self.shift[1], r[2] - self.shift[0], r[3] - self.shift[1]
        wide = (x0 - MARGIN, y0 - MARGIN, x1 + MARGIN, y1 + MARGIN)
        return not any(_crosses(s, wide) for s in self.outline) and _holds(self.outline, (x0 + x1) / 2.0, (y0 + y1) / 2.0)


def _crosses(s: tuple, r: Rect) -> bool:
    """Le segment passe-t-il dans le rectangle ? (séparation par les axes, puis par la droite du segment)"""
    x1, y1, x2, y2 = s
    if (x1 < r[0] and x2 < r[0]) or (x1 > r[2] and x2 > r[2]) or (y1 < r[1] and y2 < r[1]) or (y1 > r[3] and y2 > r[3]):
        return False
    dx, dy = x2 - x1, y2 - y1
    sides = [dx * (y - y1) - dy * (x - x1) for x in (r[0], r[2]) for y in (r[1], r[3])]
    return not (min(sides) > 0.0 or max(sides) < 0.0)


def _holds(segs: list[tuple], x: float, y: float) -> bool:
    """Point dans le contour (règle pair-impair, trous compris)."""
    inside = False
    for x1, y1, x2, y2 in segs:
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def buried(rect: Rect, nearest: float, screens: list[Screen], splits: int = 3) -> bool:
    """Vrai si un objet d'emprise ``rect``, dont le point le plus proche est à ``nearest``, est caché en entier. Les écrans peuvent se
    partager l'emprise : elle est coupée en quatre jusqu'à ``splits`` fois."""
    near = [s for s in screens if s.box[0] < rect[2] and s.box[2] > rect[0] and s.box[1] < rect[3] and s.box[3] > rect[1]
            and s.depth(rect) > nearest + 1e-3]
    if any(s.covers(rect) for s in near):
        return True
    if not near or splits == 0:
        return False
    x0, y0, x1, y1 = rect
    xm, ym = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    return all(buried(r, nearest, near, splits - 1) for r in ((x0, y0, xm, ym), (xm, y0, x1, ym), (x0, ym, xm, y1), (xm, ym, x1, y1)))


def stacks(boxes: list[Rect]) -> list[list[int]]:
    """Regroupe, de proche en proche, les emprises qui se touchent : deux groupes ne peuvent pas se cacher l'un l'autre."""
    parent = list(range(len(boxes)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    active: list[int] = []
    for i in sorted(range(len(boxes)), key=lambda i: boxes[i][0]):
        b = boxes[i]
        active = [j for j in active if boxes[j][2] >= b[0]]
        for j in active:
            if boxes[j][1] <= b[3] and boxes[j][3] >= b[1]:
                parent[root(i)] = root(j)
        active.append(i)
    groups: dict[int, list[int]] = {}
    for i in range(len(boxes)):
        groups.setdefault(root(i), []).append(i)
    return list(groups.values())
