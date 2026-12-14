"""Contours 2D fermés faits de segments et d'arcs : outils de découpe « forme spécifique » (sans Qt ni OCC).

Un contour est une liste de sommets ``(x, y, bombement)``. Le bombement décrit l'arc qui part du sommet vers le suivant
(``tan(angle / 4)``, positif dans le sens trigonométrique, 0 pour un segment droit) : c'est la convention du DXF. Le
contour est toujours fermé, son dernier sommet rejoint le premier. Unités : mm.
"""
from __future__ import annotations

import math
import re
from typing import Iterable

from .component import CutoutFeature

Vec2 = tuple[float, float]
Vertex = tuple[float, float, float]
Contour = list[Vertex]

EPS = 1e-7


# ---------------------------------------------------------------------- arcs
def arc_geometry(p, q, bulge: float) -> tuple[float, float, float, float, float]:
    """``(cx, cy, rayon, angle de départ, angle balayé)`` de l'arc ``p -> q`` (radians, signé)."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    k = (1.0 - bulge * bulge) / (4.0 * bulge)
    cx, cy = (p[0] + q[0]) / 2.0 - dy * k, (p[1] + q[1]) / 2.0 + dx * k
    return cx, cy, math.hypot(p[0] - cx, p[1] - cy), math.atan2(p[1] - cy, p[0] - cx), 4.0 * math.atan(bulge)


def bulge_through(p, q, m) -> float:
    """Bombement de l'arc ``p -> q`` passant par ``m`` ; 0 si les trois points sont alignés."""
    ax, ay, bx, by = p[0] - m[0], p[1] - m[1], q[0] - m[0], q[1] - m[1]
    cross, dot = ax * by - ay * bx, ax * bx + ay * by
    if abs(cross) < EPS * max(1.0, abs(dot)) and dot <= 0.0:
        return 0.0
    inscribed = math.atan2(abs(cross), dot)
    side = (q[0] - p[0]) * (m[1] - p[1]) - (q[1] - p[1]) * (m[0] - p[0])
    return math.copysign(math.tan((math.pi - inscribed) / 2.0), -side)


def bulge_for_radius(p, q, radius: float) -> float:
    """Bombement du petit arc de rayon ``|radius|`` ; négatif : arc de l'autre côté."""
    chord = math.dist(p[:2], q[:2])
    if abs(radius) * 2.0 < chord - 1e-9:
        raise ValueError(f"rayon trop petit : {chord / 2.0:.2f} mm au minimum pour ce segment")
    return math.copysign(math.tan(math.asin(min(1.0, chord / 2.0 / abs(radius))) / 2.0), radius)


def segment_points(p, q, bulge: float, step: float = 6.0) -> list[Vec2]:
    """Points de ``p`` (inclus) à ``q`` (exclu) ; ``step`` : pas angulaire des arcs, en degrés."""
    if abs(bulge) < EPS:
        return [(p[0], p[1])]
    cx, cy, r, a0, sweep = arc_geometry(p, q, bulge)
    n = max(2, math.ceil(abs(math.degrees(sweep)) / step))
    return [(cx + r * math.cos(a0 + sweep * i / n), cy + r * math.sin(a0 + sweep * i / n)) for i in range(n)]


# ---------------------------------------------------------------------- mesures
def edges(contour: Contour):
    for i, p in enumerate(contour):
        yield p, contour[(i + 1) % len(contour)]


def outline(contour: Contour, step: float = 6.0) -> list[Vec2]:
    return [pt for p, q in edges(contour) for pt in segment_points(p, q, p[2], step)]


def area(contour: Contour) -> float:
    """Aire signée exacte (positive dans le sens trigonométrique), arcs compris."""
    total = 0.0
    for p, q in edges(contour):
        total += (p[0] * q[1] - q[0] * p[1]) / 2.0
        if abs(p[2]) > EPS:
            _cx, _cy, r, _a, sweep = arc_geometry(p, q, p[2])
            total += r * r * (sweep - math.sin(sweep)) / 2.0
    return total


def length(contour: Contour) -> float:
    total = 0.0
    for p, q in edges(contour):
        if abs(p[2]) < EPS:
            total += math.dist(p[:2], q[:2])
        else:
            _cx, _cy, r, _a, sweep = arc_geometry(p, q, p[2])
            total += r * abs(sweep)
    return total


