"""Générateurs paramétriques légers : visserie ISO (M2..M10), platines/façades, rails DIN 35 mm et goulottes de câblage.

Les pièces sont des primitives B-Rep propres, sans hélice de filetage (exports légers, rendu fluide).
Repère local des fixations : plan d'appui sous tête en z = 0, tige vers -Z.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from OCP.TopoDS import TopoDS_Shape

from . import geometry as geo
from . import profile2d as p2
from . import transform as tf
from .component import Anchor
from .materials import RGBA, material_or_default
from .paths import get_standards_dir

SIZES = ["M2", "M2.5", "M3", "M4", "M5", "M6", "M8", "M10"]


@lru_cache(maxsize=1)
def standards() -> dict[str, Any]:
    path = get_standards_dir() / "fasteners_iso.json"
    return json.loads(path.read_text(encoding="utf-8"))


def fastener_types() -> list[tuple[str, str]]:
    types = standards()["types"]
    return [(code, f"{t['label']} ({t['standard']})") for code, t in types.items()]


def size_data(size: str) -> dict[str, Any]:
    try:
        return standards()["sizes"][size]
    except KeyError as exc:
        raise ValueError(f"taille inconnue : {size}") from exc


def lengths_for(type_code: str, size: str) -> list[float]:
    t = standards()["types"][type_code]
    return [float(v) for v in t.get("lengths", {}).get(size, [])]


def type_family(type_code: str) -> str:
    return standards()["types"][type_code]["family"]


@dataclass
class HoleSpec:
    """Données d'usinage associées à une fixation (perçage automatique associé)."""

    size: str
    nominal: float
    clearance: dict[str, float]
    tap_drill: float
    counterbore_diameter: float = 0.0
    counterbore_depth: float = 0.0
    countersink_diameter: float = 0.0
    head: str = ""
    origin: tf.Vec = (0.0, 0.0, 0.0)
    direction: tf.Vec = (0.0, 0.0, -1.0)
    length: float = 0.0


@dataclass
class GeneratedPart:
    shape: TopoDS_Shape
    name: str
    category: str
    reference: str
    material: str
    body_color: RGBA
    density: float
    anchors: list[Anchor] = field(default_factory=list)
    face_colors: dict[int, RGBA] = field(default_factory=dict)
    hole: HoleSpec | None = None
    is_fastener: bool = False
    standard: str = ""
    mount_behavior: str = "surface_2d"  # Snap & Slide : comment la pièce elle-même se pose
    guide: tuple | None = None  # rail DIN : (origine, normale, axe, longueur) de la face d'accrochage, repère local
    mount_rules: tuple = ("face", "edges")  # règles cumulables (visserie : trous seulement)


def generator_key(generator: str, params: dict[str, Any]) -> str:
    return f"gen:{generator}:{json.dumps(params, sort_keys=True, ensure_ascii=False)}"


def generate(generator: str, params: dict[str, Any]) -> GeneratedPart:
    return _generate_cached(generator, json.dumps(params, sort_keys=True, ensure_ascii=False))


@lru_cache(maxsize=256)
def _generate_cached(generator: str, params_json: str) -> GeneratedPart:
    params = json.loads(params_json)
    try:
        fn = GENERATORS[generator]
    except KeyError as exc:
        raise ValueError(f"générateur inconnu : {generator}") from exc
    return fn(params)


def _mat(params: dict[str, Any], default: str):
    return material_or_default(params.get("material") or default)


def _fmt(v: float) -> str:
    return f"{v:g}".replace(".", ",")


