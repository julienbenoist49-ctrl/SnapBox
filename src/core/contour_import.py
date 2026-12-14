"""Lecture d'un contour de découpe dans un fichier 2D ``.dxf`` ou ``.svg``, à l'échelle 1:1 en millimètres (sans Qt).

Lecteurs volontairement limités à la géométrie : textes, cotes, hachures et styles sont ignorés. Les tronçons sont reliés
bout à bout et seuls les contours fermés sont gardés. Segments et arcs restent exacts ; courbes de Bézier, splines et
ellipses sont approchées à ``FLATNESS`` près.
"""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from . import profile2d as p2
from .profile2d import Contour

FLATNESS = 0.01  # mm
MAX_BYTES = 40_000_000

DXF_UNITS = {1: 25.4, 2: 304.8, 4: 1.0, 5: 10.0, 6: 1000.0, 8: 25.4e-6, 9: 0.0254, 10: 914.4, 13: 0.001, 14: 100.0}
SVG_UNITS = {"mm": 1.0, "cm": 10.0, "in": 25.4, "pt": 25.4 / 72.0, "pc": 25.4 / 6.0, "px": 25.4 / 96.0, "m": 1000.0}


class ContourImportError(ValueError):
    pass


@dataclass
class ImportedContours:
    contours: list[Contour]
    notes: list[str] = field(default_factory=list)


def import_contours(path: str | Path) -> ImportedContours:
    """Contours fermés du fichier, du plus grand au plus petit."""
    path = Path(path)
    if path.stat().st_size > MAX_BYTES:
        raise ContourImportError("fichier trop volumineux pour un contour de découpe")
    ext = path.suffix.lower()
    if ext == ".dxf":
        paths, notes = _read_dxf(path.read_bytes())
    elif ext == ".svg":
        paths, notes = _read_svg(path.read_bytes())
    else:
        raise ContourImportError(f"format non pris en charge : {ext or path.name} (DXF ou SVG)")
    contours, unused = p2.chain(paths)
    contours = [c for c in contours if abs(p2.area(c)) > 1e-4]
    if not contours:
        raise ContourImportError("aucun contour fermé dans ce fichier"
                                 + (f" ({unused} tronçon(s) ouvert(s) : le tracé ne se referme pas)" if unused else ""))
    if unused:
        notes.append(f"{unused} tronçon(s) ouvert(s) ignoré(s)")
    contours = _unique(contours)
    contours.sort(key=lambda c: -abs(p2.area(c)))
    return ImportedContours(contours, notes)


def _unique(contours: list[Contour]) -> list[Contour]:
    """Un même contour tracé deux fois (calques superposés) ne compte qu'une fois."""
    seen, out = set(), []
    for c in contours:
        sig = (*(round(v, 3) for v in p2.bounds([c])), round(abs(p2.area(c)), 3))
        if sig not in seen:
            seen.add(sig)
            out.append(c)
    return out


# ====================================================================== transformations affines
# (a, b, c, d, e, f) comme en SVG : x' = a x + c y + e ; y' = b x + d y + f
Affine = tuple[float, float, float, float, float, float]
IDENTITY: Affine = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _mul(m: Affine, n: Affine) -> Affine:
    a, b, c, d, e, f = m
    g, h, i, j, k, l = n
    return a * g + c * h, b * g + d * h, a * i + c * j, b * i + d * j, a * k + c * l + e, b * k + d * l + f


def _apply(m: Affine, path: Contour) -> Contour:
    """Transforme un tronçon ; un arc ne survit qu'à une similitude, sinon il est découpé en segments."""
    a, b, c, d, e, f = m
    det = a * d - b * c
    similar = abs(a * a + b * b - c * c - d * d) < 1e-9 * max(1.0, a * a + b * b) and abs(a * c + b * d) < 1e-9 * max(1.0, abs(det))
    if not similar and any(abs(p[2]) > p2.EPS for p in path):
        flat: Contour = []
        for p, q in zip(path, path[1:]):
            flat += [(x, y, 0.0) for x, y in p2.segment_points(p, q, p[2], 3.0)]
        path = flat + [path[-1]]
    s = 1.0 if det >= 0 else -1.0
    return [(a * x + c * y + e, b * x + d * y + f, s * w) for x, y, w in path]


