"""Détection des points d'ancrage et des modes de pose d'un modèle importé (sans Qt) : de quoi le poser, le visser et le
clipser sans rien saisir.

Vocabulaire de l'interface (onglet *Aimantation* de l'éditeur) : un **point d'ancrage** est une ancre du code (``Anchor``,
repère précis) ; un **mode de pose** est une règle du code (``mount_rules`` : face, trous, arêtes, rail, baie).

- **Trous de fixation** : cylindres intérieurs complets de Ø 2 à 9 mm (taraudage M2,5 à passage M8) → ancres ``hole`` à leur
  débouché (normale sortante, Ø connu). Un trou traversant reçoit l'ancre du côté de l'appui (−Z) quand il y débouche.
- **Plan d'appui** : faces planes tournées vers −Z au plus bas du modèle (convention SnapBox) → ancre de plaquage centrée.
- **Encoche de clipsage DIN 35 mm** : deux parois planes en vis-à-vis, écartées de 34,5 à 36,5 mm, au bas du modèle →
  ancre ``rail`` au fond de l'encoche, centrée entre les parois, axe du rail en x, et règle *rail* cochée.

Tout est proposé, rien n'est imposé : l'éditeur de composants montre les points trouvés (vert : appui et clip, bleu : trous)
et chacun s'ajoute, se déplace ou se supprime comme un autre. Le modèle doit être dans son repère SnapBox (base vers −Z) :
après un recalage, *Détecter points et modes de pose* se relance d'un clic.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from . import transform as tf
from .component import Anchor

HOLE_MIN, HOLE_MAX = 2.0, 9.0  # Ø : taraudage M2,5 (2,05) à passage M8 (9)
DIN_MIN, DIN_MAX = 34.5, 36.5  # écartement des parois d'une encoche de clipsage (rail de 35 mm)
DIN_IDEAL = 35.3
NOTCH_REACH = 15.0  # mm : l'encoche est près du point le plus bas
MAX_HOLES = 24
DOWN = (0.0, 0.0, -1.0)
DETECTED_MOUNT = "Appui détecté"


@dataclass
class Detection:
    anchors: list[Anchor] = field(default_factory=list)
    rules: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def summary(self) -> str:
        return " · ".join(self.notes) if self.notes else "aucun point d'ancrage reconnu"


def is_detected(a: Anchor) -> bool:
    """Ancre posée par une détection précédente (remplacée quand on relance la détection)."""
    return a.kind in ("hole", "rail") or a.name == DETECTED_MOUNT


# ---------------------------------------------------------------------- outils
def _face_bounds(face) -> tuple:
    from .geometry import bounds

    return bounds(face, False)


def _canonical(d: tf.Vec) -> tf.Vec:
    d = tf.normalize(d)
    k = max(range(3), key=lambda i: abs(d[i]))
    return tf.scale(d, -1.0) if d[k] < 0 else d


def _inside(shape, solids, point, tol: float = 1e-4) -> bool:
    """``point`` dans la matière (un des solides, sinon la forme entière)."""
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.TopAbs import TopAbs_IN, TopAbs_ON
    from OCP.gp import gp_Pnt

    p = gp_Pnt(*point)
    for s in solids or [shape]:
        try:
            c = BRepClass3d_SolidClassifier(s, p, tol)
            if c.State() in (TopAbs_IN, TopAbs_ON):
                return True
        except Exception:
            continue
    return False


# ---------------------------------------------------------------------- trous
def _hole_groups(topo) -> list[dict]:
    """Cylindres intérieurs regroupés par axe et rayon (un trou est souvent fait de deux demi-cylindres)."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepLProp import BRepLProp_SLProps
    from OCP.TopAbs import TopAbs_REVERSED

    from .geometry import _sample_edge
    from .occ import iter_shapes

    groups: dict[tuple, dict] = {}
    for info in topo.face_infos():
        if info.kind != "cylinder" or not (HOLE_MIN <= 2.0 * info.radius <= HOLE_MAX) or info.axis_dir is None:
            continue
        face = topo.faces[info.index]
        surf = BRepAdaptor_Surface(face)
        u0, u1 = surf.FirstUParameter(), surf.LastUParameter()
        v0, v1 = surf.FirstVParameter(), surf.LastVParameter()
        um, vm = (u0 + u1) / 2.0, (v0 + v1) / 2.0
        props = BRepLProp_SLProps(surf, um, vm, 1, 1e-7)
        if not props.IsNormalDefined():
            continue
        p, n = props.Value(), props.Normal()
        p, n = (p.X(), p.Y(), p.Z()), (n.X(), n.Y(), n.Z())
        if face.Orientation() == TopAbs_REVERSED:
            n = tf.scale(n, -1.0)
        d = _canonical(info.axis_dir)
        o = info.axis_origin
        radial = tf.sub(p, tf.add(o, tf.scale(d, tf.dot(tf.sub(p, o), d))))
        if tf.dot(n, radial) >= 0.0:  # normale vers l'extérieur de l'axe : tenon, pas trou
            continue
        foot = tf.sub(o, tf.scale(d, tf.dot(o, d)))  # point de l'axe le plus proche de l'origine : clé de l'axe
        key = (round(info.radius, 2), tuple(round(c, 3) for c in d), tuple(round(c, 2) for c in foot))
        ts = [tf.dot(q, d) for e in iter_shapes(face, "edge") for q in _sample_edge(e, 8)]
        g = groups.setdefault(key, {"radius": info.radius, "dir": d, "foot": foot, "span": 0.0, "t0": math.inf, "t1": -math.inf})
        g["span"] += abs(u1 - u0)
        if ts:
            g["t0"], g["t1"] = min(g["t0"], min(ts)), max(g["t1"], max(ts))
    return [g for g in groups.values() if g["span"] >= 2.0 * math.pi * 0.92 and g["t1"] > g["t0"]]


