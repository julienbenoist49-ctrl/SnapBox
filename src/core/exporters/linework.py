"""Mise au propre des traits projetés, avant l'écriture d'un plan.

Le moteur rapide ne rend que de courts segments, parfois en double. Ici :

- les segments posés sur un cercle connu du modèle redeviennent un cercle ou un arc exact ;
- les segments alignés et jointifs, ou superposés, deviennent un seul trait ;
- les facettes des autres courbes (ellipses, splines) sont enchaînées en polylignes ;
- une arête cachée n'est gardée que là où aucun trait visible ne la recouvre.
"""
from __future__ import annotations

import math
from typing import Callable, Iterable

from .drawing import Arc2D, Circle2D, Line2D, Poly2D

Segment = tuple[float, float, float, float]
Span = tuple[float, float]

TAU = 2.0 * math.pi
#: longueur en dessous de laquelle un trait est du bruit numérique (mm)
TINY = 5e-4
#: écart toléré entre un segment et la droite qui le porte (mm)
ON_LINE = 2e-3
#: jeu toléré entre deux traits jointifs (mm)
GAP = 2e-3
ANGLE_BIN = 1e-3
OFFSET_BIN = 2e-2


def merged(spans: Iterable[Span], gap: float) -> list[Span]:
    """Réunion d'intervalles ; deux intervalles distants de moins de ``gap`` n'en font qu'un."""
    out: list[Span] = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1] + gap:
            if b > out[-1][1]:
                out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
    return out


def without(spans: list[Span], cover: list[Span], least: float) -> list[Span]:
    """Parties de ``spans`` non recouvertes par ``cover`` (tous deux triés et réunis), miettes exclues."""
    out: list[Span] = []
    for a, b in spans:
        for c, d in cover:
            if d <= a:
                continue
            if c >= b:
                break
            if c - a > least:
                out.append((a, c))
            a = max(a, d)
        if b - a > least:
            out.append((a, b))
    return out


class _Line:
    __slots__ = ("x", "y", "dx", "dy", "shown", "hidden")

    def __init__(self, x: float, y: float, dx: float, dy: float):
        self.x, self.y, self.dx, self.dy = x, y, dx, dy
        self.shown: list[Span] = []
        self.hidden: list[Span] = []

    def far(self, x: float, y: float) -> float:
        return abs((x - self.x) * self.dy - (y - self.y) * self.dx)

    def at(self, x: float, y: float) -> float:
        return (x - self.x) * self.dx + (y - self.y) * self.dy


class _Ring:
    __slots__ = ("cx", "cy", "r", "shown", "hidden")

    def __init__(self, cx: float, cy: float, r: float):
        self.cx, self.cy, self.r = cx, cy, r
        self.shown: list[Span] = []
        self.hidden: list[Span] = []

    def add(self, a0: float, sweep: float, hidden: bool) -> None:
        """Portion de ``sweep`` radians à partir de ``a0``, dans le sens trigonométrique."""
        target = self.hidden if hidden else self.shown
        a0 %= TAU
        if a0 + sweep > TAU:
            target.append((a0, TAU))
            target.append((0.0, a0 + sweep - TAU))
        else:
            target.append((a0, a0 + sweep))


