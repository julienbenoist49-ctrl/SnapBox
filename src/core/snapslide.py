"""Aimant auto (ex-Snap & Slide) : placement et glissement guidés, juxtaposition automatique (sans Qt).

Aide non bloquante : à l'approche, la pièce se colle bord à bord contre ses voisines et s'aligne sur leurs arêtes (zone de
contact rendue en vert clair, ``Result.zones``) ; sur un rail DIN elle se cale et coulisse le long du rail (flèches
``Result.arrows``) ; tirer plus loin la décroche. Le cadenas (``Node.locked``) la fige ensuite d'un clic.

Trois guides, choisis d'après les règles d'accroche cumulables du composant (``mount_rules`` ; ``mount_behavior`` avant 0.5) :

- ``plane`` : face plane (paroi, façade, platine) ; la pièce glisse en 2D sans se décoller ni sortir de la face ;
- ``rail`` : rail DIN 35 mm (EN 60715) ; le module est clipsé et ne glisse que le long du rail ;
- ``rack`` : baie ou châssis 19" ; l'équipement reste centré en largeur, monte ou descend par crans de 1U (44,45 mm),
  et glisse en profondeur quand la vue est de côté.

Sur une face, deux aimantations s'ajoutent, par ordre de priorité **trou > arête > face** :

- règle *trous* : un trou de la pièce (ancre ``hole`` ou ``axis`` sur son plan d'appui) se centre sur un trou de la face dès
  qu'il passe à moins de 4 mm ; la visserie (trous seulement) saute de trou en trou et ne glisse pas entre eux ;
- arêtes : un bord de la pièce s'aligne sur le bord d'une voisine à moins de 4 mm (toujours) ; avec la règle *arêtes*, il
  affleure aussi un bord de la face. ``edge_first`` (touche ``Alt`` ou Paramètres) inverse la priorité et porte la portée à
  12 mm.

Le moteur ne travaille que sur des boîtes calculées au début du geste (ni OCC, ni maillage) : une image de glissement
coûte quelques dizaines de microsecondes, même parmi des centaines de pièces. Le résultat est une
:class:`~.constraints.SupportRelation` ordinaire : cotes aux bords, réédition, annulation et ``.sasm`` inchangés.

Repère d'un guide : ``u`` (axe du rail, largeur de la baie), ``v = n × u`` (hauteur dans la baie), ``n`` normale
sortante du support, origine sur sa face. Une pièce posée occupe ``n > 0`` ; dans une baie, l'équipement est à ``n < 0``.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, replace
from typing import Iterable, Sequence

from . import transform as tf
from .component import behavior_for_rules, rules_for_behavior
from .constraints import FLIP_MAT, SupportRelation

CONTACT = 4.0  # mm : en deçà, deux bords se collent
DETACH = 15.0  # mm : traction perpendiculaire qui décroche la pièce de son guide
U_PITCH = 44.45  # 1U (EIA-310)
RAIL_WIDTH = 35.0
TOUCH = 1.0  # mm : écart encore montré comme un contact (deux équipements de 1U laissent 0,8 mm)
COVER = 0.9  # une boîte qui couvre 90 % du guide est un capot, un boîtier ou un montant de baie, pas un voisin
EPS = 1e-6
HOLE_SNAP = 4.0  # mm : un trou de la pièce à cette distance d'un trou de la face s'y centre (plus pour un grand trou)
HOLE_REACH = 10.0  # mm : visserie, distance du pointeur au trou visé
EDGE_SNAP = CONTACT
EDGE_FIRST = 3.0 * CONTACT  # arêtes d'abord (Alt) : portée élargie
PLANE_RULES = frozenset({"face", "holes", "edges"})

LABELS = {"plane": "Posé sur face", "rail": "Clipsé sur rail DIN", "rack": "Dans la baie 19\"", "hole": "Dans un trou"}
_RAIL_WORDS = re.compile(r"rail\s*din|din\s*rail|en\s*60715|\bt[sh]\s*35", re.I)

Box = tuple[float, float, float, float, float, float]  # (u0, u1, v0, v1, n0, n1)
Segment = tuple[tf.Vec, tf.Vec]
Quad = tuple[tf.Vec, tf.Vec, tf.Vec, tf.Vec]
ARROW_MIN, ARROW_MAX = 15.0, 45.0  # mm : longueur des flèches de coulissement sur le rail


# ====================================================================== guides
@dataclass
class Guide:
    kind: str  # "plane" | "rail" | "rack"
    target: str
    origin: tf.Vec  # repère local de la pièce support
    normal: tf.Vec
    u: tf.Vec
    bounds: tuple[float, float, float, float]  # (umin, umax, vmin, vmax) autour de l'origine
    depth: float = 0.0  # baie : profondeur disponible derrière la façade
    face: int = -1
    holes: tuple = ()  # face : (u, v, rayon) des trous qui y débouchent, repère du guide

    @property
    def v(self) -> tf.Vec:
        return tf.cross(self.normal, self.u)

    def frame(self) -> tf.Mat:
        return tf.from_frame(self.origin, self.u, self.normal)

    def key(self) -> tuple:
        return (self.kind, self.target, tuple(round(c, 3) for c in self.origin + self.normal))


def plane_guide(target: str, face: int, center, normal, xdir, uv_bounds, holes=()) -> Guide:
    """Face plane ; ``holes`` = (centre, rayon) des trous de la face dans le repère de la pièce support."""
    u = tf.normalize(xdir) if xdir else tf.any_perpendicular(normal)
    bounds = tuple(uv_bounds) if uv_bounds else (-1e5, 1e5, -1e5, 1e5)
    g = Guide("plane", target, tf.vec(center), tf.normalize(normal), u, bounds, face=face)
    return with_holes(g, holes)


def with_holes(g: Guide, holes) -> Guide:
    """Le guide avec les trous (centre, rayon) qui sont dans son plan, convertis en (u, v, rayon)."""
    out = []
    for c, r in holes or ():
        d = tf.sub(tf.vec(c), g.origin)
        if abs(tf.dot(d, g.normal)) < 0.5:
            out.append((tf.dot(d, g.u), tf.dot(d, g.v), float(r)))
    g.holes = tuple(out)
    return g


def is_rail(name: str = "", category: str = "", reference: str = "", guide=None) -> bool:
    """Rail DIN : généré par SnapBox, ou composant dont le nom, la catégorie ou la référence le disent."""
    return guide is not None or bool(_RAIL_WORDS.search(f"{name} {category} {reference}"))


def rail_guide(target: str, local_bounds: Sequence[float], explicit=None) -> Guide:
    """Face d'accrochage d'un rail : connue pour un rail généré, sinon déduite de sa boîte (axe = plus grande
    longueur, normale = plus petite, côté positif)."""
    if explicit is not None:
        origin, normal, axis, length = explicit
        return Guide("rail", target, tf.vec(origin), tf.normalize(normal), tf.normalize(axis),
                     (-length / 2.0, length / 2.0, -RAIL_WIDTH / 2.0, RAIL_WIDTH / 2.0))
    b = local_bounds
    ext = [b[3] - b[0], b[4] - b[1], b[5] - b[2]]
    order = sorted(range(3), key=lambda k: ext[k])
    nax, wax, uax = order
    c = [(b[k] + b[k + 3]) / 2.0 for k in range(3)]
    c[nax] = b[nax + 3]
    unit = [(1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)]
    half_w = min(ext[wax], RAIL_WIDTH) / 2.0
    return Guide("rail", target, tuple(c), unit[nax], unit[uax], (-ext[uax] / 2.0, ext[uax] / 2.0, -half_w, half_w))


def rack_guide(target: str, local_bounds: Sequence[float], toward: Sequence[float]) -> Guide:
    """Baie ou châssis 19" debout (Z vertical, largeur X) : façade du côté ``toward`` (vers l'observateur) en Y."""
    x0, y0, z0, x1, y1, z1 = local_bounds
    if toward[1] <= 0.0:
        normal, u, y = (0.0, -1.0, 0.0), (1.0, 0.0, 0.0), y0
    else:
        normal, u, y = (0.0, 1.0, 0.0), (-1.0, 0.0, 0.0), y1
    w = x1 - x0
    return Guide("rack", target, ((x0 + x1) / 2.0, y, z0), normal, u, (-w / 2.0, w / 2.0, 0.0, z1 - z0), depth=y1 - y0)


