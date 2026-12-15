"""SVG vectoriel à l'échelle 1:1 en millimètres (insertion sans déformation dans Microsoft Visio)."""
from __future__ import annotations

import math
import re
from pathlib import Path
from xml.sax.saxutils import escape

from .drawing import Arc2D, Circle2D, Drawing, Line2D, Poly2D, Text2D

LAYERS = [
    ("aretes_cachees", 'stroke="#6E6E6E" stroke-width="0.18" stroke-dasharray="1.6,1.0" fill="none"'),
    ("contours", 'stroke="#000000" stroke-width="0.35" fill="none" stroke-linecap="round" stroke-linejoin="round"'),
    ("percages", 'stroke="#000000" stroke-width="0.3" fill="none"'),
    ("axes", 'stroke="#C00000" stroke-width="0.13" stroke-dasharray="4,1,1,1" fill="none"'),
    ("cotes", 'stroke="#0050C8" stroke-width="0.18" fill="none"'),
]


def _f(v: float) -> str:
    return f"{v:.4f}".rstrip("0").rstrip(".") if "." in f"{v:.4f}" else f"{v:.4f}"


def _thicker(style: str, pen: float) -> str:
    """Style dont l'épaisseur et les pointillés sont multipliés par ``pen``."""
    def scaled(m: re.Match) -> str:
        return f'{m[1]}="{",".join(_f(float(v) * pen) for v in m[2].split(","))}"'

    return re.sub(r'(stroke-width|stroke-dasharray)="([^"]+)"', scaled, style)


def drawing_to_svg(drawing: Drawing, margin: float = 5.0, grouped: bool = True, pen: float = 1.0) -> str:
    """``grouped`` : un groupe ``<g id=…>`` par nature de trait (formes groupées dans Visio), sinon des tracés isolés.
    ``pen`` : épaisseur des traits (1 = plan à l'échelle 1:1 ; plus pour une image réduite)."""
    x0, y0, x1, y1 = drawing.bounds()
    w = (x1 - x0) + 2 * margin
    h = (y1 - y0) + 2 * margin
    w, h = max(w, 1.0), max(h, 1.0)

    def X(x: float) -> float:
        return x - x0 + margin

    def Y(y: float) -> float:
        return y1 - y + margin  # axe y de la feuille vers le bas

    out = [
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" version="1.1" width="{_f(w)}mm" height="{_f(h)}mm" '
        f'viewBox="0 0 {_f(w)} {_f(h)}">',
        f"<title>{escape(drawing.title or 'SnapBox')}</title>",
        "<desc>Export SnapBox — échelle 1:1, unités en millimètres</desc>",
    ]
    for layer, layer_style in LAYERS:
        if pen != 1.0:
            layer_style = _thicker(layer_style, pen)
        if grouped:
            out.append(f'<g id="{layer}" {layer_style}>')
        style = "" if grouped else f" {layer_style}"
        for e in drawing.layer(layer):
            if isinstance(e, Line2D):
                out.append(f'<line x1="{_f(X(e.x1))}" y1="{_f(Y(e.y1))}" x2="{_f(X(e.x2))}" y2="{_f(Y(e.y2))}"{style}/>')
            elif isinstance(e, Circle2D):
                out.append(f'<circle cx="{_f(X(e.cx))}" cy="{_f(Y(e.cy))}" r="{_f(e.r)}"{style}/>')
            elif isinstance(e, Arc2D):
                a0, a1 = math.radians(e.a0), math.radians(e.a1)
                sweep = (e.a1 - e.a0) % 360.0
                large = 1 if sweep > 180.0 else 0
                sx, sy = X(e.cx + e.r * math.cos(a0)), Y(e.cy + e.r * math.sin(a0))
                ex, ey = X(e.cx + e.r * math.cos(a1)), Y(e.cy + e.r * math.sin(a1))
                out.append(f'<path d="M {_f(sx)} {_f(sy)} A {_f(e.r)} {_f(e.r)} 0 {large} 0 {_f(ex)} {_f(ey)}"{style}/>')
            elif isinstance(e, Poly2D):
                pts = " L ".join(f"{_f(X(px))} {_f(Y(py))}" for px, py in e.points)
                out.append(f'<path d="M {pts}"{style}/>')
            elif isinstance(e, Text2D):
                out.append(
                    f'<text x="{_f(X(e.x))}" y="{_f(Y(e.y))}" font-family="Arial" font-size="{_f(e.height)}" '
                    f'fill="#0050C8" stroke="none" text-anchor="{e.anchor}">{escape(e.text)}</text>'
                )
        if grouped:
            out.append("</g>")
    out.append("</svg>")
    return "\n".join(out)


def export_svg(drawing: Drawing, path: Path | str, margin: float = 5.0, grouped: bool = True) -> Path:
    path = Path(path)
    path.write_text(drawing_to_svg(drawing, margin, grouped), encoding="utf-8")
    return path
