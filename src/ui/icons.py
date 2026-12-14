"""Icônes vectorielles SnapBox (SVG 24×24 dessinés pour l'application, rendus via QtSvg)."""
from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

_S = 'fill="none" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"'
_F = 'fill="{a}" stroke="none"'

ICONS: dict[str, str] = {
    "new": f'<path {_S} d="M6 3h8l4 4v14H6z"/><path {_S} d="M14 3v4h4"/><path {_S} d="M12 11v6M9 14h6"/>',
    "open": f'<path {_S} d="M3 7V5h6l2 2h8v3"/><path {_S} d="M3 7v12h15l3-9H6l-3 9"/>',
    "save": f'<path {_S} d="M5 3h11l3 3v15H5z"/><path {_S} d="M8 3v5h7V3"/><rect {_S} x="8" y="13" width="8" height="6"/>',
    "pack": f'<path {_S} d="M4 8l8-4 8 4v9l-8 4-8-4z"/><path {_S} d="M4 8l8 4 8-4M12 12v9"/><path {_S} d="M8 6l8 4"/>',
    "library": f'<rect {_S} x="3" y="4" width="4" height="16"/><rect {_S} x="8" y="4" width="4" height="16"/><path {_S} d="M14 5l4-1 3 15-4 1z"/>',
    "fastener": f'<path {_S} d="M8 3h8v4H8z"/><path {_S} d="M10 7v13l2 2 2-2V7"/><path {_S} d="M10 10l4 2M10 13l4 2M10 16l4 2"/>',
    "plate": f'<path {_S} d="M3 9l9-4 9 4-9 4z"/><path {_S} d="M3 9v3l9 4 9-4V9"/><circle {_F.format(a="{c}")} cx="8" cy="9" r="1"/><circle {_F.format(a="{c}")} cx="16" cy="9" r="1"/>',
    "din": f'<path {_S} d="M2 9h20M2 15h20"/><path {_S} d="M5 9V7h14v2M5 15v2h14v-2"/><path {_S} d="M7 12h3M14 12h3"/>',
    "magnet": f'<path {_S} d="M6 3v8a6 6 0 0 0 12 0V3"/><path {_S} d="M6 7h4M14 7h4"/><path {_S} d="M10 3v8a2 2 0 0 0 4 0V3"/>',
    "ruler": f'<path {_S} d="M3 16L16 3l5 5L8 21z"/><path {_S} d="M7 12l2 2M10 9l2 2M13 6l2 2"/>',
    "align": f'<path {_S} d="M4 3v18"/><rect {_S} x="7" y="5" width="10" height="5"/><rect {_S} x="7" y="14" width="14" height="5"/>',
    "center": f'<path {_S} d="M12 2v20"/><rect {_S} x="5" y="5" width="14" height="5"/><rect {_S} x="8" y="14" width="8" height="5"/>',
    "distribute": f'<path {_S} d="M3 3v18M21 3v18"/><rect {_S} x="6" y="8" width="3" height="8"/><rect {_S} x="15" y="8" width="3" height="8"/><path {_S} d="M10.5 12h3"/>',
    "mirror": f'<path {_S} stroke-dasharray="2 2" d="M12 2v20"/><path {_S} d="M9 6L3 18h6z"/><path {_S} d="M15 6l6 12h-6z"/>',
    "duplicate": f'<rect {_S} x="8" y="8" width="12" height="12" rx="1"/><path {_S} d="M16 8V4H4v12h4"/>',
    "pattern": f'<rect {_S} x="2" y="9" width="5" height="6"/><rect {_S} x="9.5" y="9" width="5" height="6"/><rect {_S} x="17" y="9" width="5" height="6"/><path {_S} d="M2 20h20"/>',
    "detach": f'<path {_S} d="M9 15l-3 3a3 3 0 0 1-4-4l3-3"/><path {_S} d="M15 9l3-3a3 3 0 0 0-4-4l-3 3"/><path {_S} d="M4 4l3 3M20 20l-3-3M14 20v-3M20 14h-3"/>',
    "explode": f'<rect {_S} x="9" y="9" width="6" height="6"/><path {_S} d="M3 3l4 4M21 3l-4 4M3 21l4-4M21 21l-4-4"/><path {_S} d="M3 3h3M3 3v3M21 3h-3M21 3v3M3 21h3M3 21v-3M21 21h-3M21 21v-3"/>',
    "drill": f'<path {_S} d="M4 5h10l3 3-3 3H4z"/><path {_S} d="M17 8h3"/><path {_S} d="M8 11v4l2 2 2-2v-4"/><path {_S} d="M10 17v4"/>',
    "footprint": f'<rect {_S} x="3" y="5" width="18" height="14" rx="1"/><rect {_S} stroke-dasharray="2 1.6" x="7" y="8" width="10" height="8"/>',
    "measure": f'<path {_S} d="M4 4v16M20 4v16"/><path {_S} d="M4 12h16"/><path {_S} d="M7 9l-3 3 3 3M17 9l3 3-3 3"/>',
    "section": f'<path {_S} d="M4 8l8-4 8 4v8l-8 4-8-4z"/><path {_S} d="M2 13l10-5 10 5" stroke-dasharray="2 2"/>',
    "display": f'<path {_S} d="M4 8l8-4 8 4v8l-8 4-8-4z"/><path {_S} d="M4 8l8 4 8-4M12 12v8"/>',
    "xray": f'<path {_S} stroke-dasharray="2.2 1.8" d="M4 8l8-4 8 4v8l-8 4-8-4z"/><path {_S} d="M4 8l8 4 8-4M12 12v8"/>',
    "colors": f'<path {_S} d="M12 3a9 9 0 1 0 0 18c1.5 0 2-1 2-2 0-1.5-1-2 0-3s3 0 4-1c2-1 3-3 3-5 0-4-4-7-9-7z"/><circle {_F.format(a="{c}")} cx="7.5" cy="11" r="1.3"/><circle {_F.format(a="{c}")} cx="10" cy="7" r="1.3"/><circle {_F.format(a="{c}")} cx="15" cy="7" r="1.3"/>',
    "collision": f'<rect {_S} x="3" y="7" width="10" height="10"/><rect {_S} x="10" y="4" width="10" height="10"/><path {_F.format(a="{c}")} opacity="0.45" d="M10 7h3v7h-3z"/>',
    "export": f'<path {_S} d="M12 3v12"/><path {_S} d="M7 8l5-5 5 5"/><path {_S} d="M4 14v6h16v-6"/>',
    "import": f'<path {_S} d="M12 3v12"/><path {_S} d="M7 10l5 5 5-5"/><path {_S} d="M4 14v6h16v-6"/>',
    "undo": f'<path {_S} d="M9 6L4 11l5 5"/><path {_S} d="M4 11h11a5 5 0 0 1 0 10h-3"/>',
    "redo": f'<path {_S} d="M15 6l5 5-5 5"/><path {_S} d="M20 11H9a5 5 0 0 0 0 10h3"/>',
    "settings": f'<circle {_S} cx="12" cy="12" r="3"/><path {_S} d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M4.9 19.1L7 17M17 7l2.1-2.1"/>',
    "group": f'<rect {_S} stroke-dasharray="2 1.6" x="2" y="2" width="20" height="20" rx="2"/><rect {_S} x="6" y="6" width="5" height="5"/><rect {_S} x="13" y="13" width="5" height="5"/>',
    "ungroup": f'<rect {_S} x="3" y="3" width="8" height="8"/><rect {_S} x="13" y="13" width="8" height="8"/><path {_S} d="M14 4l6 6M20 4l-6 6"/>',
    "delete": f'<path {_S} d="M4 6h16M9 6V3h6v3"/><path {_S} d="M6 6l1 15h10l1-15"/><path {_S} d="M10 10v8M14 10v8"/>',
    "eye": f'<path {_S} d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle {_S} cx="12" cy="12" r="3"/>',
    "eye_off": f'<path {_S} d="M2 12s4-7 10-7c2 0 4 .8 5.5 1.8M22 12s-4 7-10 7c-2 0-4-.8-5.5-1.8"/><path {_S} d="M3 21L21 3"/>',
    "part_lib": f'<path {_S} d="M4 8l8-4 8 4v8l-8 4-8-4z"/><path {_S} d="M4 8l8 4 8-4M12 12v8"/><circle {_F.format(a="#2f80ed")} cx="19" cy="19" r="3.5"/>',
    "part_gen": f'<path {_S} d="M4 8l8-4 8 4v8l-8 4-8-4z"/><path {_S} d="M4 8l8 4 8-4M12 12v8"/><circle {_F.format(a="#27ae60")} cx="19" cy="19" r="3.5"/>',
    "part_imp": f'<path {_S} d="M4 8l8-4 8 4v8l-8 4-8-4z"/><path {_S} d="M4 8l8 4 8-4M12 12v8"/><circle {_F.format(a="#e67e22")} cx="19" cy="19" r="3.5"/>',
    "part_missing": f'<path {_S} d="M4 8l8-4 8 4v8l-8 4-8-4z"/><circle {_F.format(a="#d63031")} cx="19" cy="19" r="3.5"/>',
    "folder": f'<path {_S} d="M3 6h7l2 2h9v11H3z"/>',
    "op_hole": f'<circle {_S} cx="12" cy="12" r="8"/><circle {_S} cx="12" cy="12" r="3"/><path {_S} d="M12 2v4M12 18v4M2 12h4M18 12h4"/>',
    "op_cutout": f'<rect {_S} x="3" y="3" width="18" height="18" rx="1"/><rect {_F.format(a="{c}")} opacity="0.4" x="7" y="7" width="10" height="10"/>',
    "refresh": f'<path {_S} d="M20 11a8 8 0 1 0-2 6"/><path {_S} d="M20 4v7h-7"/>',
    "search": f'<circle {_S} cx="10.5" cy="10.5" r="6.5"/><path {_S} d="M15.5 15.5L21 21"/>',
    "fit": f'<path {_S} d="M3 8V3h5M21 8V3h-5M3 16v5h5M21 16v5h-5"/><rect {_S} x="8" y="8" width="8" height="8"/>',
    "view_iso": f'<path {_S} d="M4 8l8-4 8 4v8l-8 4-8-4z"/><path {_F.format(a="{c}")} opacity="0.35" d="M4 8l8 4 8-4-8-4z"/>',
    "png": f'<rect {_S} x="3" y="4" width="18" height="16" rx="1"/><path {_S} d="M3 16l5-5 4 4 3-3 6 6"/><circle {_S} cx="16" cy="8.5" r="1.5"/>',
    "bom": f'<rect {_S} x="4" y="3" width="16" height="18" rx="1"/><path {_S} d="M8 8h8M8 12h8M8 16h5"/>',
    "mass": f'<path {_S} d="M6 8h12l2 13H4z"/><circle {_S} cx="12" cy="5" r="2"/>',
    "flip": f'<path {_S} d="M12 3v18"/><path {_S} d="M8 7L4 12l4 5M16 7l4 5-4 5"/>',
    "rotate": f'<path {_S} d="M20 12a8 8 0 1 1-3-6.2"/><path {_S} d="M20 3v5h-5"/>',
    "check": f'<path {_S} d="M4 12l5 5L20 6"/>',
    "close": f'<path {_S} d="M5 5l14 14M19 5L5 19"/>',
    "link": f'<path {_S} d="M10 14a4 4 0 0 0 6 0l3-3a4 4 0 0 0-6-6l-1 1"/><path {_S} d="M14 10a4 4 0 0 0-6 0l-3 3a4 4 0 0 0 6 6l1-1"/>',
    "edit": f'<path {_S} d="M4 20h4L20 8l-4-4L4 16z"/><path {_S} d="M14 6l4 4"/>',
    "anchor": f'<circle {_S} cx="12" cy="5" r="2"/><path {_S} d="M12 7v14M5 14a7 7 0 0 0 14 0M8 11h8"/>',
    "keepout": f'<rect {_S} stroke-dasharray="2.5 2" x="3" y="3" width="18" height="18"/><path {_S} d="M7 7l10 10M17 7L7 17"/>',
    "select": f'<path {_S} d="M5 3l14 8-6 2-3 6z"/>',
    "camera": f'<path {_S} d="M3 7h4l2-3h6l2 3h4v12H3z"/><circle {_S} cx="12" cy="13" r="4"/>',
    "palette": f'<circle {_S} cx="12" cy="12" r="9"/><circle {_F.format(a="#c0392b")} cx="8" cy="9" r="1.6"/><circle {_F.format(a="#27ae60")} cx="12" cy="7" r="1.6"/><circle {_F.format(a="#2980b9")} cx="16" cy="9" r="1.6"/><circle {_F.format(a="#f1c40f")} cx="16" cy="14" r="1.6"/>',
    "info": f'<circle {_S} cx="12" cy="12" r="9"/><path {_S} d="M12 11v6M12 7.5v.5"/>',
    "warning": f'<path {_S} d="M12 3l10 18H2z"/><path {_S} d="M12 10v5M12 18v.5"/>',
    "menu": f'<path {_S} d="M4 6h16M4 12h16M4 18h16"/>',
    "back": f'<path {_S.replace("1.7", "2.3")} d="M10 5l-7 7 7 7"/><path {_S.replace("1.7", "2.3")} d="M3 12h18"/>',
    "move": f'<path {_S} d="M12 2v20M2 12h20"/><path {_S} d="M9.5 4.5L12 2l2.5 2.5M9.5 19.5L12 22l2.5-2.5M4.5 9.5L2 12l2.5 2.5M19.5 9.5L22 12l-2.5 2.5"/>',
    "coaxial": f'<path {_S} stroke-dasharray="4 1.6 1.2 1.6" d="M1 12h22"/><ellipse {_S} cx="6.5" cy="12" rx="2.6" ry="5"/><ellipse {_S} cx="17.5" cy="12" rx="2.6" ry="5"/>',
    "coplanar": f'<path {_S} stroke-dasharray="3 2" d="M2 6h20"/><rect {_S} x="4" y="6" width="6.5" height="13"/><rect {_S} x="13.5" y="6" width="6.5" height="8"/>',
    "export2d": f'<path {_S} d="M4 3h10l5 5v13H4z"/><path {_S} d="M14 3v5h5"/><rect {_S} x="7" y="11" width="9" height="6"/><circle {_F.format(a="{c}")} cx="11.5" cy="14" r="1.3"/>',
    "shape_hole": f'<circle {_S} cx="12" cy="12" r="7.5"/><path {_S.replace("1.7", "1")} d="M12 2v20M2 12h20"/>',
    "shape_rect": f'<rect {_S} x="3" y="6" width="18" height="12" rx="1"/>',
    "shape_slot": f'<rect {_S} x="2" y="7.5" width="20" height="9" rx="4.5"/>',
    "shape_polygon": f'<path {_S} d="M12 3l7.8 4.5v9L12 21l-7.8-4.5v-9z"/>',
    "shape_notch": f'<path {_S} d="M4 4h8v7h8v9H4z"/>',
    "view_front": f'<path {_S} d="M4 8l4-4h12v12l-4 4H4z"/><path {_S} d="M16 8l4-4M16 8v12"/><rect {_F.format(a="{c}")} opacity="0.4" x="4" y="8" width="12" height="12"/>',
    "view_back": f'<path {_S} stroke-dasharray="2 1.8" d="M4 8h12v12M16 8l4-4"/><path {_S} d="M4 8l4-4h12v12l-4 4H4z"/><rect {_F.format(a="{c}")} opacity="0.4" x="8" y="4" width="12" height="12"/>',
    "view_top": f'<path {_S} d="M4 8l4-4h12v12l-4 4H4z"/><path {_S} d="M16 8l4-4M16 8v12M4 8h12"/><path {_F.format(a="{c}")} opacity="0.4" d="M4 8l4-4h12l-4 4z"/>',
    "view_bottom": f'<path {_S} d="M4 8l4-4h12v12l-4 4H4z"/><path {_S} stroke-dasharray="2 1.8" d="M8 4v12h12M8 16l-4 4"/><path {_F.format(a="{c}")} opacity="0.4" d="M4 20l4-4h12l-4 4z"/>',
    "view_right": f'<path {_S} d="M4 8l4-4h12v12l-4 4H4z"/><path {_S} d="M16 8l4-4M16 8v12M4 8h12"/><path {_F.format(a="{c}")} opacity="0.4" d="M16 8l4-4v12l-4 4z"/>',
    "view_left": f'<path {_S} d="M4 8l4-4h12v12l-4 4H4z"/><path {_S} stroke-dasharray="2 1.8" d="M8 4v12h12M8 16l-4 4"/><path {_F.format(a="{c}")} opacity="0.4" d="M4 8l4-4v12l-4 4z"/>',
}


