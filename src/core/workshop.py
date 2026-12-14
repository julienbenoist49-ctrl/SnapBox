"""Atelier « Usinage / Perçage » : définition d'un outil de découpe placé sur une face plane (sans Qt).

La session décrit *où* (repère de la face, point d'ancrage, cotes aux bords) et *quoi* (forme, cotes, profondeur).
Elle fournit l'empreinte et les cotes à dessiner en direct, puis les :class:`MachiningOp` à enregistrer. Les
opérations restent définies par leur géométrie intrinsèque (anti-TNP) : les réglages de l'atelier ne sont conservés
dans ``op.params`` que pour pouvoir rouvrir l'opération avec les mêmes champs.

Coordonnées de face : ``u`` vers la droite et ``v`` vers le haut quand on regarde la face de l'extérieur, origine au
centre de la face.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field, fields
from typing import Any

from . import profile2d as p2
from . import transform as tf
from .component import CutoutFeature
from .fasteners import SIZES, size_data
from .machining import MachiningOp, cutout_op, hole_op

Vec2 = tuple[float, float]

SHAPES: dict[str, str] = {
    "hole": "Trou circulaire",
    "rect": "Rectangle / carré",
    "slot": "Oblong",
    "polygon": "Polygone régulier",
    "notch": "Encoche",
    "profile": "Forme spécifique",
}

HOLE_MODES: dict[str, str] = {
    "free": "Diamètre libre",
    "clearance": "Passage de vis (ISO 273)",
    "tap": "Taraudage (pré-trou)",
}

#: contours d'encoche sur le carré unité ; « custom » utilise les points saisis
NOTCHES: dict[str, tuple[str, list[Vec2]]] = {
    "l": ("En L", [(-1, -1), (1, -1), (1, 0), (0, 0), (0, 1), (-1, 1)]),
    "t": ("En T", [(-1 / 3, -1), (1 / 3, -1), (1 / 3, 1 / 3), (1, 1 / 3), (1, 1), (-1, 1), (-1, 1 / 3), (-1 / 3, 1 / 3)]),
    "trapezoid": ("Trapèze", [(-1, -1), (1, -1), (0.6, 1), (-0.6, 1)]),
    "triangle": ("Triangle", [(-1, -1), (1, -1), (0, 1)]),
    "custom": ("Points personnalisés", []),
}

#: arête de la face -> (axe, référence)
EDGES: dict[str, tuple[str, str]] = {"left": ("u", "min"), "right": ("u", "max"), "bottom": ("v", "min"), "top": ("v", "max")}
EDGE_NAMES = {"left": "Gauche", "right": "Droite", "bottom": "Bas", "top": "Haut"}

ANCHORS: dict[tuple[int, int], str] = {
    (0, 0): "Centre de la forme",
    (-1, 0): "Bord gauche",
    (1, 0): "Bord droit",
    (0, -1): "Bord bas",
    (0, 1): "Bord haut",
    (-1, -1): "Coin bas gauche",
    (1, -1): "Coin bas droit",
    (-1, 1): "Coin haut gauche",
    (1, 1): "Coin haut droit",
}


# ====================================================================== outil
@dataclass
class ToolSpec:
    shape: str = "hole"
    # trou circulaire
    hole_mode: str = "free"
    size: str = "M3"
    fit: str = "medium"
    diameter: float = 5.0
    counterbore: bool = False
    counterbore_diameter: float = 10.0
    counterbore_depth: float = 2.0
    countersink: bool = False
    countersink_diameter: float = 10.0
    # rectangle et encoche
    width: float = 20.0
    height: float = 12.0
    corner_radius: float = 0.0
    # oblong
    slot_length: float = 20.0
    slot_width: float = 5.0
    # polygone régulier
    sides: int = 6
    across_flats: float = 12.0
    # encoche
    notch: str = "l"
    points: list[Vec2] = field(default_factory=lambda: [(-10.0, -6.0), (10.0, -6.0), (10.0, 6.0), (-10.0, 6.0)])
    # forme spécifique : contours fermés (x, y, bombement), créateur de formes ou fichier DXF / SVG
    profile: list[p2.Contour] = field(default_factory=list)
    profile_name: str = ""
    # commun
    angle: float = 0.0
    through: bool = True
    depth: float = 5.0

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["points"] = [list(p) for p in self.points]
        d["profile"] = [[list(v) for v in c] for c in self.profile]
        if not self.profile:  # la plupart des perçages : réglages inutiles dans le projet
            del d["profile"], d["profile_name"]
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ToolSpec":
        known = {f.name for f in fields(cls)}
        s = cls(**{k: v for k, v in d.items() if k in known})
        s.points = [(float(p[0]), float(p[1])) for p in s.points]
        s.profile = [[(float(v[0]), float(v[1]), float(v[2])) for v in c] for c in s.profile]
        return s

    def apply_standard(self) -> None:
        """Reporte les cotes normalisées (passage, taraudage, lamage, fraisage) du diamètre métrique choisi."""
        if self.hole_mode == "free" or self.size not in SIZES:
            return
        sd = size_data(self.size)
        self.diameter = float(sd["tap_drill"] if self.hole_mode == "tap" else sd["clearance"].get(self.fit, sd["clearance"]["medium"]))
        cb = sd.get("counterbore") or {}
        self.counterbore_diameter = float(cb.get("diameter", self.counterbore_diameter))
        self.counterbore_depth = float(cb.get("depth", self.counterbore_depth))
        self.countersink_diameter = float(sd.get("countersink_diameter") or self.countersink_diameter)

    # ---------------------------------------------------------------- contour
    def notch_points(self) -> list[Vec2]:
        if self.notch == "custom":
            return [tuple(p) for p in self.points]
        return [(x * self.width / 2.0, y * self.height / 2.0) for x, y in NOTCHES[self.notch][1]]

    def polygon_points(self) -> list[Vec2]:
        """Polygone régulier posé sur un côté plat, coté sur plats (ou hauteur pour un nombre impair de côtés)."""
        n = max(3, int(self.sides))
        radius = self.across_flats / 2.0 / math.cos(math.pi / n)
        start = -math.pi / 2.0 - math.pi / n
        return [(radius * math.cos(start + 2 * math.pi * i / n), radius * math.sin(start + 2 * math.pi * i / n)) for i in range(n)]

    def contours(self) -> list[list[Vec2]]:
        """Contours fermés à dessiner, orientés selon ``angle``. Les :attr:`through_count` premiers débouchent."""
        if self.shape == "hole":
            out = [_circle(self.diameter / 2.0)]
            if self.counterbore:
                out.append(_circle(self.counterbore_diameter / 2.0))
            if self.countersink:
                out.append(_circle(self.countersink_diameter / 2.0))
            return out
        if self.shape == "profile":
            return [[_rotate(p, self.angle) for p in p2.outline(c)] for c in self.profile]
        if self.shape == "rect":
            pts = _rounded_rect(self.width, self.height, self.corner_radius)
        elif self.shape == "slot":
            pts = _rounded_rect(self.slot_length, self.slot_width, min(self.slot_length, self.slot_width) / 2.0)
        elif self.shape == "polygon":
            pts = self.polygon_points()
        else:
            pts = self.notch_points()
        return [[_rotate(p, self.angle) for p in pts]]

    @property
    def through_count(self) -> int:
        """Un lamage ou un fraisage n'est dessiné qu'en surface ; tous les contours d'une forme spécifique débouchent."""
        return len(self.profile) if self.shape == "profile" else 1

    def describe(self) -> str:
        if self.shape == "profile":
            x0, x1, y0, y1 = p2.bounds(self.profile)
            return f"{self.profile_name or 'Forme spécifique'} {x1 - x0:.4g}×{y1 - y0:.4g}"
        if self.shape == "hole":
            name = {"free": f"Ø{self.diameter:g}", "clearance": f"passage {self.size} Ø{self.diameter:g}",
                    "tap": f"taraudage {self.size}"}[self.hole_mode]
            extra = (" lamé" if self.counterbore else "") + (" fraisé" if self.countersink else "")
            return f"Perçage {name}{extra}"
        if self.shape == "rect":
            r = f" R{self.corner_radius:g}" if self.corner_radius > 0 else ""
            return f"Découpe {self.width:g}×{self.height:g}{r}"
        if self.shape == "slot":
            return f"Oblong {self.slot_length:g}×{self.slot_width:g}"
        if self.shape == "polygon":
            return f"Polygone {self.sides} côtés, {self.across_flats:g} sur plats"
        if self.notch == "custom":
            return f"Encoche {len(self.points)} points"
        return f"Encoche {NOTCHES[self.notch][0].replace('En ', 'en ')} {self.width:g}×{self.height:g}"

    def errors(self) -> list[str]:
        """Réglages impossibles, vérifiés avant d'appeler le moteur géométrique."""
        out: list[str] = []
        if self.shape == "hole":
            if self.diameter <= 0:
                out.append("le diamètre doit être positif")
            if self.counterbore and self.counterbore_diameter <= self.diameter:
                out.append("le lamage doit être plus large que le trou")
            if self.counterbore and not self.through and self.counterbore_depth >= self.depth:
                out.append("le lamage doit être moins profond que le trou")
            if self.countersink and self.countersink_diameter <= self.diameter:
                out.append("le fraisage doit être plus large que le trou")
        elif self.shape == "rect":
            if min(self.width, self.height) <= 0:
                out.append("la largeur et la hauteur doivent être positives")
            elif self.corner_radius * 2.0 > min(self.width, self.height) + 1e-9:
                out.append(f"le rayon des coins ne peut pas dépasser {min(self.width, self.height) / 2.0:g} mm")
        elif self.shape == "slot":
            if min(self.slot_length, self.slot_width) <= 0:
                out.append("la longueur et la largeur doivent être positives")
            elif self.slot_length < self.slot_width:
                out.append("la longueur de l'oblong doit être au moins égale à sa largeur")
        elif self.shape == "profile":
            out += p2.errors(self.profile) if self.profile else ["aucune forme choisie : ouvrez le créateur de formes"]
        else:
            pts = self.contours()[0]
            if len(pts) < 3 or abs(polygon_area(pts)) < 1e-6:
                out.append("le contour doit avoir au moins 3 points non alignés")
            elif self_intersects(pts):
                out.append("le contour se recoupe lui-même")
        if not self.through and self.depth <= 0:
            out.append("la profondeur doit être positive")
        return out


