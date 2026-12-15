"""Entités d'un plan 2D, en millimètres : communes au SVG, au DXF et à l'image."""
from __future__ import annotations

import math
from dataclasses import dataclass, field


@dataclass
class Line2D:
    x1: float
    y1: float
    x2: float
    y2: float
    layer: str


@dataclass
class Circle2D:
    cx: float
    cy: float
    r: float
    layer: str


@dataclass
class Arc2D:
    cx: float
    cy: float
    r: float
    a0: float  # degrés, sens trigonométrique
    a1: float
    layer: str


@dataclass
class Poly2D:
    points: list[tuple[float, float]]
    layer: str


@dataclass
class Text2D:
    x: float
    y: float
    text: str
    height: float
    layer: str
    anchor: str = "middle"


@dataclass
class Drawing:
    title: str = ""
    entities: list = field(default_factory=list)

    def bounds(self, annotations: bool = True) -> tuple[float, float, float, float]:
        """Étendue du dessin ; sans ``annotations``, celle des pièces seules (ni croix d'axes, ni cotes)."""
        xs: list[float] = []
        ys: list[float] = []
        for e in self.entities:
            if not annotations and e.layer in ("axes", "cotes"):
                continue
            if isinstance(e, Line2D):
                xs += [e.x1, e.x2]
                ys += [e.y1, e.y2]
            elif isinstance(e, Circle2D):
                xs += [e.cx - e.r, e.cx + e.r]
                ys += [e.cy - e.r, e.cy + e.r]
            elif isinstance(e, Arc2D):  # seulement la portion tracée : un arc rentrant ne déborde pas de la pièce
                sweep = (e.a1 - e.a0) % 360.0
                angles = [e.a0, e.a1] + [q for q in (0.0, 90.0, 180.0, 270.0) if (q - e.a0) % 360.0 < sweep]
                xs += [e.cx + e.r * math.cos(math.radians(a)) for a in angles]
                ys += [e.cy + e.r * math.sin(math.radians(a)) for a in angles]
            elif isinstance(e, Poly2D):
                xs += [p[0] for p in e.points]
                ys += [p[1] for p in e.points]
            elif isinstance(e, Text2D):  # largeur estimée : une cote ne doit pas sortir de la feuille
                w = 0.6 * e.height * len(e.text)
                left = e.x - {"start": 0.0, "middle": 0.5, "end": 1.0}[e.anchor] * w
                xs += [left, left + w]
                ys += [e.y, e.y + e.height]
        if not xs:
            return (0.0, 0.0, 0.0, 0.0)
        return (min(xs), min(ys), max(xs), max(ys))

    def layer(self, name: str) -> list:
        return [e for e in self.entities if e.layer == name]
