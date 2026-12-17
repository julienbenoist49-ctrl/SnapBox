"""Mini-barre flottante de l'outil actif : flèche « Quitter l'outil », consigne et réglages propres à l'outil.

La barre ne contient aucune logique : elle émet des signaux que le Viewport traduit en commandes.
"""
from __future__ import annotations

import html
import re

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..core.workshop import SHAPES
from .gizmo import AXIS_COLORS
from .icons import icon
from .numeric import NumberSpin

TITLES = {
    "select": "Sélection",
    "move": "Déplacer / Transformer",
    "mate": "Aimant 2 clics",
    "align_hole": "Trou sur trou",
    "align_edge": "Bord sur bord",
    "drill": "Usinage / Perçage",
    "measure": "Pied à coulisse",
}

SHAPE_ICONS = {"hole": "shape_hole", "rect": "shape_rect", "slot": "shape_slot", "polygon": "shape_polygon", "notch": "shape_notch",
               "profile": "shape_profile"}

#: couleurs des axes du Gizmo et des projections de mesure (rouge X, vert Y, bleu Z)
AXIS_HEX = {name: "#%02x%02x%02x" % tuple(round(255 * c) for c in AXIS_COLORS[k]) for k, name in enumerate(("ΔX", "ΔY", "ΔZ"))}
_DELTA = re.compile(r"(Δ[XYZ] = -?[\d.]+)")


def _axis_colored(text: str) -> str:
    """Bandeau de mesure en texte riche : chaque ΔX / ΔY / ΔZ dans la couleur de son axe."""
    out = []
    for piece in _DELTA.split(text):
        if _DELTA.fullmatch(piece):
            out.append(f"<span style='color:{AXIS_HEX[piece[:2]]}'>{html.escape(piece)}</span>")
        else:
            out.append(html.escape(piece))
    return "".join(out).replace("   ", "&nbsp;&nbsp;&nbsp;")


def _button(text: str, ic: str, tip: str, slot=None, checkable: bool = False) -> QToolButton:
    b = QToolButton()
    b.setIcon(icon(ic))
    b.setIconSize(QSize(18, 18))
    b.setToolTip(tip)
    b.setCheckable(checkable)
    if text:
        b.setText(text)
        b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
    if slot is not None:
        b.clicked.connect(slot)
    return b


def _spin(suffix: str = " mm", lo: float = -1e5, hi: float = 1e5, width: int = 84) -> QDoubleSpinBox:
    s = NumberSpin()
    s.setRange(lo, hi)
    s.setDecimals(2)
    s.setSuffix(suffix)
    s.setKeyboardTracking(False)
    s.setFixedWidth(width)
    return s


