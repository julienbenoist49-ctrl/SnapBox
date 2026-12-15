"""Éditeur de composant isolé : import STEP normalisé mm, recalage d'axes, couleurs MatLib par face,
points d'aimantation, empreinte de découpe, zone Keep-Out, puis compilation atomique en ``.scmp``."""
from __future__ import annotations

import math
from pathlib import Path

import vtkmodules.qt

vtkmodules.qt.PyQtImpl = "PySide6"

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QColor  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from vtkmodules.qt.QVTKRenderWindowInteractor import QVTKRenderWindowInteractor  # noqa: E402
from vtkmodules.vtkFiltersSources import vtkCubeSource  # noqa: E402
from vtkmodules.vtkInteractionStyle import vtkInteractorStyleUser  # noqa: E402
from vtkmodules.vtkRenderingCore import vtkActor, vtkCellPicker, vtkLightKit, vtkPolyDataMapper, vtkRenderer  # noqa: E402

from ..core import bodies as bd  # noqa: E402
from ..core import crashlog  # noqa: E402
from ..core import geometry as geo  # noqa: E402
from ..core import profile2d as p2  # noqa: E402
from ..core import transform as tf  # noqa: E402
from ..core.component import DEFAULT_MOUNT, MOUNT_BEHAVIORS, Anchor, ComponentDefinition, CutoutFeature, CutoutProfile, KeepOutZone  # noqa: E402
from ..core.connectors import face_connectors, nearest  # noqa: E402
from ..core.footprint import footprint  # noqa: E402
from ..core.library import ReadOnlyLibraryError  # noqa: E402
from ..core.materials import all_materials, material_or_default, rgba_to_hex  # noqa: E402
from ..render.camera import STANDARD_VIEWS, frame_depth, set_view  # noqa: E402
from ..render import gl_support  # noqa: E402
from ..render.scene import apply_background  # noqa: E402
from ..render.vtk_utils import edges_polydata, face_color_array, lines_polydata, mesh_polydata  # noqa: E402
from .bodies_tab import BodiesTab  # noqa: E402
from .icons import icon  # noqa: E402
from .mouse_profiles import DEFAULT_PROFILE, is_drag  # noqa: E402
from .navigation import CameraNavigator  # noqa: E402
from .numeric import NumberSpin  # noqa: E402

NORMALS = [("−Z", (0.0, 0.0, -1.0)), ("+Z", (0.0, 0.0, 1.0)), ("−X", (-1.0, 0.0, 0.0)), ("+X", (1.0, 0.0, 0.0)),
           ("−Y", (0.0, -1.0, 0.0)), ("+Y", (0.0, 1.0, 0.0))]


class _Preview(QVTKRenderWindowInteractor):
    """Aperçu isolé : mêmes gestes de caméra que la vue principale ; un clic gauche bref choisit une face."""

    def __init__(self, parent, editor: "ComponentEditor"):
        super().__init__(parent)
        self.editor = editor
        self.nav: CameraNavigator | None = None
        self._down = None
        self.closed = False

    @crashlog.guarded("Clic dans l'aperçu")
    def mousePressEvent(self, ev):
        if self.nav is None:
            return
        pos, button, buttons = ev.position(), ev.button(), ev.buttons() | ev.button()
        if button != Qt.LeftButton or self.nav.engaged or buttons != button:
            self._down = None
            self.nav.press(buttons, pos, ev.modifiers())
            return
        self._down = pos
        if self.editor.mouse_profile() == "classic" and self.editor.pick(pos) is None:
            self.nav.press(buttons, pos, ev.modifiers(), background=True)

    @crashlog.guarded("Navigation dans l'aperçu")
    def mouseMoveEvent(self, ev):
        if self.nav is None or not self.nav.engaged:
            return
        if ev.buttons() == Qt.NoButton:  # bouton relâché hors de la fenêtre
            self.nav.reset()
        elif self.nav.move(ev.buttons(), ev.position()):
            self.editor.render()

    @crashlog.guarded("Clic dans l'aperçu")
    def mouseReleaseEvent(self, ev):
        if self.nav is None:
            return
        down = self._down
        if self.nav.engaged:
            result = self.nav.release(ev.buttons(), ev.modifiers())
            if result != "click":
                self._down = None
                return
        if ev.button() == Qt.LeftButton and down is not None:
            self._down = None
            if not is_drag(down, ev.position()):
                self.editor.click_face(down, bool(ev.modifiers() & Qt.ShiftModifier))

    def mouseDoubleClickEvent(self, ev):
        self.mousePressEvent(ev)

    @crashlog.guarded("Zoom dans l'aperçu")
    def wheelEvent(self, ev):
        if self.nav is not None:
            steps = ev.angleDelta().y() / 120.0 * (-1.0 if self.editor.invert_zoom() else 1.0)
            self.nav.zoom_at(*self.editor.display(ev.position()), 1.18 ** steps)
            self.editor.render()

    def paintEvent(self, ev):
        if not self.closed:  # la fenêtre OpenGL est rendue à Windows avant que Qt ait fini de masquer la boîte
            super().paintEvent(ev)

    def resizeEvent(self, ev):
        if not self.closed:
            super().resizeEvent(ev)

    def enterEvent(self, ev):
        pass

    def leaveEvent(self, ev):
        pass

    def contextMenuEvent(self, ev):
        ev.accept()

    def keyPressEvent(self, ev):  # pas de raccourcis VTK ('e'/'q')
        ev.ignore()

    def keyReleaseEvent(self, ev):
        ev.ignore()


def _spin(value=0.0, lo=-1e5, hi=1e5, dec=3, suffix=" mm") -> QDoubleSpinBox:
    s = NumberSpin()
    s.setRange(lo, hi)
    s.setDecimals(dec)
    s.setSuffix(suffix)
    s.setValue(value)
    return s