def _ellipse_path(cx, cy, ux, uy, vx, vy, t0: float, t1: float) -> Contour:
    """Arc d'ellipse ``centre + cos t · u + sin t · v`` ; arc de cercle exact si les demi-axes sont égaux et perpendiculaires."""
    ru, rv = math.hypot(ux, uy), math.hypot(vx, vy)

    def at(t):
        return cx + math.cos(t) * ux + math.sin(t) * vx, cy + math.cos(t) * uy + math.sin(t) * vy

    sweep = t1 - t0
    if abs(ru - rv) < 1e-6 * max(1.0, ru) and abs(ux * vx + uy * vy) < 1e-6 * max(1.0, ru * rv):
        sign = 1.0 if ux * vy - uy * vx >= 0 else -1.0
        n = max(1, math.ceil(abs(sweep) / math.pi - 1e-9))
        pts = [at(t0 + sweep * i / n) for i in range(n + 1)]
        bulge = sign * math.tan(sweep / n / 4.0)
        return [(*p, bulge) for p in pts[:-1]] + [(*pts[-1], 0.0)]
    n = max(8, math.ceil(abs(sweep) / (2.0 * math.acos(max(0.0, 1.0 - FLATNESS / max(ru, rv, FLATNESS))) or 0.1)))
    return [(*at(t0 + sweep * i / n), 0.0) for i in range(n + 1)]


# ====================================================================== DXF
def _read_dxf(data: bytes) -> tuple[list[Contour], list[str]]:
    if data.startswith(b"AutoCAD Binary DXF"):
        raise ContourImportError("DXF binaire : enregistrez le fichier en DXF ASCII")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    lines = text.splitlines()
    pairs: list[tuple[int, str]] = []
    for i in range(0, len(lines) - 1, 2):
        try:
            pairs.append((int(lines[i]), lines[i + 1].strip()))
        except ValueError as exc:
            raise ContourImportError("fichier DXF illisible") from exc
    scale, notes = _dxf_scale(pairs)
    blocks, entities = _dxf_sections(pairs)
    out: list[Contour] = []
    _dxf_entities(entities, blocks, (scale, 0.0, 0.0, scale, 0.0, 0.0), out, 0)
    return out, notes


def _dxf_scale(pairs) -> tuple[float, list[str]]:
    for i, (code, value) in enumerate(pairs[:-1]):
        if code == 9 and value == "$INSUNITS":
            unit = int(float(pairs[i + 1][1]))
            if unit in DXF_UNITS:
                return DXF_UNITS[unit], [] if unit == 4 else [f"unité du fichier convertie en mm (×{DXF_UNITS[unit]:g})"]
            break
        if code == 2 and value == "ENTITIES":
            break
    return 1.0, ["unité non précisée dans le fichier : 1 unité = 1 mm"]


def _dxf_sections(pairs):
    """``(blocs, entités)`` ; une entité est la liste de ses couples (code, valeur)."""
    groups: list[list[tuple[int, str]]] = []
    for code, value in pairs:
        if code == 0:
            groups.append([])
        if groups:
            groups[-1].append((code, value))
    blocks: dict[str, tuple[float, float, list]] = {}
    entities: list = []
    section, block = "", None
    for g in groups:
        kind = g[0][1].upper()
        if kind == "SECTION":
            section = next((v for c, v in g if c == 2), "").upper()
        elif kind == "ENDSEC":
            section = ""
        elif section == "BLOCKS" and kind == "BLOCK":
            block = (_num(g, 10), _num(g, 20), [])
            blocks[next((v for c, v in g if c == 2), "")] = block
        elif section == "BLOCKS" and kind == "ENDBLK":
            block = None
        elif section == "BLOCKS" and block is not None:
            block[2].append(g)
        elif section == "ENTITIES":
            entities.append(g)
    return blocks, entities


def _num(group, code: int, default: float = 0.0) -> float:
    return next((float(v) for c, v in group if c == code), default)


def _nums(group, code: int) -> list[float]:
    return [float(v) for c, v in group if c == code]


