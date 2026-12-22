"""Icônes vectorielles SnapBox (SVG 24×24 dessinés pour l'application, rendus via QtSvg).

Chaque icône est dessinée avec quatre jetons de couleur : ``{c}`` trait, ``{f}`` aplat, ``{l}`` aplat clair, ``{g}`` gris
d'appoint. La famille de l'icône (:data:`FAMILIES`) choisit la palette : on reconnaît le métier à la couleur, dans les
barres d'outils comme dans l'arborescence.
"""
from __future__ import annotations

import re
from functools import lru_cache

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

#: famille -> (trait, aplat, aplat clair)
PALETTES: dict[str, tuple[str, str, str]] = {
    "part": ("#1f4e79", "#4f8fc4", "#cfe1f1"),  # bleu acier : pièces et platines
    "magnet": ("#8a5f00", "#f2b413", "#fdebb8"),  # or : aimants, ancres, connecteurs
    "group": ("#12603c", "#2faa6b", "#caecd9"),  # vert émeraude : groupes et sous-assemblages
    "fastener": ("#8a420e", "#e07f35", "#f9dcc3"),  # cuivre : visserie
    "machining": ("#97241f", "#e4574c", "#fbd5d1"),  # corail : usinage
    "measure": ("#0a6074", "#14a6c2", "#c6edf4"),  # cyan : cotes et mesures
    "neutral": ("#334155", "#8291a7", "#e3e9f1"),  # ardoise : fichiers, vues, réglages
}
GREY = "#7b8798"
DISABLED = ("#a9b4c4", "#cdd5e0", "#eef1f5")

_S = 'fill="none" stroke="{c}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"'
_L = 'fill="{l}" stroke="{c}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"'
_M = 'fill="{f}" stroke="{c}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"'
_F = 'fill="{f}" stroke="none"'
_C = 'fill="{c}" stroke="none"'
_T = 'fill="none" stroke="{c}" stroke-width="1" stroke-linecap="round"'
_G = 'fill="none" stroke="{g}" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"'
_B = 'fill="none" stroke="{c}" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"'

_CUBE = f'<path {_L} d="M4 8l8-4 8 4v8l-8 4-8-4z"/><path {_F} d="M12 12l8-4v8l-8 4z"/><path {_S} d="M4 8l8 4 8-4M12 12v8M4 8l8-4 8 4v8l-8 4-8-4z"/>'


def _badge(color: str) -> str:
    return f'<circle fill="{color}" stroke="#ffffff" stroke-width="1.2" cx="18.6" cy="18.6" r="4"/>'


_VIEW = f'<path {_L} d="M4 8l4-4h12v12l-4 4H4z"/>'