class Linework:
    """Accumule les traits visibles puis cachés, et rend les entités du plan."""

    def __init__(self, circles: Iterable[tuple[float, float, float]] = (), angular: float = 0.3, linear: float = 0.05, extent: float = 1000.0):
        self.angular = angular  # finesse du maillage projeté : borne l'écart entre une facette et son cercle
        self.linear = linear
        self.rings: dict[tuple[int, int, int], _Ring] = {}
        self.cell = max(extent / 150.0, 0.5)
        self._grid: dict[tuple[int, int], list[_Ring]] = {}
        self.lines: dict[tuple[int, int], list[_Line]] = {}
        self.polys: list[tuple[Poly2D, bool]] = []
        self._loose: list[tuple[float, Segment, bool]] = []
        for cx, cy, r in circles:
            self._ring(cx, cy, r)

    def _ring(self, cx: float, cy: float, r: float) -> _Ring:
        key = (round(cx * 1000), round(cy * 1000), round(r * 1000))
        ring = self.rings.get(key)
        if ring is None:
            ring = self.rings[key] = _Ring(cx, cy, r)
            steps = 8 + int(TAU * r / self.cell * 2.0)
            cells = {(math.floor((cx + r * math.cos(TAU * i / steps)) / self.cell), math.floor((cy + r * math.sin(TAU * i / steps)) / self.cell))
                     for i in range(steps)}
            for c in {(i + di, j + dj) for i, j in cells for di in (-1, 0, 1) for dj in (-1, 0, 1)}:
                self._grid.setdefault(c, []).append(ring)
        return ring

    # ---------------------------------------------------------------- apports
    def add_segment(self, seg: Segment, hidden: bool = False) -> None:
        x1, y1, x2, y2 = seg
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy)
        if length < TINY:
            return
        mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        for ring in self._grid.get((math.floor(mx / self.cell), math.floor(my / self.cell)), ()):
            if self._on_ring(ring, seg, mx, my, dx / length, dy / length):
                a1, a2 = math.atan2(y1 - ring.cy, x1 - ring.cx), math.atan2(y2 - ring.cy, x2 - ring.cx)
                sweep = (a2 - a1) % TAU
                ring.add(*((a1, sweep) if sweep < math.pi else (a2, TAU - sweep)), hidden)
                return
        self._loose.append((length, seg, hidden))

    def _on_ring(self, ring: _Ring, seg: Segment, mx: float, my: float, ux: float, uy: float) -> bool:
        """Facette d'un cercle : milieu et extrémités entre la corde et l'arc. Un méplat a ses deux bouts sur le cercle, mais
        pas son milieu."""
        r = ring.r
        low = r - min(r * (1.0 - math.cos(0.6 * self.angular)), 1.5 * self.linear) - ON_LINE
        for x, y in (seg[:2], seg[2:], (mx, my)):
            if not low <= math.hypot(x - ring.cx, y - ring.cy) <= r + ON_LINE:
                return False
        return abs((mx - ring.cx) * ux + (my - ring.cy) * uy) < (0.6 * self.angular + 0.02) * r

    def add_entity(self, e, hidden: bool = False) -> None:
        """Trait déjà exact (moteur précis) : seuls les doublons et les recouvrements restent à traiter."""
        if isinstance(e, Line2D):
            self._loose.append((math.hypot(e.x2 - e.x1, e.y2 - e.y1), (e.x1, e.y1, e.x2, e.y2), hidden))
        elif isinstance(e, Circle2D):
            self._ring(e.cx, e.cy, e.r).add(0.0, TAU, hidden)
        elif isinstance(e, Arc2D):
            self._ring(e.cx, e.cy, e.r).add(math.radians(e.a0), math.radians((e.a1 - e.a0) % 360.0), hidden)
        else:
            self.polys.append((e, hidden))

    def _place(self, seg: Segment, length: float, hidden: bool) -> None:
        x1, y1, x2, y2 = seg
        dx, dy = (x2 - x1) / length, (y2 - y1) / length
        if dy < 0.0 or (dy == 0.0 and dx < 0.0):
            dx, dy = -dx, -dy
        angle = math.atan2(dy, dx) % math.pi
        offset = x1 * dy - y1 * dx
        ia, io = round(angle / ANGLE_BIN), round(offset / OFFSET_BIN)
        turn = round(math.pi / ANGLE_BIN)
        line = None
        for da in (0, -1, 1):
            a = ia + da
            # 0 et 180° désignent la même direction, mais le décalage y change de signe
            keys = [(a, io)] if 1 < a < turn - 1 else [(a, io), (a + turn, -io), (a - turn, -io)]
            for a, o in keys:
                for d in (0, -1, 1):
                    for cand in self.lines.get((a, o + d), ()):
                        if cand.far(x1, y1) < ON_LINE and cand.far(x2, y2) < ON_LINE:
                            line = cand
                            break
                    if line is not None:
                        break
                if line is not None:
                    break
            if line is not None:
                break
        if line is None:
            line = _Line(x1, y1, dx, dy)
            self.lines.setdefault((ia, io), []).append(line)
        a, b = line.at(x1, y1), line.at(x2, y2)
        (line.hidden if hidden else line.shown).append((min(a, b), max(a, b)))

    # ---------------------------------------------------------------- résultat
    def entities(self, progress: Callable[[float], None] | None = None) -> list:
        self._loose.sort(key=lambda t: -t[0])  # la droite de référence est portée par le trait le plus long, donc le plus précis
        for i, (length, seg, hidden) in enumerate(self._loose):
            if length >= TINY:
                self._place(seg, length, hidden)
            if progress is not None and i % 5000 == 0:
                progress(i / len(self._loose))
        shown: list = []
        under: list = []
        segments: dict[bool, list[Segment]] = {False: [], True: []}
        for bucket in self.lines.values():
            for line in bucket:
                visible = merged(line.shown, GAP)
                for spans, hidden in ((visible, False), (without(merged(line.hidden, GAP), visible, 2.0 * GAP), True)):
                    segments[hidden] += [(line.x + a * line.dx, line.y + a * line.dy, line.x + b * line.dx, line.y + b * line.dy) for a, b in spans]
        for ring in self.rings.values():
            if not ring.shown and not ring.hidden:
                continue
            gap = max(GAP / max(ring.r, 1e-6), 1e-4)
            visible = merged(ring.shown, gap)
            shown += self._arcs(ring, visible, gap, "contours", "percages")
            under += self._arcs(ring, without(merged(ring.hidden, gap), visible, 2.0 * gap), gap, "aretes_cachees", "aretes_cachees")
        for hidden, layer, out in ((False, "contours", shown), (True, "aretes_cachees", under)):
            lines, chains = chained(segments[hidden])
            out += [Line2D(*s, layer) for s in lines] + [Poly2D(p, layer) for p in chains]
            out += [e for e, h in self.polys if h is hidden]
        return shown + under

    @staticmethod
    def _arcs(ring: _Ring, spans: list[Span], gap: float, layer: str, full_layer: str) -> list:
        if not spans:
            return []
        if spans[0][0] <= gap and spans[-1][1] >= TAU - gap:  # l'origine des angles ne coupe pas un arc
            if len(spans) == 1:
                return [Circle2D(ring.cx, ring.cy, ring.r, full_layer)]
            spans = [*spans[1:-1], (spans[-1][0], spans[0][1] + TAU)]
        return [Arc2D(ring.cx, ring.cy, ring.r, math.degrees(a) % 360.0, math.degrees(b) % 360.0, layer) for a, b in spans]


