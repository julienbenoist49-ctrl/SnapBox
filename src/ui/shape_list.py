"""Formes partagées ``.sshp`` en miniatures : un clic suffit pour en choisir une (atelier d'usinage et créateur de formes)."""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QPointF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..core import crashlog
from ..core import profile2d as p2
from ..core.shape_library import SharedShape, ShapeLibrary
from .icons import icon


def shape_pixmap(shape: SharedShape, size: int, ratio: float = 2.0) -> QPixmap:
    """Miniature : matière retirée en bleu, point d'accroche en or."""
    side = round(size * ratio)
    pm = QPixmap(side, side)
    pm.fill(Qt.transparent)
    contours = shape.contours()
    x0, x1, y0, y1 = p2.bounds(contours)
    k = 0.86 * side / max(x1 - x0, y1 - y0, 1e-6)
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0

    def px(p) -> QPointF:
        return QPointF(side / 2.0 + (p[0] - cx) * k, side / 2.0 - (p[1] - cy) * k)

    path = QPainterPath()
    path.setFillRule(Qt.OddEvenFill)
    for c in contours:
        path.addPolygon(QPolygonF([px(q) for q in p2.outline(c)]))
        path.closeSubpath()
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor("#1a56db"), 1.6 * ratio))
    p.setBrush(QColor(26, 86, 219, 45))
    p.drawPath(path)
    a, r = px(shape.anchor), 3.0 * ratio
    p.setPen(QPen(QColor("#b7791f"), 1.5 * ratio))
    p.drawLine(a - QPointF(r, 0), a + QPointF(r, 0))
    p.drawLine(a - QPointF(0, r), a + QPointF(0, r))
    p.end()
    pm.setDevicePixelRatio(ratio)
    return pm


class SharedShapesView(QWidget):
    picked = Signal(str)  # identifiant de la forme cliquée

    def __init__(self, shapes: Callable[[], ShapeLibrary], parent=None, icon_size: int = 56):
        super().__init__(parent)
        self._shapes = shapes
        self._filled = False
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(4)
        row = QHBoxLayout()
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Rechercher une forme partagée…")
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(lambda _t: self.fill())
        row.addWidget(self.filter, 1)
        self.refresh_button = QToolButton()
        self.refresh_button.setIcon(icon("refresh"))
        self.refresh_button.setToolTip("Actualiser : relit les formes du dossier partagé (ajouts et modifications des collègues)")
        self.refresh_button.clicked.connect(lambda: self.reload())
        row.addWidget(self.refresh_button)
        v.addLayout(row)
        self.list = QListWidget()
        self.list.setViewMode(QListView.IconMode)
        self.list.setResizeMode(QListView.Adjust)
        self.list.setMovement(QListView.Static)
        self.list.setWordWrap(True)
        self.list.setTextElideMode(Qt.ElideRight)
        self.list.setIconSize(QSize(icon_size, icon_size))
        self.list.setGridSize(QSize(icon_size + 34, icon_size + 40))
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.list.itemClicked.connect(lambda it: self.picked.emit(it.data(Qt.UserRole)))
        v.addWidget(self.list, 1)
        self.message = QLabel()
        self.message.setObjectName("hint")
        self.message.setWordWrap(True)
        v.addWidget(self.message)

    def showEvent(self, ev) -> None:
        super().showEvent(ev)
        if not self._filled:  # le dossier réseau n'est lu que si on regarde la liste
            self.fill()

    def follow(self) -> None:
        """Le dossier partagé a changé : relu tout de suite si la liste est visible, sinon à son prochain affichage."""
        if self.isVisible():
            self.fill()
        else:
            self._filled = False

    def reload(self) -> None:
        self._shapes().refresh()
        self.fill()

    @crashlog.guarded("Formes partagées")
    def fill(self) -> None:
        self._filled = True
        lib = self._shapes()
        chosen = self.current()
        shapes = lib.shapes(self.filter.text())
        self.list.clear()
        for s in shapes:
            w, h = s.size()
            it = QListWidgetItem(QIcon(shape_pixmap(s, self.list.iconSize().width())), s.name)
            it.setData(Qt.UserRole, s.uuid)
            it.setTextAlignment(Qt.AlignHCenter | Qt.AlignTop)
            it.setToolTip("\n".join(t for t in (s.name, f"{w:.2f} × {h:.2f} mm", " · ".join(x for x in (s.category, s.manufacturer, s.reference) if x), s.notes) if t))
            self.list.addItem(it)
            if s.uuid == chosen:
                self.list.setCurrentItem(it)
        if lib.errors:
            self.message.setText("⚠ " + " ; ".join(lib.errors[:3]))
        elif not shapes:
            self.message.setText("Aucune forme ne correspond." if self.filter.text().strip() else
                                 "Aucune forme partagée pour l'instant : enregistrez-en une depuis le créateur de formes.")
        self.message.setVisible(bool(lib.errors) or not shapes)
        self.list.setVisible(bool(shapes) or bool(self.filter.text().strip()))

    def current(self) -> str | None:
        it = self.list.currentItem()
        return it.data(Qt.UserRole) if it is not None else None

    def select(self, uid: str) -> None:
        for i in range(self.list.count()):
            if self.list.item(i).data(Qt.UserRole) == uid:
                self.list.setCurrentRow(i)


