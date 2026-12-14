"""Gestes de caméra communs à la vue principale et à l'éditeur de bibliothèque.

La navigation ne dépend que des boutons enfoncés : aucune sélection 3D, aucun minuteur, aucun seuil. Le panoramique
commence au premier pixel dès que la molette est enfoncée ; ajouter le clic droit (ou gauche) passe aussitôt en orbite,
dans un ordre comme dans l'autre. Un clic bref reste un clic : la caméra reprend exactement sa position de départ.
"""
from __future__ import annotations

from PySide6.QtCore import Qt

from ..core import transform as tf
from ..render.camera import display_ray, frame_depth, ray_plane, world_per_pixel
from .mouse_profiles import gesture, is_drag

ORBIT_DEGREES_PER_PX = 0.35


class CameraNavigator:
    def __init__(self, renderer, ratio, profile):
        """``ratio()`` : pixels physiques par pixel Qt ; ``profile()`` : profil de navigation choisi."""
        self.renderer = renderer
        self._ratio = ratio
        self._profile = profile
        self.reset()

    def reset(self) -> None:
        self.engaged = False  # un geste est en cours, jusqu'au relâchement du dernier bouton
        self.mode: str | None = None  # "orbit", "pan", ou None (boutons restants sans action)
        self.moved = False
        self.chord = False  # plusieurs boutons : jamais un clic
        self._start = self._last = None
        self._saved = None

    @property
    def camera(self):
        return self.renderer.GetActiveCamera()

    # ---------------------------------------------------------------- boutons
    def press(self, buttons, pos, mods, background: bool = False) -> bool:
        """Bouton enfoncé ; vrai si la caméra prend la main (ou la garde)."""
        mode = gesture(self._profile(), buttons, mods, background)
        if not self.engaged:
            if mode is None:
                return False
            cam = self.camera
            self.engaged = True
            self._start = pos
            self._saved = (cam.GetPosition(), cam.GetFocalPoint(), cam.GetViewUp())
            self.chord = _count(buttons) > 1
        else:
            self.chord = True
        if mode is not None:
            self._set_mode(mode)
        self._last = pos
        return True

    def move(self, buttons, pos) -> bool:
        """Pointeur déplacé ; vrai si la caméra a changé (il faut rendre)."""
        if not self.engaged:
            return False
        dx, dy = pos.x() - self._last.x(), pos.y() - self._last.y()
        self._last = pos
        self.moved = self.moved or is_drag(self._start, pos)
        if self.mode is None or (dx == 0 and dy == 0):
            return False
        (self.orbit if self.mode == "orbit" else self.pan)(dx, dy)
        return True

    def release(self, buttons, mods) -> str | None:
        """Bouton relâché : ``None`` s'il en reste, ``"click"`` pour un clic bref, sinon ``"gesture"``."""
        if _count(buttons):
            self.chord = True
            self.mode = None
            mode = gesture(self._profile(), buttons, mods, False)
            if mode is not None:
                self._set_mode(mode)
            return None
        click = not self.moved and not self.chord
        if click:
            position, focal, up = self._saved
            cam = self.camera
            cam.SetPosition(*position)
            cam.SetFocalPoint(*focal)
            cam.SetViewUp(*up)
        self.reset()
        return "click" if click else "gesture"

    def _set_mode(self, mode: str) -> None:
        if mode == "orbit" and self.mode != "orbit":
            self._recenter_depth()
        self.mode = mode

    # ---------------------------------------------------------------- mouvements
    def _recenter_depth(self) -> None:
        """Centre de rotation : le centre de la vue, ramené à la profondeur de la scène s'il en est sorti."""
        b = self.renderer.ComputeVisiblePropBounds()
        if b is None or b[0] > b[1]:
            return
        cam = self.camera
        focal, d = cam.GetFocalPoint(), cam.GetDirectionOfProjection()
        depths = [tf.dot(tf.sub((x, y, z), focal), d) for x in b[0:2] for y in b[2:4] for z in b[4:6]]
        near, far = min(depths), max(depths)
        if near <= 0.0 <= far or not cam.GetParallelProjection():
            return
        shift = tf.scale(d, (near + far) / 2.0)
        cam.SetFocalPoint(*tf.add(focal, shift))
        cam.SetPosition(*tf.add(cam.GetPosition(), shift))

    def orbit(self, dx: float, dy: float) -> None:
        cam = self.camera
        cam.Azimuth(-dx * ORBIT_DEGREES_PER_PX)
        cam.Elevation(dy * ORBIT_DEGREES_PER_PX)
        cam.OrthogonalizeViewUp()

    def pan(self, dx: float, dy: float) -> None:
        cam = self.camera
        wpp = world_per_pixel(self.renderer, cam.GetFocalPoint()) * self._ratio()
        up = tf.normalize(cam.GetViewUp())
        right = tf.cross(tf.normalize(cam.GetDirectionOfProjection()), up)
        self._shift(tf.add(tf.scale(right, -dx * wpp), tf.scale(up, dy * wpp)))

    def zoom_at(self, x: float, y: float, factor: float) -> None:
        """Zoom centré sous le pointeur (coordonnées écran VTK)."""
        cam = self.camera
        before = self._focal_plane_point(x, y)
        if cam.GetParallelProjection():
            cam.SetParallelScale(max(1e-3, cam.GetParallelScale() / factor))
        else:
            cam.Dolly(factor)
        after = self._focal_plane_point(x, y)
        if before is not None and after is not None:
            self._shift(tf.sub(before, after))

    def _shift(self, move) -> None:
        cam = self.camera
        cam.SetFocalPoint(*tf.add(cam.GetFocalPoint(), move))
        cam.SetPosition(*tf.add(cam.GetPosition(), move))

    def _focal_plane_point(self, x: float, y: float):
        cam = self.camera
        o, d = display_ray(self.renderer, x, y)
        return ray_plane(o, d, cam.GetFocalPoint(), tf.normalize(cam.GetDirectionOfProjection()))


def _count(buttons) -> int:
    return sum(1 for b in (Qt.LeftButton, Qt.MiddleButton, Qt.RightButton) if buttons & b)


__all__ = ["CameraNavigator", "frame_depth"]
