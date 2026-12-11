"""Boîtes de dialogue métier : visserie/platines/rails DIN, perçage guidé, miroir, réseau, mesures, collisions."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QRadioButton,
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
from ..core.fasteners import SIZES, fastener_types, generate, lengths_for, size_data, type_family
from ..core.machining import hole_op
from ..core.materials import all_materials
from ..core.thumbnail import render_mesh_png
from .icons import icon


def _spin(value, lo, hi, dec=2, suffix=" mm", step=1.0) -> QDoubleSpinBox:
    s = QDoubleSpinBox()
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
        self.setWindowTitle("Visserie & Platines / Rails DIN")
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
        self.r_slot = QCheckBox("Perforé (lumières 5,2 × 15 mm, pas 25)")
        self.r_slot.setChecked(True)
        self.r_mat = _material_combo("Acier zingué")
        f.addRow("Longueur", self.r_len)
        f.addRow("", self.r_slot)
        f.addRow("Matière", self.r_mat)
        f.addRow(QLabel("Profil symétrique EN 60715 — 35 × 7,5 mm"))
        self.r_len.valueChanged.connect(lambda _v: self._schedule())
        self.r_slot.toggled.connect(lambda _v: self._schedule())
        self.r_mat.currentIndexChanged.connect(lambda _i: self._schedule())
        return w

    def value(self) -> tuple[str, dict]:
        i = self.tabs.currentIndex()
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
        p = {"length": self.r_len.value(), "slotted": self.r_slot.isChecked()}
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


# ====================================================================== perçage guidé
class DrillDialog(QDialog):
    """Perçage sur face plane : cotes X/Y depuis les bords, trou libre / passage ISO 273 / taraudage, lamage/fraisage."""

    def __init__(self, controller, part_id: str, face: int | None = None, point=None, op_id: str | None = None, parent=None):
        super().__init__(parent)
        self.ctl = controller
        self.part = controller.document.assembly.part(part_id)
        self.op = next((o for o in self.part.ops if o.id == op_id), None) if op_id else None
        self.setWindowTitle("Modifier le perçage" if self.op else f"Perçage — {self.part.name}")
        self.setWindowIcon(icon("drill"))
        self.face = None
        lay = QVBoxLayout(self)
        topo = controller.document.provider.topology(self.part)
        if face is not None and face >= 0:
            info = topo.face_infos()[face]
            if info.kind == "plane":
                self.face = info
        g = QGroupBox("Position")
        f = QFormLayout(g)
        if self.face is not None:
            n = self.face.normal
            self.x = tf.normalize(self.face.xdir or tf.any_perpendicular(n))
            self.y = tf.cross(n, self.x)
            umin, umax, vmin, vmax = self.face.uv_bounds
            self.bounds = (umin, umax, vmin, vmax)
            rel = tf.sub(point, self.face.center) if point is not None else (0.0, 0.0, 0.0)
            u, v = tf.dot(rel, self.x), tf.dot(rel, self.y)
            self.du = _spin(u - umin, -1e5, 1e5, 2, " mm", 0.5)
            self.dv = _spin(v - vmin, -1e5, 1e5, 2, " mm", 0.5)
            self.ref_u = QComboBox()
            self.ref_u.addItems(["du bord gauche", "du bord droit"])
            self.ref_v = QComboBox()
            self.ref_v.addItems(["du bord bas", "du bord haut"])
            self.ref_u.currentIndexChanged.connect(lambda i: self._flip_ref("u", i))
            self.ref_v.currentIndexChanged.connect(lambda i: self._flip_ref("v", i))
            r1 = QHBoxLayout()
            r1.addWidget(self.du)
            r1.addWidget(self.ref_u)
            r2 = QHBoxLayout()
            r2.addWidget(self.dv)
            r2.addWidget(self.ref_v)
            f.addRow("Cote horizontale", r1)
            f.addRow("Cote verticale", r2)
            f.addRow(QLabel(f"Face : {umax - umin:.2f} × {vmax - vmin:.2f} mm"))
            self.repeat = QSpinBox()
            self.repeat.setRange(1, 100)
            self.step = _spin(10.0, -1e4, 1e4)
            self.step_axis = QComboBox()
            self.step_axis.addItems(["horizontal", "vertical"])
            r3 = QHBoxLayout()
            r3.addWidget(self.repeat)
            r3.addWidget(QLabel("trous, pas"))
            r3.addWidget(self.step)
            r3.addWidget(self.step_axis)
            f.addRow("Répétition", r3)
        else:
            o = self.op.origin if self.op else (0.0, 0.0, 0.0)
            self.ox, self.oy, self.oz = (_spin(o[i], -1e6, 1e6, 3) for i in range(3))
            r = QHBoxLayout()
            for s, a in ((self.ox, "X"), (self.oy, "Y"), (self.oz, "Z")):
                r.addWidget(QLabel(a))
                r.addWidget(s)
            f.addRow("Origine (repère pièce)", r)
        lay.addWidget(g)

        g2 = QGroupBox("Trou")
        f2 = QFormLayout(g2)
        self.mode = QComboBox()
        self.mode.addItem("Diamètre libre", "free")
        self.mode.addItem("Passage de vis (ISO 273)", "clearance")
        self.mode.addItem("Taraudage (pré-trou)", "tap")
        self.size = QComboBox()
        self.size.addItems(SIZES)
        self.size.setCurrentText("M3")
        self.fit = QComboBox()
        self.fit.addItem("Fin (H12)", "fine")
        self.fit.addItem("Moyen (H13)", "medium")
        self.fit.addItem("Large (H14)", "coarse")
        self.fit.setCurrentIndex(max(0, self.fit.findData(controller.settings.fabrication.hole_fit)))
        self.diameter = _spin(self.op.diameter if self.op else 3.4, 0.1, 500, 3)
        self.through = QCheckBox("Débouchant")
        self.through.setChecked(self.op is None or self.op.depth is None)
        self.depth = _spin(self.op.depth if self.op and self.op.depth else 5.0, 0.1, 1000)
        self.depth.setEnabled(not self.through.isChecked())
        self.through.toggled.connect(lambda on: self.depth.setEnabled(not on))
        self.cbore = QCheckBox("Lamage")
        self.cbore_d = _spin(self.op.counterbore_diameter if self.op and self.op.counterbore_diameter else 6.5, 0.1, 500)
        self.cbore_h = _spin(self.op.counterbore_depth if self.op and self.op.counterbore_depth else 3.4, 0.1, 500)
        self.cbore.setChecked(bool(self.op and self.op.counterbore_diameter))
        self.csink = QCheckBox("Fraisage 90°")
        self.csink_d = _spin(self.op.countersink_diameter if self.op and self.op.countersink_diameter else 6.9, 0.1, 500)
        self.csink.setChecked(bool(self.op and self.op.countersink_diameter))
        f2.addRow("Type", self.mode)
        rr = QHBoxLayout()
        rr.addWidget(self.size)
        rr.addWidget(self.fit)
        f2.addRow("Norme", rr)
        f2.addRow("Diamètre", self.diameter)
        rd = QHBoxLayout()
        rd.addWidget(self.through)
        rd.addWidget(self.depth)
        f2.addRow("Profondeur", rd)
        rc = QHBoxLayout()
        rc.addWidget(self.cbore)
        rc.addWidget(QLabel("Ø"))
        rc.addWidget(self.cbore_d)
        rc.addWidget(QLabel("prof."))
        rc.addWidget(self.cbore_h)
        f2.addRow(rc)
        rs = QHBoxLayout()
        rs.addWidget(self.csink)
        rs.addWidget(QLabel("Ø"))
        rs.addWidget(self.csink_d)
        f2.addRow(rs)
        lay.addWidget(g2)
        for wdg in (self.mode, self.size, self.fit):
            wdg.currentIndexChanged.connect(self._sync_norm)
        if self.op and self.op.thread:
            self.mode.setCurrentIndex(2)
            self.size.setCurrentText(self.op.thread)
        self._sync_norm()
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Appliquer" if self.op else "Percer")
        bb.button(QDialogButtonBox.Ok).setObjectName("primary")
        bb.accepted.connect(self._apply)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _flip_ref(self, axis: str, index: int) -> None:
        umin, umax, vmin, vmax = self.bounds
        if axis == "u":
            span = umax - umin
            self.du.setValue(span - self.du.value())
        else:
            span = vmax - vmin
            self.dv.setValue(span - self.dv.value())

    def _sync_norm(self, *_):
        mode = self.mode.currentData()
        self.size.setEnabled(mode != "free")
        self.fit.setEnabled(mode == "clearance")
        if mode == "free":
            return
        sd = size_data(self.size.currentText())
        if mode == "clearance":
            self.diameter.setValue(sd["clearance"].get(self.fit.currentData(), sd["clearance"]["medium"]))
        else:
            self.diameter.setValue(sd["tap_drill"])
        cb = sd.get("counterbore", {})
        if cb:
            self.cbore_d.setValue(cb.get("diameter", self.cbore_d.value()))
            self.cbore_h.setValue(cb.get("depth", self.cbore_h.value()))
        if sd.get("countersink_diameter"):
            self.csink_d.setValue(sd["countersink_diameter"])

    def _hole_kwargs(self) -> dict:
        kw = {"diameter": self.diameter.value(), "depth": None if self.through.isChecked() else self.depth.value()}
        if self.cbore.isChecked():
            kw["counterbore_diameter"] = self.cbore_d.value()
            kw["counterbore_depth"] = self.cbore_h.value()
        if self.csink.isChecked():
            kw["countersink_diameter"] = self.csink_d.value()
        if self.mode.currentData() == "tap":
            kw["thread"] = self.size.currentText()
        return kw

    def _apply(self) -> None:
        kw = self._hole_kwargs()
        if self.op is not None:
            changes = dict(kw)
            changes.setdefault("counterbore_diameter", 0.0)
            changes.setdefault("countersink_diameter", 0.0)
            changes.setdefault("thread", "")
            changes["label"] = ""
            if self.face is None:
                changes["origin"] = [self.ox.value(), self.oy.value(), self.oz.value()]
            self.ctl.run(C.UpdateOp(self.part.id, self.op.id, changes))
            self.accept()
            return
        if self.face is None:
            o = (self.ox.value(), self.oy.value(), self.oz.value())
            self.ctl.run(C.AddOp(self.part.id, hole_op(o, (0, 0, -1), (1, 0, 0), **kw)))
            self.accept()
            return
        umin, umax, vmin, vmax = self.bounds
        u = umin + self.du.value() if self.ref_u.currentIndex() == 0 else umax - self.du.value()
        v = vmin + self.dv.value() if self.ref_v.currentIndex() == 0 else vmax - self.dv.value()
        n = self.face.normal
        direction = tf.scale(n, -1.0)
        ops = []
        for i in range(self.repeat.value()):
            du = self.step.value() * i if self.step_axis.currentIndex() == 0 else 0.0
            dv = self.step.value() * i if self.step_axis.currentIndex() == 1 else 0.0
            o = tf.add(self.face.center, tf.add(tf.scale(self.x, u + du), tf.scale(self.y, v + dv)))
            ops.append(hole_op(o, direction, self.x, **kw))
        for op in ops:
            self.ctl.run(C.AddOp(self.part.id, op, label="Perçage"))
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
