"""Fenêtre « Export 2D (SVG / DXF) » : pièces à projeter, orientation, aperçu vectoriel à l'échelle, enregistrement.

La fenêtre n'est pas modale : on peut changer de face, masquer ou déplacer une pièce dans la vue 3D, l'aperçu suit.
"""
from __future__ import annotations

import copy
import os
from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QPainter, QPen
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtSvgWidgets import QGraphicsSvgItem
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QDialog,
    QFileDialog,
    QGraphicsScene,
    QGraphicsView,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core import crashlog
from ..core import exporters as X
from ..core import transform as tf
from ..core.assembly import Group
from ..core.exporters.projection import VIEWS, Drawing, add_axes, add_dimensions, project_parts
from ..render.camera import camera_frame
from .icons import icon

ROLE_ID = Qt.UserRole

#: orientation -> (libellé, icône, ligne, colonne) ; disposition en développé, comme un cube déplié
ORIENTATIONS = {
    "top": ("Dessus", "view_top", 0, 1),
    "left": ("Gauche", "view_left", 1, 0),
    "front": ("Face Avant", "view_front", 1, 1),
    "right": ("Droite", "view_right", 1, 2),
    "back": ("Face Arrière", "view_back", 1, 3),
    "bottom": ("Dessous", "view_bottom", 2, 1),
}
EXTRA_ORIENTATIONS = {
    "face": ("Face sélectionnée", "footprint"),
    "iso": ("Isométrique", "view_iso"),
    "camera": ("Vue actuelle", "camera"),
}