def _dxf_entities(entities, blocks, m: Affine, out: list[Contour], depth: int) -> None:
    poly: tuple[Contour, bool] | None = None
    for g in entities:
        kind = g[0][1].upper()
        if kind == "VERTEX" and poly is not None:
            if not int(_num(g, 70)) & 16:  # point de contrôle d'une spline, pas du tracé
                poly[0].append((_num(g, 10), _num(g, 20), _num(g, 42)))
            continue
        if kind == "SEQEND" and poly is not None:
            _emit(poly[0], poly[1], m, out)
            poly = None
            continue
        flip = (-1.0, 0.0, 0.0, 1.0, 0.0, 0.0) if _num(g, 230, 1.0) < 0 else IDENTITY  # entité vue de dessous
        local = _mul(m, flip)
        if kind == "LINE":
            _emit([(_num(g, 10), _num(g, 20), 0.0), (_num(g, 11), _num(g, 21), 0.0)], False, m, out)
        elif kind == "CIRCLE":
            r = _num(g, 40)
            if r > 0:
                _emit(p2.circle(_num(g, 10), _num(g, 20), 2.0 * r), True, local, out)
        elif kind == "ARC":
            r, a0, a1 = _num(g, 40), math.radians(_num(g, 50)), math.radians(_num(g, 51))
            if r > 0:
                sweep = (a1 - a0) % (2.0 * math.pi) or 2.0 * math.pi
                _emit(_ellipse_path(_num(g, 10), _num(g, 20), r, 0.0, 0.0, r, a0, a0 + sweep), False, local, out)
        elif kind == "ELLIPSE":
            ux, uy, k = _num(g, 11), _num(g, 21), _num(g, 40, 1.0)
            s = -1.0 if _num(g, 230, 1.0) < 0 else 1.0
            t0, t1 = _num(g, 41, 0.0), _num(g, 42, 2.0 * math.pi)
            if t1 <= t0:
                t1 += 2.0 * math.pi
            _emit(_ellipse_path(_num(g, 10), _num(g, 20), ux, uy, -s * uy * k, s * ux * k, t0, t1), False, m, out)
        elif kind == "LWPOLYLINE":
            pts: Contour = []
            for c, v in g:
                if c == 10:
                    pts.append((float(v), 0.0, 0.0))
                elif c == 20 and pts:
                    pts[-1] = (pts[-1][0], float(v), pts[-1][2])
                elif c == 42 and pts:
                    pts[-1] = (pts[-1][0], pts[-1][1], float(v))
            _emit(pts, bool(int(_num(g, 70)) & 1), local, out)
        elif kind == "POLYLINE":
            poly = ([], bool(int(_num(g, 70)) & 1))
        elif kind == "SPLINE":
            pts = _spline(g)
            if pts:
                _emit([(x, y, 0.0) for x, y in pts], False, m, out)
        elif kind == "INSERT" and depth < 8:
            name = next((v for c, v in g if c == 2), "")
            if name in blocks:
                bx, by, children = blocks[name]
                a = math.radians(_num(g, 50))
                sx, sy = _num(g, 41, 1.0), _num(g, 42, 1.0)
                place = (math.cos(a) * sx, math.sin(a) * sx, -math.sin(a) * sy, math.cos(a) * sy, _num(g, 10), _num(g, 20))
                _dxf_entities(children, blocks, _mul(_mul(local, place), (1.0, 0.0, 0.0, 1.0, -bx, -by)), out, depth + 1)


def _emit(path: Contour, closed: bool, m: Affine, out: list[Contour]) -> None:
    if len(path) < 2:
        return
    if closed:
        path = list(path) + [(path[0][0], path[0][1], 0.0)]
    out.append(_apply(m, path))


def _spline(g) -> list[tuple[float, float]]:
    degree = int(_num(g, 71, 3))
    knots, ctrl = _nums(g, 40), list(zip(_nums(g, 10), _nums(g, 20)))
    if len(ctrl) <= degree or len(knots) != len(ctrl) + degree + 1:
        return list(zip(_nums(g, 11), _nums(g, 21)))  # points de passage seulement
    weights = _nums(g, 41)
    if len(weights) != len(ctrl):
        weights = [1.0] * len(ctrl)
    spans = sorted({k for k in knots[degree:len(ctrl) + 1]})
    params = [a + (b - a) * i / 16.0 for a, b in zip(spans, spans[1:]) for i in range(16)] + [spans[-1]]
    return [_de_boor(degree, knots, ctrl, weights, u) for u in params]


def _de_boor(p: int, knots, ctrl, weights, u: float) -> tuple[float, float]:
    k = p
    while k < len(ctrl) - 1 and u >= knots[k + 1]:
        k += 1
    d = [(ctrl[j][0] * weights[j], ctrl[j][1] * weights[j], weights[j]) for j in range(k - p, k + 1)]
    for r in range(1, p + 1):
        for j in range(p, r - 1, -1):
            lo, hi = knots[j + k - p], knots[j + 1 + k - r]
            a = 0.0 if hi == lo else (u - lo) / (hi - lo)
            d[j] = tuple((1.0 - a) * s + a * t for s, t in zip(d[j - 1], d[j]))
    return d[p][0] / d[p][2], d[p][1] / d[p][2]


