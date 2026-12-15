"""Aperçu d'un plan ou d'une image dans la fenêtre d'export, et rendu d'un plan en image."""
from __future__ import annotations

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtSvgWidgets import QGraphicsSvgItem
from PySide6.QtWidgets import QGraphicsScene, QGraphicsView

from ..core.exporters.drawing import Drawing
from ..core.exporters.svg_export import drawing_to_svg


class DrawingView(QGraphicsView):
    """Molette pour zoomer, glisser pour déplacer, double-clic pour tout voir."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.Antialiasing)
        self.setRenderHint(QPainter.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setBackgroundBrush(QBrush(QColor("#e6eaf0")))
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._renderer: QSvgRenderer | None = None
        self._sheet: QRectF | None = None
        self._zoomed = False

    def show_svg(self, svg: str) -> None:
        renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")), self)
        box = renderer.viewBoxF()
        self._lay_sheet(box.width(), box.height(), QBrush(Qt.white))
        item = QGraphicsSvgItem()
        item.setSharedRenderer(renderer)
        # l'élément adopte la taille du document en pixels : on le ramène à 1 unité de scène = 1 mm
        size = item.boundingRect()
        if size.width() > 0:
            item.setScale(box.width() / size.width())
        self.scene().addItem(item)
        if self._renderer is not None:
            self._renderer.deleteLater()
        self._renderer = renderer
        if not self._zoomed:
            self.fit()

    def show_image(self, pixmap: QPixmap) -> None:
        """Image sur un damier : les zones transparentes se voient."""
        tile = QPixmap(16, 16)
        tile.fill(QColor("#ffffff"))
        p = QPainter(tile)
        p.fillRect(0, 0, 8, 8, QColor("#dfe3ea"))
        p.fillRect(8, 8, 8, 8, QColor("#dfe3ea"))
        p.end()
        self._lay_sheet(pixmap.width(), pixmap.height(), QBrush(tile))
        self.scene().addPixmap(pixmap).setTransformationMode(Qt.SmoothTransformation)
        if not self._zoomed:
            self.fit()

    def _lay_sheet(self, w: float, h: float, brush: QBrush) -> None:
        self.scene().clear()
        self._sheet = self.scene().addRect(QRectF(0, 0, w, h), QPen(QColor("#b8c1d0"), 0), brush).rect()
        self.scene().setSceneRect(self._sheet.adjusted(-w, -h, w, h))

    def clear(self) -> None:
        self.scene().clear()
        self._sheet = None

    def fit(self) -> None:
        self._zoomed = False
        if self._sheet is not None:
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


def drawing_to_image(drawing: Drawing, width: int, height: int, transparent: bool) -> QImage:
    """Plan lissé, centré dans l'image. Les traits sont épaissis si besoin : à petite échelle, 0,35 mm ferait moins d'un pixel."""
    x0, y0, x1, y1 = drawing.bounds()
    margin = max(5.0, 0.03 * max(x1 - x0, y1 - y0))
    w, h = max(x1 - x0 + 2 * margin, 1.0), max(y1 - y0 + 2 * margin, 1.0)
    per_mm = min(width / w, height / h)
    svg = drawing_to_svg(drawing, margin, pen=max(1.0, max(1.6, height / 900.0) / (0.35 * per_mm)))
    image = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent if transparent else Qt.white)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing)
    QSvgRenderer(QByteArray(svg.encode("utf-8"))).render(painter, QRectF((width - w * per_mm) / 2.0, (height - h * per_mm) / 2.0, w * per_mm, h * per_mm))
    painter.end()
    return image