class DrawingView(QGraphicsView):
    """Aperçu vectoriel : molette pour zoomer, glisser pour déplacer, double-clic pour tout voir."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.Antialiasing)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setBackgroundBrush(QBrush(QColor("#e6eaf0")))
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._renderer: QSvgRenderer | None = None
        self._zoomed = False

    def show_svg(self, svg: str) -> None:
        self.scene().clear()
        renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")), self)
        box = renderer.viewBoxF()
        sheet = self.scene().addRect(QRectF(0, 0, box.width(), box.height()), QPen(QColor("#b8c1d0"), 0), QBrush(Qt.white))
        item = QGraphicsSvgItem()
        item.setSharedRenderer(renderer)
        # l'élément adopte la taille du document en pixels : on le ramène à 1 unité de scène = 1 mm
        size = item.boundingRect()
        if size.width() > 0:
            item.setScale(box.width() / size.width())
        self.scene().addItem(item)
        self.scene().setSceneRect(sheet.rect().adjusted(-box.width(), -box.height(), box.width(), box.height()))
        if self._renderer is not None:
            self._renderer.deleteLater()
        self._renderer = renderer
        self._sheet = sheet.rect()
        if not self._zoomed:
            self.fit()

    def clear(self) -> None:
        self.scene().clear()
        self._sheet = None

    def fit(self) -> None:
        self._zoomed = False
        if getattr(self, "_sheet", None) is not None:
            m = 0.03 * max(self._sheet.width(), self._sheet.height())
            self.fitInView(self._sheet.adjusted(-m, -m, m, m), Qt.KeepAspectRatio)

    def wheelEvent(self, ev) -> None:
        self._zoomed = True
        f = 1.2 ** (ev.angleDelta().y() / 120.0)
        self.scale(f, f)

    def mouseDoubleClickEvent(self, _ev) -> None:
        self.fit()

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        if not self._zoomed:
            self.fit()


class Export2DDialog(QDialog):
    def __init__(self, controller, viewport, parent=None, ids: list[str] | None = None, view: str = "front"):
        super().__init__(parent)
        self.ctl = controller
        self.viewport = viewport
        self.setWindowTitle("Export 2D (SVG / DXF)")
        self.setWindowIcon(icon("export2d"))
        self.setWindowFlag(Qt.WindowMaximizeButtonHint, True)
        self.resize(1120, 700)
        self._cache: tuple | None = None  # (clé, projection sans axes ni cotes)
        self._drawing: Drawing | None = None
        self._filling = False
        lay = QHBoxLayout(self)
        left = QVBoxLayout()
        left.addWidget(self._parts_box(), 1)
        left.addWidget(self._orientation_box())
        left.addWidget(self._options_box())
        side = QWidget()
        side.setLayout(left)
        side.setFixedWidth(350)
        left.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(side)
        right = QVBoxLayout()
        head = QHBoxLayout()
        self.size_label = QLabel()
        self.size_label.setObjectName("title")
        head.addWidget(self.size_label, 1)
        fit = QToolButton()
        fit.setIcon(icon("fit"))
        fit.setToolTip("Voir toute la feuille (double-clic)")
        head.addWidget(fit)
        right.addLayout(head)
        self.preview = DrawingView()
        fit.clicked.connect(lambda: self.preview.fit())
        right.addWidget(self.preview, 1)
        self.info = QLabel()
        self.info.setObjectName("hint")
        self.info.setWordWrap(True)
        right.addWidget(self.info)
        row = QHBoxLayout()
        close = QPushButton("Fermer")
        close.clicked.connect(lambda: self.close())
        row.addWidget(close)
        row.addStretch(1)
        self.dxf_button = QPushButton("Enregistrer en DXF")
        self.dxf_button.clicked.connect(lambda: self.save("dxf"))
        self.svg_button = QPushButton("Enregistrer en SVG (1:1 mm)")
        self.svg_button.setObjectName("primary")
        self.svg_button.clicked.connect(lambda: self.save("svg"))
        for b in (self.dxf_button, self.svg_button):
            b.setIcon(icon("export", "#ffffff" if b is self.svg_button else "#2d3748"))
            b.setAutoDefault(False)
            row.addWidget(b)
        close.setAutoDefault(False)
        right.addLayout(row)
        lay.addLayout(right, 1)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(120)
        self._timer.timeout.connect(self.update_preview)
        controller.documentChanged.connect(lambda _p: self._on_document())
        controller.documentReset.connect(self._on_document)
        viewport.facePicked.connect(lambda _p, _f: self._on_face())
        self.start(ids, view)

    # ---------------------------------------------------------------- construction
    def _parts_box(self) -> QGroupBox:
        g = QGroupBox("Pièces à projeter")
        v = QVBoxLayout(g)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.itemChanged.connect(lambda _it, _c: None if self._filling else self._timer.start())
        v.addWidget(self.tree, 1)
        row = QHBoxLayout()
        for text, fn in (("Tout", lambda: self.check(None)), ("Aucune", lambda: self.check([])),
                         ("Sélection 3D", lambda: self.check(list(self.ctl.selection)))):
            b = QPushButton(text)
            b.setAutoDefault(False)
            b.clicked.connect(lambda _c=False, f=fn: f())
            row.addWidget(b)
        v.addLayout(row)
        return g

    def _orientation_box(self) -> QGroupBox:
        g = QGroupBox("Orientation")
        v = QVBoxLayout(g)
        grid = QGridLayout()
        grid.setSpacing(4)
        self.view_group = QButtonGroup(self)
        self.view_buttons: dict[str, QToolButton] = {}
        for code, (label, ic, r, c) in ORIENTATIONS.items():
            grid.addWidget(self._view_button(code, label, ic, Qt.ToolButtonTextUnderIcon, QSize(26, 26)), r, c)
        for c in range(4):
            grid.setColumnStretch(c, 1)
        v.addLayout(grid)
        row = QGridLayout()
        row.setSpacing(4)
        for i, (code, (label, ic)) in enumerate(EXTRA_ORIENTATIONS.items()):
            b = self._view_button(code, label, ic, Qt.ToolButtonTextBesideIcon, QSize(18, 18))
            row.addWidget(b, *((0, 0, 1, 2) if i == 0 else (1, i - 1)))
        v.addLayout(row)
        self.view_buttons["face"].setToolTip("Face plane cliquée en dernier dans la vue 3D (cette fenêtre reste ouverte)")
        return g

    def _view_button(self, code: str, label: str, ic: str, style, size: QSize) -> QToolButton:
        b = QToolButton()
        b.setText(label)
        b.setIcon(icon(ic))
        b.setIconSize(size)
        b.setToolButtonStyle(style)
        b.setCheckable(True)
        b.setObjectName("choice")
        b.setSizePolicy(b.sizePolicy().Policy.Expanding, b.sizePolicy().Policy.Fixed)
        b.clicked.connect(lambda _c=False, k=code: self.set_view(k))
        self.view_group.addButton(b)
        self.view_buttons[code] = b
        return b

    def _options_box(self) -> QGroupBox:
        g = QGroupBox("Tracé")
        v = QVBoxLayout(g)
        self.hidden = QCheckBox("Arêtes cachées en pointillés")
        self.axes = QCheckBox("Croix d'axes sur les perçages")
        self.dims = QCheckBox("Cotes (encombrement L × H et diamètres)")
        self.layers = QCheckBox("Calques groupés pour Visio (SVG)")
        self.layers.setToolTip("Un groupe par nature de trait : contours, perçages, axes, arêtes cachées, cotes")
        self.axes.setChecked(True)
        self.dims.setChecked(True)
        self.layers.setChecked(True)
        for c in (self.hidden, self.axes, self.dims, self.layers):
            c.toggled.connect(lambda _on: self._timer.start())
            v.addWidget(c)
        return g

    # ---------------------------------------------------------------- pièces
    def start(self, ids: list[str] | None, view: str | None = None) -> None:
        """(Ré)ouvre la fenêtre sur des pièces données ; ``None`` = toutes les pièces visibles."""
        self._fill_tree(None)
        self.check(ids)
        self.set_view(view or self.view)

    def _fill_tree(self, checked: set[str] | None) -> None:
        asm = self.ctl.document.assembly
        self._filling = True
        try:
            self.tree.clear()

            def add(nid, parent):
                node = asm.nodes[nid]
                it = QTreeWidgetItem(parent, [node.name])
                it.setData(0, ROLE_ID, nid)
                group = isinstance(node, Group)
                it.setIcon(0, icon("group" if group else "part_gen" if node.source.kind == "generated" else "part_lib"))
                flags = Qt.ItemIsEnabled | Qt.ItemIsUserCheckable | Qt.ItemIsSelectable
                it.setFlags(flags | Qt.ItemIsAutoTristate if group else flags)
                if group:
                    for c in node.children:
                        add(c, it)
                    it.setExpanded(True)
                else:
                    on = asm.is_visible(nid) if checked is None else nid in checked
                    it.setCheckState(0, Qt.Checked if on else Qt.Unchecked)

            for nid in asm.roots:
                add(nid, self.tree.invisibleRootItem())
        finally:
            self._filling = False

    def _part_items(self) -> list[QTreeWidgetItem]:
        out, stack = [], [self.tree.invisibleRootItem()]
        asm = self.ctl.document.assembly
        while stack:
            it = stack.pop()
            nid = it.data(0, ROLE_ID)
            if nid in asm.nodes and not isinstance(asm.nodes[nid], Group):
                out.append(it)
            stack += [it.child(i) for i in range(it.childCount())]
        return out

    def checked_ids(self) -> list[str]:
        on = {it.data(0, ROLE_ID) for it in self._part_items() if it.checkState(0) == Qt.Checked}
        return [p.id for p in self.ctl.document.assembly.parts() if p.id in on]

    def check(self, ids: list[str] | None) -> None:
        """Coche les pièces de ``ids`` (groupes compris) ; ``None`` = toutes les pièces visibles."""
        asm = self.ctl.document.assembly
        if ids is None:
            wanted = {p.id for p in asm.parts() if asm.is_visible(p.id)}
        else:
            wanted = {p.id for nid in ids if nid in asm.nodes for p in asm.parts_under(nid)}
        self._filling = True
        try:
            for it in self._part_items():
                it.setCheckState(0, Qt.Checked if it.data(0, ROLE_ID) in wanted else Qt.Unchecked)
        finally:
            self._filling = False
        self._timer.start()

    @crashlog.guarded("Export 2D")
    def _on_document(self) -> None:
        known = {it.data(0, ROLE_ID) for it in self._known_items()}
        checked = {it.data(0, ROLE_ID) for it in self._known_items() if it.checkState(0) == Qt.Checked}
        asm = self.ctl.document.assembly
        checked |= {p.id for p in asm.parts() if p.id not in known and asm.is_visible(p.id)}  # pièce ajoutée entre-temps
        self._cache = None
        self._fill_tree(checked)
        self._timer.start()

    def _known_items(self) -> list[QTreeWidgetItem]:
        out, stack = [], [self.tree.invisibleRootItem()]
        while stack:
            it = stack.pop()
            if it.childCount() == 0 and it.data(0, ROLE_ID):
                out.append(it)
            stack += [it.child(i) for i in range(it.childCount())]
        return out

    # ---------------------------------------------------------------- orientation
    @property
    def view(self) -> str:
        return next((k for k, b in self.view_buttons.items() if b.isChecked()), "front")

    def set_view(self, code: str) -> None:
        self.view_buttons[code if code in self.view_buttons else "front"].setChecked(True)
        if code == "camera":
            self._cache = None  # la caméra a pu bouger depuis
        self.preview._zoomed = False
        self._timer.start()

    def _on_face(self) -> None:
        if self.isVisible() and self.view == "face":
            self._timer.start()

    def _frame(self) -> tuple[tf.Vec, tf.Vec, str]:
        """(direction vers l'observateur, axe horizontal de la feuille, titre)."""
        view = self.view
        if view in VIEWS:
            return VIEWS[view]
        if view == "camera":
            d, x = camera_frame(self.viewport.renderer.GetActiveCamera())
            return d, x, "Vue actuelle"
        from ..core.workshop import FaceFrame

        face = self.viewport.last_face
        doc = self.ctl.document
        if face is None or face[0] not in doc.assembly.nodes:
            raise ValueError("Cliquez d'abord une face plane dans la vue 3D : cette fenêtre peut rester ouverte.")
        part = doc.assembly.part(face[0])
        infos = doc.provider.topology(part).face_infos()
        info = infos[face[1]] if face[1] < len(infos) else None
        if info is None or info.kind != "plane":
            raise ValueError("La face sélectionnée n'est pas plane : cliquez une face plane dans la vue 3D.")
        W = doc.assembly.world(part.id)
        fr = FaceFrame.from_face(info, W)
        return tf.normalize(tf.apply_vector(W, fr.normal)), tf.normalize(tf.apply_vector(W, fr.xdir)), f"{part.name} — face sélectionnée"

    # ---------------------------------------------------------------- dessin
    def drawing(self) -> Drawing:
        """Dessin complet selon les réglages ; la projection n'est recalculée que si elle change."""
        ids = self.checked_ids()
        if not ids:
            raise ValueError("Cochez au moins une pièce à projeter.")
        d, x, title = self._frame()
        key = (tuple(ids), tuple(round(c, 9) for c in (*d, *x)), self.hidden.isChecked())
        if self._cache is None or self._cache[0] != key:
            self._cache = (key, project_parts(self.ctl.document, ids, d, x, self.hidden.isChecked(), title))
        dr = copy.copy(self._cache[1])
        dr.entities = list(dr.entities)
        if not dr.entities:
            raise ValueError("Rien à dessiner pour cette orientation.")
        self._extent = dr.bounds()
        if self.axes.isChecked():
            add_axes(dr)
        if self.dims.isChecked():
            add_dimensions(dr)
        return dr

    def update_preview(self) -> None:
        if not self.isVisible():
            return
        self._timer.stop()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self._drawing = self.drawing()
            self.preview.show_svg(X.drawing_to_svg(self._drawing))
            x0, y0, x1, y1 = self._extent
            self.size_label.setText(f"{self._drawing.title} — {x1 - x0:.2f} × {y1 - y0:.2f} mm")
            holes = len({(round(e.cx, 3), round(e.cy, 3)) for e in self._drawing.layer("percages")})
            self.info.setText(f"Échelle 1:1 en millimètres · {len(self.checked_ids())} pièce(s) · {holes} perçage(s) circulaire(s) · "
                              "Molette : zoom · Glisser : déplacer · Double-clic : tout voir")
        except ValueError as exc:
            self._nothing(str(exc))
        except Exception as exc:
            crashlog.log_exception("Aperçu de l'export 2D", exc)
            self._nothing(f"Aperçu indisponible : {crashlog.summary(exc)}")
        finally:
            QApplication.restoreOverrideCursor()
        for b in (self.svg_button, self.dxf_button):
            b.setEnabled(self._drawing is not None)

    def _nothing(self, message: str) -> None:
        self._drawing = None
        self.preview.clear()
        self.size_label.setText("Aucun aperçu")
        self.info.setText(message)

    def showEvent(self, ev) -> None:
        super().showEvent(ev)
        self._timer.start()

    # ---------------------------------------------------------------- enregistrement
    def _default_dir(self) -> str:
        s, path = self.ctl.settings, self.ctl.document.path
        if s.exports_dir and os.path.isdir(s.exports_dir):
            return s.exports_dir
        return str(path.parent if path else Path.home())

    def save(self, fmt: str, path: Path | str | None = None) -> Path | None:
        doc = self.ctl.document
        if path is None:
            base = doc.path.stem if doc.path else doc.assembly.name
            label = {**ORIENTATIONS, **EXTRA_ORIENTATIONS}[self.view][0].lower().replace(" ", "_")
            chosen, _f = QFileDialog.getSaveFileName(self, f"Enregistrer en {fmt.upper()}", str(Path(self._default_dir()) / f"{base}_{label}.{fmt}"),
                                                     "SVG (*.svg)" if fmt == "svg" else "DXF (*.dxf)")
            if not chosen:
                return None
            path = chosen
        path = Path(path)
        if path.suffix.lower() != f".{fmt}":
            path = path.with_suffix(f".{fmt}")
        try:
            dr = self.drawing()
            if fmt == "svg":
                X.export_svg(dr, path, grouped=self.layers.isChecked())
            else:
                X.export_dxf(dr, path)
        except ValueError as exc:
            self.info.setText(f"⚠ {exc}")
            return None
        except Exception as exc:
            crashlog.log_exception("Export 2D", exc, notify=False)
            self.info.setText(f"⚠ {path.name} n'a pas pu être enregistré : {crashlog.summary(exc)}")
            return None
        self.info.setText(f"✔ Enregistré : {path}")
        self.ctl.status(f"Export terminé : {path}", 8000)
        return path