def fits_bay(local_bounds: Sequence[float], box: Box) -> bool:
    """Une pièce peut servir de baie à l'équipement ``box`` : assez large (oreilles comprises), haute et profonde."""
    x0, y0, z0, x1, y1, z1 = local_bounds
    return x1 - x0 >= 0.9 * (box[1] - box[0]) and z1 - z0 >= box[3] - box[2] and y1 - y0 >= 20.0


# ====================================================================== pièce déplacée
@dataclass
class Mover:
    behavior: str
    frame: tuple  # (origine, normale, x) dans le repère du nœud
    bounds: tuple  # boîte du nœud dans son repère (x0, y0, z0, x1, y1, z1)
    angle: float = 0.0
    flip: bool = False
    ext: tuple | None = None  # empreinte exacte (u0, u1, v0, v1) quand elle est connue
    rules: frozenset | None = None  # règles cumulables ; None : celles de ``behavior``
    points: tuple = ()  # trous de la pièce : (origine, normale, Ø) dans le repère du nœud
    rail_frame: tuple | None = None  # ancre de clipsage DIN (encoche détectée), sinon le repère d'accroche
    pin_diameter: float = 0.0  # visserie : Ø nominal, pion à l'origine du repère d'assise

    def __post_init__(self):
        self.rules = frozenset(rules_for_behavior(self.behavior) if self.rules is None else self.rules)

    def holes_only(self) -> bool:
        """Visserie, entretoise : posée sur un trou, jamais glissée entre deux."""
        return "holes" in self.rules and not self.rules & {"face", "edges"}

    def for_kind(self, kind: str) -> "Mover":
        """Repère d'accroche propre au guide : l'encoche DIN pour un rail."""
        if kind == "rail" and self.rail_frame is not None and tuple(map(tuple, self.rail_frame)) != tuple(map(tuple, self.frame)):
            return replace(self, frame=self.rail_frame, ext=None)
        return self

    def pins(self) -> list[tuple[float, float, float]]:
        """Trous de la pièce sur son plan d'appui : (u, v, rayon) dans le repère d'assise (rayon 0 : inconnu)."""
        seat = self.seat()
        out = []
        for o, n, dia in self.points:
            p, d = tf.apply_point(seat, o), tf.normalize(tf.apply_vector(seat, n))
            if abs(p[2]) < 0.5 and abs(d[2]) > 0.999:
                out.append((p[0], p[1], max(0.0, float(dia)) / 2.0))
        if not out and self.holes_only():
            out.append((0.0, 0.0, self.pin_diameter / 2.0))
        return out

    def seat(self) -> tf.Mat:
        """Repère du nœud -> repère d'assise (origine sur le guide, ``z`` = normale du guide)."""
        o, n, x = self.frame
        return tf.chain(tf.rot_z(self.angle), tf.identity() if self.flip else FLIP_MAT, tf.inverse(tf.from_frame(o, x, n)))

    def box(self) -> Box:
        b = tf.transform_bounds(self.seat(), self.bounds)
        u0, u1, v0, v1 = self.ext if self.ext else (b[0], b[3], b[1], b[4])
        return (u0, u1, v0, v1, b[2], b[5])


def default_frame(behavior: str, bounds: Sequence[float], anchors: Iterable = ()) -> tuple:
    """Repère d'accroche : façade avant (−Y) en bas pour un équipement de baie, sinon l'ancre de plaquage tournée vers
    −Z (le dos d'une platine ou d'un rail), puis la première ancre de plaquage, sinon le dessous (convention SnapBox :
    face d'appui sur Z = 0, normale −Z)."""
    x0, y0, z0, x1, y1, z1 = bounds
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    if behavior == "rack_slot":
        return (cx, y0, z0), (0.0, 1.0, 0.0), (1.0, 0.0, 0.0)
    anchors = list(anchors)
    if behavior == "rail_1d":
        rail = next((a for a in anchors if a.kind == "rail"), None)
        if rail is not None:
            return tuple(rail.origin), tuple(rail.normal), tuple(rail.xdir)
    mounts = [a for a in anchors if a.kind == "mount"]
    anchor = next((a for a in mounts if tf.dot(tf.normalize(a.normal), (0.0, 0.0, -1.0)) > 0.999), mounts[0] if mounts else None)
    if anchor is not None:
        return tuple(anchor.origin), tuple(anchor.normal), tuple(anchor.xdir)
    return (cx, cy, z0), (0.0, 0.0, -1.0), (1.0, 0.0, 0.0)