class ShapeCard(QDialog):
    """Fiche d'une forme à enregistrer : nom et métadonnées. Un nom déjà pris remplace la forme existante, et le dit."""

    def __init__(self, shape: SharedShape, shapes: ShapeLibrary, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Enregistrer dans les formes partagées")
        self.setMinimumWidth(440)
        self._shape, self._shapes = shape, shapes
        v = QVBoxLayout(self)
        row = QHBoxLayout()
        pic = QLabel()
        pic.setPixmap(shape_pixmap(shape, 96))
        row.addWidget(pic)
        w, h = shape.size()
        info = QLabel(f"{w:.2f} × {h:.2f} mm<br>{len(shape.contours())} contour(s)<br>Dossier : {shapes.directory}")
        info.setWordWrap(True)
        info.setObjectName("hint")
        row.addWidget(info, 1)
        v.addLayout(row)
        f = QFormLayout()
        self.name = QLineEdit(shape.name)
        self.category = QComboBox()
        self.category.setEditable(True)
        self.category.addItems(shapes.categories())
        self.category.setCurrentText(shape.category)
        self.reference, self.manufacturer = QLineEdit(shape.reference), QLineEdit(shape.manufacturer)
        self.notes = QPlainTextEdit(shape.notes)
        self.notes.setFixedHeight(64)
        for label, field in (("Nom", self.name), ("Catégorie", self.category), ("Référence", self.reference), ("Fabricant", self.manufacturer), ("Notes", self.notes)):
            f.addRow(label, field)
        v.addLayout(f)
        self.warning = QLabel()
        self.warning.setWordWrap(True)
        v.addWidget(self.warning)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Save).setObjectName("primary")
        self.buttons.button(QDialogButtonBox.Cancel).setText("Annuler")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        v.addWidget(self.buttons)
        self.name.textChanged.connect(lambda _t: self._check())
        self._check()

    def _check(self) -> None:
        name = self.name.text().strip()
        taken = self._shapes.named(name) if name else None
        save = self.buttons.button(QDialogButtonBox.Save)
        save.setEnabled(bool(name))
        save.setText("Remplacer" if taken is not None else "Enregistrer")
        self.warning.setText("<span style='color:#b42318'>⚠ Une forme porte déjà ce nom dans le dossier partagé : elle sera remplacée pour tous.</span>"
                             if taken is not None else "")

    def result_shape(self) -> SharedShape:
        s = self._shape
        taken = self._shapes.named(self.name.text())
        fields = {"category": self.category.currentText().strip(), "reference": self.reference.text().strip(),
                  "manufacturer": self.manufacturer.text().strip(), "notes": self.notes.toPlainText().strip()}
        if taken is not None:
            fields |= {"uuid": taken.uuid, "created": taken.created}
        return SharedShape.from_contours(self.name.text(), s.contours(), s.anchor, **fields)