# ====================================================================== SVG
_NUMBER = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_COMMAND = re.compile(r"([MmLlHhVvCcSsQqTtAaZz])([^MmLlHhVvCcSsQqTtAaZz]*)")
_SKIPPED = {"defs", "clipPath", "mask", "pattern", "marker", "symbol", "metadata", "title", "desc", "style", "text", "image"}


def _read_svg(data: bytes) -> tuple[list[Contour], list[str]]:
    if b"<!ENTITY" in data:  # expansion d'entités : jamais dans un dessin exporté par un logiciel de CAO
        raise ContourImportError("SVG refusé : le fichier déclare des entités XML")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ContourImportError(f"fichier SVG illisible ({exc})") from exc
    if _tag(root) != "svg":
        raise ContourImportError("ce fichier n'est pas un SVG")
    (kx, ky), notes = _svg_scale(root)
    out: list[Contour] = []
    ids = {e.get("id"): e for e in root.iter() if e.get("id")}
    for child in root:
        _svg_element(child, (kx, 0.0, 0.0, -ky, 0.0, 0.0), out, ids, 0)  # l'axe Y du SVG descend
    return out, notes


def _tag(e) -> str:
    return e.tag.rsplit("}", 1)[-1] if isinstance(e.tag, str) else ""


def _svg_length(text: str | None) -> tuple[float, str] | None:
    m = re.match(r"\s*([-+\d.eE]+)\s*([a-z%]*)", text or "")
    try:
        return (float(m.group(1)), m.group(2)) if m else None
    except ValueError:
        return None


def _svg_scale(root) -> tuple[tuple[float, float], list[str]]:
    w, h = _svg_length(root.get("width")), _svg_length(root.get("height"))
    box = [float(v) for v in _NUMBER.findall(root.get("viewBox") or "")]
    if w and h and w[1] in SVG_UNITS and h[1] in SVG_UNITS:
        wmm, hmm = w[0] * SVG_UNITS[w[1]], h[0] * SVG_UNITS[h[1]]
        if len(box) == 4 and box[2] > 0 and box[3] > 0:
            kx, ky = wmm / box[2], hmm / box[3]
            if abs(kx - ky) > 1e-4 * kx and (root.get("preserveAspectRatio") or "").strip() != "none":
                kx = ky = min(kx, ky)
            return (kx, ky), []
        return (SVG_UNITS["px"],) * 2, []  # sans viewBox, une unité du dessin est un pixel CSS
    return (1.0, 1.0), ["unité non précisée dans le fichier : 1 unité = 1 mm"]


def _svg_transform(text: str | None) -> Affine:
    m = IDENTITY
    for name, args in re.findall(r"(\w+)\s*\(([^)]*)\)", text or ""):
        v = [float(x) for x in _NUMBER.findall(args)]
        if name == "matrix" and len(v) == 6:
            n = tuple(v)
        elif name == "translate" and v:
            n = (1.0, 0.0, 0.0, 1.0, v[0], v[1] if len(v) > 1 else 0.0)
        elif name == "scale" and v:
            n = (v[0], 0.0, 0.0, v[1] if len(v) > 1 else v[0], 0.0, 0.0)
        elif name == "rotate" and v:
            c, s = math.cos(math.radians(v[0])), math.sin(math.radians(v[0]))
            n = (c, s, -s, c, 0.0, 0.0)
            if len(v) == 3:
                n = _mul(_mul((1.0, 0.0, 0.0, 1.0, v[1], v[2]), n), (1.0, 0.0, 0.0, 1.0, -v[1], -v[2]))
        elif name == "skewX" and v:
            n = (1.0, 0.0, math.tan(math.radians(v[0])), 1.0, 0.0, 0.0)
        elif name == "skewY" and v:
            n = (1.0, math.tan(math.radians(v[0])), 0.0, 1.0, 0.0, 0.0)
        else:
            continue
        m = _mul(m, n)
    return m