def detect_holes(shape, topo, zmin: float | None = None, limit: int = MAX_HOLES) -> list[Anchor]:
    """Ancres de trou au débouché de chaque perçage (côté appui d'abord), Ø connu."""
    from .occ import unique_shapes

    solids = unique_shapes(shape, "solid")
    out: list[tuple[tuple, Anchor]] = []
    for g in _hole_groups(topo):
        d, foot, r = g["dir"], g["foot"], g["radius"]
        ends = []
        for t, sign in ((g["t0"], -1.0), (g["t1"], 1.0)):
            beyond = tf.add(foot, tf.scale(d, t + sign * 0.4))
            if not _inside(shape, solids, beyond):
                ends.append((tf.add(foot, tf.scale(d, t)), tf.scale(d, sign)))
        if not ends:
            continue
        origin, normal = max(ends, key=lambda e: tf.dot(e[1], DOWN))  # côté appui quand il débouche dessous
        x = tf.any_perpendicular(normal)
        a = Anchor(f"Trou Ø{2.0 * r:.2f}".rstrip("0").rstrip(".").replace(".", ","), tuple(origin), tuple(tf.normalize(normal)),
                   tuple(x), "hole", round(2.0 * r, 3))
        on_base = zmin is not None and tf.dot(normal, DOWN) > 0.999 and abs(origin[2] - zmin) < 0.5
        out.append(((0 if on_base else 1, -r, origin), a))
    out.sort(key=lambda e: e[0])
    return [a for _k, a in out[:limit]]


# ---------------------------------------------------------------------- appui et encoche DIN
def _down_planes(topo) -> list:
    return [f for f in topo.face_infos() if f.kind == "plane" and tf.dot(f.normal, DOWN) > 0.999]


def detect_bearing(topo, b: tuple) -> Anchor:
    """Ancre de plaquage au centre des faces d'appui les plus basses (repli : bas de la boîte englobante)."""
    zmin = b[2]
    downs = _down_planes(topo)
    low = [f for f in downs if abs(f.center[2] - zmin) < 0.05]
    if not low and downs:
        z = min(f.center[2] for f in downs)
        low = [f for f in downs if abs(f.center[2] - z) < 0.05]
    if low:
        boxes = [_face_bounds(topo.faces[f.index]) for f in low]
        x0, y0 = min(bb[0] for bb in boxes), min(bb[1] for bb in boxes)
        x1, y1 = max(bb[3] for bb in boxes), max(bb[4] for bb in boxes)
        origin = ((x0 + x1) / 2.0, (y0 + y1) / 2.0, low[0].center[2])
    else:
        origin = ((b[0] + b[3]) / 2.0, (b[1] + b[4]) / 2.0, zmin)
    return Anchor(DETECTED_MOUNT, origin, DOWN, (1.0, 0.0, 0.0), "mount")