class ToolHud(QFrame):
    exitRequested = Signal()
    mateFlip = Signal()
    mateRotate = Signal()
    mateOffset = Signal(float)
    mateDetach = Signal()
    moveApplied = Signal(tuple, int, float)  # translation (mm), axe de rotation, angle (°)
    rotationToggled = Signal(bool)  # Gizmo : afficher les arcs de rotation (R)
    quarterTurn = Signal(float)  # −90° / +90° autour de la verticale
    holeOptions = Signal()
    edgeOptions = Signal()
    shapeChosen = Signal(str)
    measureFrom = Signal(bool)  # coter le centre (faux) ou le bord extérieur (vrai) de la découpe
    machiningApply = Signal()

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("hud")
        self.setAttribute(Qt.WA_NativeWindow)  # au-dessus du rendu OpenGL
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 4, 8, 4)
        root.setSpacing(2)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.back = _button("Quitter", "back", "Quitter l'outil et revenir à la sélection (Échap)", self.exitRequested.emit)
        self.back.setObjectName("exitTool")
        self.back.setIconSize(QSize(20, 20))
        row.addWidget(self.back)
        self.title = QLabel("")
        self.title.setObjectName("hudTitle")
        row.addWidget(self.title)
        self.pages: dict[str, QWidget] = {
            "mate": self._mate_page(),
            "move": self._move_page(),
            "align_hole": self._hole_page(),
            "align_edge": self._edge_page(),
            "drill": self._machining_page(),
            "measure": self._measure_page(),
        }
        self.row, self.second = row, QHBoxLayout()
        for w in self.pages.values():
            w.setVisible(False)
            row.addWidget(w)
        row.addStretch(1)
        self.second.addStretch(1)
        root.addLayout(row)
        root.addLayout(self.second)
        self.hint = QLabel("")
        self.hint.setObjectName("hint")
        self.hint.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        root.addWidget(self.hint)
        self.hide()

    # ---------------------------------------------------------------- pages
    @staticmethod
    def _row() -> tuple[QWidget, QHBoxLayout]:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(4)
        return w, h

    def _mate_page(self) -> QWidget:
        w, h = self._row()
        h.addWidget(_button("Inverser", "flip", "Inverser la normale de plaquage", self.mateFlip.emit))
        h.addWidget(_button("90° (R)", "rotate", "Pivoter la pièce de 90° autour de la normale", self.mateRotate.emit))
        h.addWidget(QLabel("Décalage"))
        self.mate_offset = _spin(lo=-1000, hi=1000)
        self.mate_offset.valueChanged.connect(self.mateOffset.emit)
        h.addWidget(self.mate_offset)
        h.addWidget(_button("", "detach", "Libérer / démonter la pièce", self.mateDetach.emit))
        return w

    def _move_page(self) -> QWidget:
        """Épurée : ΔX / ΔY / ΔZ et quart de tour ; l'angle libre n'apparaît qu'avec « Rotation (R) »."""
        w, h = self._row()
        self.move_spins = []
        for axis in "XYZ":
            h.addWidget(QLabel(f"Δ{axis}"))
            s = _spin(width=76)
            s.setToolTip(f"Translation relative selon {axis}")
            self.move_spins.append(s)
            h.addWidget(s)
        self.rot_box, rb = self._row()
        self.move_axis = QButtonGroup(self)  # axe de rotation : trois boutons, jamais de liste déroulante
        for i, axis in enumerate("XYZ"):
            b = QToolButton()
            b.setText(axis)
            b.setCheckable(True)
            b.setToolTip(f"Rotation autour de {axis} (centre de la sélection)")
            self.move_axis.addButton(b, i)
            rb.addWidget(b)
        self.move_axis.button(2).setChecked(True)
        self.move_angle = _spin(" °", -360, 360, 70)
        self.move_angle.setSingleStep(15.0)
        self.move_angle.setToolTip("Angle de rotation")
        rb.addWidget(self.move_angle)
        self.rot_box.setVisible(False)
        h.addWidget(self.rot_box)
        self.move_apply = QPushButton("Appliquer")
        self.move_apply.setObjectName("primary")
        self.move_apply.setToolTip("Déplace toute la sélection d'un bloc")
        self.move_apply.clicked.connect(self._emit_move)
        h.addWidget(self.move_apply)
        self.rot_toggle = _button("Rotation (R)", "rotate", "Afficher la rotation : arcs du Gizmo et saisie d'un angle (R)", checkable=True)
        self.rot_toggle.setObjectName("rotationToggle")
        self.rot_toggle.toggled.connect(self._on_rotation_toggled)
        h.addWidget(self.rot_toggle)
        self.turn_minus = _button("−90°", "rot_cw", "Pivoter de −90° autour de la verticale (sens horaire vu de dessus)",
                                  lambda: self.quarterTurn.emit(-90.0))
        self.turn_plus = _button("+90°", "rot_ccw", "Pivoter de +90° autour de la verticale (sens trigonométrique vu de dessus)",
                                 lambda: self.quarterTurn.emit(90.0))
        h.addWidget(self.turn_minus)
        h.addWidget(self.turn_plus)
        return w

    def _on_rotation_toggled(self, on: bool) -> None:
        self.rot_box.setVisible(on)
        self.place()
        self.rotationToggled.emit(on)

    def set_rotation(self, on: bool) -> None:
        """Reflète le réglage sans renvoyer le signal."""
        self.rot_toggle.blockSignals(True)
        self.rot_toggle.setChecked(on)
        self.rot_toggle.blockSignals(False)
        self.rot_box.setVisible(on)
        self.place()

    def _emit_move(self) -> None:
        for s in (*self.move_spins, self.move_angle):
            s.interpretText()  # valeur tapée mais pas encore validée
        delta = tuple(s.value() for s in self.move_spins)
        axis, angle = max(0, self.move_axis.checkedId()), self.move_angle.value()
        for s in (*self.move_spins, self.move_angle):  # valeurs relatives : remises à zéro une fois appliquées
            s.setValue(0.0)
        self.moveApplied.emit(delta, axis, angle)

    def _hole_page(self) -> QWidget:
        w, h = self._row()
        self.hole_invert = _button("Inverser le sens", "flip", "Retourner la pièce mobile bout pour bout sur l'axe", checkable=True)
        self.hole_face = _button("Face contre face", "coplanar", "Plaquer les deux ouvertures l'une contre l'autre", checkable=True)
        self.hole_offset = _spin()
        self.hole_offset.setToolTip("Décalage le long de l'axe")
        h.addWidget(self.hole_invert)
        h.addWidget(self.hole_face)
        h.addWidget(QLabel("Décalage"))
        h.addWidget(self.hole_offset)
        for b in (self.hole_invert, self.hole_face):
            b.toggled.connect(lambda _on: self.holeOptions.emit())
        self.hole_offset.valueChanged.connect(lambda _v: self.holeOptions.emit())
        return w

    def _edge_page(self) -> QWidget:
        w, h = self._row()
        self.edge_offset = _spin()
        self.edge_offset.setToolTip("0 = parfaitement affleurant ; positif = dépasse vers l'extérieur de la référence")
        h.addWidget(QLabel("Décalage"))
        h.addWidget(self.edge_offset)
        self.edge_offset.valueChanged.connect(lambda _v: self.edgeOptions.emit())
        return w

    def _machining_page(self) -> QWidget:
        w, h = self._row()
        self.shape_group = QButtonGroup(self)
        self.shape_buttons: dict[str, QToolButton] = {}
        for code, label in SHAPES.items():
            b = _button("", SHAPE_ICONS[code], label, checkable=True)
            b.setIconSize(QSize(22, 22))
            b.clicked.connect(lambda _c=False, s=code: self.shapeChosen.emit(s))
            self.shape_group.addButton(b)
            self.shape_buttons[code] = b
            h.addWidget(b)
        self.ref_label = QLabel("Cotes :")
        h.addWidget(self.ref_label)
        self.ref_center = _button("Centre", "ref_center", "Coter le centre de la découpe", lambda: self.measureFrom.emit(False), checkable=True)
        self.ref_border = _button("Bord ext.", "ref_border", "Coter le bord extérieur de la découpe, côté arête de référence",
                                  lambda: self.measureFrom.emit(True), checkable=True)
        h.addWidget(self.ref_center)
        h.addWidget(self.ref_border)
        self.machining_apply = QPushButton("Valider")
        self.machining_apply.setObjectName("primary")
        self.machining_apply.setToolTip("Enregistrer l'usinage (Entrée)")
        self.machining_apply.clicked.connect(self.machiningApply.emit)
        h.addWidget(self.machining_apply)
        return w

    def _measure_page(self) -> QWidget:
        """Pied à coulisse : valeurs en direct dans le bandeau et copie en un clic (plus de fenêtre au milieu de la vue)."""
        w, h = self._row()
        self.measure_values = QLabel("")
        self.measure_values.setObjectName("measureValues")
        self.measure_values.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.measure_values.setStyleSheet("font-weight:600;")
        h.addWidget(self.measure_values)
        self.measure_copy = _button("Copier les mesures", "copy", "Copier d, ΔX, ΔY et ΔZ dans le presse-papiers (une valeur par ligne)",
                                    self._copy_measure)
        self.measure_copy.setObjectName("copyMeasures")
        h.addWidget(self.measure_copy)
        self._measure_clip = ""
        self._copied = QTimer(self)
        self._copied.setSingleShot(True)
        self._copied.setInterval(1500)
        self._copied.timeout.connect(lambda: self.measure_copy.setText("Copier les mesures"))
        self.set_measure("", "")
        return w

    def set_measure(self, banner: str, copied: str) -> None:
        """Valeurs de la dernière mesure (vides : consigne) et texte que « Copier les mesures » met au presse-papiers.
        ΔX, ΔY et ΔZ prennent la couleur de leur axe, comme leurs lignes de projection dans la vue."""
        self._measure_clip = copied
        self.measure_plain = banner or "d · ΔX · ΔY · ΔZ : mesurez une arête ou deux entités"
        self.measure_values.setText(_axis_colored(self.measure_plain))
        self._copied.stop()
        self.measure_copy.setText("Copier les mesures")
        self.measure_copy.setEnabled(bool(copied))
        self.place()

    def _copy_measure(self) -> None:
        if not self._measure_clip:
            return
        QApplication.clipboard().setText(self._measure_clip)
        self.measure_copy.setText("Copié !")
        self._copied.start()

    # ---------------------------------------------------------------- affichage
    def present(self, tool: str, hint: str, options: bool = True, title: str | None = None) -> None:
        """Affiche la barre pour ``tool`` ; ``options=False`` tant que les réglages n'ont pas d'objet."""
        self.title.setText(title or TITLES.get(tool, tool))
        for name, w in self.pages.items():
            w.setVisible(options and name == tool)
        self.set_hint(hint)
        self.show()
        self.place()

    def set_hint(self, text: str) -> None:
        self.hint.setText(text)
        self.hint.setVisible(bool(text))

    def place(self, reserved_right: int = 165) -> None:
        """Centrée en haut, sans jamais recouvrir le ViewCube ni sortir du viewport."""
        if not self.isVisible():
            return
        available = max(260, self.parentWidget().width() - reserved_right - 8)
        self._shorten(False)
        if not self.pages["drill"].isHidden() and self.pages["drill"].sizeHint().width() > available - 20:
            self._shorten(True)
        for w in self.pages.values():  # réglages sur une seconde ligne quand la vue est étroite : jamais tronqués
            if not w.isHidden():
                head = self.back.sizeHint().width() + self.title.sizeHint().width() + 40
                target = self.row if head + w.sizeHint().width() <= available else self.second
                if target.indexOf(w) < 0:
                    (self.second if target is self.row else self.row).removeWidget(w)
                    target.insertWidget(2 if target is self.row else 0, w)
        self.hint.setWordWrap(self.hint.fontMetrics().horizontalAdvance(self.hint.text()) > available - 30)
        self.setMaximumWidth(available)
        self.adjustSize()
        width = min(self.width(), available)
        centered = (self.parentWidget().width() - width) // 2
        self.move(max(8, min(centered, available + 8 - width)), 8)
        self.raise_()

    def _shorten(self, compact: bool) -> None:
        """Vue étroite : les boutons de cotes gardent leur icône et leur bulle d'aide, « Valider » reste entier."""
        self.ref_label.setVisible(not compact)
        for b in (self.ref_center, self.ref_border):
            b.setToolButtonStyle(Qt.ToolButtonIconOnly if compact else Qt.ToolButtonTextBesideIcon)

    def reset_options(self) -> None:
        for w in (self.hole_invert, self.hole_face, self.hole_offset, self.edge_offset):
            w.blockSignals(True)
        self.hole_invert.setChecked(False)
        self.hole_face.setChecked(False)
        self.hole_offset.setValue(0.0)
        self.edge_offset.setValue(0.0)
        for w in (self.hole_invert, self.hole_face, self.hole_offset, self.edge_offset):
            w.blockSignals(False)

    def set_mate_offset(self, value: float) -> None:
        self.mate_offset.blockSignals(True)
        self.mate_offset.setValue(value)
        self.mate_offset.blockSignals(False)

    def sync_machining(self, shape: str, measured: str, ready: bool) -> None:
        """``measured`` : ``center``, ``border``, ou autre chose (coin choisi dans le panneau)."""
        self.shape_buttons[shape].setChecked(True)
        self.ref_center.setChecked(measured == "center")
        self.ref_border.setChecked(measured == "border")
        self.machining_apply.setEnabled(ready)