def _svg_element(e, m: Affine, out: list[Contour], ids: dict, depth: int) -> None:
    tag = _tag(e)
    style = (e.get("style") or "").replace(" ", "")
    if tag in _SKIPPED or depth > 40 or e.get("display") == "none" or "display:none" in style:
        return
    m = _mul(m, _svg_transform(e.get("transform")))

    def v(name: str) -> float:
        length = _svg_length(e.get(name))
        if length is None:
            return 0.0
        return length[0] * (SVG_UNITS[length[1]] / SVG_UNITS["px"] if length[1] in SVG_UNITS else 1.0)

    if tag in ("g", "svg", "a"):
        for child in e:
            _svg_element(child, m, out, ids, depth + 1)
    elif tag == "use":
        ref = next((val for k, val in e.attrib.items() if k.rsplit("}", 1)[-1] == "href"), "")
        target = ids.get(ref.lstrip("#"))
        if target is not None:
            _svg_element(target, _mul(m, (1.0, 0.0, 0.0, 1.0, v("x"), v("y"))), out, ids, depth + 10)
    elif tag == "rect" and v("width") > 0 and v("height") > 0:
        x, y, w, h = v("x"), v("y"), v("width"), v("height")
        rx = v("rx") or v("ry")
        ry = v("ry") or rx
        if abs(rx - ry) < 1e-9:
            _emit(p2.rectangle(w, h, min(rx, w / 2.0, h / 2.0), x + w / 2.0, y + h / 2.0), True, m, out)
        else:
            rx, ry = min(rx, w / 2.0), min(ry, h / 2.0)
            pts: Contour = []
            for cx, cy, a in ((x + w - rx, y + ry, -90), (x + w - rx, y + h - ry, 0), (x + rx, y + h - ry, 90), (x + rx, y + ry, 180)):
                pts += _ellipse_path(cx, cy, rx, 0.0, 0.0, ry, math.radians(a), math.radians(a + 90))
            _emit(pts, True, m, out)
    elif tag in ("circle", "ellipse"):
        rx, ry = (v("r"), v("r")) if tag == "circle" else (v("rx"), v("ry"))
        if rx > 0 and ry > 0:
            _emit(_ellipse_path(v("cx"), v("cy"), rx, 0.0, 0.0, ry, 0.0, 2.0 * math.pi), False, m, out)
    elif tag == "line":
        _emit([(v("x1"), v("y1"), 0.0), (v("x2"), v("y2"), 0.0)], False, m, out)
    elif tag in ("polyline", "polygon"):
        n = [float(x) for x in _NUMBER.findall(e.get("points") or "")]
        _emit([(a, b, 0.0) for a, b in zip(n[0::2], n[1::2])], tag == "polygon", m, out)
    elif tag == "path":
        scale = math.sqrt(abs(m[0] * m[3] - m[1] * m[2])) or 1.0
        for sub in _svg_path(e.get("d") or "", FLATNESS / scale):
            _emit(sub, False, m, out)


def _arc_flags(args: str) -> list[float]:
    """Arguments d'un arc SVG : les deux drapeaux peuvent être collés au nombre suivant (``a5 5 0 0110 0``)."""
    out: list[float] = []
    i = 0
    while i < len(args):
        if args[i] in " ,\t\r\n":
            i += 1
            continue
        if len(out) % 7 in (3, 4):
            out.append(float(args[i]))
            i += 1
            continue
        m = _NUMBER.match(args, i)
        if not m:
            break
        out.append(float(m.group()))
        i = m.end()
    return out