def bounds(contours: Iterable[Contour]) -> tuple[float, float, float, float]:
    """``(xmin, xmax, ymin, ymax)`` exacts : les quadrants des arcs sont pris en compte."""
    xs, ys = [], []
    for contour in contours:
        for p, q in edges(contour):
            xs.append(p[0])
            ys.append(p[1])
            if abs(p[2]) < EPS:
                continue
            cx, cy, r, a0, sweep = arc_geometry(p, q, p[2])
            lo, hi = min(a0, a0 + sweep), max(a0, a0 + sweep)
            k = math.ceil(lo / (math.pi / 2.0))
            while k * math.pi / 2.0 <= hi:
                xs.append(cx + r * math.cos(k * math.pi / 2.0))
                ys.append(cy + r * math.sin(k * math.pi / 2.0))
                k += 1
    if not xs:
        return 0.0, 0.0, 0.0, 0.0
    return min(xs), max(xs), min(ys), max(ys)


def contains(contour: Contour, point) -> bool:
    return inside(outline(contour), point)


def inside(pts: list[Vec2], point) -> bool:
    """Point dans un polygone (règle pair-impair)."""
    odd = False
    for a, b in zip(pts, pts[1:] + pts[:1]):
        if (a[1] > point[1]) != (b[1] > point[1]) and point[0] < (b[0] - a[0]) * (point[1] - a[1]) / (b[1] - a[1]) + a[0]:
            odd = not odd
    return odd


def outermost(contours: list[Contour]) -> list[bool]:
    """Pour chaque contour, vrai s'il n'est pas à l'intérieur d'un autre (un îlot serait découpé avec son entourage)."""
    out = []
    for i, c in enumerate(contours):
        out.append(not any(j != i and abs(area(o)) > abs(area(c)) and contains(o, c[0]) for j, o in enumerate(contours)))
    return out


def as_circle(contour: Contour) -> tuple[float, float, float] | None:
    """``(cx, cy, diamètre)`` si le contour est un cercle complet."""
    if len(contour) < 2 or any(abs(p[2]) < EPS for p in contour):
        return None
    arcs = [arc_geometry(p, q, p[2]) for p, q in edges(contour)]
    cx, cy, r = arcs[0][:3]
    if any(math.hypot(a[0] - cx, a[1] - cy) > 1e-4 or abs(a[2] - r) > 1e-4 for a in arcs):
        return None
    return (cx, cy, 2.0 * r) if abs(abs(sum(a[4] for a in arcs)) - 2.0 * math.pi) < 1e-3 else None


def errors(contours: list[Contour]) -> list[str]:
    """Défauts qui rendraient la découpe impossible."""
    from .workshop import self_intersects

    if not contours:
        return ["aucun contour fermé"]
    out = []
    for i, c in enumerate(contours, start=1):
        name = f"le contour {i}" if len(contours) > 1 else "le contour"
        pts = outline(c, 15.0)
        if 3 < len(pts) <= 600 and self_intersects(pts):
            out.append(f"{name} se recoupe lui-même")
        elif len(c) < 2 or abs(area(c)) < 1e-4:
            out.append(f"{name} n'entoure aucune surface")
    return out


# ---------------------------------------------------------------------- construction
def circle(x: float, y: float, diameter: float) -> Contour:
    r = diameter / 2.0
    return [(x + r, y, 1.0), (x - r, y, 1.0)]


def polygon(points: Iterable[Vec2]) -> Contour:
    return [(float(p[0]), float(p[1]), 0.0) for p in points]


def rectangle(width: float, height: float, radius: float = 0.0, x: float = 0.0, y: float = 0.0) -> Contour:
    w, h = width / 2.0, height / 2.0
    c = polygon([(x - w, y - h), (x + w, y - h), (x + w, y + h), (x - w, y + h)])
    r = min(radius, w, h)
    return fillet_all(c, r) if r > 1e-6 else c


def transformed(contour: Contour, dx: float = 0.0, dy: float = 0.0, angle: float = 0.0, scale: float = 1.0,
                mirror_y: bool = False) -> Contour:
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    out = []
    for x, y, b in contour:
        x, y = x * scale, y * scale
        if mirror_y:
            y, b = -y, -b
        out.append((c * x - s * y + dx, s * x + c * y + dy, b))
    return out


def centered(contours: list[Contour]) -> list[Contour]:
    """Ramène le milieu de l'encombrement sur l'origine : c'est là que l'atelier place la forme."""
    x0, x1, y0, y1 = bounds(contours)
    return [transformed(c, -(x0 + x1) / 2.0, -(y0 + y1) / 2.0) for c in contours]