# ------------------------------------------------------------------ visserie
def build_fastener(params: dict[str, Any]) -> GeneratedPart:
    code = params.get("type", "iso4762")
    size = params.get("size", "M3")
    t = standards()["types"][code]
    dims = t["dims"][size]
    sd = size_data(size)
    d = float(sd["d"])
    family = t["family"]
    mat = _mat(params, "Inox A2" if family != "standoff" else "Laiton")
    anchors: list[Anchor] = []
    hole = HoleSpec(
        size=size,
        nominal=d,
        clearance={k: float(v) for k, v in sd["clearance"].items()},
        tap_drill=float(sd["tap_drill"]),
        head=t["head"],
    )
    face_colors: dict[int, RGBA] = {}

    if family == "screw":
        length = float(params.get("length", (lengths_for(code, size) or [10])[0]))
        head = t["head"]
        if head == "countersunk":
            dk = dims["dk"]
            k = (dk - d) / 2.0
            head_s = _flip_cone(dk, d, k)
            shank_len = max(length - k, 0.5)
            shank = geo.cylinder(d / 2.0, shank_len + 0.01, (0, 0, -length), (0, 0, 1))
            body = geo.safe_fuse([head_s, shank])
            depth = min(0.7 * k + 0.4, k * 0.9)
            sock = geo.hex_prism(dims["s"], depth + 0.5, tf.translation(0, 0, -depth))
            body = geo.safe_cut(body, [sock])
            hole.countersink_diameter = float(sd["countersink_diameter"])
            anchors.append(Anchor("Dessus de tête (affleurant)", (0, 0, 0), (0, 0, -1), (1, 0, 0), "mount"))
            bearing_ref = f"{t['standard']} {size}x{_fmt(length)}"
        else:
            if head == "hex":
                k = dims["k"]
                head_s = geo.hex_prism(dims["s"], k)
            elif head == "button":
                k = dims["k"]
                head_s = geo.cylinder(dims["dk"] / 2.0, k)
                head_s = geo.fillet_edges(head_s, geo.circular_edges_at_z(head_s, k), 0.7 * k)
            else:  # socket_cap
                k = dims["k"]
                head_s = geo.cylinder(dims["dk"] / 2.0, k)
                head_s = geo.fillet_edges(head_s, geo.circular_edges_at_z(head_s, k), min(0.08 * dims["dk"], 0.4 * k))
            shank = geo.cylinder(d / 2.0, length + 0.01, (0, 0, -length), (0, 0, 1))
            body = geo.safe_fuse([head_s, shank])
            if head in ("socket_cap", "button"):
                depth = 0.55 * k
                sock = geo.hex_prism(dims["s"], depth + 0.1, tf.translation(0, 0, k - depth))
                body = geo.safe_cut(body, [sock])
            if head == "socket_cap":
                cb = sd["counterbore"]
                hole.counterbore_diameter = float(cb["diameter"])
                hole.counterbore_depth = float(cb["depth"])
            anchors.append(Anchor("Appui sous tête", (0, 0, 0), (0, 0, -1), (1, 0, 0), "mount"))
            bearing_ref = f"{t['standard']} {size}x{_fmt(length)}"
        anchors.append(Anchor("Pointe (axe)", (0, 0, -length), (0, 0, -1), (1, 0, 0), "axis"))
        hole.length = length
        name = f"{t['label']} {t['standard']} {size}x{_fmt(length)} – {mat.name}"
        ref = bearing_ref
    elif family == "nut":
        s, m = dims["s"], dims["m"]
        body = geo.hex_prism(s, m)
        top = m
        if t["head"] == "nylstop":
            h = dims["h"]
            ring = geo.cylinder(0.46 * s, h - m, (0, 0, m))
            ring = geo.fillet_edges(ring, geo.circular_edges_at_z(ring, h), min(0.3 * (h - m), 0.15 * s))
            body = geo.safe_fuse([body, ring])
            top = h
        body = geo.safe_cut(body, [geo.cylinder(d / 2.0, top + 2.0, (0, 0, -1.0))])
        anchors += [
            Anchor("Face d'appui", (0, 0, 0), (0, 0, -1), (1, 0, 0), "mount"),
            Anchor("Face supérieure", (0, 0, top), (0, 0, 1), (1, 0, 0), "mount"),
        ]
        if t["head"] == "nylstop":
            topo = geo.ShapeTopology(body)
            white = material_or_default("Nylon PA6 blanc").rgba
            for fi in topo.face_infos():
                if fi.center[2] > m + 0.05:
                    face_colors[fi.index] = white
        name = f"{t['label']} {t['standard']} {size} – {mat.name}"
        ref = f"{t['standard']} {size}"
    elif family == "washer":
        d1, d2, h = dims["d1"], dims["d2"], dims["h"]
        body = geo.safe_cut(geo.cylinder(d2 / 2.0, h), [geo.cylinder(d1 / 2.0, h + 2.0, (0, 0, -1.0))])
        if t["head"] == "split":
            gap = max(0.4, 0.5 * h)
            cutter = geo.box(d2, gap, h + 2.0, (0.0, -gap / 2.0, -1.0))
            body = geo.safe_cut(body, [cutter])
        anchors += [
            Anchor("Face d'appui", (0, 0, 0), (0, 0, -1), (1, 0, 0), "mount"),
            Anchor("Face supérieure", (0, 0, h), (0, 0, 1), (1, 0, 0), "mount"),
        ]
        name = f"{t['label']} {t['standard']} {size} – {mat.name}"
        ref = f"{t['standard']} {size}"
    elif family == "standoff":
        length = float(params.get("length", (lengths_for(code, size) or [10])[0]))
        variant = params.get("variant", "ff")  # "ff" femelle-femelle | "mf" mâle-femelle
        s = dims["s"]
        thread = float(dims["thread"])
        if t["head"] == "hex":
            body = geo.hex_prism(s, length)
        else:
            body = geo.cylinder(s / 2.0, length)
        tap_depth = min(thread, length / 2.0 - 0.3) if variant == "ff" else min(thread, length - 0.5)
        tools = [geo.cylinder(sd["tap_drill"] / 2.0, tap_depth + 0.5, (0, 0, length - tap_depth))]
        if variant == "ff":
            tools.append(geo.cylinder(sd["tap_drill"] / 2.0, tap_depth + 0.5, (0, 0, -0.5)))
        body = geo.safe_cut(body, tools)
        if variant == "mf":
            stud = geo.cylinder(d / 2.0, thread + 0.01, (0, 0, -thread))
            body = geo.safe_fuse([body, stud])
        anchors += [
            Anchor("Face inférieure", (0, 0, 0), (0, 0, -1), (1, 0, 0), "mount"),
            Anchor("Face supérieure", (0, 0, length), (0, 0, 1), (1, 0, 0), "mount"),
        ]
        hole.length = thread if variant == "mf" else 0.0
        kind = "M-F" if variant == "mf" else "F-F"
        name = f"{t['label']} {kind} {size}x{_fmt(length)} – {mat.name}"
        ref = f"Entretoise {kind} {size}x{_fmt(length)}"
    else:  # pragma: no cover
        raise ValueError(f"famille inconnue : {family}")

    return GeneratedPart(
        shape=body,
        name=name,
        category="Visserie",
        reference=ref,
        material=mat.name,
        body_color=mat.rgba,
        density=mat.density,
        anchors=anchors,
        face_colors=face_colors,
        hole=hole,
        is_fastener=True,
        standard=t["standard"],
        mount_behavior="free",  # posée par l'aimant sur un trou, pas glissée sur une face
        mount_rules=("holes",),  # Snap & Slide : saute de trou en trou
    )


