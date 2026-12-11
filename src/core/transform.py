"""Mathématiques de placement en Python pur (matrices 4x4 rigides, ligne par ligne).

Une matrice est un tuple de 16 flottants en ordre ligne-majeur ::

    (r00, r01, r02, tx,
     r10, r11, r12, ty,
     r20, r21, r22, tz,
     0,   0,   0,   1)
"""
from __future__ import annotations

import math
from typing import Iterable, Sequence

Vec = tuple[float, float, float]
Mat = tuple[float, ...]

EPS = 1e-9

# ------------------------------------------------------------------ vecteurs


def vec(v: Iterable[float]) -> Vec:
    x, y, z = v
    return (float(x), float(y), float(z))


def add(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def sub(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def scale(a: Sequence[float], s: float) -> Vec:
    return (a[0] * s, a[1] * s, a[2] * s)


def dot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def norm(a: Sequence[float]) -> float:
    return math.sqrt(dot(a, a))


def normalize(a: Sequence[float]) -> Vec:
    n = norm(a)
    if n < EPS:
        return (0.0, 0.0, 1.0)
    return (a[0] / n, a[1] / n, a[2] / n)


def distance(a: Sequence[float], b: Sequence[float]) -> float:
    return norm(sub(a, b))


def any_perpendicular(v: Sequence[float]) -> Vec:
    v = normalize(v)
    ref = (1.0, 0.0, 0.0) if abs(v[0]) < 0.9 else (0.0, 1.0, 0.0)
    return normalize(sub(ref, scale(v, dot(ref, v))))


def orthonormal_frame(z: Sequence[float], x: Sequence[float] | None = None) -> tuple[Vec, Vec, Vec]:
    """Repère orthonormé direct (x, y, z) à partir d'une normale et d'une direction x indicative."""
    z = normalize(z)
    if x is None or norm(cross(z, x)) < 1e-6:
        x = any_perpendicular(z)
    x = normalize(sub(x, scale(z, dot(x, z))))
    y = cross(z, x)
    return x, y, z


# ------------------------------------------------------------------ matrices
def identity() -> Mat:
    return (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)


def translation(x: float, y: float = 0.0, z: float = 0.0) -> Mat:
    if isinstance(x, (tuple, list)):
        x, y, z = x
    return (1.0, 0.0, 0.0, float(x), 0.0, 1.0, 0.0, float(y), 0.0, 0.0, 1.0, float(z), 0.0, 0.0, 0.0, 1.0)


def from_rows(r: Sequence[Sequence[float]], t: Sequence[float] = (0.0, 0.0, 0.0)) -> Mat:
    return (
        r[0][0], r[0][1], r[0][2], t[0],
        r[1][0], r[1][1], r[1][2], t[1],
        r[2][0], r[2][1], r[2][2], t[2],
        0.0, 0.0, 0.0, 1.0,
    )


def from_frame(origin: Sequence[float], xdir: Sequence[float], zdir: Sequence[float]) -> Mat:
    """Matrice dont les colonnes sont les axes du repère (passage local -> parent)."""
    x, y, z = orthonormal_frame(zdir, xdir)
    o = origin
    return (
        x[0], y[0], z[0], o[0],
        x[1], y[1], z[1], o[1],
        x[2], y[2], z[2], o[2],
        0.0, 0.0, 0.0, 1.0,
    )


def mul(a: Mat, b: Mat) -> Mat:
    out = [0.0] * 16
    for i in range(4):
        ai = 4 * i
        a0, a1, a2, a3 = a[ai], a[ai + 1], a[ai + 2], a[ai + 3]
        for j in range(4):
            out[ai + j] = a0 * b[j] + a1 * b[4 + j] + a2 * b[8 + j] + a3 * b[12 + j]
    return tuple(out)


def chain(*mats: Mat) -> Mat:
    result = identity()
    for m in mats:
        result = mul(result, m)
    return result


def inverse(m: Mat) -> Mat:
    """Inverse d'une matrice rigide (rotation orthonormée + translation)."""
    r00, r01, r02, tx = m[0], m[1], m[2], m[3]
    r10, r11, r12, ty = m[4], m[5], m[6], m[7]
    r20, r21, r22, tz = m[8], m[9], m[10], m[11]
    return (
        r00, r10, r20, -(r00 * tx + r10 * ty + r20 * tz),
        r01, r11, r21, -(r01 * tx + r11 * ty + r21 * tz),
        r02, r12, r22, -(r02 * tx + r12 * ty + r22 * tz),
        0.0, 0.0, 0.0, 1.0,
    )


def apply_point(m: Mat, p: Sequence[float]) -> Vec:
    return (
        m[0] * p[0] + m[1] * p[1] + m[2] * p[2] + m[3],
        m[4] * p[0] + m[5] * p[1] + m[6] * p[2] + m[7],
        m[8] * p[0] + m[9] * p[1] + m[10] * p[2] + m[11],
    )


def apply_vector(m: Mat, v: Sequence[float]) -> Vec:
    return (
        m[0] * v[0] + m[1] * v[1] + m[2] * v[2],
        m[4] * v[0] + m[5] * v[1] + m[6] * v[2],
        m[8] * v[0] + m[9] * v[1] + m[10] * v[2],
    )


def get_translation(m: Mat) -> Vec:
    return (m[3], m[7], m[11])


def set_translation(m: Mat, t: Sequence[float]) -> Mat:
    out = list(m)
    out[3], out[7], out[11] = float(t[0]), float(t[1]), float(t[2])
    return tuple(out)


def rotation_part(m: Mat) -> Mat:
    return set_translation(m, (0.0, 0.0, 0.0))


def axis_x(m: Mat) -> Vec:
    return (m[0], m[4], m[8])


def axis_y(m: Mat) -> Vec:
    return (m[1], m[5], m[9])


def axis_z(m: Mat) -> Vec:
    return (m[2], m[6], m[10])


def rotation(axis: Sequence[float], angle_deg: float, center: Sequence[float] | None = None) -> Mat:
    """Rotation d'angle ``angle_deg`` autour de ``axis`` (passant par ``center``)."""
    x, y, z = normalize(axis)
    a = math.radians(angle_deg)
    c, s = math.cos(a), math.sin(a)
    t = 1.0 - c
    r = (
        (t * x * x + c, t * x * y - s * z, t * x * z + s * y),
        (t * x * y + s * z, t * y * y + c, t * y * z - s * x),
        (t * x * z - s * y, t * y * z + s * x, t * z * z + c),
    )
    m = from_rows(r)
    if center is not None:
        m = chain(translation(*center), m, translation(*scale(center, -1.0)))
    return m


def rot_x(angle_deg: float) -> Mat:
    return rotation((1.0, 0.0, 0.0), angle_deg)


def rot_y(angle_deg: float) -> Mat:
    return rotation((0.0, 1.0, 0.0), angle_deg)


def rot_z(angle_deg: float) -> Mat:
    return rotation((0.0, 0.0, 1.0), angle_deg)


def from_euler_xyz(rx: float, ry: float, rz: float, t: Sequence[float] = (0.0, 0.0, 0.0)) -> Mat:
    """R = Rz · Ry · Rx (angles en degrés, convention lacet/tangage/roulis)."""
    return set_translation(chain(rot_z(rz), rot_y(ry), rot_x(rx)), t)


def to_euler_xyz(m: Mat) -> Vec:
    """Inverse de :func:`from_euler_xyz` (degrés)."""
    r20 = max(-1.0, min(1.0, m[8]))
    ry = math.asin(-r20)
    if abs(r20) < 0.999999:
        rx = math.atan2(m[9], m[10])
        rz = math.atan2(m[4], m[0])
    else:  # blocage de cardan
        rx = math.atan2(-m[6], m[5])
        rz = 0.0
    return (_clean_angle(math.degrees(rx)), _clean_angle(math.degrees(ry)), _clean_angle(math.degrees(rz)))


def _clean_angle(a: float) -> float:
    a = round(a, 9)
    if abs(a) < 1e-9:
        return 0.0
    return a


def reflection_matrix(point: Sequence[float], normal: Sequence[float]) -> Mat:
    """Réflexion (det = -1) par rapport au plan (point, normale)."""
    n = normalize(normal)
    r = [[(1.0 if i == j else 0.0) - 2.0 * n[i] * n[j] for j in range(3)] for i in range(3)]
    d = dot(n, point)
    t = (2.0 * d * n[0], 2.0 * d * n[1], 2.0 * d * n[2])
    return from_rows(r, t)


def mirror_placement(m: Mat, point: Sequence[float], normal: Sequence[float]) -> Mat:
    """Placement miroir d'une pièce : origine réfléchie, orientation conjuguée ``S·R·S``.

    Le résultat reste une transformation rigide directe (det = +1), ce qui convient aux
    composants symétriques et garde des exports STEP valides.
    """
    s = reflection_matrix(point, normal)
    s_rot = rotation_part(s)
    rot = mul(mul(s_rot, rotation_part(m)), s_rot)
    origin = apply_point(s, get_translation(m))
    return set_translation(rot, origin)


def is_close(a: Mat, b: Mat, tol: float = 1e-6) -> bool:
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def orthonormalize(m: Mat) -> Mat:
    x = normalize(axis_x(m))
    z = normalize(axis_z(m))
    x, y, z = orthonormal_frame(z, x)
    return from_frame(get_translation(m), x, z)


def to_list(m: Mat) -> list[float]:
    return [round(float(v), 10) for v in m]


def from_list(values: Sequence[float] | None) -> Mat:
    if not values:
        return identity()
    if len(values) == 12:
        values = list(values) + [0.0, 0.0, 0.0, 1.0]
    if len(values) != 16:
        raise ValueError("matrice de transformation invalide")
    return tuple(float(v) for v in values)


# ------------------------------------------------------------------ passerelles OCP
def to_gp_trsf(m: Mat):
    from OCP.gp import gp_Trsf

    t = gp_Trsf()
    t.SetValues(m[0], m[1], m[2], m[3], m[4], m[5], m[6], m[7], m[8], m[9], m[10], m[11])
    return t


def from_gp_trsf(t) -> Mat:
    return (
        t.Value(1, 1), t.Value(1, 2), t.Value(1, 3), t.Value(1, 4),
        t.Value(2, 1), t.Value(2, 2), t.Value(2, 3), t.Value(2, 4),
        t.Value(3, 1), t.Value(3, 2), t.Value(3, 3), t.Value(3, 4),
        0.0, 0.0, 0.0, 1.0,
    )


def to_location(m: Mat):
    from OCP.TopLoc import TopLoc_Location

    if is_close(m, identity(), 1e-12):
        return TopLoc_Location()
    return TopLoc_Location(to_gp_trsf(m))


def bbox_corners(bounds: Sequence[float]) -> list[Vec]:
    x0, y0, z0, x1, y1, z1 = bounds
    return [(x, y, z) for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)]


def transform_bounds(m: Mat, bounds: Sequence[float]) -> tuple[float, float, float, float, float, float]:
    pts = [apply_point(m, p) for p in bbox_corners(bounds)]
    xs, ys, zs = zip(*pts)
    return (min(xs), min(ys), min(zs), max(xs), max(ys), max(zs))
