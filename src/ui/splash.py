"""Écran de chargement : affiché dès que Qt existe, avant OpenCascade, VTK et la bibliothèque. Logo, version, barre de progression
par étapes réelles et libellé de l'étape en cours ; il se ferme quand la fenêtre principale est affichée.

Ne dépend que de PySide6 (et de l'icône SVG) : l'importer ne charge rien de lourd."""
from __future__ import annotations

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication, QWidget

from .icons import app_icon_svg
from .startup import wait_exposed

WIDTH, HEIGHT = 560, 300
BLUE = QColor("#1a56db")
INK = QColor("#14213d")
MUTED = QColor("#5b6b85")

#: étapes du démarrage : (fraction atteinte au début de l'étape, libellé)
STEPS = {
    "engine": (0.08, "Initialisation du moteur 3D (OpenCascade / VTK)…"),
    "assoc": (0.55, "Vérification des associations de fichiers…"),
    "library": (0.62, "Indexation de la bibliothèque de composants…"),
    "ui": (0.78, "Chargement de l'interface…"),
    "ready": (1.0, "Prêt"),
}


def _background(version: str, ratio: float) -> QPixmap:
    pm = QPixmap(int(WIDTH * ratio), int(HEIGHT * ratio))
    pm.setDevicePixelRatio(ratio)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.TextAntialiasing)
    card = QPainterPath()
    card.addRoundedRect(QRectF(0.5, 0.5, WIDTH - 1, HEIGHT - 1), 14, 14)
    g = QLinearGradient(0, 0, WIDTH, HEIGHT)
    g.setColorAt(0.0, QColor("#ffffff"))
    g.setColorAt(1.0, QColor("#e6edf8"))
    p.fillPath(card, g)
    p.setPen(QPen(QColor("#c3cfe2"), 1.0))
    p.drawPath(card)
    band = QPainterPath()  # liseré bleu en haut, couleur de l'application
    band.addRoundedRect(QRectF(0, 0, WIDTH, 8), 4, 4)
    p.fillPath(band, BLUE)
    QSvgRenderer(QByteArray(app_icon_svg().encode("utf-8"))).render(p, QRectF(40, 56, 104, 104))
    f = QFont("Segoe UI", 30, QFont.Bold)
    p.setFont(f)
    p.setPen(INK)
    p.drawText(QRectF(168, 58, WIDTH - 190, 52), Qt.AlignLeft | Qt.AlignVCenter, "SnapBox")
    p.setFont(QFont("Segoe UI", 10))
    p.setPen(MUTED)
    p.drawText(QRectF(170, 108, WIDTH - 190, 22), Qt.AlignLeft | Qt.AlignVCenter, "Assemblage, usinage et exports CAO")
    p.setFont(QFont("Segoe UI", 9, QFont.DemiBold))
    p.setPen(BLUE)
    p.drawText(QRectF(170, 132, WIDTH - 190, 20), Qt.AlignLeft | Qt.AlignVCenter, f"Version {version}")
    p.end()
    return pm


class Splash(QWidget):
    """``advance(clé)`` passe à une étape de :data:`STEPS` et redessine aussitôt ; ``creep`` fait vivre la barre pendant un
    chargement en arrière-plan.

    Fenêtre ordinaire, et non ``QSplashScreen`` : celui-ci attend l'exposition de sa fenêtre, qui n'arrive jamais à temps quand
    elle est translucide, soit une seconde perdue à chaque démarrage."""

    def __init__(self, version: str):
        super().__init__(None, Qt.SplashScreen | Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint)
        app = QApplication.instance()
        screen = app.primaryScreen() if app is not None else None
        self._pixmap = _background(version, screen.devicePixelRatio() if screen is not None else 1.0)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(WIDTH, HEIGHT)
        if screen is not None:
            self.move(screen.geometry().center() - self.rect().center())
        self.fraction = 0.0
        self.step = ""
        self.history: list[str] = []  # étapes affichées (tests)

    def advance(self, key: str, fraction: float | None = None) -> None:
        start, text = STEPS[key]
        self.fraction = max(self.fraction, start if fraction is None else fraction)
        self.step = text
        self.history.append(key)
        self.repaint()
        QApplication.processEvents()

    def creep(self, limit: float) -> None:
        """Avance un peu vers ``limit`` sans jamais l'atteindre : l'étape dure, mais le programme travaille."""
        if self.fraction < limit:
            self.fraction += (limit - self.fraction) * 0.02
            self.update()

    def finish(self, window) -> None:
        """La fenêtre principale est affichée : l'écran de chargement s'efface."""
        wait_exposed(window)
        self.close()

    def mousePressEvent(self, _event) -> None:
        self.hide()  # un clic l'écarte, le chargement continue

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.drawPixmap(0, 0, self._pixmap)
        x, y, w, h = 40.0, HEIGHT - 82.0, WIDTH - 80.0, 8.0
        track = QPainterPath()
        track.addRoundedRect(QRectF(x, y, w, h), 4, 4)
        painter.fillPath(track, QColor("#d5deec"))
        if self.fraction > 0:
            bar = QPainterPath()
            bar.addRoundedRect(QRectF(x, y, max(h, w * min(1.0, self.fraction)), h), 4, 4)
            painter.fillPath(bar, BLUE)
        painter.setFont(QFont("Segoe UI", 9))
        painter.setPen(INK)
        painter.drawText(QRectF(x, y + 16, w - 60, 20), Qt.AlignLeft | Qt.AlignVCenter, self.step)
        painter.setPen(MUTED)
        painter.drawText(QRectF(x + w - 60, y + 16, 60, 20), Qt.AlignRight | Qt.AlignVCenter, f"{round(100 * self.fraction)} %")
