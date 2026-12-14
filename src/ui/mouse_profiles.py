"""Profils de navigation souris (FreeCAD, SolidWorks, Fusion 360, SnapBox classique).

Table pure : pour un bouton et ses touches, dit quelle action de caméra commence au glissement. Le clic
gauche reste toujours la sélection et le Gizmo ; seul le profil classique y ajoute l'orbite sur le fond.
"""
from __future__ import annotations

from PySide6.QtCore import Qt

DEFAULT_PROFILE = "freecad"

#: au-delà de ce déplacement (pixels logiques), un clic devient un glissement : jamais de menu contextuel
CLICK_TOLERANCE_PX = 4.0

#: clé -> (libellé, aide détaillée)
PROFILES: dict[str, tuple[str, str]] = {
    "freecad": ("Style FreeCAD (Gesture / CAD)",
                "Gauche : sélection et Gizmo · Molette maintenue : panoramique · Molette + clic droit : orbite · "
                "Droit maintenu : orbite · "
                "Molette : zoom sous le curseur · Clic droit bref : menu contextuel"),
    "solidworks": ("Style SolidWorks",
                   "Gauche : sélection · Molette maintenue : orbite · Ctrl + molette maintenue : panoramique · "
                   "Molette : zoom sous le curseur · Clic droit : menu contextuel"),
    "fusion": ("Style Fusion 360",
               "Gauche : sélection · Molette maintenue : panoramique · Maj + molette maintenue : orbite · "
               "Molette : zoom sous le curseur · Clic droit : menu contextuel"),
    "classic": ("Style SnapBox Classique",
                "Gauche : sélection · Gauche sur le fond ou droit maintenu : orbite · Molette maintenue : "
                "panoramique · Molette : zoom sous le curseur · Clic droit bref : menu contextuel"),
}


def camera_action(profile: str, button, mods, on_background: bool = False) -> str | None:
    """``"orbit"``, ``"pan"`` ou ``None`` pour un glissement du bouton ``button``."""
    if profile == "solidworks":
        if button == Qt.MiddleButton:
            return "pan" if mods & Qt.ControlModifier else "orbit"
        return None
    if profile == "fusion":
        if button == Qt.MiddleButton:
            return "orbit" if mods & Qt.ShiftModifier else "pan"
        return None
    if button == Qt.RightButton:
        return "orbit"
    if button == Qt.MiddleButton:
        return "pan"
    if profile == "classic" and button == Qt.LeftButton and on_background:
        return "orbit"
    return None


def gesture(profile: str, buttons, mods, on_background: bool = False) -> str | None:
    """Action de caméra pour l'ensemble des boutons enfoncés. Molette + clic droit (ou gauche) : orbite dans tous les profils."""
    if buttons & Qt.MiddleButton and (buttons & Qt.RightButton or buttons & Qt.LeftButton):
        return "orbit"
    for button in (Qt.MiddleButton, Qt.RightButton, Qt.LeftButton):
        if buttons == button:
            return camera_action(profile, button, mods, on_background)
    return None


def is_drag(start, current) -> bool:
    """Vrai dès que le pointeur s'est écarté de plus de ``CLICK_TOLERANCE_PX`` du point d'appui."""
    dx, dy = current.x() - start.x(), current.y() - start.y()
    return dx * dx + dy * dy > CLICK_TOLERANCE_PX ** 2
