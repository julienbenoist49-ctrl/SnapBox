"""Vues standards et utilitaires de caméra (repère monde Z vers le haut)."""
from __future__ import annotations

import math

from ..core import transform as tf

SQ3 = 1.0 / math.sqrt(3.0)
FIT_MARGIN = 1.08  # « Cadrer l'ensemble » : 8 % de marge autour des pièces

#: nom -> (direction vers l'observateur, vecteur haut, libellé, touche)
STANDARD_VIEWS: dict[str, tuple[tf.Vec, tf.Vec, str, str]] = {
    "front": ((0.0, -1.0, 0.0), (0.0, 0.0, 1.0), "Face avant", "1"),
    "back": ((0.0, 1.0, 0.0), (0.0, 0.0, 1.0), "Face arrière", "2"),
    "left": ((-1.0, 0.0, 0.0), (0.0, 0.0, 1.0), "Gauche", "3"),
    "right": ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0), "Droite", "4"),
    "top": ((0.0, 0.0, 1.0), (0.0, 1.0, 0.0), "Dessus", "5"),
    "bottom": ((0.0, 0.0, -1.0), (0.0, -1.0, 0.0), "Dessous", "6"),
    "iso": ((SQ3, -SQ3, SQ3), (0.0, 0.0, 1.0), "Isométrique", "0"),
}


def bounds_center_radius(b) -> tuple[tf.Vec, float]:
    """``b`` au format VTK (xmin, xmax, ymin, ymax, zmin, zmax)."""
    c = ((b[0] + b[1]) / 2.0, (b[2] + b[3]) / 2.0, (b[4] + b[5]) / 2.0)
    r = 0.5 * math.sqrt((b[1] - b[0]) ** 2 + (b[3] - b[2]) ** 2 + (b[5] - b[4]) ** 2)
    return c, max(r, 1.0)


def fit_bounds(camera, bounds, aspect: float, margin: float = FIT_MARGIN) -> None:
    """Cadre au plus juste ``bounds`` (format VTK) dans une image de proportions ``aspect`` (largeur / hauteur), sans changer
    l'orientation : rien ne déborde, ni en largeur ni en hauteur."""
    if not bounds:
        return
    aspect = max(aspect, 1e-6)
    d = tf.normalize(tf.sub(camera.GetPosition(), camera.GetFocalPoint()))
    top = tf.normalize(camera.GetViewUp())
    right = tf.cross(top, d)
    ext = [bounds[2 * i + 1] - bounds[2 * i] for i in range(3)]
    c, r = bounds_center_radius(bounds)
    if camera.GetParallelProjection():
        half_w = 0.5 * sum(abs(right[i]) * ext[i] for i in range(3))
        half_h = 0.5 * sum(abs(top[i]) * ext[i] for i in range(3))
        camera.SetFocalPoint(*c)
        camera.SetPosition(*tf.add(c, tf.scale(d, 4.0 * r)))
        camera.SetParallelScale(margin * max(half_h, half_w / aspect, 1.0))
    else:
        t = math.tan(math.radians(camera.GetViewAngle()) / 2.0)
        t = min(t, t * aspect)  # l'angle de vue de VTK est vertical : une image étroite est limitée par sa largeur
        camera.SetFocalPoint(*c)
        camera.SetPosition(*tf.add(c, tf.scale(d, margin * r / t)))


def widen_for_aspect(camera, view_aspect: float | None, out_aspect: float) -> None:
    """Reprend le point de vue d'une vue 3D de proportions ``view_aspect`` dans une image de proportions ``out_aspect`` : tout ce
    que montrait la vue reste dans l'image. VTK garde la hauteur visible : une image plus étroite que la vue perdrait ses bords."""
    if not view_aspect or out_aspect <= 0.0 or out_aspect >= view_aspect:
        return
    k = view_aspect / out_aspect
    if camera.GetParallelProjection():
        camera.SetParallelScale(camera.GetParallelScale() * k)
    else:
        a = math.radians(camera.GetViewAngle()) / 2.0
        camera.SetViewAngle(min(170.0, math.degrees(2.0 * math.atan(math.tan(a) * k))))


def set_view(camera, direction, up, bounds=None, margin: float = 1.15) -> None:
    """Oriente la caméra selon ``direction`` (vers l'observateur) et cadre les bornes."""
    d = tf.normalize(direction)
    if bounds is None:
        fp = camera.GetFocalPoint()
        dist = camera.GetDistance()
        c, r = tuple(fp), max(dist * 0.4, 1.0)
    else:
        c, r = bounds_center_radius(bounds)
    if abs(tf.dot(tf.normalize(up), d)) > 0.999:
        up = tf.any_perpendicular(d)
    dist = r * 4.0
    camera.SetFocalPoint(*c)
    camera.SetPosition(*tf.add(c, tf.scale(d, dist)))
    camera.SetViewUp(*up)
    camera.OrthogonalizeViewUp()
    camera.SetParallelScale(r * margin)
    angle = math.radians(camera.GetViewAngle() / 2.0)
    if not camera.GetParallelProjection():
        camera.SetPosition(*tf.add(c, tf.scale(d, r * margin / math.tan(angle))))
    camera.SetClippingRange(dist * 0.01, dist * 10.0)


