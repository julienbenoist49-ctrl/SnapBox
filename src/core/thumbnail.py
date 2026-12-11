"""Miniatures PNG des composants : rastérisation logicielle (sans GPU) et encodeur PNG pur Python.

Le rendu ne dépend ni de VTK ni d'OpenGL : il fonctionne sur un serveur d'intégration continue
ou un poste sans carte graphique.
"""
from __future__ import annotations

import math
import struct
import zlib
from typing import Callable, Sequence

from . import transform as tf
from .geometry import MeshData

RGBA = tuple[float, float, float, float]


def encode_png(width: int, height: int, rgba: bytes | bytearray) -> bytes:
    """Encode des pixels RGBA 8 bits (ligne par ligne) en PNG."""
    stride = width * 4
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        raw.extend(rgba[y * stride:(y + 1) * stride])

    def chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b"")


def decode_png_size(data: bytes) -> tuple[int, int]:
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("PNG invalide")
    return struct.unpack(">II", data[16:24])


def render_mesh_png(
    mesh: MeshData,
    color_of_face: Callable[[int], RGBA],
    size: int = 128,
    view_dir: Sequence[float] = (1.0, -1.2, 0.9),
    supersample: int = 2,
    background: RGBA | None = None,
) -> bytes:
    """Rendu isométrique ombré (tampon de profondeur) d'un maillage, retourne un PNG RGBA."""
    w = h = size * supersample
    if mesh.n_triangles == 0:
        return encode_png(size, size, bytes(size * size * 4))
    eye = tf.normalize(view_dir)
    forward = tf.scale(eye, -1.0)
    up = (0.0, 0.0, 1.0)
    right = tf.normalize(tf.cross(forward, up))
    up2 = tf.cross(right, forward)
    light = tf.normalize(tf.add(tf.scale(eye, 1.0), (0.3, 0.2, 0.8)))

    pos = mesh.positions
    n_pts = len(pos) // 3
    b = mesh.bounds()
    center = ((b[0] + b[3]) / 2, (b[1] + b[4]) / 2, (b[2] + b[5]) / 2)
    proj = [None] * n_pts
    xs, ys = [], []
    for i in range(n_pts):
        p = (pos[3 * i] - center[0], pos[3 * i + 1] - center[1], pos[3 * i + 2] - center[2])
        x, y, z = tf.dot(p, right), tf.dot(p, up2), tf.dot(p, forward)
        proj[i] = (x, y, z)
        xs.append(x)
        ys.append(y)
    span = max(max(xs) - min(xs), max(ys) - min(ys), 1e-6)
    margin = 0.08
    scale = (1.0 - 2 * margin) * w / span
    cx = (max(xs) + min(xs)) / 2
    cy = (max(ys) + min(ys)) / 2
    scr = [((x - cx) * scale + w / 2, h / 2 - (y - cy) * scale, z) for x, y, z in proj]

    zbuf = [math.inf] * (w * h)
    img = bytearray(w * h * 4)
    if background is not None:
        bg = bytes(int(c * 255) for c in background)
        for i in range(w * h):
            img[4 * i:4 * i + 4] = bg

    idx = mesh.indices
    for t in range(len(idx) // 3):
        ia, ib, ic = idx[3 * t], idx[3 * t + 1], idx[3 * t + 2]
        ax, ay, az = scr[ia]
        bx, by, bz = scr[ib]
        cx_, cy_, cz = scr[ic]
        area = (bx - ax) * (cy_ - ay) - (by - ay) * (cx_ - ax)
        if abs(area) < 1e-12:
            continue
        pa = (pos[3 * ia], pos[3 * ia + 1], pos[3 * ia + 2])
        pb = (pos[3 * ib], pos[3 * ib + 1], pos[3 * ib + 2])
        pc = (pos[3 * ic], pos[3 * ic + 1], pos[3 * ic + 2])
        n = tf.normalize(tf.cross(tf.sub(pb, pa), tf.sub(pc, pa)))
        facing = tf.dot(n, eye)
        shade = 0.38 + 0.62 * max(0.0, tf.dot(n, light))
        if facing < 0:
            shade *= 0.55
        col = color_of_face(mesh.tri_faces[t])
        r = min(255, int(col[0] * shade * 255))
        g = min(255, int(col[1] * shade * 255))
        bl = min(255, int(col[2] * shade * 255))
        a = int(max(0.25, col[3]) * 255)
        x0 = max(0, int(min(ax, bx, cx_)))
        x1 = min(w - 1, int(max(ax, bx, cx_)) + 1)
        y0 = max(0, int(min(ay, by, cy_)))
        y1 = min(h - 1, int(max(ay, by, cy_)) + 1)
        inv = 1.0 / area
        for py in range(y0, y1 + 1):
            fy = py + 0.5
            row = py * w
            for px in range(x0, x1 + 1):
                fx = px + 0.5
                w0 = ((bx - fx) * (cy_ - fy) - (by - fy) * (cx_ - fx)) * inv
                w1 = ((cx_ - fx) * (ay - fy) - (cy_ - fy) * (ax - fx)) * inv
                w2 = 1.0 - w0 - w1
                if w0 < -1e-9 or w1 < -1e-9 or w2 < -1e-9:
                    continue
                depth = w0 * az + w1 * bz + w2 * cz
                k = row + px
                if depth < zbuf[k]:
                    zbuf[k] = depth
                    o = 4 * k
                    img[o] = r
                    img[o + 1] = g
                    img[o + 2] = bl
                    img[o + 3] = a
    if supersample > 1:
        img = _downsample(img, w, h, supersample)
    return encode_png(size, size, img)


def _downsample(img: bytearray, w: int, h: int, f: int) -> bytearray:
    ow, oh = w // f, h // f
    out = bytearray(ow * oh * 4)
    nn = f * f
    for y in range(oh):
        for x in range(ow):
            acc = [0, 0, 0, 0]
            for dy in range(f):
                base = ((y * f + dy) * w + x * f) * 4
                for dx in range(f):
                    o = base + dx * 4
                    a = img[o + 3]
                    acc[0] += img[o] * a
                    acc[1] += img[o + 1] * a
                    acc[2] += img[o + 2] * a
                    acc[3] += a
            o = (y * ow + x) * 4
            if acc[3]:
                out[o] = acc[0] // acc[3]
                out[o + 1] = acc[1] // acc[3]
                out[o + 2] = acc[2] // acc[3]
                out[o + 3] = acc[3] // nn
    return out