def chained(segments: list[Segment], max_turn: float = 35.0) -> tuple[list[Segment], list[list[tuple[float, float]]]]:
    """Facettes consécutives d'une même courbe -> polylignes ; retourne ``(segments isolés, polylignes)``.

    On n'enchaîne que deux segments seuls à se toucher et tournant doucement : un angle vif reste un angle vif."""
    nodes: dict[tuple[int, int], int] = {}
    points: list[tuple[float, float]] = []
    at: list[list[tuple[int, int]]] = []  # nœud -> (segment, extrémité)

    def node(x: float, y: float) -> int:
        i, j = round(x / GAP), round(y / GAP)
        for di in (0, -1, 1):
            for dj in (0, -1, 1):
                n = nodes.get((i + di, j + dj))
                if n is not None and math.hypot(points[n][0] - x, points[n][1] - y) <= 1.5 * GAP:
                    return n
        n = nodes[(i, j)] = len(points)
        points.append((x, y))
        at.append([])
        return n

    ends: list[tuple[int, int]] = []
    for k, (x1, y1, x2, y2) in enumerate(segments):
        a, b = node(x1, y1), node(x2, y2)
        ends.append((a, b))
        at[a].append((k, 0))
        at[b].append((k, 1))
    least = math.cos(math.radians(max_turn))

    def following(k: int, end: int) -> tuple[int, int] | None:
        """Segment qui prolonge ``k`` au-delà de son extrémité ``end``, et l'extrémité par laquelle on y entre."""
        n = ends[k][end]
        if len(at[n]) != 2:
            return None
        other = at[n][0] if at[n][1][0] == k else at[n][1]
        if other[0] == k:
            return None
        p, q, r = points[ends[k][1 - end]], points[n], points[ends[other[0]][1 - other[1]]]
        ux, uy, vx, vy = q[0] - p[0], q[1] - p[1], r[0] - q[0], r[1] - q[1]
        size = math.hypot(ux, uy) * math.hypot(vx, vy)
        return other if size > 0.0 and (ux * vx + uy * vy) / size > least else None

    used = [False] * len(segments)
    alone: list[Segment] = []
    chains: list[list[tuple[float, float]]] = []
    for k in range(len(segments)):
        if used[k]:
            continue
        used[k] = True
        sides = []
        for end in (0, 1):
            run: list[int] = []
            cur = (k, end)
            while True:
                nxt = following(*cur)
                if nxt is None or used[nxt[0]]:
                    if nxt is not None and nxt[0] == k and run:
                        run.append(ends[k][1 - end])  # courbe fermée : on revient au départ
                    break
                used[nxt[0]] = True
                run.append(ends[nxt[0]][1 - nxt[1]])
                cur = (nxt[0], 1 - nxt[1])
            sides.append(run)
            if run and run[-1] == ends[k][1 - end]:
                break
        if not any(sides):
            alone.append(segments[k])
            continue
        before, after = sides[0], sides[1] if len(sides) > 1 else []
        chain = [*reversed(before), ends[k][0], ends[k][1], *after]
        chains.append([points[n] for i, n in enumerate(chain) if i == 0 or n != chain[i - 1]])
    return alone, chains