def svg_source(name: str, color: str = "#2d3748") -> str:
    body = ICONS.get(name, ICONS["info"]).replace("{c}", color)
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="24" height="24">{body}</svg>'


@lru_cache(maxsize=512)
def icon(name: str, color: str = "#2d3748", disabled_color: str = "#a0aec0") -> QIcon:
    ic = QIcon()
    for col, mode in ((color, QIcon.Normal), (disabled_color, QIcon.Disabled), ("#1a56db", QIcon.Active)):
        renderer = QSvgRenderer(QByteArray(svg_source(name, col).encode("utf-8")))
        for size in (16, 20, 24, 32, 48):
            pm = QPixmap(size, size)
            pm.fill(Qt.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.Antialiasing)
            renderer.render(p, QRectF(0, 0, size, size))
            p.end()
            ic.addPixmap(pm, mode)
    return ic


def app_icon() -> QIcon:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        '<rect x="2" y="2" width="60" height="60" rx="12" fill="#1f3b70"/>'
        '<path d="M14 24l18-9 18 9v18l-18 9-18-9z" fill="#3d7be0" stroke="#e8f0ff" stroke-width="2.5" stroke-linejoin="round"/>'
        '<path d="M14 24l18 9 18-9M32 33v18" fill="none" stroke="#e8f0ff" stroke-width="2.5" stroke-linejoin="round"/>'
        '<circle cx="32" cy="33" r="4" fill="#ffb020"/></svg>'
    )
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    ic = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        renderer.render(p, QRectF(0, 0, size, size))
        p.end()
        ic.addPixmap(pm)
    return ic


def app_icon_svg() -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        '<rect x="2" y="2" width="60" height="60" rx="12" fill="#1f3b70"/>'
        '<path d="M14 24l18-9 18 9v18l-18 9-18-9z" fill="#3d7be0" stroke="#e8f0ff" stroke-width="2.5" stroke-linejoin="round"/>'
        '<path d="M14 24l18 9 18-9M32 33v18" fill="none" stroke="#e8f0ff" stroke-width="2.5" stroke-linejoin="round"/>'
        '<circle cx="32" cy="33" r="4" fill="#ffb020"/></svg>'
    )