def make_mover(rules, bounds: Sequence[float], anchors: Iterable = (), pin_diameter: float = 0.0, frame=None,
               angle: float = 0.0, flip: bool = False) -> Mover:
    """Pièce déplacée d'après ses règles et ses ancres : repère d'accroche, trous sur l'appui, clip DIN."""
    rules = frozenset(rules)
    behavior = behavior_for_rules(rules)
    anchors = list(anchors)
    bounds = tuple(bounds)
    rail = next((a for a in anchors if a.kind == "rail"), None)
    rail_frame = (tuple(rail.origin), tuple(rail.normal), tuple(rail.xdir)) if rail is not None else None
    points = tuple((tuple(a.origin), tf.normalize(a.normal), float(getattr(a, "diameter", 0.0) or 0.0))
                   for a in anchors if a.kind in ("hole", "axis"))
    return Mover(behavior, frame or default_frame(behavior, bounds, anchors), bounds, angle, flip, rules=rules, points=points,
                 rail_frame=rail_frame, pin_diameter=pin_diameter)


def fits_hole(pin_r: float, hole_r: float) -> bool:
    """Un trou de la pièce (ou une vis) et un trou de la face vont ensemble : rayon inconnu, ou du simple au double environ."""
    return pin_r <= 0.0 or 0.6 * pin_r <= hole_r <= 1.8 * pin_r


@dataclass
class Item:
    """Pièce voisine : repère monde et boîte locale, lus une fois au début du geste."""

    id: str
    world: tf.Mat
    bounds: tuple


# ====================================================================== résolution
def resolve_1d(want: float, lo: float, hi: float, obstacles: Sequence[tuple[float, float]], limits=None,
               gap: float = 0.0, contact: float = CONTACT) -> float | None:
    """Position ``p`` de l'intervalle ``[p + lo, p + hi]`` la plus proche de ``want`` sans chevaucher aucun obstacle
    ``[a, b]`` (écart ``gap``), collée bord contre bord à moins de ``contact`` mm. ``None`` : aucune place."""
    zones: list[list[float]] = []
    for z0, z1 in sorted((a - gap - hi, b + gap - lo) for a, b in obstacles):
        if zones and z0 <= zones[-1][1] + EPS:
            zones[-1][1] = max(zones[-1][1], z1)
        else:
            zones.append([z0, z1])
    lo_lim, hi_lim = limits if limits is not None else (-math.inf, math.inf)
    if lo_lim > hi_lim:  # guide plus court que la pièce : elle reste au milieu
        lo_lim = hi_lim = (lo_lim + hi_lim) / 2.0

    def blocked(x: float) -> bool:
        return any(z0 + EPS < x < z1 - EPS for z0, z1 in zones)

    def inside(x: float) -> bool:
        return lo_lim - EPS <= x <= hi_lim + EPS

    edges = [e for z in zones for e in z if inside(e) and not blocked(e)]
    p = min(max(want, lo_lim), hi_lim)
    if blocked(p):  # de l'autre côté du voisin dès que le pointeur passe son milieu
        return min(edges, key=lambda e: abs(e - want)) if edges else None
    near = [e for e in edges if abs(e - p) < contact]
    return min(near, key=lambda e: abs(e - p)) if near else p


def _overlap(a0: float, a1: float, b0: float, b1: float) -> bool:
    return a0 < b1 - EPS and b0 < a1 - EPS


def _hits(p, ext: Sequence[float], o: Sequence[float], gap: float = 0.0) -> bool:
    return (_overlap(p[0] + ext[0] - gap, p[0] + ext[1] + gap, o[0], o[1])
            and _overlap(p[1] + ext[2] - gap, p[1] + ext[3] + gap, o[2], o[3]))


def _within(p, lim) -> bool:
    return lim is None or (lim[0] - EPS <= p[0] <= lim[1] + EPS and lim[2] - EPS <= p[1] <= lim[3] + EPS)


def resolve_2d(want: tuple[float, float], ext: Sequence[float], obstacles: Sequence[Sequence[float]], limits=None,
               gap: float = 0.0, contact: float = CONTACT) -> tuple[float, float] | None:
    """Comme :func:`resolve_1d` sur un plan : empreinte ``ext`` = (u0, u1, v0, v1) autour de la position, obstacles
    (u0, u1, v0, v1). Un chevauchement se résout par le côté le plus proche du pointeur."""
    a_u0, a_u1, a_v0, a_v1 = ext
    if limits is not None:
        lu0, lu1, lv0, lv1 = limits
        if lu0 > lu1:
            lu0 = lu1 = (lu0 + lu1) / 2.0
        if lv0 > lv1:
            lv0 = lv1 = (lv0 + lv1) / 2.0
    else:
        lu0 = lv0 = -math.inf
        lu1 = lv1 = math.inf

    def ok(p) -> bool:
        return lu0 - EPS <= p[0] <= lu1 + EPS and lv0 - EPS <= p[1] <= lv1 + EPS

    def hits(p, o) -> bool:
        return (_overlap(p[0] + a_u0 - gap, p[0] + a_u1 + gap, o[0], o[1])
                and _overlap(p[1] + a_v0 - gap, p[1] + a_v1 + gap, o[2], o[3]))

    p = (min(max(want[0], lu0), lu1), min(max(want[1], lv0), lv1))
    for _ in range(8):
        o = next((o for o in obstacles if hits(p, o)), None)
        if o is None:
            break
        cands = [(o[0] - gap - a_u1, p[1]), (o[1] + gap - a_u0, p[1]), (p[0], o[2] - gap - a_v1), (p[0], o[3] + gap - a_v0)]
        cands = [c for c in cands if ok(c)]
        if not cands:
            return None
        p = min(cands, key=lambda c: math.hypot(c[0] - want[0], c[1] - want[1]))
    if any(hits(p, o) for o in obstacles):
        return None
    for axis in (0, 1):  # collage bord contre bord, un axe après l'autre
        shifts = []
        for o in obstacles:
            if axis == 0 and not _overlap(p[1] + a_v0, p[1] + a_v1, o[2], o[3]):
                continue
            if axis == 1 and not _overlap(p[0] + a_u0, p[0] + a_u1, o[0], o[1]):
                continue
            lo_e, hi_e = (a_u0, a_u1) if axis == 0 else (a_v0, a_v1)
            a, b = (o[0], o[1]) if axis == 0 else (o[2], o[3])
            d1 = a - gap - (p[axis] + hi_e)
            d2 = (p[axis] + lo_e) - (b + gap)
            if 0.0 < d1 < contact:
                shifts.append(d1)
            if 0.0 < d2 < contact:
                shifts.append(-d2)
        for s in sorted(shifts, key=abs):
            q = (p[0] + s, p[1]) if axis == 0 else (p[0], p[1] + s)
            if ok(q) and not any(hits(q, o) for o in obstacles):
                p = q
                break
    return p