def detect_din_notch(topo, b: tuple) -> Anchor | None:
    """Encoche de clipsage : deux parois en vis-à-vis à 35 mm l'une de l'autre, près de la base ; ancre au fond de l'encoche."""
    zmin = b[2]
    walls = []
    for f in topo.face_infos():
        if f.kind != "plane" or abs(f.normal[2]) > 0.02:
            continue
        fb = _face_bounds(topo.faces[f.index])
        if fb[2] < zmin + NOTCH_REACH:
            walls.append((f, fb))
    best = None
    for fa, ba in walls:
        na = fa.normal
        axis = _canonical(tf.cross(na, (0.0, 0.0, 1.0)))
        for fb_, bb in walls:
            if tf.dot(na, fb_.normal) > -0.999:
                continue
            s = tf.dot(tf.sub(fb_.center, fa.center), na)  # les deux normales se font face
            if not DIN_MIN <= s <= DIN_MAX:
                continue
            ra = [tf.dot((x, y, 0.0), axis) for x in (ba[0], ba[3]) for y in (ba[1], ba[4])]
            rb = [tf.dot((x, y, 0.0), axis) for x in (bb[0], bb[3]) for y in (bb[1], bb[4])]
            overlap = min(max(ra), max(rb)) - max(min(ra), min(rb))
            if overlap < 1.0:
                continue
            score = (abs(s - DIN_IDEAL), -overlap)
            if best is None or score < best[0]:
                best = (score, fa, s, axis)
    if best is None:
        return None
    _score, fa, s, axis = best
    na = fa.normal
    a0 = tf.dot(fa.center, na)
    floors = [f for f in _down_planes(topo) if zmin + 0.2 < f.center[2] < zmin + NOTCH_REACH
              and 0.0 < tf.dot(f.center, na) - a0 < s]
    z = max(floors, key=lambda f: f.area).center[2] if floors else zmin
    base = ((b[0] + b[3]) / 2.0, (b[1] + b[4]) / 2.0, z)
    origin = tf.add(base, tf.scale(na, a0 + s / 2.0 - tf.dot(base, na)))
    return Anchor(f"Clip rail DIN 35 (encoche {s:.1f} mm)".replace(".", ","), tuple(origin), DOWN, tuple(axis), "rail")


def detect(shape, topo=None) -> Detection:
    """Ancres et règles d'accroche proposées pour un modèle (repère SnapBox : base vers −Z)."""
    from .geometry import ShapeTopology, bounds

    topo = topo or ShapeTopology(shape)
    b = bounds(shape, False)
    out = Detection()
    bearing = detect_bearing(topo, b)
    out.anchors.append(bearing)
    notch = detect_din_notch(topo, b)
    holes = detect_holes(shape, topo, b[2])
    if notch is not None:
        out.anchors.append(notch)
        out.rules = ["rail"]
        out.notes.append("encoche DIN 35 mm : clipsage sur rail")
    else:
        out.rules = ["face", "holes", "edges"]
        out.notes.append("plan d'appui")
    out.anchors += holes
    base_holes = sum(1 for a in holes if tf.dot(a.normal, DOWN) > 0.999 and abs(a.origin[2] - b[2]) < 0.5)
    if holes:
        out.notes.append(f"{len(holes)} trou(s) Ø 2 à 9 mm" + (f", dont {base_holes} sous l'appui" if base_holes else ""))
    return out


# ---------------------------------------------------------------------- trous d'une face support
def face_holes(topo, face_index: int, rmin: float = 0.5, rmax: float = 60.0) -> list[tuple[tf.Vec, float]]:
    """Trous débouchant sur une face plane (contours intérieurs circulaires) : (centre, rayon) dans le repère de la pièce."""
    from OCP.BRepTools import BRepTools

    from .occ import iter_shapes

    infos = topo.face_infos()
    if not 0 <= face_index < len(infos) or infos[face_index].kind != "plane":
        return []
    info, face = infos[face_index], topo.faces[face_index]
    try:
        outer = BRepTools.OuterWire_s(face)
    except Exception:
        outer = None
    groups: dict[tuple, list] = {}
    edges = topo.edge_infos()
    for wire in iter_shapes(face, "wire"):
        if outer is not None and wire.IsSame(outer):
            continue
        for e in iter_shapes(wire, "edge"):
            i = topo.edge_index(e)
            if i < 0:
                continue
            ei = edges[i]
            if ei.kind != "circle" or ei.center is None or not rmin <= ei.radius <= rmax:
                continue
            if abs(tf.dot(tf.normalize(ei.axis), info.normal)) < 0.999:
                continue
            key = (tuple(round(c, 2) for c in ei.center), round(ei.radius, 2))
            g = groups.setdefault(key, [ei.center, ei.radius, 0.0])
            g[2] += ei.length / ei.radius
    return [(c, r) for c, r, span in groups.values() if span >= 2.0 * math.pi * 0.9]