def _circle(r: float, n: int = 64) -> list[Vec2]:
    return [(r * math.cos(2 * math.pi * i / n), r * math.sin(2 * math.pi * i / n)) for i in range(n)]


def _rounded_rect(w: float, h: float, r: float, n: int = 8) -> list[Vec2]:
    hw, hh = w / 2.0, h / 2.0
    r = max(0.0, min(r, hw, hh))
    if r < 1e-6:
        return [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]
    out: list[Vec2] = []
    for cx, cy, a0 in ((hw - r, -hh + r, -90.0), (hw - r, hh - r, 0.0), (-hw + r, hh - r, 90.0), (-hw + r, -hh + r, 180.0)):
        out += [(cx + r * math.cos(math.radians(a0 + 90.0 * i / n)), cy + r * math.sin(math.radians(a0 + 90.0 * i / n))) for i in range(n + 1)]
    return out


def _rotate(p: Vec2, angle: float) -> Vec2:
    if abs(angle) < 1e-12:
        return float(p[0]), float(p[1])
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    return c * p[0] - s * p[1], s * p[0] + c * p[1]


def polygon_area(pts: list[Vec2]) -> float:
    return 0.5 * sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(pts, pts[1:] + pts[:1]))


def self_intersects(pts: list[Vec2]) -> bool:
    """Vrai si deux côtés non consécutifs se croisent ou si deux sommets sont confondus."""

    def side(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    n = len(pts)
    if any(math.dist(pts[i], pts[j]) < 1e-9 for i in range(n) for j in range(i + 1, n)):
        return True
    for i in range(n):
        a, b = pts[i], pts[(i + 1) % n]
        for j in range(i + 1, n):
            if j == i or (j + 1) % n == i or (i + 1) % n == j:
                continue
            c, d = pts[j], pts[(j + 1) % n]
            if side(a, b, c) * side(a, b, d) <= 0 and side(c, d, a) * side(c, d, b) <= 0:
                if max(a[0], b[0]) >= min(c[0], d[0]) and max(c[0], d[0]) >= min(a[0], b[0]) \
                        and max(a[1], b[1]) >= min(c[1], d[1]) and max(c[1], d[1]) >= min(a[1], b[1]):
                    return True
    return False


# ====================================================================== repère de la face
@dataclass
class FaceFrame:
    origin: tf.Vec
    normal: tf.Vec
    xdir: tf.Vec
    bounds: tuple[float, float, float, float]  # umin, umax, vmin, vmax

    @classmethod
    def from_face(cls, info, world: tf.Mat | None = None) -> "FaceFrame":
        """Repère de la face, tourné par quarts de tour pour que « haut » soit le haut de la scène.

        Mêmes conventions que les vues standards : Z vers le haut, et +Y (dessus) ou -Y (dessous) pour une face
        horizontale. Gauche, droite, haut et bas correspondent ainsi à ce que montre la caméra face à la paroi.
        """
        n = tf.normalize(info.normal)
        x = tf.normalize(info.xdir or tf.any_perpendicular(n))
        umin, umax, vmin, vmax = info.uv_bounds
        world = world or tf.identity()
        nw = tf.normalize(tf.apply_vector(world, n))
        up = (0.0, 0.0, 1.0) if abs(nw[2]) < 0.9 else (0.0, 1.0 if nw[2] > 0 else -1.0, 0.0)
        best = None
        for _ in range(4):
            y = tf.cross(n, x)
            score = tf.dot(tf.apply_vector(world, y), up)
            if best is None or score > best[0] + 1e-6:
                best = (score, x, (umin, umax, vmin, vmax))
            # quart de tour : le nouvel axe u est l'ancien v, le nouvel axe v est l'opposé de l'ancien u
            x, (umin, umax, vmin, vmax) = y, (vmin, vmax, -umax, -umin)
        return cls(tuple(info.center), n, best[1], best[2])

    @property
    def ydir(self) -> tf.Vec:
        return tf.cross(self.normal, self.xdir)

    def to_uv(self, point: tf.Vec) -> Vec2:
        d = tf.sub(point, self.origin)
        return tf.dot(d, self.xdir), tf.dot(d, self.ydir)

    def to_local(self, u: float, v: float, height: float = 0.0) -> tf.Vec:
        p = tf.add(self.origin, tf.add(tf.scale(self.xdir, u), tf.scale(self.ydir, v)))
        return tf.add(p, tf.scale(self.normal, height))


# ====================================================================== session
@dataclass
class MachiningSession:
    part_id: str
    frame: FaceFrame
    spec: ToolSpec = field(default_factory=ToolSpec)
    anchor: tuple[int, int] = (0, 0)
    ref_u: str = "min"  # cote horizontale depuis le bord gauche ("min") ou droit ("max")
    ref_v: str = "min"  # cote verticale depuis le bord bas ("min") ou haut ("max")
    u: float = 0.0  # position du point d'ancrage sur la face
    v: float = 0.0
    placed: bool = False  # l'empreinte ne suit plus le pointeur
    from_border: bool = False  # coter le bord extérieur de la découpe le plus proche de l'arête, au lieu de son centre
    op_id: str | None = None  # opération en cours de modification
    count: int = 1
    pitch: float = 10.0
    repeat_axis: str = "u"
    material_depth: float = 10.0  # épaisseur de matière sous la face (aperçu d'un usinage débouchant)
    guides: list[Vec2] = field(default_factory=list)  # centres d'usinages existants : accrochage

    # ---------------------------------------------------------------- création
    @classmethod
    def on_face(cls, doc, part_id: str, face_index: int, spec: ToolSpec | None = None) -> "MachiningSession":
        part = doc.assembly.part(part_id)
        info = doc.provider.topology(part).face_info(face_index)
        if info.kind != "plane":
            raise ValueError("L'usinage se fait sur une face plane")
        s = cls(part_id, FaceFrame.from_face(info, doc.assembly.world(part_id)), spec or ToolSpec())
        s._read_part(doc, part)
        s.u, s.v = s.middle()
        return s

    @classmethod
    def from_op(cls, doc, part_id: str, op_id: str) -> "MachiningSession | None":
        """Rouvre une opération existante ; ``None`` si elle n'est pas éditable ici (empreinte associative…)."""
        part = doc.assembly.part(part_id)
        op = next((o for o in part.ops if o.id == op_id), None)
        if op is None or op.linked_instance or (op.kind == "cutout" and not op.features):
            return None
        normal = tf.scale(op.direction, -1.0)
        info = doc.provider.topology(part).find_coplanar_face(op.origin, normal) \
            or doc.provider.base_topology(part).find_coplanar_face(op.origin, normal)
        if info is not None:
            frame = FaceFrame.from_face(info, doc.assembly.world(part_id))
        else:  # la face a disparu : repère de l'opération, bords à ±50 mm
            frame = FaceFrame(op.origin, normal, op.xdir, (-50.0, 50.0, -50.0, 50.0))
        spec, center = _spec_from_op(op, frame)
        if spec is None:
            return None
        s = cls(part_id, frame, spec, op_id=op.id, placed=True)
        s._read_part(doc, part, skip=op.id)
        s.u, s.v = center
        saved = op.params.get("anchor")
        if saved and tuple(saved) in ANCHORS:
            s.set_anchor(tuple(saved))
        s.ref_u = op.params.get("ref_u", "min")
        s.ref_v = op.params.get("ref_v", "min")
        s.from_border = bool(op.params.get("from_border", False))
        return s

    def resync(self, doc) -> bool:
        """Après une modification du document (annulation, autre commande) : ``False`` si la face n'existe plus."""
        asm = doc.assembly
        if self.part_id not in asm.nodes:
            return False
        part = asm.part(self.part_id)
        if self.op_id is not None and all(o.id != self.op_id for o in part.ops):
            return False
        info = doc.provider.topology(part).find_coplanar_face(self.frame.origin, self.frame.normal) \
            or doc.provider.base_topology(part).find_coplanar_face(self.frame.origin, self.frame.normal)
        if info is None:
            return False
        point = self.frame.to_local(self.u, self.v)
        self.frame = FaceFrame.from_face(info, asm.world(self.part_id))
        self.u, self.v = self.frame.to_uv(point)
        self._read_part(doc, part, skip=self.op_id)
        return True

    def _read_part(self, doc, part, skip: str | None = None) -> None:
        corners = tf.bbox_corners(doc.provider.local_bounds(part))
        self.material_depth = max(0.1, max(tf.dot(tf.sub(self.frame.origin, c), self.frame.normal) for c in corners))
        self.guides = [self.frame.to_uv(o.origin) for o in part.ops
                       if o.id != skip and abs(tf.dot(o.direction, self.frame.normal)) > 0.999
                       and abs(tf.dot(tf.sub(o.origin, self.frame.origin), self.frame.normal)) < 1e-3]

    # ---------------------------------------------------------------- position
    def middle(self) -> Vec2:
        umin, umax, vmin, vmax = self.frame.bounds
        return (umin + umax) / 2.0, (vmin + vmax) / 2.0

    def extents(self) -> tuple[float, float, float, float]:
        pts = [p for c in self.spec.contours()[:self.spec.through_count] for p in c]
        if not pts:  # forme spécifique pas encore choisie
            return 0.0, 0.0, 0.0, 0.0
        us, vs = [p[0] for p in pts], [p[1] for p in pts]
        return min(us), max(us), min(vs), max(vs)

    def anchor_offset(self) -> Vec2:
        """Position du point d'ancrage par rapport au centre de la forme."""
        a0, a1, b0, b1 = self.extents()
        ax, ay = self.anchor
        return (a0 if ax < 0 else a1 if ax > 0 else 0.0), (b0 if ay < 0 else b1 if ay > 0 else 0.0)

    def center(self) -> Vec2:
        du, dv = self.anchor_offset()
        return self.u - du, self.v - dv

    def set_anchor(self, anchor: tuple[int, int]) -> None:
        """Change le point de référence sans déplacer la forme : seules les cotes affichées changent."""
        c = self.center()
        self.anchor = tuple(anchor)
        du, dv = self.anchor_offset()
        self.u, self.v = c[0] + du, c[1] + dv

    def choose_anchor(self, anchor: tuple[int, int]) -> None:
        """Point coté choisi à la main : le mode « bord extérieur » automatique s'arrête."""
        self.from_border = False
        self.set_anchor(anchor)

    def measure_from(self, border: bool) -> None:
        """Cote le **centre** de la découpe, ou son **bord extérieur** côté arête de référence. La forme ne bouge pas."""
        self.from_border = bool(border)
        self.set_anchor(self._border_anchor() if border else (0, 0))

    def _border_anchor(self) -> tuple[int, int]:
        return (-1 if self.ref_u == "min" else 1), (-1 if self.ref_v == "min" else 1)

    def set_reference(self, axis: str, ref: str) -> None:
        """Change l'arête d'où part la cote (``min`` : gauche ou bas ; ``max`` : droite ou haut) sans déplacer la forme."""
        setattr(self, f"ref_{axis}", ref)
        if self.from_border:
            self.set_anchor(self._border_anchor())

    def edit(self, **changes) -> None:
        """Modifie l'outil : le point d'ancrage reste fixe, la forme grandit à partir de lui."""
        for k, val in changes.items():
            if not hasattr(self.spec, k):
                raise AttributeError(k)
            setattr(self.spec, k, val)
        if {"hole_mode", "size", "fit"} & set(changes):
            self.spec.apply_standard()

    @property
    def x(self) -> float:
        umin, umax, _a, _b = self.frame.bounds
        return self.u - umin if self.ref_u == "min" else umax - self.u

    @x.setter
    def x(self, value: float) -> None:
        umin, umax, _a, _b = self.frame.bounds
        self.u = umin + value if self.ref_u == "min" else umax - value

    @property
    def y(self) -> float:
        _a, _b, vmin, vmax = self.frame.bounds
        return self.v - vmin if self.ref_v == "min" else vmax - self.v

    @y.setter
    def y(self, value: float) -> None:
        _a, _b, vmin, vmax = self.frame.bounds
        self.v = vmin + value if self.ref_v == "min" else vmax - value

    def set_distance(self, edge: str, value: float) -> None:
        """Impose la distance du point d'ancrage à un bord (``left``/``right``/``bottom``/``top``)."""
        axis, ref = EDGES[edge]
        self.set_reference(axis, ref)
        setattr(self, "x" if axis == "u" else "y", value)

    def follow(self, point: tf.Vec, step: float = 0.0, magnet: float = 0.0) -> None:
        """Amène le point d'ancrage sous le pointeur : axes de la face et usinages existants d'abord, sinon pas de grille."""
        u, v = self.frame.to_uv(point)
        umin, umax, vmin, vmax = self.frame.bounds
        mid = self.middle()
        centers = [mid, *self.guides]
        self.u = self._snap(u, [c[0] for c in centers], umin if self.ref_u == "min" else umax, step, magnet)
        self.v = self._snap(v, [c[1] for c in centers], vmin if self.ref_v == "min" else vmax, step, magnet)

    @staticmethod
    def _snap(value: float, targets: list[float], origin: float, step: float, magnet: float) -> float:
        if magnet > 0 and targets:
            best = min(targets, key=lambda t: abs(t - value))
            if abs(best - value) <= magnet:
                return best
        if step > 0:
            return origin + round((value - origin) / step) * step
        return value

    # ---------------------------------------------------------------- aperçu
    def centers(self) -> list[Vec2]:
        cu, cv = self.center()
        n = max(1, int(self.count)) if self.op_id is None else 1
        return [(cu + self.pitch * i, cv) if self.repeat_axis == "u" else (cu, cv + self.pitch * i) for i in range(n)]

    def depth_mm(self) -> float:
        return self.material_depth if self.spec.through else min(self.spec.depth, self.material_depth)

    def preview(self, lift: float = 0.03) -> dict[str, Any]:
        """Géométrie à dessiner, dans le repère local de la pièce."""
        contours = self.spec.contours()
        depth = self.depth_mm()
        fills, outlines, bottom, sides = [], [], [], []
        through = self.spec.through_count
        for cu, cv in self.centers():
            for k, contour in enumerate(contours):
                pts = [(cu + a, cv + b) for a, b in contour]
                outlines.append([self.frame.to_local(a, b, lift) for a, b in pts])
                if k < through:
                    bottom.append([self.frame.to_local(a, b, -depth) for a, b in pts])
                    for i in range(0, len(pts), max(1, len(pts) // 8)):
                        sides.append((self.frame.to_local(*pts[i], lift), self.frame.to_local(*pts[i], -depth)))
            shown = contours if self.spec.shape == "profile" else [max(contours, key=lambda c: abs(polygon_area(c)) if len(c) > 2 else 0.0)]
            fills += [[self.frame.to_local(cu + a, cv + b, lift) for a, b in c] for c in shown]
        return {"fills": fills, "outlines": outlines, "bottom": bottom, "sides": sides,
                "anchor": self.frame.to_local(self.u, self.v, lift), "center": self.frame.to_local(*self.center(), lift)}

    def dimension_lines(self, lift: float = 0.05) -> list[dict[str, Any]]:
        """Cotes du point d'ancrage aux quatre bords ; ``primary`` marque les deux bords de référence."""
        umin, umax, vmin, vmax = self.frame.bounds
        L = self.frame.to_local
        out = []
        if self.from_border:  # chaque cote va d'une arête au bord de la découpe qui lui fait face
            (cu, cv), (a0, a1, b0, b1) = self.center(), self.extents()
            sides = {"left": (cu + a0, cv), "right": (cu + a1, cv), "bottom": (cu, cv + b0), "top": (cu, cv + b1)}
        else:
            sides = dict.fromkeys(EDGES, (self.u, self.v))
        for edge, value, start, end, primary in (
            ("left", sides["left"][0] - umin, (umin, sides["left"][1]), sides["left"], self.ref_u == "min"),
            ("right", umax - sides["right"][0], (umax, sides["right"][1]), sides["right"], self.ref_u == "max"),
            ("bottom", sides["bottom"][1] - vmin, (sides["bottom"][0], vmin), sides["bottom"], self.ref_v == "min"),
            ("top", vmax - sides["top"][1], (sides["top"][0], vmax), sides["top"], self.ref_v == "max"),
        ):
            edge_pts = ((start[0], vmin), (start[0], vmax)) if edge in ("left", "right") else ((umin, start[1]), (umax, start[1]))
            out.append({"edge": edge, "value": value, "primary": primary, "start": L(*start, lift), "end": L(*end, lift),
                        "edge_a": L(*edge_pts[0], lift), "edge_b": L(*edge_pts[1], lift)})
        return out

    def notice(self) -> str:
        """Remarque non bloquante : découpe ouverte sur un bord ou hors de la face."""
        umin, umax, vmin, vmax = self.frame.bounds
        a0, a1, b0, b1 = self.extents()
        out = partly = False
        for cu, cv in self.centers():
            if cu + a1 <= umin or cu + a0 >= umax or cv + b1 <= vmin or cv + b0 >= vmax:
                out = True
            elif cu + a0 < umin - 1e-9 or cu + a1 > umax + 1e-9 or cv + b0 < vmin - 1e-9 or cv + b1 > vmax + 1e-9:
                partly = True
        if out:
            return "La découpe est en dehors de la face."
        return "La découpe débouche sur un bord de la pièce." if partly else ""

    # ---------------------------------------------------------------- opérations
    def build_ops(self) -> list[MachiningOp]:
        errors = self.spec.errors()
        if errors:
            raise ValueError("Réglage impossible : " + " ; ".join(errors))
        sp, fr = self.spec, self.frame
        direction = tf.scale(fr.normal, -1.0)
        depth = None if sp.through else sp.depth
        xdir = fr.xdir
        if sp.shape != "hole":
            a = math.radians(sp.angle)
            xdir = tf.add(tf.scale(fr.xdir, math.cos(a)), tf.scale(fr.ydir, math.sin(a)))
        params = {"tool": sp.to_dict(), "anchor": list(self.anchor), "ref_u": self.ref_u, "ref_v": self.ref_v}
        if self.from_border:
            params["from_border"] = True
        ops = []
        for cu, cv in self.centers():
            origin = fr.to_local(cu, cv)
            if sp.shape == "hole":
                kw: dict[str, Any] = {}
                if sp.counterbore:
                    kw.update(counterbore_diameter=sp.counterbore_diameter, counterbore_depth=sp.counterbore_depth)
                if sp.countersink:
                    kw.update(countersink_diameter=sp.countersink_diameter)
                if sp.hole_mode == "tap":
                    kw.update(thread=sp.size)
                op = hole_op(origin, direction, xdir, sp.diameter, depth, **kw)
            else:
                op = cutout_op(origin, direction, xdir, self._features(), depth=depth)
            op.label = sp.describe() + (" débouchant" if sp.through else f" prof. {sp.depth:g}")
            op.params = dict(params)
            ops.append(op)
        return ops

    def _features(self) -> list[CutoutFeature]:
        # l'opération regarde vers l'intérieur de la matière : son axe y est opposé à celui de la face
        return p2.to_features(self.spec.profile, mirror_y=True) if self.spec.shape == "profile" else [self._feature()]

    def _feature(self) -> CutoutFeature:
        sp = self.spec
        if sp.shape == "rect":
            return CutoutFeature("rect", width=sp.width, height=sp.height, corner_radius=sp.corner_radius)
        if sp.shape == "slot":
            return CutoutFeature("obround", width=sp.slot_length, height=sp.slot_width)
        pts = sp.polygon_points() if sp.shape == "polygon" else sp.notch_points()
        return CutoutFeature("polygon", points=[(float(x), -float(y)) for x, y in pts])

    def changes(self) -> dict[str, Any]:
        """Dictionnaire de modification pour ``UpdateOp`` (opération rouverte)."""
        d = self.build_ops()[0].to_dict()
        d.pop("id", None)
        d.pop("enabled", None)
        return d


def _spec_from_op(op: MachiningOp, frame: FaceFrame) -> tuple[ToolSpec | None, Vec2]:
    center = frame.to_uv(op.origin)
    if op.params.get("tool"):
        spec = ToolSpec.from_dict(op.params["tool"])
    else:
        spec = ToolSpec()
    spec.through, spec.depth = op.depth is None, op.depth if op.depth is not None else spec.depth
    if op.kind == "hole":
        spec.shape = "hole"
        spec.diameter = op.diameter
        spec.counterbore = op.counterbore_diameter > 0
        spec.countersink = op.countersink_diameter > 0
        if spec.counterbore:
            spec.counterbore_diameter, spec.counterbore_depth = op.counterbore_diameter, op.counterbore_depth
        if spec.countersink:
            spec.countersink_diameter = op.countersink_diameter
        if op.thread in SIZES:
            spec.hole_mode, spec.size = "tap", op.thread
        return spec, center
    spec.angle = round(math.degrees(math.atan2(tf.dot(op.xdir, frame.ydir), tf.dot(op.xdir, frame.xdir))), 6)
    f = op.features[0]
    if len(op.features) > 1 or f.shape == "path":
        if op.clearance > 0 and any(g.shape in ("polygon", "path") for g in op.features):
            return None, center  # jeu appliqué par le moteur géométrique : se règle dans l'inspecteur
        if spec.shape != "profile" or not spec.profile:
            spec.shape = "profile"
            spec.profile = [p2.transformed(p2.from_feature(g, op.clearance), mirror_y=True) for g in op.features]
            spec.profile_name = spec.profile_name or "Empreinte"
        return spec, center
    if spec.shape == "profile" and spec.profile:  # forme spécifique réduite à un seul contour rond
        return spec, center
    if f.x or f.y:  # élément décalé dans l'opération : ramené sur son propre centre
        y_op = tf.cross(op.direction, op.xdir)
        center = frame.to_uv(tf.add(op.origin, tf.add(tf.scale(op.xdir, f.x), tf.scale(y_op, f.y))))
    if f.shape == "circle":
        spec.shape, spec.diameter = "hole", f.diameter + 2 * op.clearance
    elif f.shape == "rect":
        c = op.clearance
        spec.shape, spec.width, spec.height = "rect", f.width + 2 * c, f.height + 2 * c
        spec.corner_radius = f.corner_radius + (c if f.corner_radius > 0 else 0.0)
    elif f.shape == "obround":
        w, h = f.width + 2 * op.clearance, f.height + 2 * op.clearance
        if h > w:
            w, h, spec.angle = h, w, spec.angle + 90.0
        spec.shape, spec.slot_length, spec.slot_width = "slot", w, h
    elif f.shape == "polygon":
        if not op.params.get("tool"):
            spec.shape, spec.notch = "notch", "custom"
            spec.points = [(x, -y) for x, y in f.points]
    else:
        return None, center
    return spec, center
