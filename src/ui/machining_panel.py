"""Panneau droit de l'atelier « Usinage / Perçage » : tous les réglages, et les boutons de validation toujours visibles.

Le panneau ne calcule rien : il lit et modifie la session de :class:`~src.ui.machining_mode.MachiningMode`. Chaque
frappe met à jour l'aperçu dans la vue 3D.
"""
from __future__ import annotations

from html import escape

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..core import profile2d as p2
from ..core.fasteners import SIZES
from ..core.workshop import ANCHORS, EDGE_NAMES, EDGES, HOLE_MODES, NOTCHES, SHAPES
from .icons import icon
from .numeric import NumberSpin
from .shape_list import SharedShapesView
from .tool_hud import SHAPE_ICONS

#: libellés courts des boutons : lisibles en entier dans un panneau étroit (libellé complet en infobulle)
SHORT_SHAPES = {"hole": "Trou", "rect": "Rectangle", "slot": "Oblong", "polygon": "Polygone", "notch": "Encoche",
                "profile": "Spécifique"}
FITS = {"fine": "Fin (H12)", "medium": "Moyen (H13)", "coarse": "Large (H14)"}


class _Form(QGridLayout):
    """Grille libellé / champ : libellés alignés, champs extensibles, rien ne déborde d'un panneau étroit."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setContentsMargins(0, 2, 0, 2)
        self.setHorizontalSpacing(8)
        self.setVerticalSpacing(6)
        self.setColumnMinimumWidth(0, 70)
        self.setColumnStretch(1, 1)

    def row(self, label: str | QWidget, *fields: QWidget) -> None:
        r = self.rowCount()
        self.addWidget(QLabel(label) if isinstance(label, str) else label, r, 0)
        if len(fields) == 1:
            self.addWidget(fields[0], r, 1)
            return
        h = QHBoxLayout()
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        for f in fields:
            h.addWidget(f, 1)
        self.addLayout(h, r, 1)


def _shrinkable(w: QWidget, minimum: int = 56) -> QWidget:
    w.setMinimumWidth(minimum)
    w.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    return w


class MachiningPanel(QWidget):
    def __init__(self, mode, parent=None):
        super().__init__(parent)
        self.mode = mode
        self._syncing = False
        self._fields: dict[str, QWidget] = {}
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget()
        self.body = QVBoxLayout(body)
        self.body.setContentsMargins(8, 6, 8, 8)
        self.body.setSpacing(8)
        self.heading = QLabel("Usinage / Perçage")
        self.heading.setObjectName("title")
        self.heading.setWordWrap(True)
        self.body.addWidget(self.heading)
        self.body.addWidget(self._shape_box())
        self.body.addWidget(self._size_box())
        self.body.addWidget(self._position_box())
        self.repeat_box = self._repeat_box()
        self.body.addWidget(self.repeat_box)
        self.body.addStretch(1)
        self.scroll.setWidget(body)
        root.addWidget(self.scroll, 1)
        root.addWidget(self._footer())
        mode.changed.connect(self.sync)
        self.sync()

    # ---------------------------------------------------------------- champs
    def _spin(self, key: str, lo: float = 0.0, hi: float = 5000.0, suffix: str = " mm", step: float = 0.5, decimals: int = 2) -> QDoubleSpinBox:
        s = NumberSpin()
        s.setRange(lo, hi)
        s.setDecimals(decimals)
        s.setSuffix(suffix)
        s.setSingleStep(step)
        s.setAlignment(Qt.AlignRight)
        s.valueChanged.connect(lambda v, k=key: self._edit(k, v))
        self._fields[key] = s
        return _shrinkable(s)

    def _check(self, key: str, text: str) -> QCheckBox:
        c = QCheckBox(text)
        c.toggled.connect(lambda on, k=key: self._edit(k, on))
        self._fields[key] = c
        return c

    def _combo(self, key: str, items: dict) -> QComboBox:
        c = QComboBox()
        for data, label in items.items():
            c.addItem(label, data)
        c.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        c.setMinimumContentsLength(4)
        c.currentIndexChanged.connect(lambda _i, k=key, w=c: self._edit(k, w.currentData()))
        self._fields[key] = c
        return _shrinkable(c)

    def _edit(self, key: str, value) -> None:
        if not self._syncing:
            self.mode.set_tool_values(**{key: value})

    # ---------------------------------------------------------------- groupes
    def _shape_box(self) -> QGroupBox:
        g = QGroupBox("Forme")
        grid = QGridLayout(g)
        grid.setSpacing(4)
        self.shape_group = QButtonGroup(self)
        self.shape_buttons = {}
        for i, (code, label) in enumerate(SHAPES.items()):
            b = QToolButton()
            b.setIcon(icon(SHAPE_ICONS[code]))
            b.setIconSize(QSize(22, 22))
            b.setText(SHORT_SHAPES[code])
            b.setToolTip(label)
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.setCheckable(True)
            b.setObjectName("choice")
            _shrinkable(b, 100)
            b.clicked.connect(lambda _c=False, s=code: self._choose_shape(s))
            self.shape_group.addButton(b)
            self.shape_buttons[code] = b
            grid.addWidget(b, i // 2, i % 2)
        return g

    def _choose_shape(self, shape: str) -> None:
        self._edit("shape", shape)
        if shape == "profile" and not self._spec().profile:  # rien à découper : on propose aussitôt d'en créer une
            self.mode.open_creator()

    def _section(self, *shapes: str) -> _Form:
        w = QWidget()
        self._sections.append((shapes, w))
        self._size_layout.addWidget(w)
        return _Form(w)

    def _size_box(self) -> QGroupBox:
        g = QGroupBox("Dimensions")
        self._size_layout = QVBoxLayout(g)
        self._size_layout.setSpacing(4)
        self._sections: list[tuple[tuple, QWidget]] = []

        f = self._section("hole")
        f.row("Type", self._combo("hole_mode", HOLE_MODES))
        self.size_label = QLabel("Norme")
        f.row(self.size_label, self._combo("size", {s: s for s in SIZES}))
        f.row("Jeu", self._combo("fit", FITS))
        f.row("Diamètre", self._spin("diameter", 0.1, 500.0, decimals=3))
        f.row(self._check("counterbore", "Lamage"), self._spin("counterbore_diameter", 0.1, 500.0))
        f.row("", self._spin("counterbore_depth", 0.1, 500.0))
        f.row(self._check("countersink", "Fraisage"), self._spin("countersink_diameter", 0.1, 500.0))
        for key, prefix in (("counterbore_diameter", "Ø "), ("counterbore_depth", "prof. "), ("countersink_diameter", "Ø ")):
            self._fields[key].setPrefix(prefix)

        f = self._section("notch")
        f.row("Contour", self._combo("notch", {k: v[0] for k, v in NOTCHES.items()}))
        f = self._section("rect", "notch")
        f.row("Largeur L", self._spin("width", 0.1))
        f.row("Hauteur H", self._spin("height", 0.1))
        self._lh_section = self._sections[-1][1]
        f = self._section("rect")
        f.row("Rayon R", self._spin("corner_radius", 0.0, 500.0))
        f = self._section("slot")
        f.row("Longueur", self._spin("slot_length", 0.1))
        f.row("Largeur", self._spin("slot_width", 0.1))
        f = self._section("polygon")
        sides = QSpinBox()
        sides.setRange(3, 24)
        sides.valueChanged.connect(lambda v: self._edit("sides", v))
        self._fields["sides"] = sides
        f.row("Côtés", _shrinkable(sides))
        f.row("Sur plats", self._spin("across_flats", 0.1))

        points = QWidget()
        pv = QVBoxLayout(points)
        pv.setContentsMargins(0, 0, 0, 0)
        self.points = QTableWidget(0, 2)
        self.points.setHorizontalHeaderLabels(["X (mm)", "Y (mm)"])
        self.points.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.points.setFixedHeight(150)
        self.points.setToolTip("Sommets du contour, par rapport au centre de la forme")
        self.points.itemChanged.connect(lambda _it: self._read_points())
        pv.addWidget(self.points)
        row = QHBoxLayout()
        for text, fn in (("Ajouter", self._add_point), ("Retirer", self._remove_point)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(_shrinkable(b))
        pv.addLayout(row)
        self._points_section = points
        self._size_layout.addWidget(points)

        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        self.profile_label = QLabel()
        self.profile_label.setWordWrap(True)
        v.addWidget(self.profile_label)
        self.creator_button = QPushButton("Créateur de formes…")
        self.creator_button.setIcon(icon("shape_editor"))
        self.creator_button.setToolTip("Dessiner un contour, importer un DXF / SVG ou choisir une découpe normalisée (connecteur, presse-étoupe, bouton, afficheur…)")
        self.creator_button.clicked.connect(lambda: self.mode.open_creator())
        v.addWidget(_shrinkable(self.creator_button))
        self.shared = SharedShapesView(lambda: self.mode.ctl.library.shapes)
        self.shared.setMinimumWidth(120)
        self.shared.list.setFixedHeight(200)
        self.shared.picked.connect(self.mode.use_shared)
        self.mode.ctl.shapesChanged.connect(self.shared.follow)
        v.addWidget(self.shared)
        self._sections.append((("profile",), w))
        self._size_layout.addWidget(w)

        f = self._section("rect", "slot", "polygon", "notch", "profile")
        f.row("Orientation", self._spin("angle", -360.0, 360.0, " °", 15.0))
        f = self._section(*SHAPES)
        f.row(self._check("through", "Débouchant"), self._spin("depth", 0.05, 2000.0))
        self._fields["depth"].setPrefix("prof. ")
        return g

    def _position_box(self) -> QGroupBox:
        g = QGroupBox("Position")
        v = QVBoxLayout(g)
        v.setSpacing(6)
        self.measure_group = QButtonGroup(self)
        self.measure_group.setExclusive(False)  # aucun des deux quand un coin précis est choisi dans la grille
        self.measure_buttons = {}
        for key, text, ic, tip in (
            ("center", "Centre de la découpe", "ref_center", "Les cotes vont des arêtes de référence au centre de la découpe"),
            ("border", "Bord extérieur de la découpe", "ref_border", "Les cotes s'arrêtent au bord de la découpe le plus proche de chaque arête"),
        ):
            b = QToolButton()
            b.setIcon(icon(ic))
            b.setIconSize(QSize(20, 20))
            b.setText(text)
            b.setToolTip(tip)
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.setCheckable(True)
            b.setObjectName("choice")
            b.clicked.connect(lambda _c=False, k=key: self.mode.measure_from(k == "border"))
            self.measure_group.addButton(b)
            self.measure_buttons[key] = b
            v.addWidget(_shrinkable(b, 170))
        v.addWidget(self._edge_selector())
        self.origin_label = QLabel()
        self.origin_label.setObjectName("hint")
        self.origin_label.setWordWrap(True)
        v.addWidget(self.origin_label)
        w = QWidget()
        f = _Form(w)
        self.pos, self.pos_labels = {}, {}
        for key in ("x", "y"):
            s = NumberSpin()
            s.setRange(-1e5, 1e5)
            s.setDecimals(2)
            s.setSuffix(" mm")
            s.setSingleStep(0.5)
            s.setAlignment(Qt.AlignRight)
            s.valueChanged.connect(lambda val, k=key: None if self._syncing else self.mode.set_position(k, val))
            self.pos[key], self.pos_labels[key] = s, QLabel("Depuis la gauche")
            f.row(self.pos_labels[key], _shrinkable(s, 80))
        v.addWidget(w)
        row = QHBoxLayout()
        for text, axis, tip in (("Centrer", None, "Centrer la forme sur la face"), ("↔ Axe H", "u", "Centrer horizontalement"), ("↕ Axe V", "v", "Centrer verticalement")):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(lambda _c=False, a=axis: self.mode.center_on_face(a))
            row.addWidget(_shrinkable(b))
        v.addLayout(row)
        self.position_box = g
        return g

    def _edge_selector(self) -> QWidget:
        """La face en miniature : ses quatre arêtes de référence, et au centre les neuf points cotables de la découpe."""
        w = QWidget()
        grid = QGridLayout(w)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(3)
        self.edge_buttons = {}
        for edge, (r, c) in {"top": (0, 1), "left": (1, 0), "right": (1, 2), "bottom": (2, 1)}.items():
            b = QToolButton()
            b.setText(EDGE_NAMES[edge])
            b.setCheckable(True)
            b.setObjectName("edge")
            b.setToolTip(f"Mesurer depuis l'arête : {EDGE_NAMES[edge].lower()} (elle se clique aussi dans la vue 3D)")
            b.clicked.connect(lambda _c=False, e=edge: self.mode.choose_edge(e))
            self.edge_buttons[edge] = b
            if c == 1:
                b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
                grid.addWidget(b, r, c)
            else:
                grid.addWidget(b, r, c, Qt.AlignCenter)
        face = QFrame()
        face.setObjectName("miniFace")
        cells = QGridLayout(face)
        cells.setContentsMargins(6, 5, 6, 5)
        cells.setSpacing(2)
        self.anchor_group = QButtonGroup(self)
        self.anchor_buttons = {}
        for (ax, ay), label in ANCHORS.items():
            b = QToolButton()
            b.setCheckable(True)
            b.setFixedSize(20, 20)
            b.setObjectName("anchor")
            b.setToolTip(f"Coter ce point de la découpe : {label.lower()}")
            b.clicked.connect(lambda _c=False, a=(ax, ay): self.mode.set_anchor(a))
            self.anchor_group.addButton(b)
            self.anchor_buttons[(ax, ay)] = b
            cells.addWidget(b, 1 - ay, ax + 1, Qt.AlignCenter)
        grid.addWidget(face, 1, 1)
        grid.setColumnStretch(1, 1)
        return w

    def _repeat_box(self) -> QGroupBox:
        g = QGroupBox("Répétition")
        w = QWidget()
        QVBoxLayout(g).addWidget(w)
        f = _Form(w)
        self.count = QSpinBox()
        self.count.setRange(1, 100)
        self.pitch = NumberSpin()
        self.pitch.setRange(-5000.0, 5000.0)
        self.pitch.setDecimals(2)
        self.pitch.setSuffix(" mm")
        self.repeat_axis = QComboBox()
        self.repeat_axis.addItem("Horizontale", "u")
        self.repeat_axis.addItem("Verticale", "v")
        f.row("Nombre", _shrinkable(self.count))
        f.row("Pas", _shrinkable(self.pitch))
        f.row("Direction", _shrinkable(self.repeat_axis))
        for sig in (self.count.valueChanged, self.pitch.valueChanged, self.repeat_axis.currentIndexChanged):
            sig.connect(lambda _v: None if self._syncing else self.mode.set_repeat(self.count.value(), self.pitch.value(), self.repeat_axis.currentData()))
        return g

    def _footer(self) -> QFrame:
        """Hors de la zone défilante : la validation reste visible quelle que soit la hauteur du panneau."""
        bar = QFrame()
        bar.setObjectName("panelFooter")
        v = QVBoxLayout(bar)
        v.setContentsMargins(8, 6, 8, 8)
        v.setSpacing(6)
        self.notice = QLabel()
        self.notice.setWordWrap(True)
        self.notice.setObjectName("hint")
        v.addWidget(self.notice)
        row = QHBoxLayout()
        self.apply_button = QPushButton("Valider")
        self.apply_button.setObjectName("primary")
        self.apply_button.clicked.connect(lambda: self.mode.apply())
        self.quit_button = QPushButton("Quitter")
        self.quit_button.setIcon(icon("back"))
        self.quit_button.setToolTip("Quitter l'usinage et revenir à la sélection (Échap)")
        self.quit_button.clicked.connect(lambda: self.mode.vp.exit_tool())
        self.face_button = QPushButton()
        self.face_button.setIcon(icon("view_front"))
        self.face_button.setToolTip("Vue de face : replacer la caméra face à la paroi")
        self.face_button.clicked.connect(lambda: self.mode.face_view())
        row.addWidget(_shrinkable(self.quit_button, 84), 2)
        row.addWidget(self.face_button)
        row.addWidget(_shrinkable(self.apply_button, 84), 3)
        v.addLayout(row)
        return bar

    # ---------------------------------------------------------------- points de l'encoche personnalisée
    def _read_points(self) -> None:
        if self._syncing:
            return
        pts = []
        for r in range(self.points.rowCount()):
            try:
                pts.append(tuple(float(self.points.item(r, c).text().replace(",", ".")) for c in (0, 1)))
            except (AttributeError, ValueError):
                self.notice.setText("Coordonnées de contour invalides : saisissez des nombres")
                return
        self._edit("points", pts)

    def _spec(self):
        return self.mode.session.spec if self.mode.session is not None else self.mode.spec

    def _add_point(self) -> None:
        pts = list(self._spec().points)
        a, b = pts[-1], pts[0]  # au milieu du dernier côté : le contour reste simple
        self._edit("points", pts + [((a[0] + b[0]) / 2.0 - 1.0, (a[1] + b[1]) / 2.0)])

    def _remove_point(self) -> None:
        pts = list(self._spec().points)
        if len(pts) > 3:
            r = self.points.currentRow()
            pts.pop(r if r >= 0 else len(pts) - 1)
            self._edit("points", pts)

    # ---------------------------------------------------------------- synchronisation
    def sync(self) -> None:
        """Recopie la session dans les champs, sans toucher à celui que l'utilisateur est en train de remplir."""
        s, spec = self.mode.session, self._spec()
        self._syncing = True
        try:
            self.shape_buttons[spec.shape].setChecked(True)
            for key, w in self._fields.items():
                value = getattr(spec, key)
                if isinstance(w, QCheckBox):
                    w.setChecked(bool(value))
                elif isinstance(w, QComboBox):
                    w.setCurrentIndex(max(0, w.findData(value)))
                else:
                    self._set(w, value)
            custom = spec.shape == "notch" and spec.notch == "custom"
            for shapes, w in self._sections:
                w.setVisible(spec.shape in shapes)
            self._lh_section.setVisible(spec.shape in ("rect", "notch") and not custom)
            self._points_section.setVisible(custom)
            if custom and not self.points.state() == QTableWidget.EditingState:
                self._fill_points(spec.points)
            norm = spec.hole_mode != "free"
            self._fields["size"].setEnabled(norm)
            self._fields["fit"].setEnabled(spec.hole_mode == "clearance")
            self._fields["diameter"].setEnabled(not norm)
            self._fields["counterbore_diameter"].setEnabled(spec.counterbore)
            self._fields["counterbore_depth"].setEnabled(spec.counterbore)
            self._fields["countersink_diameter"].setEnabled(spec.countersink)
            self._fields["depth"].setEnabled(not spec.through)
            anchor = s.anchor if s is not None else self.mode.anchor
            self.anchor_buttons[anchor].setChecked(True)
            for key, b in self.measure_buttons.items():
                b.setChecked(key == self.mode.measured)
            x0, x1, y0, y1 = p2.bounds(spec.profile)
            self.profile_label.setText(f"<b>{escape(spec.profile_name or 'Forme spécifique')}</b><br>{x1 - x0:.2f} × {y1 - y0:.2f} mm, "
                                       f"{len(spec.profile)} contour(s)" if spec.profile else "Aucune forme choisie.")
            self.position_box.setEnabled(s is not None)
            self.repeat_box.setVisible(s is None or s.op_id is None)
            self.repeat_box.setEnabled(s is not None)
            if s is not None:
                self._set(self.pos["x"], s.x)
                self._set(self.pos["y"], s.y)
                refs = {"u": s.ref_u, "v": s.ref_v}
                names = [EDGE_NAMES[e].lower() for e, (axis, ref) in EDGES.items() if refs[axis] == ref]
                for edge, (axis, ref) in EDGES.items():
                    self.edge_buttons[edge].setChecked(refs[axis] == ref)
                # une forme spécifique se pose par son point d'accroche, qui n'est pas toujours son milieu
                hooked = spec.shape == "profile" and anchor == (0, 0) and max(abs(x0 + x1), abs(y0 + y1)) > 1e-3
                point = "bord extérieur" if s.from_border else "point d'accroche de la forme" if hooked else ANCHORS[anchor].lower()
                self.origin_label.setText(f"Cotes depuis les arêtes {names[0]} et {names[1]} jusqu'au point : {point}.")
                self.pos_labels["x"].setText(f"X ({names[0]})")
                self.pos_labels["y"].setText(f"Y ({names[1]})")
                self._set(self.count, s.count)
                self._set(self.pitch, s.pitch)
                self.repeat_axis.setCurrentIndex(self.repeat_axis.findData(s.repeat_axis))
        finally:
            self._syncing = False
        self._sync_footer(s)

    @staticmethod
    def _set(w, value) -> None:
        if abs(w.value() - value) > 0.5 * 10 ** -(w.decimals() if isinstance(w, QDoubleSpinBox) else 0):
            w.setValue(value)

    def _fill_points(self, pts) -> None:
        self.points.setRowCount(len(pts))
        for r, p in enumerate(pts):
            for c in (0, 1):
                text = f"{p[c]:g}"
                it = self.points.item(r, c)
                if it is None:
                    self.points.setItem(r, c, QTableWidgetItem(text))
                elif it.text() != text:
                    it.setText(text)

    def _sync_footer(self, s) -> None:
        errors = self.mode.errors()
        editing = s is not None and s.op_id is not None
        self.apply_button.setText("Appliquer" if editing else "Valider")
        self.apply_button.setEnabled(self.mode.ready)
        self.face_button.setEnabled(s is not None)
        if s is None:
            self.heading.setText("Usinage / Perçage")
        else:
            part = self.mode.doc.assembly.nodes.get(s.part_id)
            self.heading.setText(f"{'Modifier' if editing else 'Usiner'} : {part.name if part else '?'}")
        if errors:
            text = "⚠ " + " ; ".join(errors).capitalize()
        elif s is None:
            text = "Cliquez la face plane à usiner dans la vue 3D. Les réglages peuvent être préparés dès maintenant."
        elif not s.placed:
            text = f"{s.spec.describe()} — cliquez sa position dans la vue, ou saisissez les cotes."
        else:
            text = s.notice() or s.spec.describe()
        self.notice.setText(text)