class ComponentEditor(QDialog):
    def __init__(self, library, shape, definition: ComponentDefinition, is_new: bool, controller=None, parent=None):
        super().__init__(parent)
        self.library = library
        self.ctl = controller
        self.shape = shape
        self.original_shape = shape
        self.d = definition.copy()
        self.d.bodies = self.d.bodies or bd.from_shape(shape)
        self.moved = tf.identity()  # recalage appliqué depuis l'import
        self.at_origin = True
        self.creator = None
        self.is_new = is_new
        self.selected_faces: set[int] = set()
        self.last_pick: tuple | None = None
        self.saved_path: Path | None = None
        self.setWindowTitle(("Nouveau composant" if is_new else "Éditer le modèle maître") + f" — {self.d.name}")
        self.setWindowIcon(icon("library"))
        lay = QVBoxLayout(self)
        split = QSplitter()
        lay.addWidget(split, 1)
        # ---------------------------------------------------------------- aperçu 3D isolé
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        self.vtk = _Preview(left, self)
        lv.addWidget(self.vtk, 1)
        bar = QHBoxLayout()
        for key in ("front", "top", "right", "iso"):
            b = QToolButton()
            b.setText(STANDARD_VIEWS[key][2])
            b.clicked.connect(lambda _c=False, k=key: self._view(k))
            bar.addWidget(b)
        bar.addStretch(1)
        self.pick_label = QLabel("Cliquez une face pour la sélectionner (Maj : ajouter)")
        self.pick_label.setObjectName("hint")
        bar.addWidget(self.pick_label)
        lv.addLayout(bar)
        split.addWidget(left)
        self.renderer = vtkRenderer()
        apply_background(self.renderer, "gradient_light")
        kit = vtkLightKit()
        kit.AddLightsToRenderer(self.renderer)
        rw = self.vtk.GetRenderWindow()
        rw.AddRenderer(self.renderer)
        rw.SetMultiSamples(gl_support.multisamples(4))
        self.iren = rw.GetInteractor()
        self.iren.SetInteractorStyle(vtkInteractorStyleUser())
        self.vtk.nav = CameraNavigator(self.renderer, self._ratio, self.mouse_profile)
        self.renderer.GetActiveCamera().SetParallelProjection(True)
        self.actor = vtkActor()
        self.mapper = vtkPolyDataMapper()
        self.actor.SetMapper(self.mapper)
        self.edges = vtkActor()
        self.edges_mapper = vtkPolyDataMapper()
        self.edges.SetMapper(self.edges_mapper)
        self.edges.GetProperty().SetColor(0.1, 0.1, 0.12)
        self.edges.GetProperty().LightingOff()
        self.edges.PickableOff()
        self.overlay = vtkActor()
        self.overlay_mapper = vtkPolyDataMapper()
        self.overlay.SetMapper(self.overlay_mapper)
        self.overlay.GetProperty().SetLineWidth(3.0)
        self.overlay.GetProperty().SetColor(0.85, 0.1, 0.75)
        self.overlay.GetProperty().LightingOff()
        self.overlay.PickableOff()
        self.cutout_actor = vtkActor()
        self.cutout_mapper = vtkPolyDataMapper()
        self.cutout_actor.SetMapper(self.cutout_mapper)
        self.cutout_actor.GetProperty().SetLineWidth(2.5)
        self.cutout_actor.GetProperty().SetColor(0.0, 0.55, 0.9)
        self.cutout_actor.GetProperty().LightingOff()
        self.cutout_actor.PickableOff()
        self.ko_cube = vtkCubeSource()
        self.ko_actor = vtkActor()
        m = vtkPolyDataMapper()
        m.SetInputConnection(self.ko_cube.GetOutputPort())
        self.ko_actor.SetMapper(m)
        self.ko_actor.GetProperty().SetColor(1.0, 0.55, 0.0)
        self.ko_actor.GetProperty().SetOpacity(0.18)
        self.ko_actor.GetProperty().EdgeVisibilityOn()
        self.ko_actor.GetProperty().SetEdgeColor(1.0, 0.55, 0.0)
        self.ko_actor.PickableOff()
        for a in (self.actor, self.edges, self.overlay, self.cutout_actor, self.ko_actor):
            self.renderer.AddActor(a)
        self.picker = vtkCellPicker()
        self.picker.SetTolerance(0.0005)

        # ---------------------------------------------------------------- onglets
        right = QWidget()
        rv = QVBoxLayout(right)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("compactTabs")  # sept onglets visibles d'un coup, sans flèches de défilement
        self.tabs.addTab(self._info_tab(), "Infos")
        self.tabs.addTab(self._align_tab(), "Recalage")
        self.bodies_tab = BodiesTab(self)
        self.tabs.addTab(self.bodies_tab, "Sous-pièces")
        self.tabs.addTab(self._color_tab(), "Couleurs")
        self.tabs.addTab(self._anchor_tab(), "Ancres")
        self.tabs.addTab(self._cutout_tab(), "Empreinte")
        self.tabs.addTab(self._keepout_tab(), "Keep-Out")
        if not is_new:
            self.tabs.setTabEnabled(1, False)
            self.tabs.setTabToolTip(1, "La géométrie d'un modèle maître est immuable (instances existantes).")
        rv.addWidget(self.tabs, 1)
        row = QHBoxLayout()
        self.target = QLabel()
        self.target.setWordWrap(True)
        self.target.setObjectName("hint")
        row.addWidget(self.target, 1)
        cancel = QPushButton("Annuler")
        cancel.clicked.connect(self.reject)
        self.compile_btn = QPushButton("Compiler dans la bibliothèque")
        self.compile_btn.setObjectName("primary")
        self.compile_btn.setIcon(icon("check", "#ffffff"))
        self.compile_btn.clicked.connect(self.compile)
        row.addWidget(cancel)
        row.addWidget(self.compile_btn)
        rv.addLayout(row)
        split.addWidget(right)
        split.setSizes([660, 560])
        ro = library.read_only
        self.target.setText(f"Destination : {library.directory}" + ("  —  LECTURE SEULE" if ro else ""))
        self.compile_btn.setEnabled(not ro)
        self._rebuild_mesh()
        self._load_fields()
        self.bodies_tab.populate()
        if is_new and bd.is_composed(self.d.bodies):
            self.tabs.setCurrentWidget(self.bodies_tab)
        self.vtk.Initialize()
        self.vtk.Start()
        self.resize(1240, 780)  # la création de la fenêtre OpenGL native a ramené la boîte à sa taille minimale
        self._view("iso")

    # ================================================================ aperçu
    def mouse_profile(self) -> str:
        return self.ctl.settings.display.mouse_preset if self.ctl is not None else DEFAULT_PROFILE

    def invert_zoom(self) -> bool:
        return self.ctl is not None and self.ctl.settings.display.invert_zoom

    def _ratio(self) -> float:
        return float(self.vtk.devicePixelRatioF() or 1.0)

    def display(self, pos) -> tuple[float, float]:
        r = self._ratio()
        return pos.x() * r, (self.vtk.height() - pos.y() - 1) * r

    def render(self) -> None:
        if self.vtk.closed:
            return
        frame_depth(self.renderer)
        self.vtk.GetRenderWindow().Render()

    # ================================================================ onglets
    def _info_tab(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        self.f_name = QLineEdit()
        self.f_ref = QLineEdit()
        self.f_cat = QComboBox()
        self.f_cat.setEditable(True)
        cats = sorted(set(self.library.categories()) | {"Connectique", "Électronique", "Mécanique", "Interface", "Alimentation",
                                                          "Boîtier", "Visserie", "Divers"}, key=str.lower)
        self.f_cat.addItems(cats)
        self.f_man = QLineEdit()
        self.f_sup = QLineEdit()
        self.f_url = QLineEdit()
        self.f_desc = QPlainTextEdit()
        self.f_desc.setMaximumHeight(70)
        self.f_mat = QComboBox()
        self.f_mat.addItem("(aucune)", "")
        for m in all_materials():
            self.f_mat.addItem(m.name, m.name)
        self.f_mat.currentIndexChanged.connect(self._on_material)
        self.f_density = _spin(1.0, 0.01, 30.0, 3, " g/cm³")
        self.f_tags = QLineEdit()
        self.f_tags.setPlaceholderText("mots-clés séparés par des virgules")
        self.f_mount = QComboBox()  # Snap & Slide : un seul choix, le plan ou l'axe d'accroche est trouvé seul
        for key, label in MOUNT_BEHAVIORS.items():
            self.f_mount.addItem(label, key)
        self.f_mount.setToolTip("Snap & Slide (G) : comment le composant se pose quand on le glisse.\n"
                                "Sur paroi : plaqué sur la face plane, glisse en 2D (voyants, boutons, cartes).\n"
                                "Sur rail DIN : clipsé sur un rail 35 mm, glisse le long du rail (dos du module sur Z = 0).\n"
                                "Dans baie / rack 19\" : centré dans la baie, crans de 1U (façade vers −Y, dessus vers +Z).\n"
                                "Libre : seulement le Gizmo et les aimants.")
        f.addRow("Nom", self.f_name)
        f.addRow("Référence interne", self.f_ref)
        f.addRow("Catégorie", self.f_cat)
        f.addRow("Fabricant / vendeur", self.f_man)
        f.addRow("Fournisseur", self.f_sup)
        f.addRow("URL produit", self.f_url)
        f.addRow("Description", self.f_desc)
        f.addRow("Matériau", self.f_mat)
        f.addRow("Densité", self.f_density)
        f.addRow("Mots-clés", self.f_tags)
        f.addRow("Type de montage", self.f_mount)
        self.bbox_label = QLabel()
        f.addRow("Encombrement", self.bbox_label)
        return w

    def _align_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(QLabel("Redéfinissez le repère local (0,0,0) et l'orientation avant compilation.\n"
                           "Convention : la face d'appui du composant repose sur le plan Z = 0, normale −Z."))
        g = QGroupBox("Origine")
        gl = QVBoxLayout(g)
        for text, fn in (("Centrer l'origine sur la base (dessous de l'encombrement)", self._origin_base),
                         ("Centrer l'origine au centre de l'encombrement", self._origin_center),
                         ("Origine au centre de la face sélectionnée — face d'appui (normale −Z)", lambda: self._origin_face(True)),
                         ("Origine au centre de la face sélectionnée — normale +Z", lambda: self._origin_face(False))):
            b = QPushButton(text)
            b.clicked.connect(fn)
            gl.addWidget(b)
        v.addWidget(g)
        g = QGroupBox("Orientation")
        grid = QGridLayout(g)
        for i, axis in enumerate("XYZ"):
            for j, ang in enumerate((90, -90, 180)):
                b = QPushButton(f"{axis} {ang:+d}°")
                b.clicked.connect(lambda _c=False, a=i, d=ang: self._rotate(a, d))
                grid.addWidget(b, i, j)
        v.addWidget(g)
        reset = QPushButton("Annuler le recalage (géométrie importée)")
        reset.clicked.connect(self._reset_geometry)
        v.addWidget(reset)
        v.addStretch(1)
        return w

    def _color_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(QLabel("Palette MatLib : appliquée aux faces sélectionnées (ou au corps si aucune face)."))
        grid = QGridLayout()
        for i, m in enumerate(all_materials()):
            b = QPushButton()
            b.setFixedSize(34, 26)
            b.setToolTip(f"{m.name} — ρ {m.density:g} g/cm³")
            b.setStyleSheet(f"background:{rgba_to_hex(m.rgba)};border:1px solid #8a94a6;border-radius:3px;")
            b.clicked.connect(lambda _c=False, mm=m: self._apply_color(mm.rgba, mm))
            grid.addWidget(b, i // 8, i % 8)
        v.addLayout(grid)
        row = QHBoxLayout()
        custom = QPushButton("Couleur personnalisée (RVB / opacité)…")
        custom.setIcon(icon("palette"))
        custom.clicked.connect(self._custom_color)
        row.addWidget(custom)
        clear = QPushButton("Retirer la couleur des faces")
        clear.clicked.connect(self._clear_face_colors)
        row.addWidget(clear)
        v.addLayout(row)
        row = QHBoxLayout()
        allf = QPushButton("Tout désélectionner")
        allf.clicked.connect(lambda: (self.selected_faces.clear(), self._refresh_colors()))
        row.addWidget(allf)
        coplanar = QPushButton("Étendre aux faces de même couleur")
        coplanar.clicked.connect(self._select_same_color)
        row.addWidget(coplanar)
        v.addLayout(row)
        self.body_btn = QPushButton("Couleur du corps…")
        self.body_btn.clicked.connect(self._body_color)
        v.addWidget(self.body_btn)
        self.color_info = QLabel()
        self.color_info.setObjectName("hint")
        v.addWidget(self.color_info)
        v.addStretch(1)
        return w

    def _anchor_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(QLabel("Points d'aimantation : origine + normale de plaquage (sortante) + axe directeur."))
        self.anchor_list = QListWidget()
        self.anchor_list.currentRowChanged.connect(self._load_anchor)
        v.addWidget(self.anchor_list)
        row = QHBoxLayout()
        for text, fn in (("Sur la face sélectionnée", self._anchor_from_face), ("Au connecteur cliqué", self._anchor_from_pick),
                         ("Appui à la base", self._anchor_base), ("Supprimer", self._anchor_delete)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        v.addLayout(row)
        g = QGroupBox("Ancre sélectionnée")
        f = QFormLayout(g)
        self.a_name = QLineEdit()
        self.a_kind = QComboBox()
        self.a_kind.addItem("Plaquage (montage)", "mount")
        self.a_kind.addItem("Axe (vissage / insertion)", "axis")
        self.a_kind.addItem("Personnalisée", "custom")
        self.a_o = [_spin() for _ in range(3)]
        self.a_n = QComboBox()
        for label, n in NORMALS:
            self.a_n.addItem(label, n)
        self.a_n.addItem("(personnalisée)", None)
        ro = QHBoxLayout()
        for s in self.a_o:
            ro.addWidget(s)
        f.addRow("Nom", self.a_name)
        f.addRow("Type", self.a_kind)
        f.addRow("Origine", ro)
        f.addRow("Normale", self.a_n)
        apply = QPushButton("Appliquer")
        apply.clicked.connect(self._anchor_apply)
        f.addRow(apply)
        v.addWidget(g)
        return w

    def _cutout_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        self.c_enable = QCheckBox("Définir un contour d'empreinte (perçage automatique de la paroi support)")
        self.c_enable.toggled.connect(self._cutout_changed)
        v.addWidget(self.c_enable)
        plane = QLabel("Plan de découpe = ancre de plaquage (origine, normale = sens de pénétration dans la paroi).")
        plane.setWordWrap(True)
        v.addWidget(plane)
        self.c_table = QTableWidget(0, 6)
        self.c_table.setHorizontalHeaderLabels(["Forme", "X", "Y", "Largeur / Ø", "Hauteur", "Rayon"])
        self.c_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.c_table.itemChanged.connect(lambda _i: self._cutout_changed())
        v.addWidget(self.c_table)
        row = QHBoxLayout()
        for text, shape in (("+ Rectangle", "rect"), ("+ Cercle", "circle"), ("+ Oblong", "obround")):
            b = QPushButton(text)
            b.clicked.connect(lambda _c=False, s=shape: self._add_feature(CutoutFeature(s, width=10, height=6, diameter=5)))
            row.addWidget(b)
        dele = QPushButton("Supprimer")
        dele.clicked.connect(lambda: (self.c_table.removeRow(self.c_table.currentRow()), self._cutout_changed()))
        row.addWidget(dele)
        v.addLayout(row)
        row = QHBoxLayout()
        shape = QPushButton("Créateur de formes…")
        shape.setToolTip("Tracé, import DXF / SVG, formes normalisées")
        shape.setIcon(icon("shape_editor"))
        shape.clicked.connect(lambda: self.open_creator())
        shared = QPushButton("Formes partagées…")
        shared.setToolTip("Associe à ce composant une forme .sshp du dossier partagé")
        shared.setIcon(icon("library"))
        shared.clicked.connect(lambda: self.open_creator(shared=True))
        row.addWidget(shape)
        row.addWidget(shared)
        v.addLayout(row)
        auto = QPushButton("Générer depuis les sous-pièces qui traversent l'appui")
        auto.setToolTip("Contour réel des corps cochés « Empreinte » dans l'onglet Sous-pièces, sinon de tous les corps visibles")
        auto.setIcon(icon("footprint"))
        auto.clicked.connect(self._auto_cutout)
        v.addWidget(auto)
        holes = QPushButton("Ajouter les trous de fixation de la face sélectionnée")
        holes.clicked.connect(self._holes_from_face)
        v.addWidget(holes)
        return w

    def _keepout_tab(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        self.k_enable = QCheckBox("Définir un volume de dégagement (Keep-Out)")
        self.k_enable.toggled.connect(self._keepout_changed)
        f.addRow(self.k_enable)
        self.k_label = QLineEdit("Dégagement")
        f.addRow("Libellé", self.k_label)
        self.k_min = [_spin() for _ in range(3)]
        self.k_max = [_spin() for _ in range(3)]
        rmin, rmax = QHBoxLayout(), QHBoxLayout()
        for s in self.k_min:
            rmin.addWidget(s)
            s.valueChanged.connect(lambda _v: self._keepout_changed())
        for s in self.k_max:
            rmax.addWidget(s)
            s.valueChanged.connect(lambda _v: self._keepout_changed())
        f.addRow("Min (X, Y, Z)", rmin)
        f.addRow("Max (X, Y, Z)", rmax)
        self.k_margin = _spin(5.0, 0, 1000, 1)
        self.k_depth = _spin(40.0, 0, 5000, 1)
        f.addRow("Marge latérale", self.k_margin)
        f.addRow("Profondeur derrière l'appui", self.k_depth)
        b = QPushButton("Calculer depuis l'encombrement")
        b.clicked.connect(self._auto_keepout)
        f.addRow(b)
        f.addRow(QLabel("Volume affiché en orange translucide et pris en compte par le contrôle de collisions."))
        return w

    # ================================================================ chargement / sauvegarde des champs
    def _load_fields(self) -> None:
        d = self.d
        self.f_name.setText(d.name)
        self.f_ref.setText(d.reference)
        self.f_cat.setCurrentText(d.category)
        self.f_man.setText(d.manufacturer)
        self.f_sup.setText(d.supplier)
        self.f_url.setText(d.url)
        self.f_desc.setPlainText(d.description)
        self.f_mat.blockSignals(True)
        self.f_mat.setCurrentIndex(max(0, self.f_mat.findData(d.material)))
        self.f_mat.blockSignals(False)
        self.f_density.setValue(d.density)
        self.f_tags.setText(", ".join(d.tags))
        self.f_mount.setCurrentIndex(max(0, self.f_mount.findData(d.mount_behavior)))
        self._refresh_anchors()
        self.c_enable.blockSignals(True)
        self.c_enable.setChecked(d.cutout is not None)
        self.c_enable.blockSignals(False)
        self.c_table.blockSignals(True)
        self.c_table.setRowCount(0)
        for feat in (d.cutout.features if d.cutout else []):
            self._add_feature(feat, refresh=False)
        self.c_table.blockSignals(False)
        ko = d.keepout
        self.k_enable.blockSignals(True)
        self.k_enable.setChecked(ko is not None)
        self.k_enable.blockSignals(False)
        if ko is not None:
            for s, val in zip(self.k_min + self.k_max, list(ko.min) + list(ko.max)):
                s.blockSignals(True)
                s.setValue(val)
                s.blockSignals(False)
            self.k_label.setText(ko.label)
        self._refresh_overlays()

    def _collect(self) -> ComponentDefinition:
        d = self.d
        d.name = self.f_name.text().strip() or "Composant"
        d.reference = self.f_ref.text().strip()
        d.category = self.f_cat.currentText().strip() or "Divers"
        d.mount_behavior = self.f_mount.currentData() or DEFAULT_MOUNT
        d.manufacturer = self.f_man.text().strip()
        d.supplier = self.f_sup.text().strip()
        d.url = self.f_url.text().strip()
        d.description = self.f_desc.toPlainText().strip()
        d.material = self.f_mat.currentData() or ""
        d.density = self.f_density.value()
        d.tags = [t.strip() for t in self.f_tags.text().split(",") if t.strip()]
        d.cutout = self._cutout_from_table() if self.c_enable.isChecked() else None
        d.keepout = self._keepout_from_fields() if self.k_enable.isChecked() else None
        return d

    def _on_material(self, _i) -> None:
        name = self.f_mat.currentData()
        if not name:
            return
        m = material_or_default(name)
        self.f_density.setValue(m.density)
        if not self.d.face_colors or QMessageBox.question(self, "Matériau", "Appliquer aussi la couleur du matériau au corps ?") == QMessageBox.Yes:
            self.d.body_color = m.rgba
            self._refresh_colors()

    # ================================================================ maillage et rendu
    def _rebuild_mesh(self) -> None:
        b = geo.bounds(self.shape, False)
        diag = max(geo.bounds_size(b)) or 1.0
        self.mesh = geo.tessellate(self.shape, max(0.02, diag / 400.0), 0.4)
        self.topo = geo.ShapeTopology(self.shape)
        self._show_mesh()
        s = geo.bounds_size(b)
        self.bbox_label.setText(f"{s[0]:.2f} × {s[1]:.2f} × {s[2]:.2f} mm  (X {b[0]:.1f}…{b[3]:.1f}, Y {b[1]:.1f}…{b[4]:.1f}, Z {b[2]:.1f}…{b[5]:.1f})")
        self._refresh_colors()

    def _show_mesh(self) -> None:
        """Affiche les corps visibles seulement ; l'identifiant de face des triangles reste celui du B-Rep complet."""
        hidden = bd.hidden_faces(self.d.bodies)
        self.shown = self.mesh.without_faces(hidden) if hidden else self.mesh
        self.polydata = mesh_polydata(self.shown)
        self.mapper.SetInputData(self.polydata)
        self.edges_mapper.SetInputData(edges_polydata(self.shown))

    def refresh_visibility(self) -> None:
        self._show_mesh()
        self._refresh_colors()

    def _refresh_colors(self) -> None:
        colors = dict(self.d.face_colors)
        for f in self.selected_faces:
            colors[f] = (0.13, 0.55, 0.98, 1.0)
        self.polydata.GetCellData().SetScalars(face_color_array(self.shown, self.d.body_color, colors))
        self.mapper.SetScalarModeToUseCellData()
        self.mapper.SetColorModeToDirectScalars()
        self.mapper.ScalarVisibilityOn()
        self.polydata.Modified()
        self.body_btn.setStyleSheet(f"background:{rgba_to_hex(self.d.body_color)};")
        self.color_info.setText(f"{len(self.selected_faces)} face(s) sélectionnée(s) — {len(self.d.face_colors)} face(s) colorée(s) "
                                f"sur {len(self.topo.faces)}")
        self.render()

    def _refresh_overlays(self) -> None:
        b = geo.bounds(self.shape, False)
        size = max(geo.bounds_size(b)) or 10.0
        r = 0.04 * size
        segs = []
        for a in self.d.anchors:
            n = tf.normalize(a.normal)
            x = tf.normalize(a.xdir)
            y = tf.cross(n, x)
            o = a.origin
            pts = [tf.add(o, tf.add(tf.scale(x, r * math.cos(t)), tf.scale(y, r * math.sin(t)))) for t in [2 * math.pi * i / 24 for i in range(24)]]
            segs += [(pts[i], pts[(i + 1) % 24]) for i in range(24)]
            segs.append((o, tf.add(o, tf.scale(n, 3 * r))))
            segs.append((o, tf.add(o, tf.scale(x, 1.8 * r))))
        self.overlay_mapper.SetInputData(lines_polydata(segs) if segs else lines_polydata([((0, 0, 0), (0, 0, 0))]))
        self.overlay.SetVisibility(bool(segs))
        cut = self._cutout_from_table() if self.c_enable.isChecked() else None
        csegs = []
        if cut is not None:
            F = cut.frame()
            for feat in cut.features:
                pts = [tf.apply_point(F, (p[0], p[1], 0.0)) for p in p2.outline(p2.from_feature(feat))]
                csegs += [(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))]
        self.cutout_mapper.SetInputData(lines_polydata(csegs) if csegs else lines_polydata([((0, 0, 0), (0, 0, 0))]))
        self.cutout_actor.SetVisibility(bool(csegs))
        ko = self._keepout_from_fields() if self.k_enable.isChecked() else None
        if ko is not None:
            self.ko_cube.SetBounds(ko.min[0], ko.max[0], ko.min[1], ko.max[1], ko.min[2], ko.max[2])
            self.ko_cube.Update()
        self.ko_actor.SetVisibility(ko is not None)
        self.render()

    def _view(self, key: str) -> None:
        d, up, _l, _k = STANDARD_VIEWS[key]
        b = geo.bounds(self.shape, False)
        set_view(self.renderer.GetActiveCamera(), d, up, (b[0], b[3], b[1], b[4], b[2], b[5]))
        self.render()

    # ================================================================ sélection de faces
    def pick(self, pos) -> tuple[int, tuple] | None:
        """``(face, point)`` sous le pointeur."""
        if not self.picker.Pick(*self.display(pos), 0.0, self.renderer) or self.picker.GetActor() is not self.actor:
            return None
        arr = self.polydata.GetCellData().GetArray("face_id")
        return int(arr.GetValue(self.picker.GetCellId())), tuple(self.picker.GetPickPosition())

    def click_face(self, pos, add: bool = False) -> None:
        by_body = self.tabs.currentWidget() is self.bodies_tab  # dans cet onglet, une face désigne toute sa sous-pièce
        hit = self.pick(pos)
        if hit is None:
            if not add:
                if by_body:
                    self.bodies_tab.select_face(-1)
                else:
                    self.selected_faces.clear()
                    self._refresh_colors()
            return
        face = hit[0]
        self.last_pick = hit
        if by_body:
            self.bodies_tab.select_face(face, add)
            body = bd.body_of_face(self.d.bodies, face)
            self.pick_label.setText(body.name if body is not None else "")
            return
        if add:
            self.selected_faces ^= {face}
        else:
            self.selected_faces = {face}
        info = self.topo.face_infos()[face]
        txt = {"plane": "plane", "cylinder": f"cylindrique Ø{2 * info.radius:.2f}"}.get(info.kind, info.kind)
        self.pick_label.setText(f"Face {face} ({txt}) — aire {info.area:.1f} mm²")
        self._refresh_colors()

    # ================================================================ recalage
    def _apply_matrix(self, m: tf.Mat) -> None:
        self.shape = geo.transformed_copy(self.shape, m)
        self.moved, self.at_origin = tf.mul(m, self.moved), False
        self._move_definition(m)

    def _move_definition(self, m: tf.Mat) -> None:
        """Ancres, empreinte et Keep-Out suivent la géométrie."""
        d = self.d
        d.anchors = [Anchor(a.name, tf.apply_point(m, a.origin), tf.normalize(tf.apply_vector(m, a.normal)),
                            tf.normalize(tf.apply_vector(m, a.xdir)), a.kind) for a in d.anchors]
        if d.cutout is not None or self.c_enable.isChecked():
            cut = self._cutout_from_table()
            if cut is not None:
                d.cutout = CutoutProfile(tf.apply_point(m, cut.origin), tf.normalize(tf.apply_vector(m, cut.normal)),
                                         tf.normalize(tf.apply_vector(m, cut.xdir)), cut.features)
        ko = self._keepout_from_fields() if self.k_enable.isChecked() else None
        if ko is not None:
            nb = tf.transform_bounds(m, ko.bounds())
            for s, val in zip(self.k_min + self.k_max, nb):
                s.blockSignals(True)
                s.setValue(val)
                s.blockSignals(False)
        self.selected_faces.clear()
        self._rebuild_mesh()
        self._refresh_anchors()
        self._refresh_overlays()
        self._view("iso")

    def _origin_base(self) -> None:
        b = geo.bounds(self.shape, False)
        c = geo.bounds_center(b)
        self._apply_matrix(tf.translation(-c[0], -c[1], -b[2]))

    def _origin_center(self) -> None:
        c = geo.bounds_center(geo.bounds(self.shape, False))
        self._apply_matrix(tf.translation(-c[0], -c[1], -c[2]))

    def _selected_planar(self):
        for f in self.selected_faces:
            info = self.topo.face_infos()[f]
            if info.kind == "plane":
                return info
        QMessageBox.information(self, "Recalage", "Sélectionnez d'abord une face plane dans l'aperçu.")
        return None

    def _origin_face(self, mount: bool) -> None:
        info = self._selected_planar()
        if info is None:
            return
        n = info.normal
        x = info.xdir or tf.any_perpendicular(n)
        frame = tf.from_frame(info.center, x, tf.scale(n, -1.0) if mount else n)
        self._apply_matrix(tf.inverse(frame))
        if mount and not any(a.kind == "mount" for a in self.d.anchors):
            self.d.anchors.insert(0, Anchor("Appui", (0.0, 0.0, 0.0), (0.0, 0.0, -1.0), (1.0, 0.0, 0.0), "mount"))
            self._refresh_anchors()
            self._refresh_overlays()

    def _rotate(self, axis: int, deg: float) -> None:
        self._apply_matrix(tf.rotation((1.0, 0.0, 0.0) if axis == 0 else (0.0, 1.0, 0.0) if axis == 1 else (0.0, 0.0, 1.0), deg))

    def _reset_geometry(self) -> None:
        back = tf.inverse(self.moved)
        self.shape, self.moved, self.at_origin = self.original_shape, tf.identity(), True
        self._move_definition(back)

    # ================================================================ couleurs
    def _apply_color(self, rgba, material=None) -> None:
        if self.selected_faces:
            for f in self.selected_faces:
                self.d.face_colors[f] = tuple(rgba)
            self.selected_faces.clear()
        else:
            self.d.body_color = tuple(rgba)
            if material is not None:
                self.f_mat.blockSignals(True)
                self.f_mat.setCurrentIndex(max(0, self.f_mat.findData(material.name)))
                self.f_mat.blockSignals(False)
                self.f_density.setValue(material.density)
        self._refresh_colors()
        self.bodies_tab.sync()

    def _custom_color(self) -> None:
        c = QColorDialog.getColor(QColor.fromRgbF(*self.d.body_color[:3]), self, "Couleur", QColorDialog.ShowAlphaChannel)
        if c.isValid():
            self._apply_color((c.redF(), c.greenF(), c.blueF(), c.alphaF()))

    def _body_color(self) -> None:
        sel = set(self.selected_faces)
        self.selected_faces.clear()
        c = QColorDialog.getColor(QColor.fromRgbF(*self.d.body_color[:3]), self, "Couleur du corps", QColorDialog.ShowAlphaChannel)
        if c.isValid():
            self.d.body_color = (c.redF(), c.greenF(), c.blueF(), c.alphaF())
        self.selected_faces = sel
        self._refresh_colors()

    def _clear_face_colors(self) -> None:
        for f in self.selected_faces or list(self.d.face_colors):
            self.d.face_colors.pop(f, None)
        self.selected_faces.clear()
        self._refresh_colors()
        self.bodies_tab.sync()

    def _select_same_color(self) -> None:
        cols = {self.d.face_colors.get(f) for f in self.selected_faces}
        self.selected_faces |= {f for f, c in self.d.face_colors.items() if c in cols}
        self._refresh_colors()

    # ================================================================ ancres
    def _refresh_anchors(self) -> None:
        self.anchor_list.blockSignals(True)
        self.anchor_list.clear()
        for a in self.d.anchors:
            kind = {"mount": "plaquage", "axis": "axe", "custom": "perso"}.get(a.kind, a.kind)
            self.anchor_list.addItem(QListWidgetItem(icon("anchor"), f"{a.name}  [{kind}]  ({a.origin[0]:.1f}, {a.origin[1]:.1f}, {a.origin[2]:.1f})"))
        self.anchor_list.blockSignals(False)

    def _load_anchor(self, row: int) -> None:
        if not 0 <= row < len(self.d.anchors):
            return
        a = self.d.anchors[row]
        self.a_name.setText(a.name)
        self.a_kind.setCurrentIndex(max(0, self.a_kind.findData(a.kind)))
        for s, v in zip(self.a_o, a.origin):
            s.setValue(v)
        idx = next((i for i, (_l, n) in enumerate(NORMALS) if tf.dot(n, tf.normalize(a.normal)) > 0.9999), len(NORMALS))
        self.a_n.setCurrentIndex(idx)

    def _anchor_apply(self) -> None:
        row = self.anchor_list.currentRow()
        if not 0 <= row < len(self.d.anchors):
            return
        a = self.d.anchors[row]
        n = self.a_n.currentData() or a.normal
        x = a.xdir if abs(tf.dot(tf.normalize(a.xdir), tf.normalize(n))) < 0.99 else tf.any_perpendicular(n)
        self.d.anchors[row] = Anchor(self.a_name.text() or a.name, tuple(s.value() for s in self.a_o), n, x, self.a_kind.currentData())
        self._refresh_anchors()
        self.anchor_list.setCurrentRow(row)
        self._refresh_overlays()

    def _anchor_from_face(self) -> None:
        info = self._selected_planar()
        if info is None:
            return
        self.d.anchors.append(Anchor(f"Ancre {len(self.d.anchors) + 1}", info.center, info.normal,
                                     info.xdir or tf.any_perpendicular(info.normal), "mount"))
        self._refresh_anchors()
        self._refresh_overlays()

    def _anchor_from_pick(self) -> None:
        if self.last_pick is None:
            QMessageBox.information(self, "Ancres", "Cliquez d'abord près d'un perçage, d'une arête ou d'un sommet.")
            return
        face, point = self.last_pick
        c = nearest(face_connectors(self.topo, face), point)
        if c is None:
            return
        kind = "axis" if c.kind in ("hole_center", "circle_center", "axis") else "mount"
        self.d.anchors.append(Anchor(f"{c.label or c.kind} {len(self.d.anchors) + 1}", c.origin, c.normal, c.xdir, kind))
        self._refresh_anchors()
        self._refresh_overlays()

    def _anchor_base(self) -> None:
        b = geo.bounds(self.shape, False)
        c = geo.bounds_center(b)
        self.d.anchors.append(Anchor("Appui base", (c[0], c[1], b[2]), (0.0, 0.0, -1.0), (1.0, 0.0, 0.0), "mount"))
        self._refresh_anchors()
        self._refresh_overlays()

    def _anchor_delete(self) -> None:
        row = self.anchor_list.currentRow()
        if 0 <= row < len(self.d.anchors):
            del self.d.anchors[row]
            self._refresh_anchors()
            self._refresh_overlays()

    # ================================================================ empreinte
    def _mount_anchor(self) -> Anchor:
        for a in self.d.anchors:
            if a.kind == "mount":
                return a
        return Anchor("Appui", (0.0, 0.0, 0.0), (0.0, 0.0, -1.0), (1.0, 0.0, 0.0), "mount")

    def _add_feature(self, feat: CutoutFeature, refresh: bool = True) -> None:
        self.c_table.blockSignals(True)
        r = self.c_table.rowCount()
        self.c_table.insertRow(r)
        combo = QComboBox()
        combo.addItem("Rectangle", "rect")
        combo.addItem("Cercle", "circle")
        combo.addItem("Oblong", "obround")
        free = feat.shape in ("path", "polygon")
        if free:  # contour libre : sa forme se modifie dans le créateur, seul son décalage est numérique
            combo.clear()
            combo.addItem("Contour", feat.shape)
            combo.setEnabled(False)
            combo.setToolTip("Contour libre : modifiable dans le créateur de formes")
        combo.setCurrentIndex(max(0, combo.findData(feat.shape)))
        combo.currentIndexChanged.connect(lambda _i: self._cutout_changed())
        self.c_table.setCellWidget(r, 0, combo)
        size, height, radius = feat.diameter if feat.shape == "circle" else feat.width, feat.height, feat.corner_radius
        if free:
            x0, x1, y0, y1 = p2.bounds([p2.from_feature(feat)])
            size, height, radius = round(x1 - x0, 3), round(y1 - y0, 3), 0.0
        for c, val in enumerate((feat.x, feat.y, size, height, radius), start=1):
            it = QTableWidgetItem(f"{val:g}")
            if free and c > 2:
                it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.c_table.setItem(r, c, it)
        if free:
            self.c_table.item(r, 1).setData(Qt.UserRole, [list(p) for p in feat.points])
        self.c_table.blockSignals(False)
        if refresh:
            self.c_enable.setChecked(True)
            self._cutout_changed()

    def _cutout_from_table(self) -> CutoutProfile | None:
        feats = []
        for r in range(self.c_table.rowCount()):
            combo = self.c_table.cellWidget(r, 0)
            vals = []
            for c in range(1, 6):
                it = self.c_table.item(r, c)
                try:
                    vals.append(float((it.text() if it else "0").replace(",", ".")))
                except ValueError:
                    vals.append(0.0)
            shape = combo.currentData() if combo else "rect"
            if shape in ("path", "polygon"):
                points = self.c_table.item(r, 1).data(Qt.UserRole) or []
                feats.append(CutoutFeature(shape, vals[0], vals[1], points=[tuple(float(v) for v in p) for p in points]))
            elif shape == "circle":
                feats.append(CutoutFeature("circle", vals[0], vals[1], diameter=max(0.01, vals[2])))
            else:
                feats.append(CutoutFeature(shape, vals[0], vals[1], max(0.01, vals[2]), max(0.01, vals[3]), corner_radius=max(0.0, vals[4])))
        a = self._mount_anchor()
        base = self.d.cutout
        if base is not None:
            return CutoutProfile(base.origin, base.normal, base.xdir, feats)
        return CutoutProfile(a.origin, tf.normalize(a.normal), a.xdir, feats)

    def _cutout_changed(self, *_):
        self._refresh_overlays()

    def _auto_cutout(self) -> None:
        a = self._mount_anchor()
        F = tf.from_frame(a.origin, a.xdir, a.normal)  # z local = sens de pénétration
        inv = tf.inverse(F)
        leaves = bd.leaves(self.d.bodies)
        marked = [b.id for b in leaves if b.cutout]
        visible = [b.id for b in leaves if b.visible]
        shapes = [bd.shape_of(self.shape, self.d.bodies, [i]) for i in marked] or [
            bd.shape_of(self.shape, self.d.bodies, visible) if visible else self.shape]
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            features = footprint(geo.transformed_copy(s, inv) for s in shapes)
        finally:
            QApplication.restoreOverrideCursor()
        if not features:
            QMessageBox.information(self, "Empreinte", "Aucun des corps retenus ne traverse le plan d'appui (ancre de plaquage).")
            return
        self._set_features(features)

    def _set_features(self, features: list[CutoutFeature]) -> None:
        a = self._mount_anchor()
        self.d.cutout = CutoutProfile(a.origin, tf.normalize(a.normal), a.xdir, [])
        self.c_table.setRowCount(0)
        for f in features:
            self._add_feature(f, refresh=False)
        self.c_enable.setChecked(True)
        self._cutout_changed()

    @crashlog.guarded("Créateur de formes")
    def open_creator(self, shared: bool = False) -> None:
        """Le créateur montre la découpe vue de face (y vers le haut) ; le plan de découpe regarde dans l'autre sens."""
        from .shape_creator import TAB_SHARED, ShapeCreator

        if self.creator is None:
            self.creator = ShapeCreator(lambda: self.library.shapes, self)
            if self.ctl is not None:
                self.creator.libraryEdited.connect(self.ctl.shapesChanged)
            self.creator.shapeReady.connect(lambda contours, _name: self._set_features(p2.to_features(contours, mirror_y=True)))
        cut = self._cutout_from_table()
        current = [p2.transformed(p2.from_feature(f), mirror_y=True) for f in cut.features] if self.c_enable.isChecked() else []
        self.creator.start(current, self.f_name.text(), "origin" if current else "center", TAB_SHARED if shared else None)

    def _holes_from_face(self) -> None:
        info = self._selected_planar()
        if info is None:
            return
        a = self._mount_anchor()
        F = tf.from_frame(a.origin, a.xdir, a.normal)
        inv = tf.inverse(F)
        count = 0
        for c in face_connectors(self.topo, info.index):
            if c.kind in ("hole_center", "circle_center") and c.radius > 0:
                p = tf.apply_point(inv, c.origin)
                self._add_feature(CutoutFeature("circle", round(p[0], 4), round(p[1], 4), diameter=round(2 * c.radius, 4)), refresh=False)
                count += 1
        self.c_enable.setChecked(True)
        self._cutout_changed()
        if not count:
            QMessageBox.information(self, "Empreinte", "Aucun perçage circulaire trouvé sur cette face.")

    # ================================================================ keep-out
    def _keepout_from_fields(self) -> KeepOutZone | None:
        lo = tuple(s.value() for s in self.k_min)
        hi = tuple(s.value() for s in self.k_max)
        lo2 = tuple(min(a, b) for a, b in zip(lo, hi))
        hi2 = tuple(max(a, b) for a, b in zip(lo, hi))
        if min(h - l for l, h in zip(lo2, hi2)) <= 0:
            return None
        return KeepOutZone(lo2, hi2, self.k_label.text() or "Dégagement")

    def _keepout_changed(self, *_):
        self._refresh_overlays()

    def _auto_keepout(self) -> None:
        b = geo.bounds(self.shape, False)
        m = self.k_margin.value()
        a = self._mount_anchor()
        lo = [b[0] - m, b[1] - m, b[2] - self.k_depth.value()]
        hi = [b[3] + m, b[4] + m, min(b[5], a.origin[2])]
        if hi[2] <= lo[2]:
            hi[2] = b[5]
        for s, v in zip(self.k_min + self.k_max, lo + hi):
            s.blockSignals(True)
            s.setValue(v)
            s.blockSignals(False)
        self.k_enable.setChecked(True)
        self._refresh_overlays()

    # ================================================================ compilation
    def compile(self) -> None:
        d = self._collect()
        if not d.anchors:
            b = geo.bounds(self.shape, False)
            c = geo.bounds_center(b)
            d.anchors = [Anchor("Appui", (c[0], c[1], b[2]), (0.0, 0.0, -1.0), (1.0, 0.0, 0.0), "mount")]
        try:
            self.saved_path = self.library.save(d, self.shape)
        except ReadOnlyLibraryError as exc:
            QMessageBox.warning(self, "Bibliothèque", str(exc))
            return
        except Exception as exc:
            QMessageBox.critical(self, "Compilation", f"Écriture impossible : {exc}")
            return
        self.d = d
        self.accept()

    def _release(self) -> None:
        if not self.vtk.closed:
            self.vtk.closed = True
            if self.creator is not None:
                self.creator.close()
            self.vtk.GetRenderWindow().Finalize()

    def closeEvent(self, ev):
        self._release()
        super().closeEvent(ev)

    def done(self, r):
        self._release()
        super().done(r)
