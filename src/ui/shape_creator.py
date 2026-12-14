"""Créateur d'empreinte / forme spécifique : tracé 2D sur grille millimétrée, import DXF / SVG ou forme normalisée.

Fenêtre non modale partagée par l'atelier d'usinage et l'éditeur de composants. Elle ne découpe rien elle-même : elle émet
``shapeReady(contours, nom)`` avec des contours fermés, définis en mm autour de l'origine. La géométrie vient de
:mod:`src.core.profile2d`.
"""
from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core import crashlog
from ..core import profile2d as p2
from ..core.contour_import import ContourImportError, import_contours
from ..core.standard_shapes import FIELDS, SHAPES
from .icons import icon
from .numeric import NumberSpin

PICK_PX = 9.0
TOOLS = (
    ("edit", "Modifier", "edit", "Glissez un sommet. Double-clic sur un côté : ajouter un sommet. Suppr : retirer le sommet choisi"),
    ("line", "Segment", "line", "Cliquez les sommets ; cliquez le premier (ou Entrée) pour fermer le contour"),
    ("arc", "Arc", "arc", "Cliquez l'extrémité de l'arc, puis un point par lequel il passe"),
    ("rect", "Rectangle", "shape_rect", "Cliquez deux coins opposés"),
    ("circle", "Cercle", "shape_hole", "Cliquez le centre, puis un point du cercle"),
    ("fillet", "Congé", "fillet", "Cliquez un sommet entre deux segments droits : il est arrondi au rayon indiqué"),
    ("chamfer", "Chanfrein", "chamfer", "Cliquez un sommet entre deux segments droits : il est coupé à la cote indiquée"),
)
HINTS = {key: hint for key, _label, _icon, hint in TOOLS}
BLUE, RED, GREY, INK = QColor("#1a56db"), QColor("#c0362c"), QColor("#94a3b8"), QColor("#334155")


def _spin(value: float, lo: float, hi: float, step: float = 0.5, decimals: int = 2, suffix: str = " mm") -> NumberSpin:
    s = NumberSpin()
    s.setRange(lo, hi)
    s.setDecimals(decimals)
    s.setSingleStep(step)
    s.setSuffix(suffix)
    s.setValue(value)
    s.setAlignment(Qt.AlignRight)
    s.setMinimumWidth(78)
    return s