def _flip_cone(dk: float, d: float, k: float) -> TopoDS_Shape:
    """Tête fraisée 90° : grand diamètre en z = 0, petit diamètre en z = -k."""
    return geo.cone(d / 2.0, dk / 2.0, k, (0, 0, -k), (0, 0, 1))


# ------------------------------------------------------------------ platines
def build_plate(params: dict[str, Any]) -> GeneratedPart:
    w = float(params.get("width", 100.0))
    h = float(params.get("height", 60.0))
    t = float(params.get("thickness", 2.0))
    r = float(params.get("corner_radius", 0.0))
    mat = _mat(params, "Aluminium brut")
    body = geo.box_centered(w, h, t)
    if r > 0:
        r = min(r, w / 2.0 - 0.01, h / 2.0 - 0.01)
        body = geo.fillet_edges(body, geo.edges_parallel_to(body, (0, 0, 1)), r)
    anchors = [
        Anchor("Face (dessus)", (0, 0, t), (0, 0, 1), (1, 0, 0), "mount"),
        Anchor("Dos (dessous)", (0, 0, 0), (0, 0, -1), (1, 0, 0), "mount"),
    ]
    label = params.get("label") or "Platine"
    rtxt = f" R{_fmt(r)}" if r > 0 else ""
    return GeneratedPart(
        shape=body,
        name=f"{label} {_fmt(w)}x{_fmt(h)}x{_fmt(t)}{rtxt} – {mat.name}",
        category="Platine",
        reference=f"PL-{_fmt(w)}x{_fmt(h)}x{_fmt(t)}",
        material=mat.name,
        body_color=mat.rgba,
        density=mat.density,
        anchors=anchors,
    )


# ------------------------------------------------------------------ rail DIN
def din_rail_types() -> dict[str, str]:
    return {k: f"{v['label']} — hauteur {_fmt(v['height'])} mm, tôle {_fmt(v['thickness'])} mm" for k, v in standards()["din_rail"].items()}


def din_rail_profile(spec: dict[str, float]) -> p2.Contour:
    """Section EN 60715 en tôle pliée d'épaisseur constante : canal intérieur de 27 mm et deux retours de 4 mm (35 mm hors tout).

    Chaque pli a un rayon intérieur ``R`` et un rayon extérieur ``R + e``, de même centre.
    """
    e, h, r = spec["thickness"], spec["height"], spec["bend_radius"]
    edge, inner = spec["width"] / 2.0, spec["inner_width"] / 2.0
    outer = inner + e
    half = [(inner, e, r), (inner, h, r + e), (edge, h, 0.0), (edge, h - e, 0.0), (outer, h - e, r), (outer, 0.0, r + e)]
    corners = half + [(-x, y, k) for x, y, k in reversed(half)]
    contour = p2.polygon([(x, y) for x, y, _k in corners])
    for i in range(len(corners) - 1, -1, -1):
        if corners[i][2] > 0.0:
            contour = p2.fillet(contour, i, corners[i][2])
    return contour