# ====================================================================== session de glissement
@dataclass
class Result:
    attached: bool
    world: tf.Mat
    contacts: list[Segment] = field(default_factory=list)
    text: str = ""
    targets: list[Segment] = field(default_factory=list)  # arête ou cercle visé (surbrillance verte)
    zones: list[Quad] = field(default_factory=list)  # faces en contact avec les voisines (vert clair translucide)
    arrows: list[Segment] = field(default_factory=list)  # rail DIN : sens de coulissement libre


class SlideSession:
    """Un geste Snap & Slide : la pièce suit le pointeur sur son guide, ou librement entre deux guides."""

    def __init__(self, mover: Mover, items: Sequence[Item], start_world: tf.Mat, gap: float = 0.0, u_snap: bool = True):
        self.base_mover = mover
        self.mover = mover
        self.items = list(items)
        self.gap = max(0.0, float(gap))
        self.u_snap = u_snap
        self.edge_first = False  # Alt ou option de la barre : arêtes avant trous, portée élargie
        self.snapped: tuple | None = None  # ("hole", (u, v, r)) ou ("edge", texte) : aimantation de la dernière image
        self.box = mover.box()
        self.world = start_world
        self.guide: Guide | None = None
        self.gw = tf.identity()  # repère monde du guide
        self.gwi = tf.identity()
        self.pu = self.pv = self.offset = 0.0
        self.grab = [0.0, 0.0, 0.0]
        self._side: float | None = None  # baie vue de côté : prise en profondeur
        self.boxes: list[tuple[str, Box]] = []
        self._boxes: dict[tuple, list[tuple[str, Box]]] = {}
        self.released: tuple | None = None  # guide quitté par traction : pas de retour immédiat
        self.rails: list[tuple[Guide, tf.Mat]] = []
        self.bays: list[tuple[str, tf.Mat, tuple]] = []
        self._free_origin: tf.Vec | None = None
        self._free_world = start_world
        self.last = Result(False, start_world, [], "")

    # ---------------------------------------------------------------- guides
    def attach(self, guide: Guide, target_world: tf.Mat, ray=None, position=None) -> None:
        """Pose sur ``guide``. ``position`` (pu, pv, offset) garde la pièce où elle est ; sinon elle vient se centrer sous
        le pointeur (``ray``) et la traction de décrochage part de là."""
        self.guide = guide
        self.mover = self.base_mover.for_kind(guide.kind)
        self.box = self.mover.box()
        self.snapped = None
        self.gw = tf.mul(target_world, guide.frame())
        self.gwi = tf.inverse(self.gw)
        key = guide.key()
        if key not in self._boxes:
            self._boxes[key] = self._obstacles(guide)
        self.boxes = self._boxes[key]
        self._side = None
        b = self.box
        cu, cv = (b[0] + b[1]) / 2.0, (b[2] + b[3]) / 2.0
        if position is not None:
            self.pu, self.pv, self.offset = position
        else:
            self.offset = 0.0
            self.pu, self.pv = 0.0, 0.0
        point = self._on_plane(ray) if ray is not None else None
        if position is None:
            if point is not None:
                self.pu = point[0] - cu
                self.pv = 0.0 if guide.kind == "rail" else point[1] - cv
            if guide.kind == "rack":
                self.pu = 0.0
        if point is None:
            self.grab = [cu, cv, 0.0]
        elif guide.kind == "rail" and position is None:
            self.grab = [cu, point[1], 0.0]  # traction mesurée depuis le point d'accroche
        else:
            self.grab = [point[0] - self.pu, point[1] - self.pv, 0.0]

    def detach(self, remember: bool = True) -> None:
        """Décroche la pièce ; ``remember`` : le guide quitté ne la reprend qu'après l'avoir vraiment quitté."""
        if self.guide is not None and remember:
            self.released = self.guide.key()
        self.guide = None
        self.snapped = None
        self._free_origin = None
        self._free_world = self.world

    def _obstacles(self, guide: Guide) -> list[tuple[str, Box]]:
        gi = tf.inverse(self.gw)
        gu = guide.bounds[1] - guide.bounds[0]
        gv = guide.bounds[3] - guide.bounds[2]
        out = []
        for it in self.items:
            if it.id == guide.target:
                continue
            b = tf.transform_bounds(tf.mul(gi, it.world), it.bounds)
            box = (b[0], b[3], b[1], b[4], b[2], b[5])
            wu, wv = box[1] - box[0], box[3] - box[2]
            if guide.kind == "plane" and wu >= COVER * gu and wv >= COVER * gv:
                continue
            if guide.kind == "rail" and wu >= COVER * gu:
                continue
            if guide.kind == "rack" and wv >= COVER * gv:
                continue
            out.append((it.id, box))
        return out

    # ---------------------------------------------------------------- géométrie
    def _ray(self, ray) -> tuple[tf.Vec, tf.Vec]:
        o, d = ray
        return tf.apply_point(self.gwi, o), tf.apply_vector(self.gwi, d)

    def _on_plane(self, ray, n: float | None = None) -> tuple[float, float, float] | None:
        o, d = self._ray(ray)
        n = self.offset if n is None else n
        if abs(d[2]) < 0.03:
            return None
        t = (n - o[2]) / d[2]
        return (o[0] + d[0] * t, o[1] + d[1] * t, n)

    def node_world(self, pu: float | None = None, pv: float | None = None, offset: float | None = None) -> tf.Mat:
        pu = self.pu if pu is None else pu
        pv = self.pv if pv is None else pv
        offset = self.offset if offset is None else offset
        return tf.chain(self.gw, tf.translation(pu, pv, offset), self.mover.seat())

    def _world(self, u: float, v: float, n: float) -> tf.Vec:
        return tf.apply_point(self.gw, (u, v, n))

    # ---------------------------------------------------------------- geste
    def follow(self, ray) -> Result:
        """Nouvelle position pour le rayon du pointeur ; à appeler une fois par image."""
        if self.guide is None:
            return self._free(ray)
        kind = self.guide.kind
        res = self._rack(ray) if kind == "rack" else self._slide(ray)
        if res is None:
            return self.last
        self.world = res.world
        self.last = res
        return res

    def _free(self, ray) -> Result:
        o, d = ray
        if self._free_origin is None:
            self._free_origin = tf.get_translation(self.world)
            self._free_world = self.world
            self._free_start = None
        c = self._free_origin
        dn = tf.dot(d, d) or 1.0
        t = tf.dot(tf.sub(c, o), d) / dn
        p = tf.add(o, tf.scale(d, t))  # point du rayon dans le plan de vue passant par la pièce
        if self._free_start is None:
            self._free_start = p
        delta = tf.sub(p, self._free_start)
        self.world = tf.mul(tf.translation(*delta), self._free_world)
        self.last = Result(False, self.world, [], "Libre : approchez d'une paroi, d'un rail DIN ou d'une baie")
        return self.last

    def _slide(self, ray) -> Result | None:
        g, b = self.guide, self.box
        pt = self._on_plane(ray)
        if pt is None:
            return None
        if g.kind == "plane" and self.mover.holes_only():
            return self._screw(ray, pt)
        want_u, want_v = pt[0] - self.grab[0], pt[1] - self.grab[1]
        umin, umax, vmin, vmax = g.bounds
        n0, n1 = self.offset + b[4], self.offset + b[5]
        if g.kind == "rail":
            if abs(want_v) > DETACH:
                self.detach()
                return self._free(ray)
            v0, v1 = self.pv + b[2], self.pv + b[3]
            obs = [(o[0], o[1]) for _i, o in self.boxes if _overlap(o[4], o[5], n0, n1) and _overlap(o[2], o[3], v0, v1)]
            p = resolve_1d(want_u, b[0], b[1], obs, (umin - b[0], umax - b[1]), self.gap)
            if p is None:
                return None
            self.pu = p
            contacts = self._contacts_u(obs, n1)
            text = f"{LABELS['rail']} · {self.pu + b[0] - umin:.1f} mm du bout du rail"
            if contacts:
                text += " · contact"
            return Result(True, self.node_world(), contacts, text, zones=self._zones() if contacts else [],
                          arrows=self._rail_arrows(obs))
        else:
            lim = (umin - b[0], umax - b[1], vmin - b[2], vmax - b[3])
            out = max(lim[0] - want_u, want_u - lim[1], lim[2] - want_v, want_v - lim[3], 0.0) if g.bounds[1] < 1e5 else 0.0
            if out > DETACH:
                self.detach()
                return self._free(ray)
            obs = [o[:4] for _i, o in self.boxes if _overlap(o[4], o[5], n0, n1)]
            bounded = lim if g.bounds[1] < 1e5 else None
            p = resolve_2d((want_u, want_v), b[:4], obs, bounded, self.gap)
            if p is None:
                return None
            self.snapped, targets, text = None, [], "Glissement sur la paroi"
            hole = None if self.edge_first else self._snap_hole(p, obs, bounded)
            if hole is not None:
                p, (hu, hv, hr) = hole
                self.snapped = ("hole", (hu, hv, hr))
                targets = self._circle(hu, hv, hr)
                text = f"Trou sur trou Ø{2.0 * hr:.1f}".replace(".", ",")
            else:  # arêtes des voisines toujours ; bords de la face avec la règle « arêtes » (ou Alt)
                borders = self.edge_first or "edges" in self.mover.rules
                q, targets, what = self._snap_edges(p, obs, bounded if borders else None, bounded)
                if what:
                    p, self.snapped = q, ("edge", what)
                    text = f"Glissement sur la paroi · {what}"
            self.pu, self.pv = p
            contacts = self._contacts_uv(obs, n1)
            if contacts:
                text += " · contact"
            return Result(True, self.node_world(), contacts, text, targets, zones=self._zones() if contacts else [])

    # ---------------------------------------------------------------- aimantation trous et arêtes
    def _snap_hole(self, p, obs, lim) -> tuple | None:
        """Position qui centre un trou de la pièce sur un trou de la face, si l'un passe assez près."""
        g, ext = self.guide, self.box[:4]
        pins = self.mover.pins() if "holes" in self.mover.rules else []
        best = None
        for pu, pv, pr in pins:
            for hu, hv, hr in g.holes:
                if not fits_hole(pr, hr):
                    continue
                q = (hu - pu, hv - pv)
                d = math.hypot(q[0] - p[0], q[1] - p[1])
                if d > max(HOLE_SNAP, 1.5 * hr) or (best is not None and d >= best[0]):
                    continue
                if not _within(q, lim) or any(_hits(q, ext, o, self.gap) for o in obs):
                    continue
                best = (d, q, (hu, hv, hr))
        return None if best is None else (best[1], best[2])

    def _snap_edges(self, p, obs, lim, keep_in=None) -> tuple:
        """Bord de la pièce affleurant un bord de la face (``lim`` donné), ou aligné sur le bord d'une voisine, sans sortir
        de ``keep_in`` (limites de la face, ``lim`` par défaut)."""
        b, g = self.box, self.guide
        keep_in = lim if keep_in is None else keep_in
        reach = EDGE_FIRST if self.edge_first else EDGE_SNAP
        n = self.offset + max(b[4], 0.0) + 0.05
        targets, what, q = [], [], list(p)
        for axis in (0, 1):
            lo_e, hi_e = (b[0], b[1]) if axis == 0 else (b[2], b[3])
            cands = []
            if lim is not None:
                cands += [(lim[2 * axis], "bord de la face", None, True), (lim[2 * axis + 1], "bord de la face", None, False)]
            for o in obs:
                a, c = (o[0], o[1]) if axis == 0 else (o[2], o[3])
                cands += [(a - lo_e, "aligné sur la voisine", o, True), (c - hi_e, "aligné sur la voisine", o, False)]
            best = None
            for c, label, o, low in cands:
                d = abs(c - p[axis])
                if d > reach or (best is not None and d >= best[0]):
                    continue
                r = (c, q[1]) if axis == 0 else (q[0], c)
                if not _within(r, keep_in) or any(_hits(r, b[:4], ob, self.gap) for ob in obs):
                    continue
                best = (d, c, label, o, low)
            if best is None:
                continue
            _d, c, label, o, low = best
            q[axis] = c
            what.append(label)
            edge = c + (lo_e if low else hi_e)
            if o is None:  # bord de la face : toute sa longueur
                span = (g.bounds[2], g.bounds[3]) if axis == 0 else (g.bounds[0], g.bounds[1])
            else:
                own = (q[1] + b[2], q[1] + b[3]) if axis == 0 else (q[0] + b[0], q[0] + b[1])
                other = (o[2], o[3]) if axis == 0 else (o[0], o[1])
                span = (min(own[0], other[0]), max(own[1], other[1]))
            if axis == 0:
                targets.append((self._world(edge, span[0], n), self._world(edge, span[1], n)))
            else:
                targets.append((self._world(span[0], edge, n), self._world(span[1], edge, n)))
        return (q[0], q[1]), targets, " et ".join(dict.fromkeys(what))

    def _circle(self, u: float, v: float, r: float, n: float | None = None, k: int = 32) -> list[Segment]:
        n = self.offset + 0.05 if n is None else n
        pts = [self._world(u + r * math.cos(2 * math.pi * i / k), v + r * math.sin(2 * math.pi * i / k), n) for i in range(k)]
        return [(pts[i], pts[(i + 1) % k]) for i in range(k)]

    def _nearest_hole(self, g: Guide, u: float, v: float, reach: float) -> tuple | None:
        """Trou de ``g`` le plus proche de (u, v) où la pièce peut aller (visserie)."""
        best = None
        for pu, pv, pr in self.mover.pins():
            for hu, hv, hr in g.holes:
                if not fits_hole(pr, hr):
                    continue
                d = math.hypot(hu - u, hv - v)
                if d <= max(reach, 2.0 * hr) and (best is None or d < best[0]):
                    best = (d, (hu - pu, hv - pv), (hu, hv, hr))
        return None if best is None else (best[1], best[2])

    def accepts(self, guide: Guide, target_world: tf.Mat, ray) -> bool:
        """La visserie ne se pose sur une face que près d'un de ses trous ; les autres pièces, partout."""
        if not self.mover.holes_only():
            return True
        gw = tf.mul(target_world, guide.frame())
        gi = tf.inverse(gw)
        o, d = tf.apply_point(gi, ray[0]), tf.apply_vector(gi, ray[1])
        if abs(d[2]) < 0.03:
            return False
        t = -o[2] / d[2]
        return self._nearest_hole(guide, o[0] + d[0] * t, o[1] + d[1] * t, HOLE_REACH) is not None

    def _screw(self, ray, pt) -> Result:
        """Visserie : centrée sur le trou le plus proche du pointeur, libre loin de tout trou."""
        found = self._nearest_hole(self.guide, pt[0], pt[1], HOLE_REACH)
        if found is None:
            self.detach(remember=False)
            return self._free(ray)
        (self.pu, self.pv), (hu, hv, hr) = found
        self.offset = 0.0
        self.snapped = ("hole", (hu, hv, hr))
        text = f"{LABELS['hole']} Ø{2.0 * hr:.1f}".replace(".", ",")
        return Result(True, self.node_world(), [], text, self._circle(hu, hv, hr))

    # ---------------------------------------------------------------- cotes en direct
    def live_dims(self) -> tuple[str, list[Segment]]:
        """Cotes X / Y aux bords du support, Z (décollement) et écart à la voisine la plus proche, avec leurs lignes."""
        g, b = self.guide, self.box
        if g is None:
            return "", []
        u0, u1, v0, v1 = self.pu + b[0], self.pu + b[1], self.pv + b[2], self.pv + b[3]
        umin, umax, vmin, vmax = g.bounds
        n = self.offset + max(b[4], 0.0) + 0.05
        parts, segs = [], []
        if g.kind != "rack" and umax < 1e5:
            vc = (v0 + v1) / 2.0
            left, right = u0 - umin, umax - u1
            if left <= right:
                segs.append((self._world(umin, vc, n), self._world(u0, vc, n)))
            else:
                segs.append((self._world(u1, vc, n), self._world(umax, vc, n)))
            parts.append(f"X {min(left, right):.1f}")
        if g.kind != "rail" and vmax < 1e5:
            uc = (u0 + u1) / 2.0
            low, high = v0 - vmin, vmax - v1
            if g.kind == "rack" or low <= high:
                segs.append((self._world(uc, vmin, n), self._world(uc, v0, n)))
                parts.append(f"Y {low:.1f}")
            else:
                segs.append((self._world(uc, v1, n), self._world(uc, vmax, n)))
                parts.append(f"Y {high:.1f}")
        parts.append(f"Z {(-self.offset if g.kind == 'rack' else self.offset):.1f}")
        n0, n1 = self.offset + b[4], self.offset + b[5]
        best = None
        for _i, o in self.boxes:
            if not _overlap(o[4], o[5], n0, n1):
                continue
            du = max(o[0] - u1, u0 - o[1], 0.0)
            dv = max(o[2] - v1, v0 - o[3], 0.0)
            d = math.hypot(du, dv)
            if best is None or d < best[0]:
                best = (d, o)
        if best is not None:
            d, o = best
            pa_u = u1 if o[0] >= u1 else u0 if o[1] <= u0 else (max(u0, o[0]) + min(u1, o[1])) / 2.0
            pb_u = o[0] if o[0] >= u1 else o[1] if o[1] <= u0 else pa_u
            pa_v = v1 if o[2] >= v1 else v0 if o[3] <= v0 else (max(v0, o[2]) + min(v1, o[3])) / 2.0
            pb_v = o[2] if o[2] >= v1 else o[3] if o[3] <= v0 else pa_v
            if d > EPS:
                segs.append((self._world(pa_u, pa_v, n), self._world(pb_u, pb_v, n)))
            parts.append(f"voisin {d:.1f} mm")
        return ("Cotes : " + " · ".join(parts)).replace(".", ","), segs

    def label(self) -> str:
        """Libellé de la relation obtenue (« Dans un trou » pour la visserie)."""
        if self.guide is None:
            return ""
        if self.guide.kind == "plane" and self.mover.holes_only():
            return LABELS["hole"]
        return LABELS[self.guide.kind]

    def _rack(self, ray) -> Result | None:
        g, b = self.guide, self.box
        o, d = self._ray(ray)
        umin, umax, vmin, vmax = g.bounds
        side = abs(d[0]) > abs(d[2])  # vue de côté : la souris pilote la hauteur et la profondeur
        if side:
            if abs(d[0]) < 0.03:
                return None
            t = -o[0] / d[0]
            cu, cv, cn = 0.0, o[1] + d[1] * t, o[2] + d[2] * t
            if self._side is None:
                self._side = cn - self.offset
            want_n = cn - self._side
            lo_n, hi_n = -g.depth - b[4], -b[5]  # l'équipement reste entre la façade et le fond de la baie
            offset = min(max(want_n, lo_n), hi_n) if lo_n <= hi_n else hi_n
            self.offset = 0.0 if abs(offset) < CONTACT else offset  # affleurement de la façade
        else:
            self._side = None
            pt = self._on_plane(ray)
            if pt is None:
                return None
            cu, cv = pt[0], pt[1]
        if not side and not (umin - DETACH <= cu <= umax + DETACH):
            self.detach()
            return self._free(ray)
        if not (vmin - DETACH <= cv <= vmax + DETACH):
            self.detach()
            return self._free(ray)
        want_v = cv - self.grab[1]
        n0, n1 = self.offset + b[4], self.offset + b[5]
        obs = [(o[2], o[3]) for _i, o in self.boxes if _overlap(o[4], o[5], n0, n1) and _overlap(o[0], o[1], b[0], b[1])]
        lim = (vmin - b[2], vmax - b[3])
        if self.u_snap:
            p = self._u_slot(want_v, obs, lim)
        else:
            p = resolve_1d(want_v, b[2], b[3], obs, lim, self.gap)
        if p is None:
            return None
        self.pu, self.pv = 0.0, p
        contacts = self._contacts_v(obs, n1)
        zones = self._zones() if contacts else []
        bottom = self.pv + b[2] - vmin
        text = f"{LABELS['rack']} · bas à {bottom:.2f} mm"
        if self.u_snap:
            text += f" (U{int(round(bottom / U_PITCH)) + 1})"
        text += " · en façade" if abs(self.offset) < EPS else f" · profondeur {-self.offset:+.0f} mm"
        if contacts:
            text += " · contact"
        return Result(True, self.node_world(), contacts, text, zones=zones)

    def _u_slot(self, want: float, obs: Sequence[tuple[float, float]], lim: tuple[float, float]) -> float | None:
        """Hauteur par crans de 1U, comptés depuis le plancher (ou depuis le plus bas équipement déjà posé)."""
        b, vmin = self.box, self.guide.bounds[2]
        base = vmin
        if obs:
            low = min(o[0] for o in obs)
            base = vmin + ((low - vmin) % U_PITCH)
            if U_PITCH - (base - vmin) < 0.5:
                base = vmin
        k0 = round((want + b[2] - base) / U_PITCH)
        for k in sorted(range(k0 - 60, k0 + 61), key=lambda k: (abs(k - k0), k)):
            p = base + k * U_PITCH - b[2]
            if not (lim[0] - EPS <= p <= lim[1] + EPS):
                continue
            if any(_overlap(p + b[2] - self.gap, p + b[3] + self.gap, a, c) for a, c in obs):
                continue
            return p
        return None

    # ---------------------------------------------------------------- zones de contact et flèches du rail
    def _zones(self) -> list[Quad]:
        """Faces de la pièce collées à une voisine : rectangle commun (largeur × hauteur partagées), repère monde."""
        b, out = self.box, []
        u0, u1, v0, v1 = self.pu + b[0], self.pu + b[1], self.pv + b[2], self.pv + b[3]
        n0, n1 = self.offset + b[4], self.offset + b[5]
        for _i, o in self.boxes:
            lo_n, hi_n = max(n0, o[4]), min(n1, o[5])
            if hi_n - lo_n <= EPS:
                continue
            if _overlap(v0, v1, o[2], o[3]):
                lo, hi = max(v0, o[2]), min(v1, o[3])
                for edge, other in ((u1, o[0]), (u0, o[1])):
                    if abs(abs(edge - other) - self.gap) <= TOUCH:
                        e = (edge + other) / 2.0
                        out.append((self._world(e, lo, lo_n), self._world(e, hi, lo_n), self._world(e, hi, hi_n), self._world(e, lo, hi_n)))
            if _overlap(u0, u1, o[0], o[1]):
                lo, hi = max(u0, o[0]), min(u1, o[1])
                for edge, other in ((v1, o[2]), (v0, o[3])):
                    if abs(abs(edge - other) - self.gap) <= TOUCH:
                        e = (edge + other) / 2.0
                        out.append((self._world(lo, e, lo_n), self._world(hi, e, lo_n), self._world(hi, e, hi_n), self._world(lo, e, hi_n)))
        return out

    def _rail_arrows(self, obs) -> list[Segment]:
        """Flèches posées sur le rail de part et d'autre du module : il peut coulisser par là (jusqu'au bout du rail ou à
        la voisine) ; aucune flèche du côté où il est bloqué."""
        b, (umin, umax) = self.box, self.guide.bounds[:2]
        u0, u1 = self.pu + b[0], self.pu + b[1]
        length = min(max(0.8 * (u1 - u0), ARROW_MIN), ARROW_MAX)
        n = 0.4  # juste au-dessus de la face du rail
        out: list[Segment] = []
        for start, sign in ((u1, 1.0), (u0, -1.0)):
            stops = [umax if sign > 0 else umin]
            stops += [a for a, _c in obs if a >= u1 - EPS] if sign > 0 else [c for _a, c in obs if c <= u0 + EPS]
            stop = min(stops) if sign > 0 else max(stops)
            s0 = start + 2.0 * sign
            tip = start + sign * min(length, abs(stop - start) - 1.0)
            if (tip - s0) * sign < 6.0:
                continue
            h = min(5.0, 0.4 * abs(tip - s0))
            out.append((self._world(s0, 0.0, n), self._world(tip, 0.0, n)))
            for side in (1.0, -1.0):
                out.append((self._world(tip, 0.0, n), self._world(tip - sign * h, side * 0.6 * h, n)))
        return out

    # ---------------------------------------------------------------- lignes de contact
    def _contacts_u(self, obs, n: float) -> list[Segment]:
        b, out = self.box, []
        lo, hi = self.pu + b[0], self.pu + b[1]
        v0, v1 = self.pv + b[2], self.pv + b[3]
        for a, c in obs:
            for edge, other in ((hi, a), (lo, c)):
                if abs(abs(edge - other) - self.gap) <= TOUCH:
                    out.append((self._world(edge, v0, n), self._world(edge, v1, n)))
        return out

    def _contacts_v(self, obs, n: float) -> list[Segment]:
        b, out = self.box, []
        lo, hi = self.pv + b[2], self.pv + b[3]
        u0, u1 = self.pu + b[0], self.pu + b[1]
        for a, c in obs:
            for edge, other in ((hi, a), (lo, c)):
                if abs(abs(edge - other) - self.gap) <= TOUCH:
                    out.append((self._world(u0, edge, n), self._world(u1, edge, n)))
        return out

    def _contacts_uv(self, obs, n: float) -> list[Segment]:
        b, out = self.box, []
        u0, u1, v0, v1 = self.pu + b[0], self.pu + b[1], self.pv + b[2], self.pv + b[3]
        for o in obs:
            if _overlap(v0, v1, o[2], o[3]):
                lo, hi = max(v0, o[2]), min(v1, o[3])
                for edge, other in ((u1, o[0]), (u0, o[1])):
                    if abs(abs(edge - other) - self.gap) <= TOUCH:
                        out.append((self._world(edge, lo, n), self._world(edge, hi, n)))
            if _overlap(u0, u1, o[0], o[1]):
                lo, hi = max(u0, o[0]), min(u1, o[1])
                for edge, other in ((v1, o[2]), (v0, o[3])):
                    if abs(abs(edge - other) - self.gap) <= TOUCH:
                        out.append((self._world(lo, edge, n), self._world(hi, edge, n)))
        return out

    # ---------------------------------------------------------------- recherche d'un guide (pièce libre)
    def probe(self, ray) -> tuple[Guide, tf.Mat] | None:
        """Rail DIN sous le pointeur (ou à moins de ``DETACH`` de son axe) pour un module ``rail_1d``, baie traversée
        par le rayon pour un équipement ``rack_slot``. Les faces planes viennent du lancer de rayon de la vue."""
        o, d = ray
        best = None
        if "rail" in self.mover.rules:
            for guide, tw in self.rails:
                gw = tf.mul(tw, guide.frame())
                gi = tf.inverse(gw)
                lo_, ld = tf.apply_point(gi, o), tf.apply_vector(gi, d)
                if abs(ld[2]) < 0.03:
                    continue
                t = -lo_[2] / ld[2]
                u, v = lo_[0] + ld[0] * t, lo_[1] + ld[1] * t
                reach = RAIL_WIDTH / 2.0 + DETACH
                if guide.key() == self.released:  # rail quitté par traction : il faut revenir sur son axe
                    if abs(v) > reach or not guide.bounds[0] - 10.0 <= u <= guide.bounds[1] + 10.0:
                        self.released = None
                    reach = 5.0
                if guide.bounds[0] - 10.0 <= u <= guide.bounds[1] + 10.0 and abs(v) <= reach and (best is None or t < best[0]):
                    best = (t, guide, tw)
        if best is None and "rack" in self.mover.rules:
            for target, tw, lb in self.bays:
                ti = tf.inverse(tw)
                t = _enters(lb, tf.apply_point(ti, o), tf.apply_vector(ti, d))
                if self.released is not None and self.released[:2] == ("rack", target):
                    if t is None:  # le pointeur a quitté la baie abandonnée : elle redevient disponible
                        self.released = None
                    continue
                if t is None:
                    continue
                guide = rack_guide(target, lb, tf.apply_vector(ti, tf.scale(d, -1.0)))
                if best is None or t < best[0]:
                    best = (t, guide, tw)
        return None if best is None else (best[1], best[2])

    # ---------------------------------------------------------------- résultat
    def relation(self, dim_mode: str = "center") -> SupportRelation | None:
        """Relation de pose équivalente à la position atteinte, avec les bords de référence les plus proches."""
        g = self.guide
        if g is None:
            return None
        mo, mn, mx = self.mover.frame
        rel = SupportRelation(g.target, tf.vec(g.origin), g.normal, g.u, tuple(g.bounds), tf.vec(mo), tf.normalize(mn),
                              tf.normalize(mx), angle=self.mover.angle, flip=self.mover.flip, offset=self.offset, label=self.label())
        ext = self.box[:4]
        if g.kind == "plane":
            rel.mode_u = rel.mode_v = dim_mode
        elif g.kind == "rail":
            rel.mode_u, rel.mode_v = "edge", "center"
        else:
            rel.mode_u, rel.mode_v = "center", "edge"
        rel.du, rel.dv = rel.dims_from_uv(self.pu, self.pv, ext)
        for axis in ("u", "v") if g.kind == "plane" else ("u",):
            choices = []
            for ref in ("min", "max"):
                probe = SupportRelation.from_dict(rel.to_dict())
                probe.set_reference(axis, ref=ref, ext=ext)
                choices.append((round(abs(probe.du if axis == "u" else probe.dv), 6), ref))
            rel.set_reference(axis, ref=min(choices)[1], ext=ext)
        return rel


def _enters(b: Sequence[float], p: tf.Vec, d: tf.Vec) -> float | None:
    """Paramètre d'entrée de la droite ``p + t·d`` (t ≥ 0) dans une boîte alignée, ``None`` si elle la manque."""
    lo, hi = 0.0, math.inf
    for k in range(3):
        if abs(d[k]) < 1e-12:
            if p[k] < b[k] or p[k] > b[k + 3]:
                return None
            continue
        a, c = (b[k] - p[k]) / d[k], (b[k + 3] - p[k]) / d[k]
        if a > c:
            a, c = c, a
        lo, hi = max(lo, a), min(hi, c)
        if lo > hi:
            return None
    return lo