class Canvas(QWidget):
    """Plan de dessin en mm, Y vers le haut : molette = zoom sur le curseur, bouton central ou droit = déplacer la vue."""

    edited = Signal()
    refused = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.sketch = p2.Sketch()
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumSize(320, 280)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.scale = 8.0  # pixels par mm
        self.center = QPointF(0.0, 0.0)  # point du plan au milieu de la vue
        self.tool = "edit"
        self.snap = 1.0
        self.corner_size = 1.0
        self.selected: tuple[int, int] | None = None
        self.pending: tuple[float, float] | None = None  # premier point d'un rectangle, d'un cercle ou fin d'un arc
        self.cursor_mm: tuple[float, float] | None = None
        self._drag: tuple[int, int] | None = None
        self._pan: QPointF | None = None
        self._fitted = False

    # ---------------------------------------------------------------- repères
    def to_px(self, x: float, y: float) -> QPointF:
        return QPointF(self.width() / 2.0 + (x - self.center.x()) * self.scale, self.height() / 2.0 - (y - self.center.y()) * self.scale)

    def to_mm(self, pos: QPointF) -> tuple[float, float]:
        return (pos.x() - self.width() / 2.0) / self.scale + self.center.x(), (self.height() / 2.0 - pos.y()) / self.scale + self.center.y()

    def _snapped(self, pos: QPointF, free: bool = False) -> tuple[float, float]:
        """Point visé : un sommet proche d'abord, puis la grille d'accrochage (Alt : libre)."""
        x, y = self.to_mm(pos)
        if free:
            return round(x, 3), round(y, 3)
        near = self.vertex_at(pos, skip=self._drag)
        if near is not None:
            v = self.sketch.vertices(near[0])[near[1]]
            return v[0], v[1]
        return (round(round(x / self.snap) * self.snap, 4), round(round(y / self.snap) * self.snap, 4)) if self.snap > 0 else (x, y)

    def fit(self) -> None:
        pts = [c for c in self.sketch.contours] + ([self.sketch.path] if self.sketch.path else [])
        x0, x1, y0, y1 = p2.bounds(pts) if pts else (-20.0, 20.0, -15.0, 15.0)
        self.center = QPointF((x0 + x1) / 2.0, (y0 + y1) / 2.0)
        self.scale = max(0.05, min(400.0, 0.78 * min(self.width() / max(x1 - x0, 1.0), self.height() / max(y1 - y0, 1.0))))
        self.update()

    def vertex_at(self, pos: QPointF, skip=None) -> tuple[int, int] | None:
        best = None
        for k in range(len(self.sketch.contours) + 1):
            for i, v in enumerate(self.sketch.vertices(k)):
                q = self.to_px(v[0], v[1])
                d = math.hypot(q.x() - pos.x(), q.y() - pos.y())
                if d <= PICK_PX and (k, i) != skip and (best is None or d < best[0]):
                    best = (d, (k, i))
        return best[1] if best else None

    def side_at(self, pos: QPointF) -> tuple[int, int] | None:
        """Côté sous le pointeur, désigné par son sommet de départ."""
        x, y = self.to_mm(pos)
        best = None
        for k, contour in enumerate(self.sketch.contours):
            for i, (p, q) in enumerate(p2.edges(contour)):
                pts = p2.segment_points(p, q, p[2]) + [q[:2]]
                for a, b in zip(pts, pts[1:]):
                    dx, dy = b[0] - a[0], b[1] - a[1]
                    u = max(0.0, min(1.0, ((x - a[0]) * dx + (y - a[1]) * dy) / max(dx * dx + dy * dy, 1e-12)))
                    d = math.hypot(a[0] + u * dx - x, a[1] + u * dy - y) * self.scale
                    if d <= PICK_PX and (best is None or d < best[0]):
                        best = (d, (k, i))
        return best[1] if best else None

    def set_tool(self, tool: str) -> None:
        self.tool, self.pending = tool, None
        self.setCursor(Qt.ArrowCursor if tool in ("edit", "fillet", "chamfer") else Qt.CrossCursor)
        self.update()

    # ---------------------------------------------------------------- souris et clavier
    @crashlog.guarded("Tracé 2D")
    def mousePressEvent(self, ev) -> None:
        pos = ev.position()
        self.setFocus()
        if ev.button() in (Qt.MiddleButton, Qt.RightButton):
            self._pan = pos
            return
        if ev.button() != Qt.LeftButton:
            return
        free = bool(ev.modifiers() & Qt.AltModifier)
        if self.tool in ("edit", "fillet", "chamfer"):
            self.selected = self.vertex_at(pos)
            if self.selected is not None and self.tool == "edit":
                self._drag = self.selected
                self.sketch.save()
            problem = self._round(self.selected) if self.selected is not None and self.tool != "edit" else None
            self.edited.emit()
            if problem:  # après le rafraîchissement, qui réécrit la ligne d'état
                self.refused.emit(problem)
            self.update()
            return
        self._draw_click(pos, self._snapped(pos, free))
        self.edited.emit()
        self.update()

    def _draw_click(self, pos: QPointF, point: tuple[float, float]) -> None:
        s = self.sketch
        if self.tool in ("rect", "circle"):
            if self.pending is None:
                self.pending = point
                return
            a, self.pending = self.pending, None
            if self.tool == "circle" and math.dist(a, point) > 1e-3:
                s.add_contour(p2.circle(*a, 2.0 * math.dist(a, point)))
            elif self.tool == "rect" and abs(a[0] - point[0]) > 1e-3 and abs(a[1] - point[1]) > 1e-3:
                s.add_contour(p2.rectangle(abs(a[0] - point[0]), abs(a[1] - point[1]), 0.0, (a[0] + point[0]) / 2.0, (a[1] + point[1]) / 2.0))
            return
        first = s.path[0][:2] if s.path else None
        if self.tool == "arc" and s.path:
            if self.pending is None:  # extrémité de l'arc ; le clic suivant donne sa courbure
                if math.dist(point, s.path[-1][:2]) > 1e-6:
                    self.pending = point
                return
            end, self.pending = self.pending, None
            if first is not None and math.dist(end, first) < 1e-6:
                s.close(through=point)
            else:
                s.add_point(*end, through=point)
            return
        if first is not None and len(s.path) >= 3 and math.dist(point, first) < 1e-6:
            s.close()
        else:
            s.add_point(*point)

    def _round(self, ref: tuple[int, int]) -> str | None:
        """Congé ou chanfrein au sommet cliqué ; retourne le motif si la valeur ne tient pas."""
        if ref[0] == len(self.sketch.contours):
            return "Fermez d'abord le contour"
        try:
            self.sketch.round_corner(*ref, self.corner_size, bevel=self.tool == "chamfer")
            self.selected = None
        except ValueError as exc:
            return str(exc)[:1].upper() + str(exc)[1:]
        return None

    @crashlog.guarded("Tracé 2D")
    def mouseMoveEvent(self, ev) -> None:
        pos = ev.position()
        if self._pan is not None:
            self.center -= QPointF((pos.x() - self._pan.x()) / self.scale, -(pos.y() - self._pan.y()) / self.scale)
            self._pan = pos
        elif self._drag is not None:
            self.sketch.move(*self._drag, *self._snapped(pos, bool(ev.modifiers() & Qt.AltModifier)))
            self.edited.emit()
        self.cursor_mm = self._snapped(pos, bool(ev.modifiers() & Qt.AltModifier))
        self.update()

    def mouseReleaseEvent(self, ev) -> None:
        self._pan = self._drag = None

    @crashlog.guarded("Tracé 2D")
    def mouseDoubleClickEvent(self, ev) -> None:
        side = self.side_at(ev.position())
        if self.tool == "edit" and ev.button() == Qt.LeftButton and self.vertex_at(ev.position()) is None and side is not None:
            self.selected = (side[0], self.sketch.insert(*side))
            self.edited.emit()
            self.update()
        else:
            self.mousePressEvent(ev)

    def wheelEvent(self, ev) -> None:
        before = self.to_mm(ev.position())
        self.scale = max(0.05, min(400.0, self.scale * 1.0015 ** ev.angleDelta().y()))
        after = self.to_mm(ev.position())
        self.center += QPointF(before[0] - after[0], before[1] - after[1])
        self.update()

    @crashlog.guarded("Tracé 2D")
    def keyPressEvent(self, ev) -> None:
        s = self.sketch
        ctrl = bool(ev.modifiers() & Qt.ControlModifier)
        if ev.key() in (Qt.Key_Return, Qt.Key_Enter) and s.path:
            self.pending = None
            s.close()
        elif ev.key() == Qt.Key_Escape and (s.path or self.pending is not None):
            self.pending = None
            s.cancel_path()
        elif ev.key() in (Qt.Key_Delete, Qt.Key_Backspace) and self.selected is not None:
            s.delete(*self.selected)
            self.selected = None
        elif ctrl and ev.key() == Qt.Key_Z:
            self.undo()
            return
        elif ctrl and ev.key() == Qt.Key_Y:
            s.redo()
        elif ev.key() == Qt.Key_F:
            self.fit()
        else:
            super().keyPressEvent(ev)
            return
        self.edited.emit()
        self.update()

    def undo(self) -> None:
        self.pending = self.selected = None
        self.sketch.undo()
        self.edited.emit()
        self.update()

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        if not self._fitted:  # premier affichage : taille enfin connue
            self._fitted = True
            self.fit()

    # ---------------------------------------------------------------- dessin
    @crashlog.guarded("Tracé 2D")
    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), Qt.white)
        self._draw_grid(p)
        p.setRenderHint(QPainter.Antialiasing)
        contours = self.sketch.contours
        area = QPainterPath()
        area.setFillRule(Qt.OddEvenFill)
        for c in contours:
            area.addPolygon(QPolygonF([self.to_px(*q) for q in p2.outline(c, 4.0)]))
            area.closeSubpath()
        p.setPen(QPen(RED, 2.0))
        p.setBrush(QColor(228, 87, 76, 55))
        p.drawPath(area)
        p.setBrush(Qt.NoBrush)
        self._draw_path(p)
        few = sum(len(c) for c in contours) <= 400  # un contour importé très dense reste lisible sans ses sommets
        for k in range(len(contours) + 1):
            for i, v in enumerate(self.sketch.vertices(k)):
                chosen = (k, i) == self.selected
                if few or chosen or k == len(contours):
                    q = self.to_px(v[0], v[1])
                    r = 5.0 if chosen else 3.2
                    p.setPen(QPen(BLUE if chosen else RED, 1.5))
                    p.setBrush(BLUE if chosen else Qt.white)
                    p.drawRect(QRectF(q.x() - r, q.y() - r, 2 * r, 2 * r))
        self._draw_sizes(p)
        p.end()

    def _draw_grid(self, p: QPainter) -> None:
        step = next((s for s in (0.1, 0.5, 1.0, 5.0, 10.0, 50.0, 100.0, 500.0, 1000.0) if s * self.scale >= 7.0), 5000.0)
        major = step * 10.0 if step not in (0.5, 5.0, 50.0, 500.0) else step * 2.0 if step * self.scale >= 24.0 else step * 10.0
        (x0, y1), (x1, y0) = self.to_mm(QPointF(0, 0)), self.to_mm(QPointF(self.width(), self.height()))
        p.setFont(self.font())
        for spacing, color in ((step, QColor("#eef2f7")), (major, QColor("#d5dde8"))):
            p.setPen(QPen(color, 1))
            for n in range(math.floor(x0 / spacing), math.ceil(x1 / spacing) + 1):
                x = self.to_px(n * spacing, 0).x()
                p.drawLine(QPointF(x, 0), QPointF(x, self.height()))
            for n in range(math.floor(y0 / spacing), math.ceil(y1 / spacing) + 1):
                y = self.to_px(0, n * spacing).y()
                p.drawLine(QPointF(0, y), QPointF(self.width(), y))
        o = self.to_px(0, 0)
        p.setPen(QPen(QColor("#9db7ea"), 1.4))
        p.drawLine(QPointF(0, o.y()), QPointF(self.width(), o.y()))
        p.drawLine(QPointF(o.x(), 0), QPointF(o.x(), self.height()))
        p.setPen(GREY)
        for n in range(math.floor(x0 / major), math.ceil(x1 / major) + 1):
            p.drawText(QPointF(self.to_px(n * major, 0).x() + 3, self.height() - 4), f"{n * major:g}")
        for n in range(math.floor(y0 / major), math.ceil(y1 / major) + 1):
            p.drawText(QPointF(3, self.to_px(0, n * major).y() - 3), f"{n * major:g}")

    def _draw_path(self, p: QPainter) -> None:
        """Tracé en cours : segments posés, prochain segment sous le curseur et fermeture automatique en pointillés."""
        path, cur = self.sketch.path, self.cursor_mm
        dashed = QPen(BLUE, 1.4, Qt.DashLine)
        if self.pending is not None and cur is not None:
            p.setPen(dashed)
            a = self.pending
            if self.tool == "rect":
                p.drawRect(QRectF(self.to_px(*a), self.to_px(*cur)).normalized())
            elif self.tool == "circle":
                r = math.dist(a, cur) * self.scale
                p.drawEllipse(self.to_px(*a), r, r)
        if not path:
            return
        p.setPen(QPen(RED, 2.0))
        for a, b in zip(path, path[1:]):
            p.drawPolyline(QPolygonF([self.to_px(*q) for q in p2.segment_points(a, b, a[2], 4.0)] + [self.to_px(b[0], b[1])]))
        if self.tool not in ("line", "arc") or cur is None:
            return
        last = path[-1]
        p.setPen(QPen(BLUE, 1.6))
        if self.pending is not None:
            bulge = p2.bulge_through(last, self.pending, cur)
            p.drawPolyline(QPolygonF([self.to_px(*q) for q in p2.segment_points(last, self.pending, bulge, 4.0)] + [self.to_px(*self.pending)]))
            end = self.pending
        else:
            p.drawLine(self.to_px(last[0], last[1]), self.to_px(*cur))
            end = cur
            p.drawText(self.to_px(*cur) + QPointF(12, -10), f"{math.dist(last[:2], cur):.2f} mm")
        if len(path) >= 2:
            p.setPen(dashed)
            p.drawLine(self.to_px(*end), self.to_px(path[0][0], path[0][1]))

    def _draw_sizes(self, p: QPainter) -> None:
        """Encombrement coté autour de la forme."""
        contours = self.sketch.closed()
        if not contours:
            return
        x0, x1, y0, y1 = p2.bounds(contours)
        a, b = self.to_px(x0, y1), self.to_px(x1, y0)
        p.setPen(QPen(QColor("#0a6074"), 1.2))
        top, left = a.y() - 16, a.x() - 16
        p.drawLine(QPointF(a.x(), top), QPointF(b.x(), top))
        p.drawLine(QPointF(left, a.y()), QPointF(left, b.y()))
        for q in (QPointF(a.x(), top), QPointF(b.x(), top)):
            p.drawLine(q + QPointF(0, -4), q + QPointF(0, 4))
        for q in (QPointF(left, a.y()), QPointF(left, b.y())):
            p.drawLine(q + QPointF(-4, 0), q + QPointF(4, 0))
        fm = p.fontMetrics()
        text = f"{x1 - x0:.2f}"
        p.drawText(QPointF((a.x() + b.x() - fm.horizontalAdvance(text)) / 2.0, top - 5), text)
        text = f"{y1 - y0:.2f}"
        p.drawText(QPointF(left - fm.horizontalAdvance(text) - 6, (a.y() + b.y()) / 2.0 + 4), text)


