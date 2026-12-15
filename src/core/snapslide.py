"""Snap & Slide : placement et glissement guidés, juxtaposition automatique (sans Qt).

Trois guides, choisis d'après le comportement d'accroche du composant (``mount_behavior``) :

- ``plane`` : face plane (paroi, façade, platine) ; la pièce glisse en 2D sans se décoller ni sortir de la face ;
- ``rail`` : rail DIN 35 mm (EN 60715) ; le module est clipsé et ne glisse que le long du rail ;
- ``rack`` : baie ou châssis 19" ; l'équipement reste centré en largeur, monte ou descend par crans de 1U (44,45 mm),
  et glisse en profondeur quand la vue est de côté.

Le moteur ne travaille que sur des boîtes calculées au début du geste (ni OCC, ni maillage) : une image de glissement
coûte quelques dizaines de microsecondes, même parmi des centaines de pièces. Le résultat est une
:class:`~.constraints.SupportRelation` ordinaire : cotes aux bords, réédition, annulation et ``.sasm`` inchangés.

Repère d'un guide : ``u`` (axe du rail, largeur de la baie), ``v = n × u`` (hauteur dans la baie), ``n`` normale
sortante du support, origine sur sa face. Une pièce posée occupe ``n > 0`` ; dans une baie, l'équipement est à ``n < 0``.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from . import transform as tf
from .constraints import FLIP_MAT, SupportRelation

CONTACT = 4.0  # mm : en deçà, deux bords se collent
DETACH = 15.0  # mm : traction perpendiculaire qui décroche la pièce de son guide
U_PITCH = 44.45  # 1U (EIA-310)
RAIL_WIDTH = 35.0
TOUCH = 1.0  # mm : écart encore montré comme un contact (deux équipements de 1U laissent 0,8 mm)
COVER = 0.9  # une boîte qui couvre 90 % du guide est un capot, un boîtier ou un montant de baie, pas un voisin
EPS = 1e-6

LABELS = {"plane": "Posé sur face", "rail": "Clipsé sur rail DIN", "rack": "Dans la baie 19\""}
_RAIL_WORDS = re.compile(r"rail\s*din|din\s*rail|en\s*60715|\bt[sh]\s*35", re.I)

Box = tuple[float, float, float, float, float, float]  # (u0, u1, v0, v1, n0, n1)
Segment = tuple[tf.Vec, tf.Vec]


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

    @property
    def v(self) -> tf.Vec:
        return tf.cross(self.normal, self.u)

    def frame(self) -> tf.Mat:
        return tf.from_frame(self.origin, self.u, self.normal)

    def key(self) -> tuple:
        return (self.kind, self.target, tuple(round(c, 3) for c in self.origin + self.normal))


def plane_guide(target: str, face: int, center, normal, xdir, uv_bounds) -> Guide:
    u = tf.normalize(xdir) if xdir else tf.any_perpendicular(normal)
    bounds = tuple(uv_bounds) if uv_bounds else (-1e5, 1e5, -1e5, 1e5)
    return Guide("plane", target, tf.vec(center), tf.normalize(normal), u, bounds, face=face)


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
    mounts = [a for a in anchors if a.kind == "mount"]
    anchor = next((a for a in mounts if tf.dot(tf.normalize(a.normal), (0.0, 0.0, -1.0)) > 0.999), mounts[0] if mounts else None)
    if anchor is not None:
        return tuple(anchor.origin), tuple(anchor.normal), tuple(anchor.xdir)
    return (cx, cy, z0), (0.0, 0.0, -1.0), (1.0, 0.0, 0.0)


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


class SlideSession:
    """Un geste Snap & Slide : la pièce suit le pointeur sur son guide, ou librement entre deux guides."""

    def __init__(self, mover: Mover, items: Sequence[Item], start_world: tf.Mat, gap: float = 0.0, u_snap: bool = True):
        self.mover = mover
        self.items = list(items)
        self.gap = max(0.0, float(gap))
        self.u_snap = u_snap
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

    def detach(self) -> None:
        if self.guide is not None:
            self.released = self.guide.key()
        self.guide = None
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
        else:
            lim = (umin - b[0], umax - b[1], vmin - b[2], vmax - b[3])
            out = max(lim[0] - want_u, want_u - lim[1], lim[2] - want_v, want_v - lim[3], 0.0) if g.bounds[1] < 1e5 else 0.0
            if out > DETACH:
                self.detach()
                return self._free(ray)
            obs = [o[:4] for _i, o in self.boxes if _overlap(o[4], o[5], n0, n1)]
            p = resolve_2d((want_u, want_v), b[:4], obs, lim if g.bounds[1] < 1e5 else None, self.gap)
            if p is None:
                return None
            self.pu, self.pv = p
            contacts = self._contacts_uv(obs, n1)
            text = "Glissement sur la paroi"
        if contacts:
            text += " · contact"
        return Result(True, self.node_world(), contacts, text)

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
        bottom = self.pv + b[2] - vmin
        text = f"{LABELS['rack']} · bas à {bottom:.2f} mm"
        if self.u_snap:
            text += f" (U{int(round(bottom / U_PITCH)) + 1})"
        text += " · en façade" if abs(self.offset) < EPS else f" · profondeur {-self.offset:+.0f} mm"
        if contacts:
            text += " · contact"
        return Result(True, self.node_world(), contacts, text)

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
        if self.mover.behavior == "rail_1d":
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
        elif self.mover.behavior == "rack_slot":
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
                              tf.normalize(mx), angle=self.mover.angle, flip=self.mover.flip, offset=self.offset, label=LABELS[g.kind])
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
