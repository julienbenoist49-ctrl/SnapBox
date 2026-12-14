"""Découpes de panneau normalisées : Sub-D, RJ45, USB, trou en D et ventilateurs (sans Qt).

Chaque forme est paramétrique : les cotes proposées sont les valeurs usuelles des constructeurs et restent modifiables.
Origine au centre de la forme, ``x`` vers la droite et ``y`` vers le haut, panneau vu de l'extérieur.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable

from . import profile2d as p2
from .profile2d import Contour

Params = dict[str, float]

#: libellé, valeur minimale de chaque cote réglable
FIELDS: dict[str, tuple[str, float]] = {
    "width": ("Largeur", 0.5),
    "height": ("Hauteur", 0.5),
    "radius": ("Rayon des coins", 0.0),
    "diameter": ("Diamètre", 0.5),
    "flat": ("Cote sur méplat", 0.5),
    "opening": ("Ouverture Ø", 0.5),
    "pitch": ("Entraxe des fixations", 0.0),
    "hole": ("Trous de fixation Ø", 0.0),
}


@dataclass(frozen=True)
class StandardShape:
    key: str
    label: str
    family: str
    params: Params
    build: Callable[[Params], list[Contour]]
    note: str = ""

    def contours(self, values: Params | None = None) -> list[Contour]:
        """Contours pour les cotes ``values`` ; ``ValueError`` si elles sont incompatibles entre elles."""
        return self.build({**self.params, **(values or {})})


def _side_holes(v: Params) -> list[Contour]:
    if v.get("pitch", 0.0) <= 0 or v.get("hole", 0.0) <= 0:
        return []
    return [p2.circle(s * v["pitch"] / 2.0, 0.0, v["hole"]) for s in (-1.0, 1.0)]


def _sub_d(v: Params) -> list[Contour]:
    """Trapèze à flancs inclinés de 10° (MIL-DTL-24308), grand côté en haut, et ses deux fixations."""
    w, h = v["width"] / 2.0, v["height"] / 2.0
    low = w - 2.0 * h * math.tan(math.radians(10.0))
    if low <= 0:
        raise ValueError("largeur insuffisante pour cette hauteur")
    body = p2.polygon([(-low, -h), (low, -h), (w, h), (-w, h)])
    return [p2.fillet_all(body, v["radius"]) if v["radius"] > 0 else body, *_side_holes(v)]


def _rect(v: Params) -> list[Contour]:
    if v["radius"] * 2.0 > min(v["width"], v["height"]) + 1e-9:
        raise ValueError("rayon des coins trop grand pour cette ouverture")
    return [p2.rectangle(v["width"], v["height"], v["radius"]), *_side_holes(v)]


def _d_hole(v: Params) -> list[Contour]:
    r, flat = v["diameter"] / 2.0, v["flat"]
    if not 0.0 < flat < v["diameter"]:
        raise ValueError("la cote sur méplat doit être inférieure au diamètre")
    y = flat - r  # méplat en haut, à ``flat`` mm du point opposé du cercle
    x = math.sqrt(r * r - y * y)
    return [[(x, y, 0.0), (-x, y, p2.bulge_through((-x, y), (x, y), (0.0, -r)))]]


def _fan(v: Params) -> list[Contour]:
    half = v["pitch"] / 2.0
    if math.hypot(half, half) < (v["opening"] + v["hole"]) / 2.0:
        raise ValueError("l'ouverture rejoint les trous de fixation : réduisez son diamètre")
    return [p2.circle(0.0, 0.0, v["opening"])] + [p2.circle(x, y, v["hole"]) for x in (-half, half) for y in (-half, half)]


_CHECK = "Cotes usuelles : à vérifier sur la fiche technique du connecteur."


def _db(n: int, front: float, rear: float, pitch: float) -> list[StandardShape]:
    return [
        StandardShape(f"db{n}_front", f"DB{n} (Sub-D {n}) — montage par l'avant", "Sub-D",
                      {"width": front, "height": 13.03, "radius": 3.35, "pitch": pitch, "hole": 3.1}, _sub_d, _CHECK),
        StandardShape(f"db{n}_rear", f"DB{n} (Sub-D {n}) — montage par l'arrière", "Sub-D",
                      {"width": rear, "height": 11.4, "radius": 2.6, "pitch": pitch, "hole": 3.1}, _sub_d, _CHECK),
    ]


SHAPES: dict[str, StandardShape] = {s.key: s for s in (
    *_db(9, 22.20, 20.47, 24.99),
    *_db(15, 30.53, 28.80, 33.32),
    *_db(25, 44.27, 42.52, 47.04),
    StandardShape("rj45", "RJ45 panneau", "Réseau et USB", {"width": 16.0, "height": 14.0, "radius": 0.5, "pitch": 0.0, "hole": 3.2}, _rect,
                  _CHECK + " Entraxe 0 : sans trous de fixation."),
    StandardShape("usb_b", "USB-B panneau", "Réseau et USB", {"width": 12.5, "height": 11.3, "radius": 0.5, "pitch": 0.0, "hole": 3.2}, _rect,
                  _CHECK + " Entraxe 0 : sans trous de fixation."),
    StandardShape("usb_c", "USB-C panneau", "Réseau et USB", {"width": 9.2, "height": 3.5, "radius": 1.75, "pitch": 0.0, "hole": 3.2}, _rect,
                  _CHECK + " Entraxe 0 : sans trous de fixation."),
    StandardShape("d_hole", "Trou en D (méplat)", "Trou en D", {"diameter": 12.0, "flat": 11.0}, _d_hole,
                  "Cote sur méplat : du méplat au point opposé du cercle."),
    StandardShape("fan40", "Ventilateur 40 × 40", "Ventilateurs", {"opening": 38.0, "pitch": 32.0, "hole": 3.5}, _fan),
    StandardShape("fan60", "Ventilateur 60 × 60", "Ventilateurs", {"opening": 58.0, "pitch": 50.0, "hole": 4.5}, _fan),
    StandardShape("fan80", "Ventilateur 80 × 80", "Ventilateurs", {"opening": 76.0, "pitch": 71.5, "hole": 4.5}, _fan),
)}