#: nom -> (famille, dessin)
_DRAWINGS: dict[str, tuple[str, str]] = {
    # ------------------------------------------------------------ fichier et projet
    "new": ("neutral", f'<path {_L} d="M6 3h8l4 4v14H6z"/><path {_S} d="M14 3v4h4"/><path fill="none" stroke="#2faa6b" stroke-width="2.2" stroke-linecap="round" d="M12 11v6M9 14h6"/>'),
    "open": ("magnet", f'<path {_M} d="M3 8V5h6l2 2h8v3"/><path {_L} d="M3 19l3-9h16l-3 9z"/>'),
    "save": ("part", f'<path {_M} d="M4 4h13l3 3v13H4z"/><rect fill="#ffffff" stroke="{{c}}" stroke-width="1.3" x="8" y="4.6" width="7" height="5"/><rect fill="#ffffff" stroke="{{c}}" stroke-width="1.3" x="7" y="13" width="10" height="7"/>'),
    "pack": ("magnet", f'<path {_L} d="M4 8l8-4 8 4v9l-8 4-8-4z"/><path {_F} d="M12 12l8-4v9l-8 4z"/><path {_S} d="M4 8l8 4 8-4M12 12v9M8 6l8 4M4 8l8-4 8 4v9l-8 4-8-4z"/>'),
    "import": ("part", f'<path {_L} d="M4 13v7h16v-7"/><path {_B} d="M12 3v11M7.5 10l4.5 4.5 4.5-4.5"/>'),
    "export": ("group", f'<path {_L} d="M4 13v7h16v-7"/><path {_B} d="M12 15V4M7.5 8.5L12 4l4.5 4.5"/>'),
    "export2d": ("measure", f'<path {_L} d="M4 3h10l5 5v13H4z"/><path {_S} d="M14 3v5h5"/><rect {_S} x="7" y="11" width="9" height="6"/><circle {_F} cx="11.5" cy="14" r="1.6"/>'),
    "png": ("part", f'<rect {_L} x="3" y="4" width="18" height="16" rx="1.5"/><path fill="#2faa6b" stroke="none" d="M4 19v-3l5-5 4 4 2.5-2.5L20 17v2z"/><circle fill="#f2b413" stroke="none" cx="16" cy="8.5" r="1.9"/>'),
    "bom": ("neutral", f'<rect {_L} x="4" y="3" width="16" height="18" rx="1.5"/><path {_S} d="M11 8h6M11 12h6M11 16h6"/><circle fill="#4f8fc4" stroke="none" cx="7.8" cy="8" r="1.2"/><circle fill="#e07f35" stroke="none" cx="7.8" cy="12" r="1.2"/><circle fill="#2faa6b" stroke="none" cx="7.8" cy="16" r="1.2"/>'),
    "undo": ("part", f'<path {_B} d="M9 5L4 10l5 5M4.5 10H15a5 5 0 0 1 0 10h-3"/>'),
    "redo": ("part", f'<path {_B} d="M15 5l5 5-5 5M19.5 10H9a5 5 0 0 0 0 10h3"/>'),
    "settings": ("neutral", f'<path {_L} d="M10.3 3h3.4l.6 2.6 1.8.8 2.3-1.4 2.4 2.4-1.4 2.3.8 1.8 2.6.6v3.4l-2.6.6-.8 1.8"/><path {_L} d="M10.3 3l-.6 2.6-1.8.8L5.6 5 3.2 7.4l1.4 2.3-.8 1.8L2 12v3.5l1.8.4.8 1.8L3.2 20l2.4 1.6 2.3-1.4 1.8.8.6 1.8h3.4l.6-1.8 1.8-.8 2.3 1.4L21 19l-1.6-1.3"/><circle {_M} cx="12" cy="12.8" r="3.4"/>'),
    # ------------------------------------------------------------ bibliothèque et générateurs
    "library": ("part", f'<rect {_M} x="3" y="4" width="4.4" height="16" rx=".6"/><rect fill="#2faa6b" stroke="{{c}}" stroke-width="1.6" x="8.4" y="4" width="4.4" height="16" rx=".6"/><path fill="#f2b413" stroke="{{c}}" stroke-width="1.6" stroke-linejoin="round" d="M14.2 5.4l4-1 3.2 15-4 1z"/>'),
    "fastener": ("fastener", f'<path {_M} d="M7 3h10v4.5H7z"/><path {_L} d="M9.6 7.5h4.8V19L12 21.5 9.6 19z"/><path {_S} d="M9.6 10.5l4.8 2M9.6 13.5l4.8 2M9.6 16.5l4.8 2"/>'),
    "plate": ("part", f'<path {_L} d="M3 9l9-4 9 4-9 4z"/><path {_M} d="M3 9v3.4l9 4 9-4V9l-9 4z"/><circle {_C} cx="7.6" cy="9" r="1.1"/><circle {_C} cx="16.4" cy="9" r="1.1"/>'),
    "din": ("part", f'<path {_M} d="M2 7h5.4v7.4h9.2V7H22v2.4h-3v7.4H5V9.4H2z"/><path {_T} d="M9.5 19.5h5"/>'),
    "duct": ("part", f'<path {_L} d="M3 6h3v12h12V6h3v15H3z"/><path {_S} d="M6 9h-3M6 12h-3M6 15h-3M21 9h-3M21 12h-3M21 15h-3"/><path {_M} d="M2.4 4h19.2v2H2.4z"/>'),
    "panel_layout": ("part", f'<rect {_L} x="3" y="3" width="18" height="18" rx="1"/><path {_M} d="M5.4 7.2h13.2v2.4H5.4zM5.4 14.4h13.2v2.4H5.4z"/><path {_G} d="M5.4 11.9h13.2M5.4 19.1h13.2"/>'),
    "bom_layout": ("magnet", f'<rect {_L} x="2.6" y="3" width="9" height="12" rx="1"/><path {_S} d="M5 6.6h4.2M5 9.3h4.2M5 12h4.2"/><path {_M} d="M9 17.2h12.4v2.6H9z"/><rect fill="#4f8fc4" stroke="{{c}}" stroke-width="1.3" x="13.6" y="11.6" width="3.2" height="5.6"/><rect fill="#2faa6b" stroke="{{c}}" stroke-width="1.3" x="17.4" y="11.6" width="3.2" height="5.6"/><path {_B} d="M12.4 8.4h4.4l-1.6-1.6M16.8 8.4l-1.6 1.6"/>'),
    # ------------------------------------------------------------ assemblage et aimantation
    "select": ("neutral", f'<path {_L} d="M5 3l14 8-6 2-3 6z"/>'),
    "back": ("fastener", f'<path {_B} d="M10 5l-7 7 7 7M3.5 12H21"/>'),
    "move": ("part", f'<path {_S} d="M12 3v18M3 12h18"/><path {_M} d="M12 1.8l2.8 3.6H9.2zM12 22.2l2.8-3.6H9.2zM1.8 12l3.6-2.8v5.6zM22.2 12l-3.6-2.8v5.6z"/>'),
    "magnet": ("magnet", f'<path {_M} d="M5 4h5v8a2 2 0 0 0 4 0V4h5v8a7 7 0 0 1-14 0z"/><path fill="#ffffff" stroke="{{c}}" stroke-width="1.6" d="M5 4h5v3.6H5zM14 4h5v3.6h-5z"/>'),
    "anchor": ("magnet", f'<circle {_M} cx="12" cy="5" r="2.4"/><path {_S} d="M12 7.5V21M5 14a7 7 0 0 0 14 0M8 11h8"/>'),
    "link": ("magnet", f'<path {_S} d="M10 14a4 4 0 0 0 6 0l3-3a4 4 0 0 0-6-6l-1 1M14 10a4 4 0 0 0-6 0l-3 3a4 4 0 0 0 6 6l1-1"/>'),
    "snap_slide": ("magnet", f'<path {_G} d="M2 20h20M2 17.4h20"/><rect {_M} x="2.6" y="5" width="7.4" height="11" rx="1"/><rect {_L} x="11.6" y="5" width="7.4" height="11" rx="1"/><path fill="none" stroke="#2faa6b" stroke-width="2.2" stroke-linecap="round" d="M10.8 3.6v13.8"/><path {_S} d="M22 8.2l-2.2 2.3 2.2 2.3"/>'),
    "lock": ("magnet", f'<path {_B} d="M8 11V7.6a4 4 0 0 1 8 0V11"/><rect {_M} x="4.6" y="11" width="14.8" height="10.2" rx="1.6"/><path fill="#ffffff" stroke="none" d="M12 13.8a1.7 1.7 0 0 1 .9 3.1v1.9h-1.8v-1.9a1.7 1.7 0 0 1 .9-3.1z"/>'),
    "unlock": ("magnet", f'<path {_B} d="M8 11V7.6a4 4 0 0 1 7.7-1.6"/><rect {_L} x="4.6" y="11" width="14.8" height="10.2" rx="1.6"/><path {_C} d="M12 13.8a1.7 1.7 0 0 1 .9 3.1v1.9h-1.8v-1.9a1.7 1.7 0 0 1 .9-3.1z"/>'),
    "rot_ccw": ("magnet", f'<path {_B} d="M4 12a8 8 0 1 0 3-6.2M4 3v5h5"/><path {_T} d="M12 9v6M9 12h6"/>'),
    "rot_cw": ("magnet", f'<path {_B} d="M20 12a8 8 0 1 1-3-6.2M20 3v5h-5"/><path {_T} d="M9 12h6"/>'),
    "copy": ("neutral", f'<rect {_L} x="8" y="8" width="12" height="13" rx="1.4"/><path {_S} d="M16 8V4.6A1.6 1.6 0 0 0 14.4 3H5.6A1.6 1.6 0 0 0 4 4.6v10.8A1.6 1.6 0 0 0 5.6 17H8"/>'),
    "detach": ("magnet", f'<path {_S} d="M9 15l-3 3a3 3 0 0 1-4-4l3-3M15 9l3-3a3 3 0 0 0-4-4l-3 3"/><path fill="none" stroke="#e4574c" stroke-width="2" stroke-linecap="round" d="M4 4l3 3M20 20l-3-3M14 20v-3M20 14h-3"/>'),
    "duplicate": ("part", f'<path {_L} d="M4 4h12v12H4z"/><path {_M} d="M8 8h12v12H8z"/>'),
    "pattern": ("part", f'<rect {_M} x="2" y="8" width="5" height="7"/><rect {_L} x="9.5" y="8" width="5" height="7"/><rect {_L} x="17" y="8" width="5" height="7"/><path {_G} d="M4.5 19h15M16.5 17l3 2-3 2"/>'),
    "group": ("group", f'<rect {_S} stroke-dasharray="2.4 2" x="2" y="2" width="20" height="20" rx="2.5"/><rect {_M} x="5.5" y="5.5" width="6.5" height="6.5" rx=".8"/><rect {_L} x="12" y="12" width="6.5" height="6.5" rx=".8"/>'),
    "ungroup": ("group", f'<rect {_M} x="2.5" y="2.5" width="8" height="8" rx=".8"/><rect {_L} x="13.5" y="13.5" width="8" height="8" rx=".8"/><path {_G} d="M14 10l6-6M16 4h4v4M10 14l-6 6M4 16v4h4"/>'),
    "explode": ("group", f'<rect {_M} x="9" y="9" width="6" height="6"/><path {_S} d="M3 3l4.5 4.5M21 3l-4.5 4.5M3 21l4.5-4.5M21 21l-4.5-4.5"/><path {_S} d="M3 6.5V3h3.5M17.5 3H21v3.5M3 17.5V21h3.5M17.5 21H21v-3.5"/>'),
    # ------------------------------------------------------------ alignement direct
    "align": ("part", f'<path {_G} d="M4 3v18"/><rect {_M} x="7" y="5" width="10" height="5"/><rect {_L} x="7" y="14" width="14" height="5"/>'),
    "coaxial": ("magnet", f'<rect fill="#cfe1f1" stroke="#1f4e79" stroke-width="1.5" x="2.5" y="4" width="7" height="16" rx="1"/><rect fill="#4f8fc4" stroke="#1f4e79" stroke-width="1.5" x="14.5" y="4" width="7" height="16" rx="1"/><circle fill="#ffffff" stroke="#1f4e79" stroke-width="1.3" cx="6" cy="12" r="2.3"/><circle fill="#ffffff" stroke="#1f4e79" stroke-width="1.3" cx="18" cy="12" r="2.3"/><path fill="none" stroke="#e08e00" stroke-width="1.8" stroke-dasharray="3.4 1.8" d="M1 12h22"/>'),
    "coplanar": ("magnet", f'<rect fill="#cfe1f1" stroke="#1f4e79" stroke-width="1.5" x="3.5" y="6.5" width="7" height="13.5"/><rect fill="#4f8fc4" stroke="#1f4e79" stroke-width="1.5" x="13.5" y="6.5" width="7" height="8.5"/><path fill="none" stroke="#e08e00" stroke-width="2" stroke-dasharray="3.4 1.8" d="M1 6h22"/>'),
    "center_x": ("part", f'<rect {_L} x="2.5" y="4" width="19" height="16" rx="1"/><rect {_M} x="8.5" y="8.5" width="7" height="7"/><path {_G} d="M8 12H3.5M5 10.4L3.4 12 5 13.6M16 12h4.5M19 10.4l1.6 1.6-1.6 1.6"/>'),
    "center_y": ("part", f'<rect {_L} x="4" y="2.5" width="16" height="19" rx="1"/><rect {_M} x="8.5" y="8.5" width="7" height="7"/><path {_G} d="M12 8V3.5M10.4 5L12 3.4 13.6 5M12 16v4.5M10.4 19l1.6 1.6 1.6-1.6"/>'),
    "center_z": ("part", f'<path {_L} d="M3 8.5L8.5 3H21v12.5L15.5 21H3z"/><path {_L} d="M3 8.5h12.5V21M15.5 8.5L21 3"/><rect {_M} x="7" y="12" width="5" height="5"/><path {_G} d="M7 12L3.6 15.4M4.2 13.2l-.6 2.2 2.2-.6M12 12l3.2-3.2M13 9.1l2.2-.3-.3 2.2"/>'),
    "center": ("part", f'<path {_G} d="M12 2v20"/><rect {_M} x="5" y="5" width="14" height="5"/><rect {_L} x="8" y="14" width="8" height="5"/>'),
    "distribute": ("part", f'<path {_G} d="M2.5 3v18M21.5 3v18"/><rect {_M} x="4.8" y="7.5" width="3.4" height="9"/><rect {_L} x="10.3" y="7.5" width="3.4" height="9"/><rect {_M} x="15.8" y="7.5" width="3.4" height="9"/>'),
    "mirror": ("part", f'<path {_G} stroke-dasharray="2.4 2" d="M12 2v20"/><path {_M} d="M9.4 6L3 18h6.4z"/><path {_L} d="M14.6 6L21 18h-6.4z"/>'),
    "align_min": ("part", f'<path {_B} d="M3.5 3v18"/><rect {_M} x="6.5" y="5" width="9" height="5"/><rect {_L} x="6.5" y="14" width="14" height="5"/>'),
    "align_max": ("part", f'<path {_B} d="M20.5 3v18"/><rect {_M} x="8.5" y="5" width="9" height="5"/><rect {_L} x="3.5" y="14" width="14" height="5"/>'),
    # ------------------------------------------------------------ usinage
    "drill": ("machining", f'<path {_M} d="M3 4.5h11l4 3.5-4 3.5H3z"/><path {_S} d="M18 8h3.4"/><path {_L} d="M6.5 11.5h5V16L9 18.5 6.5 16z"/><path {_B} d="M9 18.5v3"/>'),
    "footprint": ("machining", f'<rect fill="#cfe1f1" stroke="#1f4e79" stroke-width="1.5" x="2.5" y="4" width="19" height="16" rx="1"/><path {_M} d="M7 8h10v5l-2.5 3h-5L7 13z"/>'),
    "shape_editor": ("machining", f'<path {_L} d="M4 17L6.5 6l11-2 3 8.5-7 7z"/><circle {_M} cx="4" cy="17" r="1.9"/><circle {_M} cx="6.5" cy="6" r="1.9"/><circle {_M} cx="17.5" cy="4.4" r="1.9"/><circle {_M} cx="20" cy="12.5" r="1.9"/><circle {_M} cx="13.5" cy="19.3" r="1.9"/>'),
    "op_hole": ("machining", f'<circle {_L} cx="12" cy="12" r="8"/><circle {_M} cx="12" cy="12" r="3.4"/><path {_T} d="M12 1.5v5M12 17.5v5M1.5 12h5M17.5 12h5"/>'),
    "op_cutout": ("machining", f'<rect {_L} x="3" y="3" width="18" height="18" rx="1"/><rect {_M} x="7" y="7" width="10" height="10"/>'),
    "shape_hole": ("machining", f'<circle {_L} cx="12" cy="12" r="7.5"/><path {_T} d="M12 2v20M2 12h20"/>'),
    "shape_rect": ("machining", f'<rect {_L} x="3" y="6" width="18" height="12" rx="1.5"/>'),
    "shape_slot": ("machining", f'<rect {_L} x="2" y="7.5" width="20" height="9" rx="4.5"/>'),
    "shape_polygon": ("machining", f'<path {_L} d="M12 3l7.8 4.5v9L12 21l-7.8-4.5v-9z"/>'),
    "shape_notch": ("machining", f'<path {_L} d="M4 4h8v7h8v9H4z"/>'),
    "shape_profile": ("machining", f'<path {_L} d="M3 8.5C3 6 4.5 5 6.5 5h11C19.5 5 21 6 21 8.5L19.4 17c-.3 1.4-1.2 2-2.6 2H7.2c-1.4 0-2.3-.6-2.6-2z"/><circle {_M} cx="12" cy="12" r="2.6"/>'),
    "ref_center": ("measure", f'<rect {_L} x="9" y="7" width="13" height="10"/><path {_G} d="M2 3v18"/><path {_S} d="M2.5 12h13M5 9.8L2.6 12 5 14.2"/><circle {_M} cx="15.5" cy="12" r="1.9"/>'),
    "ref_border": ("measure", f'<rect {_L} x="11" y="7" width="11" height="10"/><path {_G} d="M2 3v18"/><path {_S} d="M2.5 12H11M5 9.8L2.6 12 5 14.2M8.6 9.8L11 12l-2.4 2.2"/><path {_B} d="M11 7v10"/>'),
    # ------------------------------------------------------------ cotes et mesures
    "ruler": ("measure", f'<path {_M} d="M2.5 16.5L16.5 2.5l5 5-14 14z"/><path fill="none" stroke="#ffffff" stroke-width="1.5" stroke-linecap="round" d="M7 13l2.2 2.2M10 10l2.2 2.2M13 7l2.2 2.2"/>'),
    "measure": ("measure", f'<path {_M} d="M3 4h18v4H10v9l-3 3v-12H3z"/><path {_L} d="M13 8h4v6l-4 3.4z"/><path {_T} d="M13 4v2M16 4v2M19 4v2M10 4v2"/>'),
    "mass": ("measure", f'<path {_M} d="M6 9h12l2.4 12H3.6z"/><circle {_L} cx="12" cy="5.6" r="2.6"/>'),
    "collision": ("machining", f'<rect fill="#cfe1f1" stroke="#1f4e79" stroke-width="1.5" x="2.5" y="8" width="11" height="11"/><rect fill="#cfe1f1" stroke="#1f4e79" stroke-width="1.5" x="10" y="4" width="11" height="11"/><path {_M} d="M10 8h3.5v7H10z"/>'),
    # ------------------------------------------------------------ affichage et coupe
    "section": ("measure", f'<path fill="#cfe1f1" stroke="#1f4e79" stroke-width="1.5" stroke-linejoin="round" d="M4 8l8-4 8 4v8l-8 4-8-4z"/><path {_M} opacity=".85" d="M2 14.5l12-9 8 4-12 9z"/>'),
    "display": ("part", _CUBE),
    "wireframe": ("part", f'<path {_S} d="M4 8l8-4 8 4v8l-8 4-8-4zM4 8l8 4 8-4M12 12v8"/><path {_T} stroke-dasharray="2 1.6" d="M4 16l8-4 8 4M12 4v8"/>'),
    "xray": ("measure", f'<path {_L} fill-opacity=".5" stroke-dasharray="2.4 1.8" d="M4 8l8-4 8 4v8l-8 4-8-4z"/><circle {_M} cx="12" cy="12" r="3"/>'),
    "colors": ("neutral", f'<path {_L} d="M12 3a9 9 0 1 0 0 18c1.5 0 2-1 2-2 0-1.5-1-2 0-3s3 0 4-1c2-1 3-3 3-5 0-4-4-7-9-7z"/><circle fill="#e4574c" stroke="none" cx="7.2" cy="11.4" r="1.7"/><circle fill="#f2b413" stroke="none" cx="10" cy="7" r="1.7"/><circle fill="#4f8fc4" stroke="none" cx="15" cy="7" r="1.7"/><circle fill="#2faa6b" stroke="none" cx="8.6" cy="15.8" r="1.7"/>'),
    "palette": ("neutral", f'<circle {_L} cx="12" cy="12" r="9"/><circle fill="#e4574c" stroke="none" cx="8" cy="9" r="1.8"/><circle fill="#2faa6b" stroke="none" cx="12" cy="7" r="1.8"/><circle fill="#4f8fc4" stroke="none" cx="16" cy="9" r="1.8"/><circle fill="#f2b413" stroke="none" cx="16" cy="14" r="1.8"/>'),
    "fit": ("neutral", f'<path {_B} d="M3 8V3h5M21 8V3h-5M3 16v5h5M21 16v5h-5"/><rect fill="#4f8fc4" stroke="#1f4e79" stroke-width="1.4" x="8" y="8" width="8" height="8"/>'),
    "eye": ("neutral", f'<path {_L} d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle fill="#4f8fc4" stroke="{{c}}" stroke-width="1.5" cx="12" cy="12" r="3"/>'),
    "eye_off": ("neutral", f'<path {_S} d="M2 12s4-7 10-7c2 0 4 .8 5.5 1.8M22 12s-4 7-10 7c-2 0-4-.8-5.5-1.8"/><path fill="none" stroke="#e4574c" stroke-width="2" stroke-linecap="round" d="M3 21L21 3"/>'),
    "camera": ("neutral", f'<path {_L} d="M3 7h4l2-3h6l2 3h4v12H3z"/><circle fill="#4f8fc4" stroke="{{c}}" stroke-width="1.5" cx="12" cy="13" r="3.8"/>'),
    "keepout": ("machining", f'<rect {_L} stroke-dasharray="2.6 2" x="3" y="3" width="18" height="18"/><path {_S} d="M7.5 7.5l9 9M16.5 7.5l-9 9"/>'),
    "view_iso": ("part", _CUBE),
    "view_front": ("part", f'{_VIEW}<path {_S} d="M16 8l4-4M16 8v12"/><path {_M} d="M4 8h12v12H4z"/>'),
    "view_back": ("part", f'{_VIEW}<path {_M} opacity=".75" d="M8 4h12v12H8z"/><path {_S} stroke-dasharray="2 1.8" d="M4 8h12v12M16 8l4-4"/>'),
    "view_top": ("part", f'{_VIEW}<path {_M} d="M4 8l4-4h12l-4 4z"/><path {_S} d="M16 8v12"/>'),
    "view_bottom": ("part", f'{_VIEW}<path {_M} d="M4 20l4-4h12l-4 4z"/><path {_S} stroke-dasharray="2 1.8" d="M8 4v12"/>'),
    "view_right": ("part", f'{_VIEW}<path {_M} d="M16 8l4-4v12l-4 4z"/><path {_S} d="M4 8h12"/>'),
    "view_left": ("part", f'{_VIEW}<path {_M} d="M4 8l4-4v12l-4 4z"/><path {_S} stroke-dasharray="2 1.8" d="M8 16h12"/>'),
    # ------------------------------------------------------------ arborescence
    "part_lib": ("part", _CUBE + _badge("#1a56db")),
    "part_gen": ("part", _CUBE + _badge("#2faa6b")),
    "part_imp": ("part", _CUBE + _badge("#7c3aed")),
    "part_missing": ("neutral", f'<path {_S} stroke-dasharray="2.4 2" d="M4 8l8-4 8 4v8l-8 4-8-4z"/>' + _badge("#d63031")),
    "body_assembly": ("group", f'<path {_L} d="M3 7.5l5-2.5 5 2.5v5L8 15l-5-2.5z"/><path {_M} d="M11 13.5l5-2.5 5 2.5v5L16 21l-5-2.5z"/>'),
    "body_part": ("part", f'<path {_L} d="M5 9l7-3.5L19 9v7l-7 3.5L5 16z"/><path {_S} d="M5 9l7 3.5L19 9M12 12.5v7"/>'),
    "body_solid": ("part", f'<path {_M} d="M6.5 9.5L12 6.8l5.5 2.7v5.6L12 17.8l-5.5-2.7z"/>'),
    "body_surface": ("part", f'<path {_L} stroke-dasharray="2.4 1.6" d="M3 15c4-8 7 2 11-5 2-3 4-3 7-2l-3 8c-4-1-5 3-8 3-3 0-4-3-7-4z"/>'),
    "folder": ("fastener", f'<path {_M} d="M3 6h7l2 2h9v11H3z"/><path {_L} d="M3 10.5h18V19H3z"/>'),
    # ------------------------------------------------------------ actions courantes
    "delete": ("machining", f'<path {_L} d="M6 7l1 14h10l1-14z"/><path {_S} d="M4 7h16M9 7V3.5h6V7M10 11v7M14 11v7"/>'),
    "edit": ("fastener", f'<path {_L} d="M4 20h4L20 8l-4-4L4 16z"/><path {_F} d="M14 6l2-2 4 4-2 2z"/><path {_S} d="M14 6l4 4M4 20h4L20 8l-4-4L4 16z"/>'),
    "refresh": ("group", f'<path {_B} d="M20 11a8 8 0 1 0-2 6M20 4v7h-7"/>'),
    "search": ("neutral", f'<circle {_L} cx="10.5" cy="10.5" r="6.5"/><path {_B} d="M15.5 15.5L21 21"/>'),
    "view_grid": ("neutral", f'<rect {_L} x="3" y="3" width="7.5" height="7.5" rx="1"/><rect {_L} x="13.5" y="3" width="7.5" height="7.5" rx="1"/><rect {_L} x="3" y="13.5" width="7.5" height="7.5" rx="1"/><rect {_L} x="13.5" y="13.5" width="7.5" height="7.5" rx="1"/>'),
    "view_list": ("neutral", f'<path {_B} d="M8 5.5h13M8 12h13M8 18.5h13"/><circle {_L} cx="4" cy="5.5" r="1.4"/><circle {_L} cx="4" cy="12" r="1.4"/><circle {_L} cx="4" cy="18.5" r="1.4"/>'),
    "add": ("neutral", f'<circle {_L} cx="12" cy="12" r="9"/><path {_B} d="M12 7.5v9M7.5 12h9"/>'),
    "columns": ("neutral",f'<rect {_L} x="3" y="4" width="18" height="16" rx="1.4"/><path {_B} d="M9 4v16M15 4v16"/>'),
    "flip": ("magnet", f'<path {_G} d="M12 3v18"/><path {_M} d="M8.5 7v10L3.5 12z"/><path {_L} d="M15.5 7v10l5-5z"/>'),
    "rotate": ("magnet", f'<path {_B} d="M20 12a8 8 0 1 1-3-6.2M20 3v5h-5"/>'),
    "check": ("group", f'<path {_B} d="M4 12l5 5L20 6"/>'),
    "close": ("machining", f'<path {_B} d="M5 5l14 14M19 5L5 19"/>'),
    "info": ("part", f'<circle {_L} cx="12" cy="12" r="9"/><path {_B} d="M12 11v6M12 7.2v.2"/>'),
    "warning": ("magnet", f'<path {_M} d="M12 3l10 18H2z"/><path {_B} d="M12 10v5M12 18v.2"/>'),
    "menu": ("neutral", f'<path {_B} d="M4 6h16M4 12h16M4 18h16"/>'),
    "fillet": ("machining", f'<path {_G} stroke-dasharray="2 2" d="M4 4h16v16"/><path {_B} d="M4 4h6a10 10 0 0 1 10 10v6"/>'),
    "chamfer": ("machining", f'<path {_G} stroke-dasharray="2 2" d="M4 4h16v16"/><path {_B} d="M4 4h8l8 8v8"/>'),
    "arc": ("machining", f'<path {_B} d="M3 18A11 11 0 0 1 21 18"/><circle {_M} cx="3.6" cy="18" r="2"/><circle {_M} cx="20.4" cy="18" r="2"/>'),
    "line": ("machining", f'<path {_B} d="M4 19L20 5"/><circle {_M} cx="4.4" cy="18.6" r="2"/><circle {_M} cx="19.6" cy="5.4" r="2"/>'),
}

