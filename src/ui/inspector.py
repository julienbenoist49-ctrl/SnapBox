"""Inspecteur de propriétés contextuel (QStackedWidget : projet, pièce, groupe, multi-sélection, usinage)."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..core import bodies as bd
from ..core import commands as C
from ..core import crashlog
from ..core import geometry as geo
from ..core import placement
from ..core import transform as tf
from ..core.analysis import format_mass
from ..core.assembly import Group, Part
from ..core.constraints import MateRelation, SupportRelation
from ..core.fasteners import SIZES, WIRE_DUCT_SIZES, din_rail_types, fastener_types, lengths_for, type_family
from ..core.materials import all_materials
from .icons import icon
from .numeric import NumberSpin

PAGES = ("project", "part", "group", "multi", "op")


def _spin(value: float, lo: float, hi: float, decimals: int = 2, suffix: str = " mm", step: float = 1.0) -> QDoubleSpinBox:
    s = NumberSpin()
    s.setRange(lo, hi)
    s.setDecimals(decimals)
    s.setSingleStep(step)
    s.setSuffix(suffix)
    s.setKeyboardTracking(False)
    s.setValue(value)
    s.setAlignment(Qt.AlignRight)
    return s


def _compact(root: QWidget) -> None:
    """Le panneau doit tenir dans un dock étroit : champs compressibles, jamais de débordement horizontal."""
    for s in root.findChildren(QDoubleSpinBox) + root.findChildren(QSpinBox):
        s.setMinimumWidth(62)
        s.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
    for c in root.findChildren(QComboBox):
        c.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        c.setMinimumContentsLength(5)
    for e in root.findChildren(QLineEdit):
        if not isinstance(e.parent(), (QDoubleSpinBox, QSpinBox, QComboBox)):
            e.setMinimumWidth(60)
    for b in root.findChildren(QPushButton):
        if b.fontMetrics().horizontalAdvance(b.text()) + 40 > 150:
            b.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            b.setMinimumWidth(80)
            if not b.toolTip():
                b.setToolTip(b.text())
        else:
            b.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
    for lb in root.findChildren(QLabel):
        if lb.fontMetrics().horizontalAdvance(lb.text()) > 150 and not lb.wordWrap():
            lb.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            lb.setMinimumWidth(40)
            if not lb.toolTip():
                lb.setToolTip(lb.text())


def _on_commit(spin: QDoubleSpinBox, callback) -> None:
    """Valide sur Entrée/perte de focus ou flèches, une seule fois par changement réel."""
    state = {"v": spin.value()}

    def fire(*_):
        v = spin.value()
        if abs(v - state["v"]) > 1e-9:
            state["v"] = v
            callback(v)

    spin.valueChanged.connect(fire)


def _label(text: str, obj: str | None = None) -> QLabel:
    lb = QLabel(text)
    lb.setTextInteractionFlags(Qt.TextSelectableByMouse)
    lb.setWordWrap(True)
    if obj:
        lb.setObjectName(obj)
    return lb


class Inspector(QWidget):
    editMasterRequested = Signal(str)
    pickCenterFaceRequested = Signal()  # « Autre paroi… » : la vue attend un clic sur une face plane
    exportPartRequested = Signal(list)
    editOpRequested = Signal(str, str)
    alignRequested = Signal(str, str)

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.ctl = controller
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget()
        lay.addWidget(self.stack)
        self.scrolls: dict[str, QScrollArea] = {}
        for name in PAGES:
            sa = QScrollArea()
            sa.setWidgetResizable(True)
            sa.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            sa.setFrameShape(QFrame.NoFrame)
            self.scrolls[name] = sa
            self.stack.addWidget(sa)
        self.current_op: tuple[str, str] | None = None
        self.current_body: tuple[str, str] | None = None  # sous-élément d'un composant STEP
        self.machining: QWidget | None = None  # panneau de l'atelier, affiché tant que l'outil est actif
        # Reconstruction différée : une page ne doit jamais être détruite pendant qu'un de ses propres champs est en
        # train d'émettre le signal qui a provoqué le changement (plantage natif de Qt).
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self.refresh)
        self.ctl.selectionChanged.connect(lambda _ids: self._on_selection())
        self.ctl.documentChanged.connect(lambda _p: self.schedule_refresh())
        self.ctl.documentReset.connect(self.schedule_refresh)
        self.ctl.opSelected.connect(self._on_op)
        self.ctl.bodySelected.connect(self._on_body)
        self.ctl.libraryChanged.connect(lambda _c: self.schedule_refresh())
        self.ctl.centerFaceChanged.connect(self.schedule_refresh)
        self.refresh()

    # ---------------------------------------------------------------- aiguillage
    @property
    def doc(self):
        return self.ctl.document

    def schedule_refresh(self) -> None:
        self._timer.start()

    def _on_selection(self) -> None:
        self.current_op = self.current_body = None
        self.schedule_refresh()

    def _on_op(self, part_id: str, op_id: str) -> None:
        self.current_op = (part_id, op_id) if op_id else None
        self.schedule_refresh()

    def _on_body(self, part_id: str, body_id: str) -> None:
        self.current_body = (part_id, body_id) if body_id else None
        self.schedule_refresh()

    def set_machining_panel(self, panel: QWidget) -> None:
        self.machining = panel
        self.stack.addWidget(panel)

    def show_machining(self, on: bool) -> None:
        """L'atelier d'usinage occupe tout le panneau droit ; on retrouve les propriétés en le quittant."""
        if self.machining is None:
            return
        if on:
            self.stack.setCurrentWidget(self.machining)
        elif self.stack.currentWidget() is self.machining:
            self.refresh()

    def _page_alive(self, node_id: str) -> bool:
        """Un champ peut encore émettre après la suppression de sa pièce : son action est alors ignorée."""
        return node_id in self.doc.assembly.nodes

    @crashlog.guarded("Panneau des propriétés")
    def refresh(self) -> None:
        self._timer.stop()
        asm = self.doc.assembly
        sel = [s for s in self.ctl.selection if s in asm.nodes]
        if self.current_op and self.current_op[0] in asm.nodes and len(sel) <= 1:
            part = asm.part(self.current_op[0])
            op = next((o for o in part.ops if o.id == self.current_op[1]), None)
            if op is not None:
                self._show("op", self._build_op(part, op))
                return
            self.current_op = None
        if self.current_body and self.current_body[0] in asm.nodes and len(sel) <= 1:
            part = asm.part(self.current_body[0])
            body = next((b for b in self.doc.provider.bodies(part) if b.id == self.current_body[1]), None)
            if body is not None:
                self._show("op", self._build_body(part, body))
                return
            self.current_body = None
        if not sel:
            self._show("project", self._build_project())
        elif len(sel) > 1:
            self._show("multi", self._build_multi(sel))
        elif isinstance(asm.node(sel[0]), Group):
            self._show("group", self._build_group(asm.node(sel[0])))
        else:
            self._show("part", self._build_part(asm.node(sel[0])))

    def _show(self, page: str, widget: QWidget) -> None:
        _compact(widget)
        sa = self.scrolls[page]
        position = sa.verticalScrollBar().value() if self.stack.currentWidget() is sa else 0
        old = sa.takeWidget()
        if old is not None:
            old.blockSignals(True)
            for child in old.findChildren(QWidget):
                child.blockSignals(True)  # la perte de focus d'un champ retiré ne doit plus lancer de commande
            old.hide()
            old.deleteLater()
        sa.setWidget(widget)
        sa.verticalScrollBar().setValue(position)
        if self.machining is None or self.stack.currentWidget() is not self.machining or self.machining.mode.vp.tool != "drill":
            self.stack.setCurrentWidget(sa)

    @staticmethod
    def _page() -> tuple[QWidget, QVBoxLayout]:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(8, 6, 8, 8)
        v.setSpacing(8)
        return w, v

    # ---------------------------------------------------------------- projet
    def _build_project(self) -> QWidget:
        w, v = self._page()
        asm = self.doc.assembly
        v.addWidget(_label(asm.name, "title"))
        parts = list(asm.parts())
        g = QGroupBox("Projet")
        f = QFormLayout(g)
        f.addRow("Pièces", QLabel(str(len(parts))))
        f.addRow("Sous-assemblages", QLabel(str(sum(1 for n in asm.nodes.values() if isinstance(n, Group)))))
        f.addRow("Visserie", QLabel(str(sum(1 for p in parts if self.doc.provider.info(p).is_fastener))))
        if parts:
            mass, cog = self.doc.total_mass()
            f.addRow("Masse totale", QLabel(format_mass(mass)))
            f.addRow("Centre de gravité", QLabel(f"X {cog[0]:.1f}  Y {cog[1]:.1f}  Z {cog[2]:.1f} mm"))
            b = self.doc.scene_bounds()
            if b:
                s = geo.bounds_size(b)
                f.addRow("Encombrement", QLabel(f"{s[0]:.1f} × {s[1]:.1f} × {s[2]:.1f} mm"))
        f.addRow("Fichier", _label(str(self.doc.path) if self.doc.path else "non enregistré"))
        v.addWidget(g)
        lib = self.ctl.library
        g2 = QGroupBox("Bibliothèque active")
        f2 = QFormLayout(g2)
        f2.addRow("Dossier", _label(str(lib.directory)))
        f2.addRow("Composants", QLabel(str(len(lib))))
        state = QLabel("Lecture seule" if lib.read_only else "Lecture/écriture")
        state.setObjectName("badge" if lib.read_only else "badgeOk")
        f2.addRow("Accès", state)
        if lib.fallback_message:
            f2.addRow("⚠", _label(lib.fallback_message))
        v.addWidget(g2)
        hint = _label("Astuce : ouvrez la bibliothèque (F3), double-cliquez un composant pour l'insérer, puis utilisez "
                      "l'aimant (M) pour le plaquer sur une paroi. Les cotes aux bords restent modifiables à tout moment.", "hint")
        v.addWidget(hint)
        v.addStretch(1)
        return w

    # ---------------------------------------------------------------- pièce
    def _build_part(self, part: Part) -> QWidget:
        w, v = self._page()
        prov = self.doc.provider
        info = prov.info(part)
        head = QHBoxLayout()
        name = QLineEdit(part.name)
        name.setStyleSheet("font-weight:700;font-size:13px;")
        name.editingFinished.connect(lambda: self._page_alive(part.id) and name.text().strip() != part.name
                                     and self.ctl.run(C.Rename(part.id, name.text())))
        head.addWidget(name, 1)
        src = QLabel(info.source_label)
        src.setObjectName("badge" if info.missing else "badgeOk")
        head.addWidget(src)
        v.addLayout(head)

        # informations et métadonnées
        g = QGroupBox("Informations")
        f = QFormLayout(g)
        f.addRow("Désignation", _label(info.name))
        for key, label in (("reference", "Référence"), ("manufacturer", "Fabricant"), ("supplier", "Fournisseur"), ("category", "Catégorie")):
            le = QLineEdit(getattr(info, key))
            le.setPlaceholderText("—")
            if key in part.meta_overrides:
                le.setStyleSheet("background:#fff8e6;")
                le.setToolTip("Surcharge locale (le modèle maître est différent)")
            le.editingFinished.connect(lambda k=key, e=le: self._page_alive(part.id) and e.text() != getattr(prov.info(part), k)
                                       and self.ctl.run(C.SetMeta(part.id, k, e.text())))
            f.addRow(label, le)
        if info.url:
            row = QHBoxLayout()
            url = _label(info.url)
            row.addWidget(url, 1)
            b = QToolButton()
            b.setIcon(icon("link"))
            b.setToolTip("Ouvrir la page produit dans le navigateur")
            b.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(info.url)))
            row.addWidget(b)
            f.addRow("URL", row)
        lb = prov.local_bounds(part)
        s = geo.bounds_size(lb)
        f.addRow("Dimensions", QLabel(f"{s[0]:.2f} × {s[1]:.2f} × {s[2]:.2f} mm"))
        f.addRow("Masse", QLabel(f"{format_mass(prov.mass_grams(part))}  (ρ = {info.density:.2f} g/cm³)"))
        if info.standard:
            f.addRow("Norme", QLabel(info.standard))
        if part.source.kind == "library" and not info.missing:
            f.addRow("Révision maître", QLabel(f"r{info.revision}"))
        for name, value in info.properties.items():  # propriétés personnalisées du modèle maître (bibliothèque)
            f.addRow(name, _label(value or "—"))
        v.addWidget(g)

        # matière (les couleurs se règlent dans la bibliothèque, sur le modèle maître)
        g = QGroupBox("Matière")
        f = QFormLayout(g)
        mat = QComboBox()
        mat.addItem("(matière du modèle)", "")
        for m in all_materials():
            mat.addItem(m.name, m.name)
        idx = mat.findData(part.material_override)
        mat.setCurrentIndex(max(0, idx))
        mat.currentIndexChanged.connect(lambda _i: self.ctl.run(C.SetMaterial([part.id], mat.currentData())))
        f.addRow("Matière", mat)
        reset = QPushButton("Revenir au modèle maître")
        reset.setToolTip("Revenir à la matière, aux couleurs et aux métadonnées du modèle maître "
                         "(les couleurs se modifient dans la bibliothèque, sur le modèle maître)")
        reset.clicked.connect(lambda: self.ctl.run(C.ResetOverrides([part.id])))
        f.addRow("", reset)
        v.addWidget(g)

        if part.source.kind == "generated":
            v.addWidget(self._params_box(part))
        v.addWidget(self._placement_box(part))
        if part.ops:
            v.addWidget(self._ops_box(part))
        v.addWidget(self._actions_box(part, info))
        v.addStretch(1)
        return w

    # ---------------------------------------------------------------- paramètres (visserie, platines, rails)
    def _params_box(self, part: Part) -> QGroupBox:
        p = dict(part.source.params)
        gen = part.source.generator
        g = QGroupBox("Paramètres")
        f = QFormLayout(g)

        def change(**kw):
            q = dict(part.source.params)
            q.update(kw)
            if gen == "fastener" and "size" in kw or "type" in kw:
                lens = lengths_for(q.get("type", "iso4762"), q.get("size", "M3"))
                if lens and float(q.get("length", 0) or 0) not in lens:
                    q["length"] = min(lens, key=lambda L: abs(L - float(q.get("length", lens[0]) or lens[0])))
            self.ctl.run(C.ChangeParams(part.id, q))

        if gen == "fastener":
            t = QComboBox()
            for code, label in fastener_types():
                t.addItem(label, code)
            t.setCurrentIndex(max(0, t.findData(p.get("type", "iso4762"))))
            t.currentIndexChanged.connect(lambda _i: change(type=t.currentData()))
            f.addRow("Type", t)
            sz = QComboBox()
            sz.addItems(list(SIZES))
            sz.setCurrentText(p.get("size", "M3"))
            sz.currentTextChanged.connect(lambda s: change(size=s))
            f.addRow("Diamètre", sz)
            lens = lengths_for(p.get("type", "iso4762"), p.get("size", "M3"))
            if lens:
                ln = QComboBox()
                for L in lens:
                    ln.addItem(f"{L:g} mm", L)
                cur = float(p.get("length", lens[0]))
                ln.setCurrentIndex(max(0, ln.findData(cur)))
                ln.currentIndexChanged.connect(lambda _i: change(length=ln.currentData()))
                f.addRow("Longueur", ln)
            if type_family(p.get("type", "")) == "standoff":
                var = QComboBox()
                var.addItem("Femelle-femelle", "ff")
                var.addItem("Mâle-femelle", "mf")
                var.setCurrentIndex(max(0, var.findData(p.get("variant", "ff"))))
                var.currentIndexChanged.connect(lambda _i: change(variant=var.currentData()))
                f.addRow("Variante", var)
        elif gen == "plate":
            for key, label, lo, hi, default in (("width", "Largeur", 1, 5000, 100.0), ("height", "Hauteur", 1, 5000, 60.0),
                                                ("thickness", "Épaisseur", 0.1, 200, 2.0), ("corner_radius", "Congés", 0, 500, 0.0)):
                s = _spin(float(p.get(key, default)), lo, hi)
                _on_commit(s, lambda val, k=key: change(**{k: val}))
                f.addRow(label, s)
        elif gen == "din_rail":
            kind = QComboBox()
            for code, label in din_rail_types().items():
                kind.addItem(label, code)
            kind.setCurrentIndex(max(0, kind.findData(p.get("profile", "TH35-7.5"))))
            kind.currentIndexChanged.connect(lambda _i: change(profile=kind.currentData()))
            f.addRow("Profil", kind)
            s = _spin(float(p.get("length", 200.0)), 10, 3000)
            _on_commit(s, lambda val: change(length=val))
            f.addRow("Longueur", s)
            sl = QCheckBox("Rail perforé (lumières 6,2 × 18)")
            sl.setChecked(bool(p.get("slotted", True)))
            sl.toggled.connect(lambda on: change(slotted=on))
            f.addRow("", sl)
        elif gen == "wire_duct":
            size = QComboBox()
            cur = (int(round(float(p.get("width", 40.0)))), int(round(float(p.get("height", 60.0)))))
            sizes = list(WIRE_DUCT_SIZES) + ([cur] if cur not in WIRE_DUCT_SIZES else [])
            for dw, dh in sizes:
                size.addItem(f"{dw} × {dh} mm", (dw, dh))
            size.setCurrentIndex(sizes.index(cur))  # findData ne retrouve pas un tuple
            size.currentIndexChanged.connect(lambda _i: change(width=float(size.currentData()[0]), height=float(size.currentData()[1])))
            f.addRow("Section", size)
            s = _spin(float(p.get("length", 300.0)), 20, 3000)
            _on_commit(s, lambda val: change(length=val))
            f.addRow("Longueur", s)
            for key, text in (("fingers", "Peigne (fentes)"), ("cover", "Couvercle")):
                cb = QCheckBox(text)
                cb.setChecked(bool(p.get(key, True)))
                cb.toggled.connect(lambda on, k=key: change(**{k: on}))
                f.addRow("", cb)
        mat = QComboBox()
        mat.addItem("(par défaut)", "")
        for m in all_materials():
            mat.addItem(m.name, m.name)
        mat.setCurrentIndex(max(0, mat.findData(p.get("material", ""))))
        mat.currentIndexChanged.connect(lambda _i: change(material=mat.currentData()))
        f.addRow("Matière", mat)
        return g

    # ---------------------------------------------------------------- positionnement et cotes aux bords
    def _placement_box(self, node) -> QGroupBox:
        asm = self.doc.assembly
        g = QGroupBox("Positionnement, cotes aux bords && démontage")
        v = QVBoxLayout(g)
        frozen = asm.is_frozen(node.id)
        lock_row = QHBoxLayout()
        lock = QPushButton("Déverrouiller" if frozen else "Figer ici")
        lock.setObjectName("lockButton")
        lock.setIcon(icon("lock" if frozen else "unlock"))
        lock.setToolTip("Cadenas : figée, la pièce ne peut plus être déplacée ni sortir de son rail par erreur (L)")
        lock.clicked.connect(lambda: self.ctl.run(C.SetLocked([node.id], not frozen)))
        lock_row.addWidget(_label("Pièce figée : position verrouillée." if frozen else "Position libre : figez-la quand elle est bien placée.",
                                  "hint"), 1)
        lock_row.addWidget(lock)
        v.addLayout(lock_row)
        W = asm.world(node.id)
        pos = tf.get_translation(W)
        rot = tf.to_euler_xyz(W)
        grid = QGridLayout()
        spins = []
        for i, axis in enumerate("XYZ"):
            grid.addWidget(QLabel(axis), i, 0)
            s = _spin(pos[i], -1e5, 1e5, 3, " mm")
            grid.addWidget(s, i, 1)
            spins.append(s)
        for i, axis in enumerate("XYZ"):
            grid.addWidget(QLabel(f"R{axis.lower()}"), i, 2)
            s = _spin(rot[i], -360, 360, 2, " °", 15.0)
            grid.addWidget(s, i, 3)
            spins.append(s)
        grid.setColumnStretch(1, 3)
        grid.setColumnStretch(3, 2)

        def commit(_v=None):
            vals = [s.value() for s in spins]
            self.ctl.run(C.SetPlacement(node.id, tuple(vals[:3]), tuple(vals[3:])))

        for s in spins:
            _on_commit(s, commit)
        v.addLayout(grid)

        rel = node.constraint
        virtual = placement.placement_relation(self.doc, node.id) if rel is None else None
        if isinstance(rel, SupportRelation):
            target = asm.nodes.get(rel.target)
            v.addWidget(_label(f"Posé sur : {target.name if target else '?'}", "hint"))
            v.addLayout(self._dims_grid(node, rel, False))
            extra = QHBoxLayout()
            extra.addWidget(QLabel("Rotation"))
            ang = _spin(rel.angle, -360, 360, 1, " °", 90.0)
            _on_commit(ang, lambda val: self.ctl.run(C.SetRelation(node.id, {"angle": val}, label="Rotation sur la paroi")))
            extra.addWidget(ang)
            extra.addWidget(QLabel("Décalage"))
            off = _spin(rel.offset, -1e4, 1e4, 2, " mm", 0.5)
            _on_commit(off, lambda val: self.ctl.run(C.SetRelation(node.id, {"offset": val}, label="Décalage")))
            extra.addWidget(off)
            v.addLayout(extra)
            fl = QPushButton("Inverser")
            fl.setIcon(icon("flip"))
            fl.clicked.connect(lambda: self.ctl.run(C.SetRelation(node.id, {"flip": not rel.flip}, label="Inverser")))
            v.addWidget(fl)
        elif virtual is not None:
            carrier = placement.carrier_support(asm, node.id)
            group = asm.nodes.get(carrier[0]) if carrier else None
            target = asm.nodes.get(virtual.target)
            v.addWidget(_label(f"Élément de « {group.name if group else '?'} », posé sur « {target.name if target else '?'} » : "
                               "ses cotes le déplacent dans son sous-assemblage.", "hint"))
            v.addLayout(self._dims_grid(node, virtual, True))
        elif isinstance(rel, MateRelation):
            target = asm.nodes.get(rel.target)
            v.addWidget(_label(f"Aimanté sur : {target.name if target else '?'}", "hint"))
            extra = QHBoxLayout()
            extra.addWidget(QLabel("Rotation"))
            ang = _spin(rel.angle, -360, 360, 1, " °", 90.0)
            _on_commit(ang, lambda val: self.ctl.run(C.SetRelation(node.id, {"angle": val}, label="Rotation d'aimant")))
            extra.addWidget(ang)
            extra.addWidget(QLabel("Décalage"))
            off = _spin(rel.offset, -1e4, 1e4, 2, " mm", 0.5)
            _on_commit(off, lambda val: self.ctl.run(C.SetRelation(node.id, {"offset": val}, label="Décalage d'aimant")))
            extra.addWidget(off)
            v.addLayout(extra)
            fl = QPushButton("Inverser la normale")
            fl.setIcon(icon("flip"))
            fl.clicked.connect(lambda: self.ctl.run(C.SetRelation(node.id, {"flip": not rel.flip}, label="Inverser")))
            v.addWidget(fl)

        # contraintes actives
        lst = QVBoxLayout()
        if rel is not None:
            row = QHBoxLayout()
            row.addWidget(QLabel(), 0)
            txt = _label(rel.describe())
            row.addWidget(txt, 1)
            b = QPushButton("Détacher")
            b.setIcon(icon("detach"))
            b.setToolTip("Libérer / démonter : supprime la contrainte, la pièce reste en place et devient libre")
            b.clicked.connect(lambda: self.ctl.run(C.Detach([node.id])))
            row.addWidget(b)
            lst.addLayout(row)
        else:
            lst.addWidget(_label("Aucune contrainte : pièce libre.", "hint"))
        deps = asm.dependents_of(node.id)
        if deps:
            lst.addWidget(_label(f"{len(deps)} pièce(s) aimantée(s) sur cet élément (elles suivent ses déplacements).", "hint"))
        v.addLayout(lst)
        v.addWidget(self._centering_box(node))
        if frozen:  # tout reste lisible, rien n'est modifiable tant que le cadenas est fermé
            for w in g.findChildren(QWidget):
                if w is not lock and not isinstance(w, QLabel):
                    w.setEnabled(False)
        return g

    def _dims_grid(self, node, rel: SupportRelation, virtual: bool) -> QGridLayout:
        """Cotes H et V aux bords de la paroi, bord de référence et centre / bord extérieur. ``virtual`` : élément d'un
        sous-assemblage, dont la pose est portée par le groupe (la cote le déplace dans son groupe)."""

        def set_dim(axis, val):
            key = "du" if axis == "u" else "dv"
            self.ctl.run(C.SetVirtualDims(node.id, {key: val}) if virtual else C.SetRelation(node.id, {key: val}, label="Cote au bord"))

        def set_ref(axis, ref=None, mode=None):
            if virtual:
                changes = {k: x for k, x in ((f"ref_{axis}", ref), (f"mode_{axis}", mode)) if x}
                self.ctl.run(C.SetVirtualDims(node.id, changes, label="Référence de cote"))
            else:
                self.ctl.run(C.SetEdgeReference(node.id, axis, ref=ref, mode=mode))

        dims = QGridLayout()
        dims.setColumnStretch(1, 1)
        dims.setColumnStretch(2, 1)
        for k, axis in enumerate(("u", "v")):
            row = 2 * k
            value = rel.du if axis == "u" else rel.dv
            dims.addWidget(QLabel("<b>Cote H</b>" if axis == "u" else "<b>Cote V</b>"), row, 0)
            s = _spin(value, -1e5, 1e5, 2, " mm", 0.5)
            s.setObjectName(f"dim_{axis}")
            s.setToolTip("Distance au bord de référence de la paroi support (modifiable à tout moment)")
            _on_commit(s, lambda val, a=axis: set_dim(a, val))
            dims.addWidget(s, row, 1, 1, 2)
            ref = QComboBox()
            ref.setToolTip("Bord de référence de la paroi")
            names = ("Bord gauche", "Bord droit") if axis == "u" else ("Bord bas", "Bord haut")
            ref.addItem(names[0], "min")
            ref.addItem(names[1], "max")
            ref.setCurrentIndex(0 if (rel.ref_u if axis == "u" else rel.ref_v) == "min" else 1)
            ref.currentIndexChanged.connect(lambda _i, a=axis, c=ref: set_ref(a, ref=c.currentData()))
            dims.addWidget(ref, row + 1, 1)
            mode = QComboBox()
            mode.setToolTip("Mesurer jusqu'au centre ou au bord extérieur du composant")
            mode.addItem("Centre", "center")
            mode.addItem("Bord extérieur", "edge")
            mode.setCurrentIndex(0 if (rel.mode_u if axis == "u" else rel.mode_v) == "center" else 1)
            mode.currentIndexChanged.connect(lambda _i, a=axis, c=mode: set_ref(a, mode=c.currentData()))
            dims.addWidget(mode, row + 1, 2)
        return dims

    def _centering_box(self, node) -> QGroupBox:
        """Centrer axe par axe, sur la paroi support (la sienne ou celle de son sous-assemblage) ou sur une autre paroi."""
        asm = self.doc.assembly
        face, custom = self.ctl.centering_face(node.id)
        g = QGroupBox("Centrage")
        g.setObjectName("centeringBox")
        v = QVBoxLayout(g)
        if face is None:
            v.addWidget(_label("Aucune paroi : posez la pièce sur une face (Aimant), ou choisissez une paroi de référence.", "hint"))
        else:
            owner = asm.nodes[face[0]].name
            v.addWidget(_label(f"Sur la face choisie de « {owner} »" if custom else f"Sur sa paroi support : « {owner} »", "hint"))
            a, b = placement.face_axis_names(asm, face)
            row = QHBoxLayout()
            for axes, text in (("u", f"Centrer {a}"), ("v", f"Centrer {b}"), ("uv", f"{a} et {b}")):
                bt = QPushButton(text)
                bt.setObjectName(f"center_{axes}")
                bt.setIcon(icon("center"))
                bt.setToolTip(f"Centrer selon {text.replace('Centrer ', '')} sur cette paroi ; la pièce ne quitte pas la sienne")
                bt.clicked.connect(lambda _c=False, ax=axes: self.ctl.center_on([node.id], ax, face if custom else None))
                row.addWidget(bt)
            v.addLayout(row)
        row = QHBoxLayout()
        pick = QPushButton("Autre paroi…")
        pick.setObjectName("pickCenterFace")
        pick.setIcon(icon("plate"))
        pick.setToolTip("Choisir la paroi de référence : cliquez ensuite une face plane dans la vue (Échap : annuler)")
        pick.clicked.connect(self.pickCenterFaceRequested.emit)
        row.addWidget(pick)
        if custom:
            back = QPushButton("Paroi support")
            back.setObjectName("supportCenterFace")
            back.setToolTip("Revenir au centrage sur la paroi support de la pièce")
            back.clicked.connect(self.ctl.clear_center_face)
            row.addWidget(back)
        v.addLayout(row)
        return g

    # ---------------------------------------------------------------- usinage
    def _ops_box(self, part: Part) -> QGroupBox:
        g = QGroupBox(f"Usinage non destructif ({len(part.ops)})")
        v = QVBoxLayout(g)
        lw = QListWidget()
        lw.setMaximumHeight(130)
        for op in part.ops:
            it = QListWidgetItem(icon("op_hole" if op.kind == "hole" else "op_cutout"), op.describe())
            it.setData(Qt.UserRole, op.id)
            if not op.enabled:
                it.setForeground(Qt.gray)
            lw.addItem(it)
        lw.itemDoubleClicked.connect(lambda it: self.editOpRequested.emit(part.id, it.data(Qt.UserRole)))
        v.addWidget(lw)
        errs = self.doc.provider.machining_errors(part)
        for e in errs:
            v.addWidget(_label("⚠ " + e))
        lw.setCurrentRow(0)
        row = QHBoxLayout()
        for text, ic, tip, fn in (
            ("Modifier", "edit", "Rouvrir l'usinage dans la vue 3D", lambda: lw.currentItem() and self.editOpRequested.emit(part.id, lw.currentItem().data(Qt.UserRole))),
            ("", "eye", "Activer / désactiver l'usinage", lambda: lw.currentItem() and self._toggle_op(part.id, lw.currentItem().data(Qt.UserRole))),
            ("", "delete", "Supprimer l'usinage", lambda: lw.currentItem() and self.ctl.run(C.RemoveOp(part.id, lw.currentItem().data(Qt.UserRole)))),
        ):
            b = QPushButton(text)
            b.setIcon(icon(ic))
            b.setToolTip(tip)
            b.clicked.connect(fn)
            row.addWidget(b, 1 if text else 0)
        v.addLayout(row)
        return g

    def _toggle_op(self, part_id: str, op_id: str) -> None:
        if not self._page_alive(part_id):
            return
        op = next((o for o in self.doc.assembly.part(part_id).ops if o.id == op_id), None)
        if op is not None:
            part = self.doc.assembly.part(part_id)
            self.ctl.run(C.UpdateOp(part.id, op_id, {"enabled": not op.enabled}, label="Activer/désactiver l'usinage"))

    # ---------------------------------------------------------------- actions rapides
    def _actions_box(self, part: Part, info) -> QGroupBox:
        g = QGroupBox("Actions rapides")
        v = QVBoxLayout(g)
        if info.cutout is not None:
            b = QPushButton("Percer l'empreinte sur la paroi support")
            b.setIcon(icon("footprint"))
            b.setObjectName("primary")
            b.clicked.connect(self.ctl.drill_footprint)
            v.addWidget(b)
        if info.is_fastener and info.hole is not None and info.hole.length > 0:
            row = QHBoxLayout()
            mode = QComboBox()
            mode.addItem("Trou de passage (ISO 273)", "clearance")
            mode.addItem("Taraudage dans la dernière pièce", "tap")
            row.addWidget(mode, 1)
            cb = QCheckBox("Lamage")
            row.addWidget(cb)
            v.addLayout(row)
            b = QPushButton("Percer le trou de passage / taraudage")
            b.setIcon(icon("drill"))
            b.setObjectName("primary")
            b.clicked.connect(lambda: self.ctl.drill_fastener(mode.currentData(), cb.isChecked()))
            v.addWidget(b)
        if part.source.kind == "library" and not info.missing:
            b = QPushButton("Éditer le modèle maître dans la bibliothèque")
            b.setIcon(icon("library"))
            b.clicked.connect(lambda: self.editMasterRequested.emit(part.source.component_uuid))
            v.addWidget(b)
        b = QPushButton("Exporter la pièce modifiée (STEP)")
        b.setIcon(icon("export"))
        b.clicked.connect(lambda: self.exportPartRequested.emit([part.id]))
        v.addWidget(b)
        if part.constraint is not None:
            b = QPushButton("Libérer / Démonter")
            b.setIcon(icon("detach"))
            b.clicked.connect(lambda: self.ctl.run(C.Detach([part.id])))
            v.addWidget(b)
        return g

    # ---------------------------------------------------------------- groupe
    def _build_group(self, group: Group) -> QWidget:
        w, v = self._page()
        asm = self.doc.assembly
        name = QLineEdit(group.name)
        name.setStyleSheet("font-weight:700;font-size:13px;")
        name.editingFinished.connect(lambda: self._page_alive(group.id) and name.text().strip() != group.name
                                     and self.ctl.run(C.Rename(group.id, name.text())))
        v.addWidget(name)
        g = QGroupBox("Sous-assemblage rigide")
        f = QFormLayout(g)
        parts = asm.parts_under(group.id)
        f.addRow("Pièces", QLabel(str(len(parts))))
        mass = sum(self.doc.provider.mass_grams(p) for p in parts)
        f.addRow("Masse", QLabel(format_mass(mass)))
        b = self.doc.provider.node_world_bounds(asm, group.id)
        if b:
            s = geo.bounds_size(b)
            f.addRow("Encombrement", QLabel(f"{s[0]:.1f} × {s[1]:.1f} × {s[2]:.1f} mm"))
        v.addWidget(g)
        v.addWidget(self._placement_box(group))
        row = QHBoxLayout()
        for text, ic, fn in (("Dissocier", "ungroup", self.ctl.ungroup), ("Dupliquer", "duplicate", self.ctl.duplicate)):
            bt = QPushButton(text)
            bt.setIcon(icon(ic))
            bt.clicked.connect(lambda _c=False, f=fn: f())
            row.addWidget(bt)
        v.addLayout(row)
        bt = QPushButton("Exporter le sous-assemblage (STEP)")
        bt.setIcon(icon("export"))
        bt.clicked.connect(lambda: self.exportPartRequested.emit([group.id]))
        v.addWidget(bt)
        v.addStretch(1)
        return w

    # ---------------------------------------------------------------- multi-sélection
    def _build_multi(self, sel: list[str]) -> QWidget:
        w, v = self._page()
        v.addWidget(_label(f"{len(sel)} éléments sélectionnés", "title"))
        mass = sum(self.doc.provider.mass_grams(p) for p in self.ctl.selected_parts())
        v.addWidget(QLabel(f"Masse cumulée : {format_mass(mass)}"))
        g = QGroupBox("Aligner sur le premier élément sélectionné")
        grid = QGridLayout(g)
        for r, axis in enumerate("xyz"):
            grid.addWidget(QLabel(axis.upper()), r, 0)
            for c, (mode, label) in enumerate((("min", "Min"), ("center", "Centres"), ("max", "Max")), start=1):
                b = QPushButton(label)
                b.clicked.connect(lambda _c=False, a=axis, m=mode: self.ctl.run(C.Align(list(self.ctl.selection), a, m)))
                grid.addWidget(b, r, c)
            if len(sel) >= 3:
                b = QPushButton("Répartir")
                b.setIcon(icon("distribute"))
                b.clicked.connect(lambda _c=False, a=axis: self.ctl.run(C.Distribute(list(self.ctl.selection), a)))
                grid.addWidget(b, r, 4)
        v.addWidget(g)
        row = QHBoxLayout()
        for text, ic, fn in (("Grouper", "group", self.ctl.group), ("Dupliquer", "duplicate", self.ctl.duplicate),
                             ("Détacher", "detach", self.ctl.detach)):
            b = QPushButton(text)
            b.setIcon(icon(ic))
            b.clicked.connect(lambda _c=False, f=fn: f())
            row.addWidget(b)
        v.addLayout(row)
        g2 = QGroupBox("Matière")
        h = QHBoxLayout(g2)
        mat = QComboBox()
        mat.addItem("(inchangée)", None)
        for m in all_materials():
            mat.addItem(m.name, m.name)
        mat.currentIndexChanged.connect(lambda _i: mat.currentData() and self.ctl.run(C.SetMaterial(list(self.ctl.selection), mat.currentData())))
        h.addWidget(mat, 1)
        v.addWidget(g2)
        v.addStretch(1)
        return w

    # ---------------------------------------------------------------- sous-élément d'un composant STEP
    def _build_body(self, part: Part, body: bd.SubBody) -> QWidget:
        w, v = self._page()
        v.addWidget(_label(body.name, "title"))
        v.addWidget(_label(f"{bd.KINDS.get(body.kind, 'Corps')} de : {part.name}", "hint"))
        bodies = self.doc.provider.bodies(part)
        leaves = bd.leaves(bodies, body.id)
        shape = self.doc.provider.body_shape(part, body.id)
        size = geo.bounds_size(geo.precise_bounds(shape))
        g = QGroupBox("Sous-élément")
        f = QFormLayout(g)
        f.addRow("Encombrement", QLabel(f"{size[0]:.2f} × {size[1]:.2f} × {size[2]:.2f} mm"))
        if any(b.kind == "solid" for b in leaves):
            f.addRow("Volume", QLabel(f"{geo.volume_and_centroid(shape)[0] / 1000.0:.3f} cm³"))
        f.addRow("Contenu", QLabel(f"{len(leaves)} corps, {sum(len(b.faces) for b in leaves)} faces"))
        on = QCheckBox("Affiché dans cet assemblage")
        on.setChecked(all(part.body_visibility.get(b.id, b.visible) for b in leaves))
        on.toggled.connect(lambda state: self._page_alive(part.id) and self.ctl.run(C.SetBodiesVisible(part.id, [body.id], state)))
        f.addRow("", on)
        v.addWidget(g)
        if part.source.kind == "library":
            b = QPushButton("Éditer le modèle maître dans la bibliothèque")
            b.setIcon(icon("library"))
            b.setToolTip("Supprimer, recolorer ou choisir les sous-pièces de l'empreinte, pour toutes les instances")
            b.clicked.connect(lambda: self.editMasterRequested.emit(part.source.component_uuid))
            v.addWidget(b)
        v.addStretch(1)
        return w

    # ---------------------------------------------------------------- opération d'usinage
    def _reference_box(self, part: Part, op) -> QGroupBox:
        """Point coté d'un usinage sélectionné ; les valeurs se modifient directement dans la vue 3D."""
        g = QGroupBox("Cotes aux arêtes")
        v = QVBoxLayout(g)
        if op.linked_instance:
            src = self.doc.assembly.nodes.get(op.linked_instance)
            v.addWidget(_label(f"Cette empreinte suit « {src.name if src else '?'} » : modifiez les cotes de ce composant dans la vue 3D."))
            return g
        border = bool(op.params.get("from_border"))
        anchor = tuple(op.params.get("anchor") or (0, 0))
        for text, ic, value, on in (("Centre de la découpe", "ref_center", False, not border and anchor == (0, 0)),
                                    ("Bord extérieur de la découpe", "ref_border", True, border)):
            b = QToolButton()
            b.setText(text)
            b.setIcon(icon(ic))
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.setCheckable(True)
            b.setChecked(on)
            b.setObjectName("choice")
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            b.clicked.connect(lambda _c=False, val=value: self.machining is not None and self.machining.mode.measure_from(val))
            v.addWidget(b)
        v.addWidget(_label("Dans la vue 3D : cliquez une cote pour saisir sa valeur, ou une arête (Gauche, Droite, Haut, Bas) pour mesurer depuis elle.", "hint"))
        return g

    def _build_op(self, part: Part, op) -> QWidget:
        w, v = self._page()
        v.addWidget(_label(op.describe(), "title"))
        v.addWidget(_label(f"Pièce : {part.name}", "hint"))
        b = QPushButton("Modifier dans la vue 3D")
        b.setIcon(icon("edit"))
        b.setObjectName("primary")
        b.setToolTip("Rouvre l'usinage avec toutes ses cotes")
        b.setVisible(not op.linked_instance)
        b.clicked.connect(lambda: self.editOpRequested.emit(part.id, op.id))
        v.addWidget(b)
        v.addWidget(self._reference_box(part, op))
        g = QGroupBox("Définition géométrique")
        g.setToolTip("Repère local de la pièce : l'usinage ne dépend d'aucun numéro de face")
        f = QFormLayout(g)
        f.setRowWrapPolicy(QFormLayout.WrapLongRows)
        f.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        o = op.origin
        f.addRow("Origine", _label(f"X {o[0]:.2f}   Y {o[1]:.2f}   Z {o[2]:.2f}"))
        d = op.direction
        f.addRow("Direction", _label(f"{d[0]:.2f}   {d[1]:.2f}   {d[2]:.2f}"))
        if op.kind == "hole":
            dia = _spin(op.diameter, 0.1, 500, 3)
            _on_commit(dia, lambda val: self.ctl.run(C.UpdateOp(part.id, op.id, {"diameter": val})))
            f.addRow("Diamètre", dia)
            through = QCheckBox("Débouchant")
            through.setChecked(op.depth is None)
            depth = _spin(op.depth or 5.0, 0.1, 1000, 2)
            depth.setEnabled(op.depth is not None)
            through.toggled.connect(lambda on: self.ctl.run(C.UpdateOp(part.id, op.id, {"depth": None if on else depth.value()})))
            _on_commit(depth, lambda val: self.ctl.run(C.UpdateOp(part.id, op.id, {"depth": val})))
            f.addRow("Profondeur", depth)
            f.addRow("", through)
            if op.thread:
                f.addRow("Taraudage", QLabel(op.thread))
        else:
            f.addRow("Profils", QLabel(str(len(op.features))))
            clr = _spin(op.clearance, 0.0, 10.0, 2, " mm", 0.05)
            _on_commit(clr, lambda val: self.ctl.run(C.UpdateOp(part.id, op.id, {"clearance": val})))
            f.addRow("Jeu radial", clr)
            if op.linked_instance:
                src = self.doc.assembly.nodes.get(op.linked_instance)
                f.addRow("Associée à", QLabel(src.name if src else "?"))
        en = QCheckBox("Opération active")
        en.setChecked(op.enabled)
        en.toggled.connect(lambda on: self.ctl.run(C.UpdateOp(part.id, op.id, {"enabled": on})))
        f.addRow("", en)
        v.addWidget(g)
        b = QPushButton("Supprimer l'usinage")
        b.setIcon(icon("delete"))
        b.setObjectName("danger")
        b.clicked.connect(lambda: self.ctl.run(C.RemoveOp(part.id, op.id)))
        v.addWidget(b)
        v.addStretch(1)
        return w