def _svg_path(text: str, flatness: float) -> list[Contour]:
    subs: list[Contour] = []
    cur: Contour = []
    x = y = sx = sy = 0.0
    ctrl: tuple[str, float, float] | None = None  # dernier point de contrôle, pour S et T

    def line_to(nx: float, ny: float, bulge: float = 0.0) -> None:
        nonlocal x, y
        cur[-1] = (cur[-1][0], cur[-1][1], bulge)
        cur.append((nx, ny, 0.0))
        x, y = nx, ny

    for cmd, raw in _COMMAND.findall(text):
        up, rel = cmd.upper(), cmd.islower()
        n = _arc_flags(raw) if up == "A" else [float(v) for v in _NUMBER.findall(raw)]
        if up == "Z":
            if len(cur) > 1:
                if math.dist(cur[0][:2], cur[-1][:2]) > 1e-12:
                    line_to(sx, sy)
                subs.append(cur)
            x, y, ctrl = sx, sy, None
            cur = [(x, y, 0.0)]
            continue
        size = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "A": 7}[up]
        for k in range(0, len(n) - size + 1, size):
            a = n[k:k + size]
            ox, oy = (x, y) if rel else (0.0, 0.0)
            if up == "M" and k == 0:
                if len(cur) > 1:
                    subs.append(cur)
                x, y = a[0] + ox, a[1] + oy
                sx, sy = x, y
                cur = [(x, y, 0.0)]
                ctrl = None
                continue
            if not cur:
                cur = [(x, y, 0.0)]
            if up in "ML":
                line_to(a[0] + ox, a[1] + oy)
                ctrl = None
            elif up == "H":
                line_to(a[0] + ox, y)
                ctrl = None
            elif up == "V":
                line_to(x, a[0] + oy)
                ctrl = None
            elif up == "A":
                _svg_arc(line_to, x, y, a, a[5] + ox, a[6] + oy)
                ctrl = None
            else:
                pts = [(a[i] + ox, a[i + 1] + oy) for i in range(0, size, 2)]
                family = "C" if up in "CS" else "Q"
                if up in "ST":
                    mirror = (2 * x - ctrl[1], 2 * y - ctrl[2]) if ctrl and ctrl[0] == family else (x, y)
                    pts.insert(0, mirror)
                ctrl = (family, *pts[-2])
                p0 = (x, y)
                if family == "Q":
                    q, end = pts
                    pts = [(p0[0] + 2 / 3 * (q[0] - p0[0]), p0[1] + 2 / 3 * (q[1] - p0[1])),
                           (end[0] + 2 / 3 * (q[0] - end[0]), end[1] + 2 / 3 * (q[1] - end[1])), end]
                for pt in _flatten_cubic(p0, *pts, flatness):
                    line_to(*pt)
    if len(cur) > 1:
        subs.append(cur)
    return subs


def _flatten_cubic(p0, p1, p2_, p3, flatness: float) -> list[tuple[float, float]]:
    """Nombre de segments borné par la dérivée seconde : l'écart à la courbe reste sous ``flatness``."""
    dd = max(math.hypot(p0[0] - 2 * p1[0] + p2_[0], p0[1] - 2 * p1[1] + p2_[1]),
             math.hypot(p1[0] - 2 * p2_[0] + p3[0], p1[1] - 2 * p2_[1] + p3[1]))
    n = min(400, max(1, math.ceil(math.sqrt(0.75 * dd / max(flatness, 1e-9)))))
    out = []
    for i in range(1, n + 1):
        t = i / n
        s = 1.0 - t
        out.append(tuple(s ** 3 * a + 3 * s * s * t * b + 3 * s * t * t * c + t ** 3 * d for a, b, c, d in zip(p0, p1, p2_, p3)))
    return out


def _svg_arc(line_to, x: float, y: float, a: list[float], nx: float, ny: float) -> None:
    """Arc elliptique SVG (conversion extrémités -> centre, annexe F.6.5 de la norme)."""
    rx, ry, phi, large, sweep = abs(a[0]), abs(a[1]), math.radians(a[2]), bool(a[3]), bool(a[4])
    if rx < 1e-12 or ry < 1e-12 or math.hypot(nx - x, ny - y) < 1e-12:
        line_to(nx, ny)
        return
    c, s = math.cos(phi), math.sin(phi)
    dx, dy = (x - nx) / 2.0, (y - ny) / 2.0
    x1, y1 = c * dx + s * dy, -s * dx + c * dy
    k = x1 * x1 / (rx * rx) + y1 * y1 / (ry * ry)
    if k > 1.0:
        rx, ry = rx * math.sqrt(k), ry * math.sqrt(k)
    den = rx * rx * y1 * y1 + ry * ry * x1 * x1
    f = math.sqrt(max(0.0, (rx * rx * ry * ry - den) / den)) * (-1.0 if large == sweep else 1.0)
    cx1, cy1 = f * rx * y1 / ry, -f * ry * x1 / rx
    cx, cy = c * cx1 - s * cy1 + (x + nx) / 2.0, s * cx1 + c * cy1 + (y + ny) / 2.0
    t0 = math.atan2((y1 - cy1) / ry, (x1 - cx1) / rx)
    t1 = math.atan2((-y1 - cy1) / ry, (-x1 - cx1) / rx)
    if sweep and t1 < t0:
        t1 += 2.0 * math.pi
    elif not sweep and t1 > t0:
        t1 -= 2.0 * math.pi
    path = _ellipse_path(cx, cy, c * rx, s * rx, -s * ry, c * ry, t0, t1)
    for p, q in zip(path, path[1:-1]):
        line_to(q[0], q[1], p[2])
    line_to(nx, ny, path[-2][2])  # extrémité exacte du fichier, sans erreur d'arrondi