def _corner(contour: Contour, i: int) -> tuple[Vec2, Vec2, Vec2, float, float]:
    n = len(contour)
    a, p, b = contour[i - 1], contour[i], contour[(i + 1) % n]
    if n < 3 or abs(a[2]) > EPS or abs(p[2]) > EPS:
        raise ValueError("congé et chanfrein : sommet entre deux segments droits uniquement")
    la, lb = math.dist(a[:2], p[:2]), math.dist(p[:2], b[:2])
    if min(la, lb) < EPS:
        raise ValueError("segment de longueur nulle")
    u = ((a[0] - p[0]) / la, (a[1] - p[1]) / la)
    v = ((b[0] - p[0]) / lb, (b[1] - p[1]) / lb)
    return (p[0], p[1]), u, v, la, lb


def fillet(contour: Contour, i: int, radius: float) -> Contour:
    """Arrondit le sommet ``i`` avec le rayon demandé."""
    p, u, v, la, lb = _corner(contour, i)
    half = math.acos(max(-1.0, min(1.0, u[0] * v[0] + u[1] * v[1]))) / 2.0
    if math.pi / 2.0 - half < 1e-6 or half < 1e-6:
        raise ValueError("les deux segments sont alignés : aucun angle à arrondir")
    t = radius / math.tan(half)
    if t > min(la, lb) + 1e-9:
        raise ValueError(f"congé trop grand : {min(la, lb) * math.tan(half):.2f} mm au maximum sur ce sommet")
    turn = u[1] * v[0] - u[0] * v[1]
    bulge = math.copysign(math.tan((math.pi - 2.0 * half) / 4.0), turn)
    return _clean(contour[:i] + [(p[0] + u[0] * t, p[1] + u[1] * t, bulge), (p[0] + v[0] * t, p[1] + v[1] * t, 0.0)]
                  + contour[i + 1:])


def chamfer(contour: Contour, i: int, size: float) -> Contour:
    """Coupe le sommet ``i`` à ``size`` mm de chaque côté."""
    p, u, v, la, lb = _corner(contour, i)
    if size > min(la, lb) + 1e-9:
        raise ValueError(f"chanfrein trop grand : {min(la, lb):.2f} mm au maximum sur ce sommet")
    return _clean(contour[:i] + [(p[0] + u[0] * size, p[1] + u[1] * size, 0.0), (p[0] + v[0] * size, p[1] + v[1] * size, 0.0)]
                  + contour[i + 1:])


def fillet_all(contour: Contour, radius: float) -> Contour:
    out = list(contour)
    for i in range(len(contour) - 1, -1, -1):
        out = fillet(out, i, radius)
    return out


def _clean(contour: Contour) -> Contour:
    """Retire les sommets confondus avec leur suivant (congé au maximum, raccord d'import)."""
    out = [p for p, q in edges(contour) if math.dist(p[:2], q[:2]) > 1e-6]
    return out if len(out) >= 2 else contour


# ---------------------------------------------------------------------- assemblage de tronçons
def chain(paths: list[Contour], tolerance: float = 0.05) -> tuple[list[Contour], int]:
    """Relie bout à bout des tronçons ouverts. Retourne les contours fermés et le nombre de tronçons inutilisés.

    Le dernier sommet de chaque tronçon est son extrémité (bombement ignoré). Un jour inférieur à ``tolerance`` est refermé.
    """
    closed: list[Contour] = []
    pending: list[Contour] = []
    for p in paths:
        if len(p) < 2:
            continue
        (closed if len(p) > 2 and math.dist(p[0][:2], p[-1][:2]) <= tolerance else pending).append(list(p))
    cell = max(tolerance, 1e-6)
    ends: dict[tuple[int, int], list[tuple[int, int]]] = {}

    def key(pt) -> tuple[int, int]:
        return round(pt[0] / cell), round(pt[1] / cell)

    for k, p in enumerate(pending):
        for side in (0, -1):
            ends.setdefault(key(p[side]), []).append((k, side))
    used: set[int] = set()

    def neighbour(pt) -> tuple[int, int] | None:
        kx, ky = key(pt)
        best = None
        for ix in (kx - 1, kx, kx + 1):
            for iy in (ky - 1, ky, ky + 1):
                for k, side in ends.get((ix, iy), ()):
                    d = math.dist(pending[k][side][:2], pt[:2])
                    if k not in used and d <= tolerance and (best is None or d < best[0]):
                        best = (d, k, side)
        return best[1:] if best else None

    unused = 0
    for k, start in enumerate(pending):
        if k in used:
            continue
        used.add(k)
        path, count = start, 1
        while math.dist(path[0][:2], path[-1][:2]) > tolerance:
            found = neighbour(path[-1])
            if found is None:
                break
            j, side = found
            used.add(j)
            count += 1
            nxt = pending[j] if side == 0 else reversed_path(pending[j])
            path = path[:-1] + nxt
        if len(path) > 2 and math.dist(path[0][:2], path[-1][:2]) <= tolerance:
            closed.append(path)
        else:
            unused += count
    return [_clean(p[:-1]) for p in closed if len(p) > 2], unused