ICONS: dict[str, str] = {name: body for name, (_family, body) in _DRAWINGS.items()}
#: icône -> famille de couleur
FAMILIES: dict[str, str] = {name: family for name, (family, _body) in _DRAWINGS.items()}


def _colored(name: str, stroke: str, fill: str, light: str, grey: str) -> str:
    body = ICONS.get(name, ICONS["info"])
    for token, value in (("{c}", stroke), ("{f}", fill), ("{l}", light), ("{g}", grey)):
        body = body.replace(token, value)
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="24" height="24">{body}</svg>'


def svg_source(name: str, color: str | None = None) -> str:
    """Dessin aux couleurs de sa famille ; ``color`` : silhouette d'une seule couleur (texte blanc d'un bouton bleu…)."""
    if color is not None:
        return _colored(name, color, "none", "none", color)
    return _colored(name, *PALETTES[FAMILIES.get(name, "neutral")], GREY)


def _disabled_source(name: str) -> str:
    """Version grise : les teintes fixes du dessin sont neutralisées elles aussi."""
    text = _colored(name, *DISABLED, DISABLED[0])
    return re.sub(r'(fill|stroke)="#(?!ffffff)[0-9a-fA-F]{6}"',
                  lambda m: f'{m.group(1)}="{DISABLED[0] if m.group(1) == "stroke" else DISABLED[1]}"', text)


@lru_cache(maxsize=512)
def icon(name: str, color: str | None = None) -> QIcon:
    ic = QIcon()
    for source, mode in ((svg_source(name, color), QIcon.Normal), (_disabled_source(name), QIcon.Disabled)):
        renderer = QSvgRenderer(QByteArray(source.encode("utf-8")))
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
    renderer = QSvgRenderer(QByteArray(app_icon_svg().encode("utf-8")))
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
