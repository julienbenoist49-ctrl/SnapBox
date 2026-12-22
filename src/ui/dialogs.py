"""Boîtes de dialogue métier : visserie/platines/rails DIN, miroir, réseau, mesures, collisions."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..core import commands as C
from ..core import geometry as geo
from ..core import transform as tf
from ..core.fasteners import WIRE_DUCT_SIZES, din_rail_types, SIZES, fastener_types, generate, lengths_for, type_family
from ..core.materials import all_materials
from ..core.thumbnail import render_mesh_png
from .icons import icon
from .numeric import NumberSpin


def _spin(value, lo, hi, dec=2, suffix=" mm", step=1.0) -> QDoubleSpinBox:
    s = NumberSpin()
    s.setRange(lo, hi)
    s.setDecimals(dec)
    s.setSuffix(suffix)
    s.setSingleStep(step)
    s.setValue(value)
    return s


def _material_combo(default: str = "") -> QComboBox:
    c = QComboBox()
    c.addItem("(par défaut)", "")
    for m in all_materials():
        c.addItem(m.name, m.name)
    c.setCurrentIndex(max(0, c.findData(default)))
    return c


# ====================================================================== visserie, platines, rails
class PartsDialog(QDialog):
    """Générateur de visserie ISO, platines rectangulaires et rails DIN 35 mm avec aperçu."""

    def __init__(self, settings, parent=None, tab: int = 0):
        super().__init__(parent)
        self.setWindowTitle("Visserie & Platines / Rails DIN / Goulottes")
        self.setWindowIcon(icon("fastener"))
        self.settings = settings
        self.result_value: tuple[str, dict] | None = None
        self._timer = QTimer(self)  # aperçu différé : créé avant les onglets (leurs signaux le déclenchent)
        self._timer.setSingleShot(True)
        self._timer.setInterval(120)
        self._timer.timeout.connect(self._update_preview)
        lay = QHBoxLayout(self)
        left = QVBoxLayout()
        self.tabs = QTabWidget()
        self.tabs.addTab(self._fastener_tab(), icon("fastener"), "Visserie")
        self.tabs.addTab(self._plate_tab(), icon("plate"), "Platine / façade")
        self.tabs.addTab(self._rail_tab(), icon("din"), "Rail DIN 35")
        self.tabs.addTab(self._duct_tab(), icon("duct"), "Goulotte")
        self.tabs.setCurrentIndex(tab)
        self.tabs.currentChanged.connect(lambda _i: self._schedule())
        left.addWidget(self.tabs)
        self.qty = QSpinBox()
        self.qty.setRange(1, 200)
        row = QHBoxLayout()
        row.addWidget(QLabel("Quantité à insérer"))
        row.addWidget(self.qty)
        row.addStretch(1)
        left.addLayout(row)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Insérer")
        bb.button(QDialogButtonBox.Ok).setObjectName("primary")
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        left.addWidget(bb)
        lay.addLayout(left, 1)
        right = QVBoxLayout()
        self.preview = QLabel()
        self.preview.setFixedSize(220, 220)
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setStyleSheet("background:white;border:1px solid #d9dee6;border-radius:6px;")
        right.addWidget(self.preview)
        self.desc = QLabel()
        self.desc.setWordWrap(True)
        self.desc.setFixedWidth(220)
        right.addWidget(self.desc)
        right.addStretch(1)
        lay.addLayout(right)
        self._schedule()

    def _fastener_tab(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        self.f_type = QComboBox()
        for code, label in fastener_types():
            self.f_type.addItem(label, code)
        self.f_size = QComboBox()
        self.f_size.addItems(SIZES)
        self.f_size.setCurrentText("M3")
        self.f_len = QComboBox()
        self.f_var = QComboBox()
        self.f_var.addItem("Femelle-femelle", "ff")
        self.f_var.addItem("Mâle-femelle", "mf")
        self.f_mat = _material_combo(self.settings.fabrication.fastener_material)
        f.addRow("Type", self.f_type)
        f.addRow("Diamètre", self.f_size)
        f.addRow("Longueur", self.f_len)
        f.addRow("Variante (entretoise)", self.f_var)
        f.addRow("Matière", self.f_mat)
        self.f_type.currentIndexChanged.connect(self._update_lengths)
        self.f_size.currentIndexChanged.connect(self._update_lengths)
        for c in (self.f_len, self.f_var, self.f_mat):
            c.currentIndexChanged.connect(lambda _i: self._schedule())
        self._update_lengths()
        return w

    def _update_lengths(self) -> None:
        code = self.f_type.currentData()
        lens = lengths_for(code, self.f_size.currentText())
        cur = self.f_len.currentData()
        self.f_len.blockSignals(True)
        self.f_len.clear()
        for L in lens:
            self.f_len.addItem(f"{L:g} mm", L)
        if lens:
            target = cur if cur in lens else (10 if 10 in lens else lens[len(lens) // 3])
            self.f_len.setCurrentIndex(max(0, self.f_len.findData(target)))
        self.f_len.setEnabled(bool(lens))
        self.f_len.blockSignals(False)
        self.f_var.setEnabled(type_family(code) == "standoff")
        self._schedule()

    def _plate_tab(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        self.p_w = _spin(120.0, 1, 5000)
        self.p_h = _spin(80.0, 1, 5000)
        self.p_t = _spin(2.0, 0.1, 200, step=0.5)
        self.p_r = _spin(3.0, 0, 500, step=0.5)
        self.p_mat = _material_combo(self.settings.fabrication.plate_material)
        f.addRow("Largeur (X)", self.p_w)
        f.addRow("Hauteur (Y)", self.p_h)
        f.addRow("Épaisseur (Z)", self.p_t)
        f.addRow("Rayon des congés", self.p_r)
        f.addRow("Matière", self.p_mat)
        for s in (self.p_w, self.p_h, self.p_t, self.p_r):
            s.valueChanged.connect(lambda _v: self._schedule())
        self.p_mat.currentIndexChanged.connect(lambda _i: self._schedule())
        return w

    def _rail_tab(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        self.r_len = _spin(200.0, 10, 3000)
        self.r_type = QComboBox()
        for code, label in din_rail_types().items():
            self.r_type.addItem(label, code)
        self.r_slot = QCheckBox("Perforé (lumières 6,2 × 18 mm, pas 25)")
        self.r_slot.setChecked(True)
        self.r_mat = _material_combo("Acier zingué")
        f.addRow("Profil", self.r_type)
        f.addRow("Longueur", self.r_len)
        f.addRow("", self.r_slot)
        f.addRow("Matière", self.r_mat)
        f.addRow(QLabel("Profil symétrique EN 60715 : 35 mm hors tout, canal intérieur 27 mm, retours 4 mm"))
        self.r_type.currentIndexChanged.connect(lambda _i: self._schedule())
        self.r_len.valueChanged.connect(lambda _v: self._schedule())
        self.r_slot.toggled.connect(lambda _v: self._schedule())
        self.r_mat.currentIndexChanged.connect(lambda _i: self._schedule())
        return w

    def _duct_tab(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        self.d_size = QComboBox()
        for dw, dh in WIRE_DUCT_SIZES:
            self.d_size.addItem(f"{dw} × {dh} mm (largeur × hauteur)", (dw, dh))
        self.d_size.setCurrentIndex(WIRE_DUCT_SIZES.index((40, 60)))  # findData ne retrouve pas un tuple
        self.d_len = _spin(300.0, 20, 3000)
        self.d_fingers = QCheckBox("Peigne (fentes de 4 mm au pas de 12)")
        self.d_fingers.setChecked(True)
        self.d_cover = QCheckBox("Avec couvercle")
        self.d_cover.setChecked(True)
        self.d_mat = _material_combo("Plastique gris")
        f.addRow("Section", self.d_size)
        f.addRow("Longueur", self.d_len)
        f.addRow("", self.d_fingers)
        f.addRow("", self.d_cover)
        f.addRow("Matière", self.d_mat)
        hint = QLabel("Posée à plat sur la platine, longueur en X : l'Aimant auto la colle contre les rails et les autres goulottes.")
        hint.setWordWrap(True)
        f.addRow(hint)
        self.d_size.currentIndexChanged.connect(lambda _i: self._schedule())
        self.d_len.valueChanged.connect(lambda _v: self._schedule())
        self.d_fingers.toggled.connect(lambda _v: self._schedule())
        self.d_cover.toggled.connect(lambda _v: self._schedule())
        self.d_mat.currentIndexChanged.connect(lambda _i: self._schedule())
        return w

    def value(self) -> tuple[str, dict]:
        i = self.tabs.currentIndex()
        if i == 3:
            dw, dh = self.d_size.currentData()
            p = {"width": float(dw), "height": float(dh), "length": self.d_len.value(),
                 "fingers": self.d_fingers.isChecked(), "cover": self.d_cover.isChecked()}
            if self.d_mat.currentData():
                p["material"] = self.d_mat.currentData()
            return "wire_duct", p
        if i == 0:
            p = {"type": self.f_type.currentData(), "size": self.f_size.currentText()}
            if self.f_len.isEnabled() and self.f_len.currentData() is not None:
                p["length"] = float(self.f_len.currentData())
            if self.f_var.isEnabled():
                p["variant"] = self.f_var.currentData()
            if self.f_mat.currentData():
                p["material"] = self.f_mat.currentData()
            return "fastener", p
        if i == 1:
            p = {"width": self.p_w.value(), "height": self.p_h.value(), "thickness": self.p_t.value(),
                 "corner_radius": self.p_r.value()}
            if self.p_mat.currentData():
                p["material"] = self.p_mat.currentData()
            return "plate", p
        p = {"profile": self.r_type.currentData(), "length": self.r_len.value(), "slotted": self.r_slot.isChecked()}
        if self.r_mat.currentData():
            p["material"] = self.r_mat.currentData()
        return "din_rail", p

    def _schedule(self) -> None:
        self._timer.start()

    def _update_preview(self) -> None:
        gen, params = self.value()
        try:
            g = generate(gen, params)
            b = geo.bounds(g.shape, False)
            diag = max(geo.bounds_size(b)) or 1.0
            mesh = geo.tessellate(g.shape, max(0.02, diag / 200.0), 0.5, with_edges=False)
            png = render_mesh_png(mesh, lambda i: g.face_colors.get(i, g.body_color), 220)
            pm = QPixmap()
            pm.loadFromData(png)
            self.preview.setPixmap(pm)
            mass = geo.mass_grams(geo.volume_and_centroid(g.shape)[0], g.density)
            self.desc.setText(f"<b>{g.name}</b><br>{g.reference}<br>Masse : {mass:.2f} g")
        except Exception as exc:
            self.preview.setText("Aperçu indisponible")
            self.desc.setText(str(exc))

    def _accept(self) -> None:
        self.result_value = self.value()
        self.accept()


# ====================================================================== miroir et réseau
class MirrorDialog(QDialog):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.ctl = controller
        self.setWindowTitle("Symétrie / Miroir")
        self.setWindowIcon(icon("mirror"))
        lay = QFormLayout(self)
        self.plane = QComboBox()
        self.plane.addItem("Plan YZ (normale X)", (1.0, 0.0, 0.0))
        self.plane.addItem("Plan XZ (normale Y)", (0.0, 1.0, 0.0))
        self.plane.addItem("Plan XY (normale Z)", (0.0, 0.0, 1.0))
        self.through = QComboBox()
        self.through.addItem("Plan médian de la paroi support", "support")
        self.through.addItem("Centre de la scène", "scene")
        self.through.addItem("Origine du monde", "origin")
        self.through.addItem("Coordonnée personnalisée", "custom")
        self.value = _spin(0.0, -1e6, 1e6, 3)
        self.copy = QCheckBox("Créer une copie (sinon déplacer)")
        self.copy.setChecked(True)
        lay.addRow("Plan de symétrie", self.plane)
        lay.addRow("Passant par", self.through)
        lay.addRow("Coordonnée", self.value)
        lay.addRow("", self.copy)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._apply)
        bb.rejected.connect(self.reject)
        lay.addRow(bb)

    def _point(self, normal):
        doc = self.ctl.document
        mode = self.through.currentData()
        k = [abs(c) for c in normal].index(1.0)
        if mode == "origin":
            return (0.0, 0.0, 0.0)
        if mode == "custom":
            p = [0.0, 0.0, 0.0]
            p[k] = self.value.value()
            return tuple(p)
        if mode == "support":
            for nid in self.ctl.selection:
                sup = C.support_of(doc, nid)
                if sup:
                    b = doc.provider.node_world_bounds(doc.assembly, sup)
                    return geo.bounds_center(b)
        b = doc.scene_bounds()
        return geo.bounds_center(b) if b else (0.0, 0.0, 0.0)

    def _apply(self) -> None:
        n = self.plane.currentData()
        cmd = C.Mirror(list(self.ctl.selection), self._point(n), n, self.copy.isChecked())
        if self.ctl.run(cmd) and cmd.created:
            self.ctl.select(cmd.created)
        self.accept()


class PatternDialog(QDialog):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.ctl = controller
        self.setWindowTitle("Répétition linéaire")
        self.setWindowIcon(icon("pattern"))
        lay = QFormLayout(self)
        self.count = QSpinBox()
        self.count.setRange(2, 500)
        self.count.setValue(4)
        self.axis = QComboBox()
        self.axis.addItem("X", (1.0, 0.0, 0.0))
        self.axis.addItem("Y", (0.0, 1.0, 0.0))
        self.axis.addItem("Z", (0.0, 0.0, 1.0))
        self.step = _spin(20.0, -1e5, 1e5)
        lay.addRow("Nombre d'occurrences (original inclus)", self.count)
        lay.addRow("Direction", self.axis)
        lay.addRow("Pas", self.step)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._apply)
        bb.rejected.connect(self.reject)
        lay.addRow(bb)

    def _apply(self) -> None:
        step = tf.scale(self.axis.currentData(), self.step.value())
        cmd = C.LinearPattern(list(self.ctl.selection), self.count.value(), step)
        if self.ctl.run(cmd):
            self.ctl.select(list(self.ctl.selection) + cmd.created)
        self.accept()


class DuplicateDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Dupliquer avec décalage")
        lay = QFormLayout(self)
        self.dx, self.dy, self.dz = _spin(20.0, -1e5, 1e5), _spin(0.0, -1e5, 1e5), _spin(0.0, -1e5, 1e5)
        lay.addRow("ΔX", self.dx)
        lay.addRow("ΔY", self.dy)
        lay.addRow("ΔZ", self.dz)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addRow(bb)

    def offset(self):
        return (self.dx.value(), self.dy.value(), self.dz.value())


# ====================================================================== résultats
class MeasureDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Pied à coulisse")
        self.setWindowIcon(icon("measure"))
        self.setModal(False)
        lay = QVBoxLayout(self)
        self.text = QTextEdit()
        self.text.setReadOnly(True)
        self.text.setMinimumSize(360, 160)
        lay.addWidget(self.text)
        row = QHBoxLayout()
        copy = QPushButton("Copier")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(self.text.toPlainText()))
        row.addWidget(copy)
        row.addStretch(1)
        close = QPushButton("Fermer")
        close.clicked.connect(self.hide)
        row.addWidget(close)
        lay.addLayout(row)

    def show_lines(self, lines: list[str]) -> None:
        self.text.setPlainText("\n".join(lines))
        self.show()
        self.raise_()


class CollisionsDialog(QDialog):
    pairSelected = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Contrôle des collisions")
        self.setWindowIcon(icon("collision"))
        self.setModal(False)
        lay = QVBoxLayout(self)
        self.summary = QLabel()
        lay.addWidget(self.summary)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Type", "Pièces", "Volume (mm³)"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._on_select)
        self.table.setMinimumSize(520, 220)
        lay.addWidget(self.table)
        close = QPushButton("Fermer")
        close.clicked.connect(self.hide)
        lay.addWidget(close, 0, Qt.AlignRight)
        self._rows = []

    def set_collisions(self, collisions) -> None:
        self._rows = list(collisions)
        self.table.setRowCount(len(self._rows))
        names = {"solid": ("Collision", "#d62828"), "keepout": ("Keep-Out", "#f77f00"), "thread": ("Taraudage (OK)", "#2a9d8f")}
        for r, c in enumerate(self._rows):
            label, color = names.get(c.kind, (c.kind, "#000000"))
            it = QTableWidgetItem(label)
            it.setForeground(QColor(color))
            self.table.setItem(r, 0, it)
            self.table.setItem(r, 1, QTableWidgetItem(c.label))
            self.table.setItem(r, 2, QTableWidgetItem(f"{c.volume:.2f}"))
        solid = sum(1 for c in self._rows if c.kind == "solid")
        ko = sum(1 for c in self._rows if c.kind == "keepout")
        if not self._rows:
            self.summary.setText("✔ Aucune interférence détectée.")
        else:
            self.summary.setText(f"{solid} collision(s) solide(s) (rouge), {ko} intrusion(s) Keep-Out (orange).")
        self.show()
        self.raise_()

    def _on_select(self) -> None:
        rows = {i.row() for i in self.table.selectedIndexes()}
        ids = []
        for r in rows:
            c = self._rows[r]
            ids += [c.a, c.b]
        if ids:
            self.pairSelected.emit(list(dict.fromkeys(ids)))