def build_din_rail(params: dict[str, Any]) -> GeneratedPart:
    table = standards()["din_rail"]
    code = params.get("profile", "TH35-7.5")
    spec = table.get(code) or table["TH35-7.5"]
    length = float(params.get("length", 200.0))
    slotted = bool(params.get("slotted", True))
    mat = _mat(params, "Acier zingué")
    frame = tf.from_frame((-length / 2.0, 0.0, 0.0), (0.0, 1.0, 0.0), (1.0, 0.0, 0.0))
    body = geo.prism(geo.path_face(din_rail_profile(spec), frame), (length, 0.0, 0.0))
    if slotted:
        sl, sw, pitch = spec["slot_length"], spec["slot_width"], spec["slot_pitch"]
        n = int(math.floor((length / 2.0 - sl / 2.0 - 4.0) / pitch))
        tools = []
        for i in range(-n, n + 1):
            f = geo.path_face(p2.rectangle(sl, sw, sw / 2.0, i * pitch), tf.translation(0.0, 0.0, -0.5))
            tools.append(geo.prism(f, (0.0, 0.0, spec["thickness"] + 1.0)))
        if tools:
            body = geo.safe_cut(body, tools)
    anchors = [
        Anchor("Dos du rail (montage)", (0, 0, 0), (0, 0, -1), (1, 0, 0), "mount"),
        Anchor("Face d'accrochage", (0, 0, spec["height"]), (0, 0, 1), (1, 0, 0), "mount"),
    ]
    return GeneratedPart(
        shape=body,
        name=f"Rail DIN EN 60715 {spec['label']} L={_fmt(length)} mm{' perforé' if slotted else ''} – {mat.name}",
        category="Rail DIN",
        reference=f"{code}-{_fmt(length)}",
        material=mat.name,
        body_color=mat.rgba,
        density=mat.density,
        anchors=anchors,
        standard="EN 60715",
        guide=((0.0, 0.0, spec["height"]), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0), length),
    )


# ------------------------------------------------------------------ goulotte de câblage
WIRE_DUCT_SIZES = ((25, 40), (25, 60), (40, 40), (40, 60), (40, 80), (60, 60), (60, 80), (80, 60), (80, 80), (100, 80),
                   (100, 100))  # largeur × hauteur usuelles (mm)
DUCT_SLOT = 4.0  # fente entre deux doigts du peigne
DUCT_PITCH = 12.0  # pas des fentes


def duct_wall(width: float) -> float:
    return 1.6 if width < 40 else 2.0


def build_wire_duct(params: dict[str, Any]) -> GeneratedPart:
    """Goulotte en U à peigne : longueur en X, largeur en Y, dos sur Z = 0, ouverture (ou couvercle) vers +Z."""
    w = float(params.get("width", 40.0))
    h = float(params.get("height", 60.0))
    length = float(params.get("length", 300.0))
    fingers = bool(params.get("fingers", True))
    cover = bool(params.get("cover", True))
    mat = _mat(params, "Plastique gris")
    e = duct_wall(w)
    if w <= 2 * e + 1 or h <= e + 1 or length <= 1:
        raise geo.GeometryError("goulotte trop petite")
    body = geo.box_centered(length, w, h)
    tools = [geo.box_centered(length + 2.0, w - 2 * e, h, z0=e)]
    if fingers:
        z0 = e + min(12.0, h * 0.3)  # les doigts partent au-dessus du fond
        n = int(math.floor((length - 2 * DUCT_PITCH) / DUCT_PITCH / 2.0))
        for i in range(-n, n + 1):
            tools.append(geo.box_centered(DUCT_SLOT, w + 2.0, h - z0 + 1.0, z0=z0, center=(i * DUCT_PITCH, 0.0)))
    body = geo.safe_cut(body, tools)
    top = h
    if cover:
        lid = geo.box_centered(length, w, 2.0, z0=h)  # même largeur que le corps : deux goulottes se touchent sans chevauchement
        body = geo.make_compound([body, lid])
        top = h + 2.0
    anchors = [
        Anchor("Dos de la goulotte (montage)", (0, 0, 0), (0, 0, -1), (1, 0, 0), "mount"),
        Anchor("Dessus", (0, 0, top), (0, 0, 1), (1, 0, 0), "mount"),
    ]
    size = f"{_fmt(w)}x{_fmt(h)}"
    return GeneratedPart(
        shape=body,
        name=f"Goulotte {size} L={_fmt(length)} mm{' à couvercle' if cover else ''} – {mat.name}",
        category="Goulotte",
        reference=f"GOU-{size}-{_fmt(length)}",
        material=mat.name,
        body_color=mat.rgba,
        density=mat.density,
        anchors=anchors,
    )


GENERATORS = {"fastener": build_fastener, "plate": build_plate, "din_rail": build_din_rail, "wire_duct": build_wire_duct}