def frame_depth(renderer, *overlays) -> None:
    """Règle la profondeur visible avant un rendu : toute la scène reste devant la caméra.

    En projection parallèle le zoom ne change que l'échelle, pas la distance. Une caméra placée pour une petite pièce se
    retrouve donc à l'intérieur d'un grand boîtier inséré ensuite, et VTK efface tout ce qui est derrière elle (le plan de
    coupe avant ne recule jamais au-delà de la caméra). La reculer selon l'axe de visée ne change rien à l'image.
    """
    cam = renderer.GetActiveCamera()
    if not cam.GetParallelProjection():
        renderer.ResetCameraClippingRange()
        return
    corners = []
    for ren in (renderer, *overlays):
        b = ren.ComputeVisiblePropBounds()
        if b is not None and b[0] <= b[1] and max(abs(v) for v in b) < 1e30:
            corners += [(x, y, z) for x in b[0:2] for y in b[2:4] for z in b[4:6]]
    if not corners:
        renderer.ResetCameraClippingRange()
        return
    focal = cam.GetFocalPoint()
    d = cam.GetDirectionOfProjection()
    depths = [tf.dot(tf.sub(p, focal), d) for p in corners]
    near, far = min(depths), max(depths)
    margin = max(0.05 * (far - near), 1.0)
    distance = cam.GetDistance()
    needed = 2.0 * margin - near
    if distance < needed:
        distance = needed
        cam.SetPosition(*tf.sub(focal, tf.scale(d, distance)))
    cam.SetClippingRange(distance + near - margin, distance + far + margin)


def camera_frame(camera) -> tuple[tf.Vec, tf.Vec]:
    """(direction vers l'observateur, axe x écran) de la caméra courante (pour la projection 2D)."""
    pos = camera.GetPosition()
    fp = camera.GetFocalPoint()
    d = tf.normalize(tf.sub(pos, fp))
    up = tf.normalize(camera.GetViewUp())
    x = tf.normalize(tf.cross(up, d))
    return d, x


def world_per_pixel(renderer, point=None) -> float:
    """Taille d'un pixel écran en mm au voisinage de ``point``."""
    cam = renderer.GetActiveCamera()
    h = max(renderer.GetSize()[1], 1)
    if cam.GetParallelProjection():
        return 2.0 * cam.GetParallelScale() / h
    if point is None:
        dist = cam.GetDistance()
    else:
        d = tf.normalize(tf.sub(cam.GetFocalPoint(), cam.GetPosition()))
        dist = max(tf.dot(tf.sub(point, cam.GetPosition()), d), 1e-3)
    return 2.0 * dist * math.tan(math.radians(cam.GetViewAngle() / 2.0)) / h


def world_to_display(renderer, point) -> tuple[float, float, float]:
    renderer.SetWorldPoint(point[0], point[1], point[2], 1.0)
    renderer.WorldToDisplay()
    return renderer.GetDisplayPoint()


def display_ray(renderer, x: float, y: float) -> tuple[tf.Vec, tf.Vec]:
    """Rayon (origine, direction) passant par un pixel (coordonnées VTK, origine en bas à gauche)."""
    renderer.SetDisplayPoint(x, y, 0.0)
    renderer.DisplayToWorld()
    w = renderer.GetWorldPoint()
    p0 = (w[0] / w[3], w[1] / w[3], w[2] / w[3])
    renderer.SetDisplayPoint(x, y, 1.0)
    renderer.DisplayToWorld()
    w = renderer.GetWorldPoint()
    p1 = (w[0] / w[3], w[1] / w[3], w[2] / w[3])
    return p0, tf.normalize(tf.sub(p1, p0))


def view_segment(renderer, x: float, y: float) -> tuple[tf.Vec, tf.Vec]:
    """Segment traversant toute la scène sous un pixel (sélection 3D)."""
    ends = []
    for depth in (0.0, 1.0):
        renderer.SetDisplayPoint(x, y, depth)
        renderer.DisplayToWorld()
        w = renderer.GetWorldPoint()
        ends.append((w[0] / w[3], w[1] / w[3], w[2] / w[3]))
    span = tf.sub(ends[1], ends[0])
    before = span if renderer.GetActiveCamera().GetParallelProjection() else (0.0, 0.0, 0.0)  # jamais derrière l'œil
    return tf.sub(ends[0], before), tf.add(ends[1], span)


def ray_plane(origin, direction, plane_point, plane_normal):
    denom = tf.dot(direction, plane_normal)
    if abs(denom) < 1e-9:
        return None
    t = tf.dot(tf.sub(plane_point, origin), plane_normal) / denom
    return tf.add(origin, tf.scale(direction, t))


def closest_on_axis(ray_o, ray_d, axis_o, axis_d) -> float:
    """Paramètre ``s`` du point de l'axe le plus proche du rayon."""
    w0 = tf.sub(axis_o, ray_o)
    a = tf.dot(axis_d, axis_d)
    b = tf.dot(axis_d, ray_d)
    c = tf.dot(ray_d, ray_d)
    d = tf.dot(axis_d, w0)
    e = tf.dot(ray_d, w0)
    denom = a * c - b * b
    if abs(denom) < 1e-12:
        return 0.0
    return (b * e - c * d) / denom