def reversed_path(path: Contour) -> Contour:
    """Tronçon ouvert parcouru dans l'autre sens."""
    n = len(path)
    return [(path[n - 1 - i][0], path[n - 1 - i][1], -path[n - 2 - i][2] if i < n - 1 else 0.0) for i in range(n)]


# ---------------------------------------------------------------------- empreinte du composant
def to_features(contours: list[Contour], mirror_y: bool = False) -> list[CutoutFeature]:
    """Éléments de découpe ; un contour circulaire devient un vrai perçage rond."""
    out = []
    for c in contours:
        if mirror_y:
            c = transformed(c, mirror_y=True)
        round_hole = as_circle(c)
        if round_hole is not None:
            out.append(CutoutFeature("circle", round(round_hole[0], 6), round(round_hole[1], 6), diameter=round(round_hole[2], 6)))
        else:
            out.append(CutoutFeature("path", points=[tuple(round(v, 6) for v in p) for p in c]))
    return out


def from_feature(f: CutoutFeature, clearance: float = 0.0) -> Contour:
    """Contour équivalent à un élément d'empreinte (aperçu et réédition)."""
    if f.shape == "circle":
        return circle(f.x, f.y, f.diameter + 2.0 * clearance)
    if f.shape == "obround":
        w, h = f.width + 2.0 * clearance, f.height + 2.0 * clearance
        return rectangle(w, h, min(w, h) / 2.0, f.x, f.y)
    if f.shape in ("polygon", "path"):
        return [(p[0] + f.x, p[1] + f.y, p[2] if len(p) > 2 else 0.0) for p in f.points]
    radius = f.corner_radius + (clearance if f.corner_radius > 0 else 0.0)
    return rectangle(f.width + 2.0 * clearance, f.height + 2.0 * clearance, radius, f.x, f.y)