class ShapeCreator(QDialog):
    shapeReady = Signal(list, str)  # contours fermés (mm, origine de la forme), nom

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Créateur d'empreinte / forme spécifique")
        self.setWindowIcon(icon("shape_editor"))
        self.setWindowFlag(Qt.WindowMaximizeButtonHint, True)
        self.resize(980, 660)
        self._syncing = False
        self._imported: list[p2.Contour] = []
        self.canvas = Canvas()
        self.canvas.edited.connect(self._refresh)
        self.canvas.refused.connect(self._warn)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._draw_tab(), icon("shape_editor"), "Tracé")
        self.tabs.addTab(self._import_tab(), icon("import"), "DXF / SVG")
        self.tabs.addTab(self._standard_tab(), icon("shape_profile"), "Normalisées")
        self.tabs.currentChanged.connect(self._on_tab)
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.addWidget(self.canvas, 1)
        self.hint = QLabel()
        self.hint.setObjectName("hint")
        self.hint.setWordWrap(True)
        rv.addWidget(self.hint)
        split = QSplitter()
        split.addWidget(self.tabs)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setChildrenCollapsible(False)
        split.setSizes([350, 630])
        root = QVBoxLayout(self)
        root.addWidget(split, 1)
        root.addLayout(self._footer())
        for b in self.findChildren(QPushButton):
            b.setAutoDefault(False)  # Entrée ferme le contour en cours, elle ne valide pas la fenêtre
        self._choose_tool("line")
        self._refresh()

    # ---------------------------------------------------------------- pied de fenêtre
    def _footer(self) -> QVBoxLayout:
        v = QVBoxLayout()
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        v.addWidget(self.summary)
        row = QHBoxLayout()
        row.addWidget(QLabel("Nom"))
        self.name = QLineEdit()
        self.name.setPlaceholderText("Forme spécifique")
        self.name.setMaximumWidth(260)
        row.addWidget(self.name, 1)
        self.recenter = QCheckBox("Centrer sur l'origine")
        self.recenter.setToolTip("Le milieu de la forme devient son point de pose (« centre de la découpe »)")
        self.recenter.setChecked(True)
        row.addWidget(self.recenter)
        row.addStretch(1)
        fit = QPushButton("Cadrer")
        fit.setIcon(icon("fit"))
        fit.clicked.connect(self.canvas.fit)
        row.addWidget(fit)
        close = QPushButton("Fermer")
        close.clicked.connect(self.close)
        row.addWidget(close)
        self.use = QPushButton("Utiliser cette forme")
        self.use.setObjectName("primary")
        self.use.clicked.connect(self._accept_shape)
        row.addWidget(self.use)
        v.addLayout(row)
        return v

    # ---------------------------------------------------------------- 1. tracé
    def _draw_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        grid = QGridLayout()
        grid.setSpacing(4)
        self.tool_group = QButtonGroup(self)
        self.tool_buttons = {}
        for n, (key, label, ic, tip) in enumerate(TOOLS):
            b = QToolButton()
            b.setIcon(icon(ic))
            b.setIconSize(QSize(20, 20))
            b.setText(label)
            b.setToolTip(tip)
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.setCheckable(True)
            b.setObjectName("choice")
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            b.clicked.connect(lambda _c=False, k=key: self._choose_tool(k))
            self.tool_group.addButton(b)
            self.tool_buttons[key] = b
            grid.addWidget(b, n // 3, n % 3)
        v.addLayout(grid)
        f = QFormLayout()
        self.snap = QComboBox()
        for s in (0.1, 0.5, 1.0, 2.5, 5.0, 10.0):
            self.snap.addItem(f"{s:g} mm", s)
        self.snap.setCurrentIndex(2)
        self.snap.setToolTip("Pas d'accrochage (Alt : position libre)")
        self.snap.currentIndexChanged.connect(lambda _i: setattr(self.canvas, "snap", self.snap.currentData()))
        f.addRow("Accrochage", self.snap)
        self.corner = _spin(1.0, 0.01, 500.0)
        self.corner.setToolTip("Rayon du congé ou cote du chanfrein, appliqué au sommet cliqué")
        self.corner.valueChanged.connect(lambda val: setattr(self.canvas, "corner_size", val))
        f.addRow("Congé / chanfrein", self.corner)
        v.addLayout(f)

        g = QGroupBox("Coordonnées (mm)")
        gv = QVBoxLayout(g)
        row = QHBoxLayout()
        self.add_x, self.add_y = _spin(0.0, -5000, 5000, 1.0, 2, ""), _spin(0.0, -5000, 5000, 1.0, 2, "")
        for label, s in (("X", self.add_x), ("Y", self.add_y)):
            row.addWidget(QLabel(label))
            row.addWidget(s, 1)
        add = QPushButton("Ajouter")
        add.setToolTip("Ajoute ce point au tracé en cours")
        add.clicked.connect(self._add_typed_point)
        row.addWidget(add)
        gv.addLayout(row)
        self.which = QComboBox()
        self.which.currentIndexChanged.connect(lambda _i: None if self._syncing else self._fill_table())
        gv.addWidget(self.which)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["X", "Y", "Rayon arc"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.verticalHeader().setDefaultSectionSize(22)
        self.table.setMinimumHeight(110)
        self.table.setToolTip("Rayon arc : 0 = segment droit jusqu'au point suivant ; négatif = bombé de l'autre côté")
        self.table.itemChanged.connect(self._table_edited)
        self.table.itemSelectionChanged.connect(self._table_selected)
        gv.addWidget(self.table, 1)
        row = QHBoxLayout()
        for text, tip, slot in (("Coller une liste", "Presse-papiers : une paire X Y par ligne, par exemple « 12,5 ; 3 »", self._paste),
                                ("Fermer", "Referme le tracé en cours", self._close_path), ("Retirer", "Retire le sommet choisi", self._remove_vertex)):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            row.addWidget(b)
        gv.addLayout(row)
        v.addWidget(g, 1)
        row = QHBoxLayout()
        undo = QPushButton("Annuler")
        undo.setIcon(icon("undo"))
        undo.setToolTip("Annuler la dernière modification du tracé (Ctrl+Z)")
        undo.clicked.connect(self.canvas.undo)
        clear = QPushButton("Tout effacer")
        clear.setIcon(icon("delete"))
        clear.clicked.connect(lambda: self._replace([]))
        row.addWidget(undo)
        row.addWidget(clear)
        v.addLayout(row)
        return w

    def _choose_tool(self, key: str) -> None:
        self.tool_buttons[key].setChecked(True)
        self.canvas.set_tool(key)
        self.hint.setText(f"{HINTS[key]}. Molette : zoom, bouton central : déplacer la vue, Alt : sans accrochage")

    def _add_typed_point(self) -> None:
        self.canvas.sketch.add_point(self.add_x.value(), self.add_y.value())
        self._refresh()
        self.canvas.update()

    def _close_path(self) -> None:
        if not self.canvas.sketch.close():
            self._warn("Il faut au moins trois points pour fermer un contour")
            return
        self._refresh()
        self.canvas.update()

    def _remove_vertex(self) -> None:
        c = self.canvas
        if c.selected is None:
            self._warn("Choisissez d'abord un sommet, dans la liste ou sur le dessin")
            return
        c.sketch.delete(*c.selected)
        c.selected = None
        self._refresh()
        c.update()

    @crashlog.guarded("Liste de coordonnées")
    def _paste(self) -> None:
        try:
            points = p2.parse_points(QGuiApplication.clipboard().text())
        except ValueError as exc:
            self._warn(f"Liste de coordonnées : {exc}")
            return
        if len(points) < 3:
            self._warn("Le presse-papiers ne contient pas une liste d'au moins trois points X Y")
            return
        if math.dist(points[0], points[-1]) < 1e-6:
            points.pop()
        self.canvas.sketch.add_contour(p2.polygon(points))
        self._refresh()
        self.canvas.fit()

    @crashlog.guarded("Coordonnées du contour")
    def _table_edited(self, item) -> None:
        if self._syncing:
            return
        k, i = self.which.currentData(), item.row()
        s = self.canvas.sketch
        problem = None
        try:
            value = float(item.text().replace(",", "."))
            if item.column() == 2:
                s.set_radius(k, i, value)
            else:
                v = s.vertices(k)[i]
                s.save()
                s.move(k, i, *((value, v[1]) if item.column() == 0 else (v[0], value)))
        except ValueError as exc:
            problem = str(exc) if item.column() == 2 and "rayon" in str(exc) else "Saisissez un nombre"
        self._refresh()
        if problem:
            self._warn(problem)
        self.canvas.update()

    def _table_selected(self) -> None:
        if not self._syncing and self.table.currentRow() >= 0 and self.which.currentData() is not None:
            self.canvas.selected = (self.which.currentData(), self.table.currentRow())
            self.canvas.update()

    def _fill_table(self) -> None:
        k = self.which.currentData()
        s = self.canvas.sketch
        pts = s.vertices(k) if k is not None and k <= len(s.contours) else []
        self._syncing = True
        try:
            shown = pts[:500]  # au-delà, un contour importé se retouche dans son logiciel d'origine
            self.table.setRowCount(len(shown))
            for r, v in enumerate(shown):
                for c, value in enumerate((v[0], v[1], s.radius(k, r))):
                    text = f"{value:.3f}".rstrip("0").rstrip(".").replace("-0", "0") if abs(value) < 5e-4 else f"{value:.3f}".rstrip("0").rstrip(".")
                    it = self.table.item(r, c)
                    if it is None:
                        self.table.setItem(r, c, QTableWidgetItem(text))
                    elif it.text() != text:
                        it.setText(text)
            sel = self.canvas.selected
            if sel is not None and sel[0] == k and sel[1] < len(shown):
                self.table.selectRow(sel[1])
            else:
                self.table.clearSelection()
        finally:
            self._syncing = False

    # ---------------------------------------------------------------- 2. DXF / SVG
    def _import_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        b = QPushButton("Choisir un fichier DXF ou SVG…")
        b.setIcon(icon("open"))
        b.clicked.connect(self._browse)
        v.addWidget(b)
        self.file_label = QLabel("Le contour est lu à l'échelle 1:1 en millimètres. Les tronçons sont reliés, les textes et cotes ignorés.")
        self.file_label.setWordWrap(True)
        self.file_label.setObjectName("hint")
        v.addWidget(self.file_label)
        v.addWidget(QLabel("Contours fermés trouvés"))
        self.found = QListWidget()
        self.found.itemChanged.connect(lambda _it: None if self._syncing else self._use_imported())
        v.addWidget(self.found, 1)
        f = QFormLayout()
        self.factor = _spin(1.0, 0.0001, 10000.0, 0.1, 4, "")
        self.factor.setPrefix("× ")
        self.factor.setToolTip("1 = 1:1 en mm. À changer seulement si le fichier a été enregistré dans une autre unité")
        self.factor.valueChanged.connect(lambda _v: self._use_imported())
        f.addRow("Échelle", self.factor)
        self.turn = _spin(0.0, -360.0, 360.0, 15.0, 2, " °")
        self.turn.valueChanged.connect(lambda _v: self._use_imported())
        f.addRow("Rotation", self.turn)
        v.addLayout(f)
        return w

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Importer un contour", "", "Contours 2D (*.dxf *.svg)")
        if path:
            self.load_file(path)

    @crashlog.guarded("Import DXF / SVG")
    def load_file(self, path: str | Path) -> bool:
        path = Path(path)
        try:
            result = import_contours(path)
        except (ContourImportError, OSError) as exc:
            self._warn(f"{path.name} : {exc}")
            return False
        self._imported = result.contours
        self._syncing = True
        try:
            self.factor.setValue(1.0)
            self.turn.setValue(0.0)
            self.found.clear()
            for c, outer in zip(result.contours, p2.outermost(result.contours)):
                circle = p2.as_circle(c)
                x0, x1, y0, y1 = p2.bounds([c])
                it = QListWidgetItem(f"Cercle Ø {circle[2]:.2f} mm" if circle else f"Contour {x1 - x0:.2f} × {y1 - y0:.2f} mm ({len(c)} sommets)")
                it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
                it.setCheckState(Qt.Checked if outer else Qt.Unchecked)
                if not outer:
                    it.setToolTip("À l'intérieur d'un autre contour : déjà retiré avec lui")
                self.found.addItem(it)
        finally:
            self._syncing = False
        self.file_label.setText("\n".join([path.name, *(n[:1].upper() + n[1:] for n in result.notes)]))
        self.name.setText(path.stem)
        self._use_imported()
        return True

    def _use_imported(self) -> None:
        if self._syncing or not self._imported:
            return
        chosen = [c for i, c in enumerate(self._imported) if self.found.item(i).checkState() == Qt.Checked]
        self._replace([p2.transformed(c, angle=self.turn.value(), scale=self.factor.value()) for c in chosen])

    # ---------------------------------------------------------------- 3. formes normalisées
    def _standard_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        self.shapes = QTreeWidget()
        self.shapes.setHeaderHidden(True)
        families: dict[str, QTreeWidgetItem] = {}
        for shape in SHAPES.values():
            if shape.family not in families:
                families[shape.family] = QTreeWidgetItem([shape.family])
                families[shape.family].setFlags(Qt.ItemIsEnabled)
                self.shapes.addTopLevelItem(families[shape.family])
            it = QTreeWidgetItem([shape.label])
            it.setIcon(0, icon("shape_profile"))
            it.setData(0, Qt.UserRole, shape.key)
            it.setToolTip(0, shape.label)
            families[shape.family].addChild(it)
        self.shapes.expandAll()
        self.shapes.currentItemChanged.connect(lambda it, _old: self._pick_standard(it.data(0, Qt.UserRole) if it else None))
        v.addWidget(self.shapes, 1)
        g = QGroupBox("Cotes (mm)")
        self._fields_form = QFormLayout(g)
        self.fields: dict[str, NumberSpin] = {}
        for key, (label, lo) in FIELDS.items():
            s = _spin(0.0, lo, 1000.0, 0.1, 2)
            s.valueChanged.connect(lambda _v: None if self._syncing else self._apply_standard())
            self.fields[key] = s
            self._fields_form.addRow(label, s)
        v.addWidget(g)
        self.note = QLabel()
        self.note.setObjectName("hint")
        self.note.setWordWrap(True)
        v.addWidget(self.note)
        self._standard: str | None = None
        self._show_fields({})
        return w

    def _show_fields(self, params: dict) -> None:
        for key, s in self.fields.items():
            self._fields_form.setRowVisible(s, key in params)

    @crashlog.guarded("Forme normalisée")
    def _pick_standard(self, key: str | None) -> None:
        if key is None:
            return
        shape = SHAPES[key]
        self._standard = key
        self._syncing = True
        try:
            for k, value in shape.params.items():
                self.fields[k].setValue(value)
        finally:
            self._syncing = False
        self._show_fields(shape.params)
        self.note.setText(shape.note)
        self.name.setText(shape.label.split(" — ")[0])
        self._apply_standard()
        self.canvas.fit()

    def _apply_standard(self) -> None:
        if self._standard is None:
            return
        shape = SHAPES[self._standard]
        try:
            self._replace(shape.contours({k: self.fields[k].value() for k in shape.params}), fit=False)
        except ValueError as exc:
            self._warn(str(exc)[:1].upper() + str(exc)[1:])

    # ---------------------------------------------------------------- état commun
    def start(self, contours=(), name: str = "", recenter: bool = True) -> None:
        """Ouvre la fenêtre sur une forme existante (ou vide)."""
        self.canvas.sketch = p2.Sketch(contours or ())
        self.canvas.selected = self.canvas.pending = None
        self.name.setText(name)
        self.recenter.setChecked(recenter)
        self._refresh()
        self.show()
        self.raise_()
        self.activateWindow()
        self.canvas.fit()
        self.canvas.setFocus()

    def _on_tab(self, index: int) -> None:
        if index == 0:
            self._choose_tool("edit" if self.canvas.sketch.contours else "line")
        else:
            self.canvas.set_tool("edit")
            self.hint.setText("Aperçu de la découpe. La forme reste modifiable ensuite dans l'onglet « Tracé »")

    def _replace(self, contours, fit: bool = True) -> None:
        self.canvas.selected = self.canvas.pending = None
        self.canvas.sketch.replace(contours)
        self._refresh()
        if fit:
            self.canvas.fit()
        self.canvas.update()

    def _warn(self, text: str) -> None:
        self.summary.setText(f"<span style='color:#b42318'>⚠ {text}</span>")

    def contours(self) -> list[p2.Contour]:
        return self.canvas.sketch.closed()

    @crashlog.guarded("Créateur de formes")
    def _refresh(self) -> None:
        s = self.canvas.sketch
        self._syncing = True
        try:
            wanted = [(f"Contour {i + 1}" + (f" — cercle Ø {p2.as_circle(c)[2]:.2f}" if p2.as_circle(c) else f" — {len(c)} sommets"), i)
                      for i, c in enumerate(s.contours)]
            if s.path:
                wanted.append((f"Tracé en cours — {len(s.path)} point(s)", len(s.contours)))
            current = self.canvas.selected[0] if self.canvas.selected else len(s.contours) if s.path else self.which.currentData()
            self.which.clear()
            for label, i in wanted:
                self.which.addItem(label, i)
            self.which.setCurrentIndex(max(0, self.which.findData(current)) if wanted else -1)
        finally:
            self._syncing = False
        self._fill_table()
        contours = self.contours()
        problems = p2.errors(contours)
        self.use.setEnabled(not problems)
        if not contours:
            self.summary.setText("Aucun contour fermé pour l'instant.")
            return
        x0, x1, y0, y1 = p2.bounds(contours)
        text = f"<b>{x1 - x0:.2f} × {y1 - y0:.2f} mm</b> · aire {sum(abs(p2.area(c)) for c in contours):.2f} mm² · périmètre " \
               f"{sum(p2.length(c) for c in contours):.2f} mm · {len(contours)} contour(s)"
        if s.path:
            text += " · le tracé en cours sera fermé automatiquement"
        if problems:
            text += f"<br><span style='color:#b42318'>⚠ {' ; '.join(problems)[:1].upper() + ' ; '.join(problems)[1:]}</span>"
        self.summary.setText(text)

    @crashlog.guarded("Créateur de formes")
    def _accept_shape(self) -> None:
        contours = self.contours()
        problems = p2.errors(contours)
        if problems:
            self._warn(" ; ".join(problems))
            return
        if self.recenter.isChecked():
            contours = p2.centered(contours)
        self.shapeReady.emit(contours, self.name.text().strip() or "Forme spécifique")
        self.close()

    def keyPressEvent(self, ev) -> None:
        if ev.key() in (Qt.Key_Return, Qt.Key_Enter):
            ev.accept()  # jamais de validation accidentelle depuis un champ
            return
        super().keyPressEvent(ev)