# ---------------------------------------------------------------------- tracé modifiable
class Sketch:
    """Contours en cours d'édition, avec annulation. Le tracé ouvert ``path`` se referme tout seul à la validation.

    Un sommet est désigné par ``(contour, rang)`` ; le rang ``len(contours)`` de contour désigne le tracé ouvert.
    """

    LIMIT = 100

    def __init__(self, contours: Iterable[Contour] = ()):
        self.contours: list[Contour] = [list(c) for c in contours]
        self.path: Contour = []
        self._undo: list[tuple] = []
        self._redo: list[tuple] = []

    # ------------------------------------------------------------------ historique
    def _state(self) -> tuple:
        return [list(c) for c in self.contours], list(self.path)

    def save(self) -> None:
        """À appeler avant une modification (une seule fois pour un glissement)."""
        self._undo.append(self._state())
        del self._undo[:-self.LIMIT]
        self._redo.clear()

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    def undo(self) -> bool:
        return self._swap(self._undo, self._redo)

    def redo(self) -> bool:
        return self._swap(self._redo, self._undo)

    def _swap(self, source: list, other: list) -> bool:
        if not source:
            return False
        other.append(self._state())
        self.contours, self.path = source.pop()
        return True

    # ------------------------------------------------------------------ contenu
    def replace(self, contours: Iterable[Contour]) -> None:
        self.save()
        self.contours, self.path = [list(c) for c in contours], []

    def add_contour(self, contour: Contour) -> None:
        self.save()
        self.contours.append(list(contour))

    def closed(self) -> list[Contour]:
        """Contours utilisables : le tracé ouvert est refermé s'il entoure une surface."""
        return self.contours + ([list(self.path)] if len(self.path) >= 3 or (len(self.path) == 2 and any(abs(v[2]) > EPS for v in self.path)) else [])

    def vertices(self, k: int) -> Contour:
        return self.path if k == len(self.contours) else self.contours[k]

    def _set(self, k: int, contour: Contour) -> None:
        if k == len(self.contours):
            self.path = contour
        else:
            self.contours[k] = contour

    # ------------------------------------------------------------------ tracé
    def add_point(self, x: float, y: float, through: Vec2 | None = None) -> None:
        """Ajoute un sommet ; ``through`` : l'arc depuis le sommet précédent passe par ce point."""
        if self.path and math.dist(self.path[-1][:2], (x, y)) < 1e-6:
            return
        self.save()
        if self.path and through is not None:
            a = self.path[-1]
            self.path[-1] = (a[0], a[1], bulge_through(a, (x, y), through))
        self.path.append((float(x), float(y), 0.0))

    def close(self, through: Vec2 | None = None) -> bool:
        if len(self.path) < (2 if through is not None else 3):
            return False
        self.save()
        if through is not None:
            a = self.path[-1]
            self.path[-1] = (a[0], a[1], bulge_through(a, self.path[0], through))
        self.contours.append(self.path)
        self.path = []
        return True

    def cancel_path(self) -> None:
        if self.path:
            self.save()
            self.path = []

    # ------------------------------------------------------------------ sommets
    def move(self, k: int, i: int, x: float, y: float) -> None:
        """Déplace un sommet (sans historique : voir :meth:`save`)."""
        c = list(self.vertices(k))
        c[i] = (float(x), float(y), c[i][2])
        self._set(k, c)

    def insert(self, k: int, i: int) -> int:
        """Nouveau sommet au milieu du segment qui part du sommet ``i`` ; un arc devient deux arcs."""
        self.save()
        c = list(self.vertices(k))
        p, q = c[i], c[(i + 1) % len(c)]
        if abs(p[2]) > EPS:
            x, y = segment_points(p, q, p[2], abs(math.degrees(4.0 * math.atan(p[2]))) / 2.0)[1]
            half = math.tan(math.atan(p[2]) / 2.0)
        else:
            x, y, half = (p[0] + q[0]) / 2.0, (p[1] + q[1]) / 2.0, 0.0
        c[i] = (p[0], p[1], half)
        c.insert(i + 1, (x, y, half))
        self._set(k, c)
        return i + 1

    def delete(self, k: int, i: int | None = None) -> None:
        """Retire un sommet, ou le contour entier (``i`` absent, ou contour réduit à moins de trois sommets)."""
        self.save()
        c = list(self.vertices(k))
        if i is not None:
            c.pop(i)
            if c:
                c[i - 1] = (c[i - 1][0], c[i - 1][1], 0.0)
        if k == len(self.contours):
            self.path = c if i is not None else []
        elif i is None or len(c) < 3:
            self.contours.pop(k)
        else:
            self.contours[k] = c

    def round_corner(self, k: int, i: int, size: float, bevel: bool = False) -> None:
        """Congé (ou chanfrein) ; ``ValueError`` si la valeur ne tient pas, l'état reste alors inchangé."""
        result = (chamfer if bevel else fillet)(self.vertices(k), i, size)
        self.save()
        self._set(k, result)

    def set_radius(self, k: int, i: int, radius: float) -> None:
        """Le segment qui part du sommet ``i`` devient un arc de ce rayon (0 : droit ; négatif : bombé de l'autre côté)."""
        c = list(self.vertices(k))
        p, q = c[i], c[(i + 1) % len(c)]
        bulge = bulge_for_radius(p, q, radius) if abs(radius) > 1e-9 else 0.0
        self.save()
        c[i] = (p[0], p[1], bulge)
        self._set(k, c)

    def radius(self, k: int, i: int) -> float:
        """Rayon signé du segment qui part du sommet ``i`` ; 0 s'il est droit."""
        c = self.vertices(k)
        p, q = c[i], c[(i + 1) % len(c)]
        return 0.0 if abs(p[2]) < EPS or math.dist(p[:2], q[:2]) < EPS else math.copysign(arc_geometry(p, q, p[2])[2], p[2])


def parse_points(text: str) -> list[Vec2]:
    """Liste de coordonnées collée : une paire par ligne, séparée par espace, tabulation, ``;`` ou virgule (``12,5 ; 3``)."""
    out = []
    for n, line in enumerate(text.splitlines(), start=1):
        line = line.strip().strip("()[]")
        if not line:
            continue
        parts = re.split(r"[;\t]\s*|\s+", line) if re.search(r"[;\t]|\S\s+\S", line) else line.split(",")
        values = [v.strip().strip(",") for v in parts if v.strip().strip(",")]
        try:
            x, y = (float(v.replace(",", ".")) for v in values)
        except ValueError:
            raise ValueError(f"ligne {n} illisible : « {line} » (deux nombres attendus)") from None
        out.append((x, y))
    return out
