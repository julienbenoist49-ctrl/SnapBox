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
    QScrollArea,
    QSpinBox,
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
from ..core.component import (  # noqa: E402
    ANCHOR_KINDS,
    MOUNT_RULES,
    Anchor,
    ComponentDefinition,
    CutoutFeature,
    CutoutProfile,
    KeepOutZone,
    clean_tolerance,
    valid_tolerance,
)
from ..core.connectors import face_connectors, nearest  # noqa: E402
from ..core.footprint import footprint  # noqa: E402
from ..core.library import ReadOnlyLibraryError  # noqa: E402
from ..core.materials import all_materials, rgba_to_hex  # noqa: E402
from ..render.camera import STANDARD_VIEWS, frame_depth, set_view  # noqa: E402
from ..render import gl_support  # noqa: E402
from ..render.scene import apply_background  # noqa: E402
from ..render.vtk_utils import edges_polydata, face_color_array, lines_polydata, mesh_polydata  # noqa: E402
from .bodies_tab import BodiesTab  # noqa: E402
from .icons import icon  # noqa: E402
from .mouse_profiles import DEFAULT_PROFILE, is_drag  # noqa: E402
from .navigation import CameraNavigator  # noqa: E402
from .numeric import NumberSpin  # noqa: E402
from .properties_editor import PropertiesEditor  # noqa: E402

TOL_COLUMN = 6  # tableau de l'empreinte
TOLERANCE_TIP = ("Tolérance de perçage donnée par le constructeur, élément par élément :\n"
                 "« +0,2/0 », « ±0,1 », « 0/-0,1 » ou une classe ISO comme « H11 ».\n"
                 "Information conservée avec le composant ; la découpe garde sa cote nominale.")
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
                self.editor.click_face(down, bool(ev.modifiers() & (Qt.ShiftModifier | Qt.ControlModifier)))  # Ctrl ou Maj : ajouter / retirer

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


ANCHOR_GREEN = (0.10, 0.68, 0.25)
ANCHOR_BLUE = (0.10, 0.42, 0.95)
RULE_TIPS = {
    "face": "Plaquée sur une face plane, elle y glisse en 2D sans s'en décoller (cartes, voyants, alimentations).",
    "holes": "Ses trous (points d'ancrage « trou » ou « axe » sur l'appui) se centrent sur les trous de la face.\n"
             "Seule cochée : vis, entretoise ou bouton, posé de trou en trou.",
    "edges": "Ses bords affleurent ceux de la face ou s'alignent sur ceux des voisines.\n"
             "Pendant le glissement, Alt donne la priorité aux arêtes (sinon : trou > arête > face).",
    "rail": "Clipsée sur un rail DIN 35 mm, elle ne glisse que le long du rail\n(point « Clip rail DIN » si l'encoche est détectée, sinon le dos du module).",
    "rack": "Centrée dans une baie 19\", par crans de 1U (façade vers −Y, dessus vers +Z).",
}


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
        self._crease_cache: dict = {}  # angles aux arêtes, pour « Étendre par continuité »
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
        self.overlay.GetProperty().SetColor(*ANCHOR_GREEN)  # appui, clip DIN, ancres personnalisées
        self.overlay.GetProperty().LightingOff()
        self.overlay.PickableOff()
        self.overlay_holes = vtkActor()  # trous et axes : bleu
        self.overlay_holes.SetMapper(vtkPolyDataMapper())
        self.overlay_holes.GetProperty().SetLineWidth(3.0)
        self.overlay_holes.GetProperty().SetColor(*ANCHOR_BLUE)
        self.overlay_holes.GetProperty().LightingOff()
        self.overlay_holes.PickableOff()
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
        for a in (self.actor, self.edges, self.overlay, self.overlay_holes, self.cutout_actor, self.ko_actor):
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
        self.magnet_tab = self._magnet_tab()
        self.tabs.addTab(self.magnet_tab, "Aimantation")
        self.tabs.addTab(self._cutout_tab(), "Empreinte")
        self.tabs.addTab(self._keepout_tab(), "Keep-Out")
        self.tabs.setTabToolTip(1, "Réorienter les axes et replacer l'origine X/Y/Z du composant")
        self.tabs.setTabToolTip(self.tabs.indexOf(self.magnet_tab), "Modes de pose (Aimant auto, G) et points d'ancrage (Aimant 2 clics, M)")
        self._lock_rebase()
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
        if is_new and not self.d.anchors:  # import : trous, appui et encoche DIN proposés d'emblée
            self._detect()
        self.bodies_tab.populate()
        if is_new and bd.is_composed(self.d.bodies):
            self.tabs.setCurrentWidget(self.bodies_tab)
        self.vtk.Initialize()
        self.vtk.Start()
        # la création de la fenêtre OpenGL native a ramené la boîte à sa taille minimale ; sur un petit écran
        # (1024 px, 1366 × 768) la fenêtre doit tenir entière, sinon Windows la rogne après coup
        avail = self.screen().availableSize()
        self.resize(min(1240, avail.width() - 40), min(780, avail.height() - 60))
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
        self.f_sub = QComboBox()
        self.f_sub.setEditable(True)
        self.f_sub.lineEdit().setPlaceholderText("facultatif, ex. Douille-4mm")
        self.f_sub.setToolTip("Dossier à l'intérieur de la catégorie : choisissez-en un, ou tapez un nouveau nom")
        self.f_cat.currentTextChanged.connect(lambda _t: self._list_subcategories())
        self.f_man = QLineEdit()
        self.f_sup = QLineEdit()
        self.f_supref = QLineEdit()
        self.f_supref.setPlaceholderText("référence de commande chez ce fournisseur")
        self.f_url = QLineEdit()
        self.f_desc = QPlainTextEdit()
        self.f_desc.setMaximumHeight(70)
        self.f_tags = QLineEdit()
        self.f_tags.setPlaceholderText("mots-clés séparés par des virgules")
        f.addRow("Nom", self.f_name)
        f.addRow("Référence interne", self.f_ref)
        f.addRow("Catégorie", self.f_cat)
        f.addRow("Sous-catégorie", self.f_sub)
        f.addRow("Fabricant / vendeur", self.f_man)
        f.addRow("Fournisseur", self.f_sup)
        f.addRow("Réf. fournisseur", self.f_supref)
        f.addRow("URL produit", self.f_url)
        f.addRow("Description", self.f_desc)
        f.addRow("Mots-clés", self.f_tags)
        self.f_props = PropertiesEditor(lambda: self.library.property_names(),
                                        lambda _cat: self.library.property_names(self.f_cat.currentText().strip() or None))
        self.f_props.setToolTip("Propriétés personnalisées (ex. tension de bobine, courant de contact) : colonnes de la vue Liste")
        f.addRow("Propriétés", self.f_props)
        self.bbox_label = QLabel()
        f.addRow("Encombrement", self.bbox_label)
        return w

    def _list_subcategories(self) -> None:
        """Sous-catégories déjà employées dans la catégorie choisie ; le texte saisi est gardé."""
        text = self.f_sub.currentText()
        self.f_sub.blockSignals(True)
        self.f_sub.clear()
        self.f_sub.addItems(["", *self.library.subcategories(self.f_cat.currentText().strip())])
        self.f_sub.setCurrentText(text)
        self.f_sub.blockSignals(False)

    def _align_tab(self) -> QWidget:
        w = QWidget()
        outer = QVBoxLayout(w)
        # composant déjà posé dans le projet ouvert : bandeau qui propose de déverrouiller (voir _lock_rebase)
        self.rebase_banner = QGroupBox("Composant utilisé dans le projet ouvert")
        bl = QVBoxLayout(self.rebase_banner)
        self.rebase_text = QLabel("")
        self.rebase_text.setWordWrap(True)
        bl.addWidget(self.rebase_text)
        self.rebase_button = QPushButton("Déverrouiller le recalage")
        self.rebase_button.setObjectName("primary")
        self.rebase_button.setIcon(icon("unlock", "#ffffff"))
        self.rebase_button.clicked.connect(self._unlock_rebase)
        bl.addWidget(self.rebase_button)
        self.rebase_banner.hide()
        outer.addWidget(self.rebase_banner)
        self.align_content = QWidget()
        v = QVBoxLayout(self.align_content)
        v.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.align_content)
        intro = QLabel("Réorientez les axes et replacez l'origine X/Y/Z du composant.\n"
                       "Convention : la face d'appui du composant repose sur le plan Z = 0, normale −Z.")
        intro.setWordWrap(True)
        v.addWidget(intro)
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
        reset = QPushButton("Annuler le recalage (géométrie d'origine)")
        reset.clicked.connect(self._reset_geometry)
        v.addWidget(reset)
        outer.addStretch(1)
        return w

    def project_instances(self) -> tuple[int, int]:
        """(instances de ce modèle maître dans le projet ouvert, dont figées par le cadenas)."""
        if self.is_new or self.ctl is None:
            return 0, 0
        asm = self.ctl.document.assembly
        ids = [p.id for p in asm.parts() if p.source.kind == "library" and p.source.component_uuid == self.d.uuid]
        return len(ids), sum(1 for i in ids if asm.is_frozen(i))

    def _lock_rebase(self) -> None:
        """Recalage libre si le composant n'est pas posé dans le projet ; sinon, proposé : déverrouiller (aucune instance
        figée) ou recaler puis mettre à jour les instances à la validation. Les instances ne bougent jamais."""
        n, frozen = self.project_instances()
        self.rebase_unlocked = n == 0
        self.align_content.setEnabled(n == 0)
        self.rebase_banner.setVisible(n > 0)
        if n == 0:
            return
        if frozen:
            self.rebase_text.setText(
                f"Ce composant est posé {n} fois dans le projet ouvert, dont {frozen} instance(s) figée(s) par le cadenas. "
                "Le recalage ne les déplacera pas : après validation (« Compiler »), toutes les instances sont mises à jour "
                "et restent exactement à leur place.")
            self.rebase_button.setText("Recaler, puis mettre à jour les instances après validation")
        else:
            self.rebase_text.setText(
                f"Ce composant est posé {n} fois dans le projet ouvert, et aucune instance n'est figée : vous pouvez "
                "déverrouiller le recalage. À la compilation, les instances restent exactement à leur place.")
            self.rebase_button.setText("Déverrouiller le recalage")

    def _unlock_rebase(self) -> None:
        n, _frozen = self.project_instances()
        self.rebase_unlocked = True
        self.align_content.setEnabled(True)
        self.rebase_button.hide()
        self.rebase_text.setText(f"Recalage déverrouillé. À la compilation, les {n} instance(s) du projet sont mises à jour "
                                 "sans bouger, Annuler / Rétablir compris.")

    def _color_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        intro = QLabel("Palette MatLib : appliquée en une fois à toutes les faces sélectionnées (en bleu), ou au corps si aucune.\n"
                       "Clic : une face · Ctrl+clic ou Maj+clic : ajouter / retirer une face.")
        intro.setWordWrap(True)
        v.addWidget(intro)
        grid = QGridLayout()
        for i, m in enumerate(all_materials()):
            b = QPushButton()
            b.setFixedSize(34, 26)
            b.setToolTip(m.name)
            b.setStyleSheet(f"background:{rgba_to_hex(m.rgba)};border:1px solid #8a94a6;border-radius:3px;")
            b.clicked.connect(lambda _c=False, mm=m: self._apply_color(mm.rgba))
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
        every = QPushButton("Tout sélectionner")
        every.clicked.connect(self._select_all_faces)
        row.addWidget(every)
        allf = QPushButton("Tout désélectionner")
        allf.clicked.connect(lambda: (self.selected_faces.clear(), self._refresh_colors()))
        row.addWidget(allf)
        coplanar = QPushButton("Même couleur")
        coplanar.setToolTip("Ajoute les faces qui ont déjà la couleur d'une face sélectionnée")
        coplanar.clicked.connect(self._select_same_color)
        row.addWidget(coplanar)
        v.addLayout(row)
        row = QHBoxLayout()
        smooth = QPushButton("Étendre par continuité")
        smooth.setToolTip("Ajoute les faces voisines dont la surface ne tourne pas de plus de l'angle indiqué à leur arête commune :\n"
                          "0° suit les raccords tangents (congés, perçages), 30° passe un chanfrein léger, 90° tout un bloc.")
        smooth.clicked.connect(self._select_smooth)
        row.addWidget(smooth)
        self.smooth_angle = QSpinBox()
        self.smooth_angle.setRange(0, 90)
        self.smooth_angle.setValue(10)
        self.smooth_angle.setSuffix("°")
        self.smooth_angle.setPrefix("≤ ")
        row.addWidget(self.smooth_angle)
        row.addSpacing(12)
        self.opacity = QSpinBox()
        self.opacity.setRange(5, 100)
        self.opacity.setValue(100)
        self.opacity.setSuffix(" %")
        self.opacity.setToolTip("Opacité à appliquer aux faces sélectionnées, sans changer leur couleur")
        row.addWidget(QLabel("Opacité"))
        row.addWidget(self.opacity)
        transp = QPushButton("Appliquer")
        transp.setToolTip("Applique l'opacité aux faces sélectionnées (au corps si aucune)")
        transp.clicked.connect(self._apply_opacity)
        row.addWidget(transp)
        row.addStretch(1)
        v.addLayout(row)
        self.body_btn = QPushButton("Couleur du corps…")
        self.body_btn.clicked.connect(self._body_color)
        v.addWidget(self.body_btn)
        self.color_info = QLabel()
        self.color_info.setObjectName("hint")
        v.addWidget(self.color_info)
        v.addStretch(1)
        return w

    def _magnet_tab(self) -> QWidget:
        """Onglet Aimantation : les deux notions qui font aimanter une pièce, réunies sur une page.

        - **Modes de pose** (``mount_rules``) : *comment* la pièce se pose et glisse avec l'Aimant auto (face, trous, arêtes,
          rail DIN, baie 19") ; aucune case = pose libre.
        - **Points d'ancrage** (``anchors``) : *où* elle s'accroche, des repères précis (appui, trou avec son Ø, clip DIN, axe)
          proposés par l'Aimant 2 clics et utilisés par les modes de pose (trou sur trou, encoche sur le rail).
        """
        page = QWidget()
        v = QVBoxLayout(page)
        intro = QLabel("<b>Modes de pose</b> : comment la pièce se pose et glisse (Aimant auto, G).<br>"
                       "<b>Points d'ancrage</b> : les repères précis où elle s'accroche (Aimant 2 clics, M) ; "
                       "les modes de pose s'en servent (trou sur trou, encoche sur le rail DIN).")
        intro.setWordWrap(True)
        v.addWidget(intro)
        detect = QPushButton("Détecter points et modes de pose")
        detect.setObjectName("detectMounting")
        detect.setIcon(icon("magnet"))
        detect.setToolTip("Cherche les trous de fixation (Ø 2 à 9 mm), le plan d'appui (vers −Z) et une encoche de clipsage DIN 35 mm.\n"
                          "Remplace les points détectés auparavant, garde les vôtres, et coche les modes de pose qui conviennent.\n"
                          "Le modèle doit être recalé base vers −Z (onglet Recalage).")
        detect.clicked.connect(lambda: self._detect())
        v.addWidget(detect)
        self.detect_label = QLabel("Le modèle doit être recalé base vers −Z avant la détection (onglet Recalage).")
        self.detect_label.setObjectName("hint")
        self.detect_label.setWordWrap(True)
        v.addWidget(self.detect_label)
        rules = QGroupBox("Modes de pose (Aimant auto, G)")
        rb = QVBoxLayout(rules)
        rb.setSpacing(2)
        self.f_rules: dict[str, QCheckBox] = {}
        for key, label in MOUNT_RULES.items():
            cb = QCheckBox(label.replace("&", "&&"))  # « arêtes & bords » : pas de raccourci clavier
            cb.setToolTip(RULE_TIPS[key])
            rb.addWidget(cb)
            self.f_rules[key] = cb
        free = QLabel("Aucune case cochée : pose libre (Gizmo et aimants seulement).")
        free.setObjectName("hint")
        free.setWordWrap(True)
        rb.addWidget(free)
        v.addWidget(rules)
        points = QGroupBox("Points d'ancrage (Aimant 2 clics, M)")
        pv = QVBoxLayout(points)
        legend = QLabel("Origine + normale de plaquage (sortante) + axe directeur. Vert : appui et clip rail DIN · "
                        "bleu : trous et axes (l'Aimant auto les centre sur les trous de la face).")
        legend.setObjectName("hint")
        legend.setWordWrap(True)
        pv.addWidget(legend)
        self.anchor_list = QListWidget()
        self.anchor_list.setMinimumHeight(96)
        self.anchor_list.setMaximumHeight(150)  # le formulaire « Point sélectionné » reste visible sans défiler
        self.anchor_list.currentRowChanged.connect(self._load_anchor)
        pv.addWidget(self.anchor_list)
        grid = QGridLayout()
        for i, (text, fn) in enumerate((("Sur la face sélectionnée", self._anchor_from_face),
                                        ("Au connecteur cliqué", self._anchor_from_pick),
                                        ("Appui à la base", self._anchor_base), ("Supprimer", self._anchor_delete))):
            b = QPushButton(text)
            b.clicked.connect(fn)
            grid.addWidget(b, i // 2, i % 2)
        pv.addLayout(grid)
        g = QGroupBox("Point sélectionné")
        f = QFormLayout(g)
        self.a_name = QLineEdit()
        self.a_kind = QComboBox()
        for key, label in ANCHOR_KINDS.items():
            self.a_kind.addItem(label, key)
        self.a_dia = _spin(0.0, 0.0, 500.0, 2)
        self.a_dia.setToolTip("Trou : diamètre (0 = inconnu) ; une vis ne se pose que dans un trou de taille voisine")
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
        f.addRow("Ø du trou", self.a_dia)
        f.addRow("Origine", ro)
        f.addRow("Normale", self.a_n)
        apply = QPushButton("Appliquer")
        apply.clicked.connect(self._anchor_apply)
        f.addRow(apply)
        pv.addWidget(g)
        v.addWidget(points)
        v.addStretch(1)
        scroll = QScrollArea()  # page haute : elle défile sur un petit écran au lieu d'écraser la liste des points
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setWidget(page)
        return scroll

    def _cutout_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        self.c_enable = QCheckBox("Définir un contour d'empreinte (perçage automatique de la paroi support)")
        self.c_enable.toggled.connect(self._cutout_changed)
        v.addWidget(self.c_enable)
        self.c_auto = QCheckBox("Percer automatiquement la paroi à la pose")
        self.c_auto.setToolTip(
            "Posée sur une paroi, une façade ou une platine (Aimant auto, aimant 2 clics, dépôt depuis la bibliothèque), "
            "la pièce y découpe d'office cette empreinte.\nLa découpe suit la pièce, change de paroi avec elle et "
            "disparaît avec elle. Supprimer la découpe d'une pièce posée l'en dispense.")
        self.c_auto.toggled.connect(lambda on: on and not self.c_enable.isChecked() and self.c_enable.setChecked(True))
        v.addWidget(self.c_auto)
        plane = QLabel("Plan de découpe = point d'ancrage de plaquage (origine, normale = sens de pénétration dans la paroi).")
        plane.setWordWrap(True)
        v.addWidget(plane)
        self.c_table = QTableWidget(0, 7)
        self.c_table.setHorizontalHeaderLabels(["Forme", "X", "Y", "Largeur / Ø", "Hauteur", "Rayon", "Tolérance"])
        self.c_table.horizontalHeaderItem(TOL_COLUMN).setToolTip(TOLERANCE_TIP)
        self.c_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.c_table.itemChanged.connect(self._cutout_item_changed)
        v.addWidget(self.c_table)
        tol = QLabel("Tolérance : celle du constructeur, si vous la connaissez (« +0,2/0 », « ±0,1 », « H11 »). Elle est conservée "
                     "avec l'empreinte et ne change pas la découpe.")
        tol.setObjectName("hint")
        tol.setWordWrap(True)
        v.addWidget(tol)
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
        self._list_subcategories()
        self.f_sub.setCurrentText(d.subcategory)
        self.f_man.setText(d.manufacturer)
        self.f_sup.setText(d.supplier)
        self.f_supref.setText(d.supplier_ref)
        self.f_url.setText(d.url)
        self.f_desc.setPlainText(d.description)
        self.f_tags.setText(", ".join(d.tags))
        self.f_props.set_properties(d.properties, d.category)
        for key, cb in self.f_rules.items():
            cb.setChecked(key in d.mount_rules)
        self._refresh_anchors()
        self.c_enable.blockSignals(True)
        self.c_enable.setChecked(d.cutout is not None)
        self.c_enable.blockSignals(False)
        self.c_auto.blockSignals(True)
        self.c_auto.setChecked(d.cutout is not None and d.cutout.auto)
        self.c_auto.blockSignals(False)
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
        d.subcategory = self.f_sub.currentText().strip()
        d.mount_rules = [k for k, cb in self.f_rules.items() if cb.isChecked()]
        d.manufacturer = self.f_man.text().strip()
        d.supplier = self.f_sup.text().strip()
        d.supplier_ref = self.f_supref.text().strip()
        d.url = self.f_url.text().strip()
        d.description = self.f_desc.toPlainText().strip()
        d.tags = [t.strip() for t in self.f_tags.text().split(",") if t.strip()]
        d.properties = self.f_props.properties()
        d.cutout = self._cutout_from_table() if self.c_enable.isChecked() else None
        d.keepout = self._keepout_from_fields() if self.k_enable.isChecked() else None
        return d

    # ================================================================ maillage et rendu
    def _rebuild_mesh(self) -> None:
        b = geo.bounds(self.shape, False)
        diag = max(geo.bounds_size(b)) or 1.0
        self.mesh = geo.tessellate(self.shape, max(0.02, diag / 400.0), 0.4)
        self.topo = geo.ShapeTopology(self.shape)
        self._crease_cache = {}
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
        segs, hole_segs = [], []
        for a in self.d.anchors:
            n = tf.normalize(a.normal)
            x = tf.normalize(a.xdir)
            y = tf.cross(n, x)
            o = a.origin
            out = hole_segs if a.kind in ("hole", "axis") else segs
            ra = a.diameter / 2.0 if a.diameter > 0 else r
            pts = [tf.add(o, tf.add(tf.scale(x, ra * math.cos(t)), tf.scale(y, ra * math.sin(t)))) for t in [2 * math.pi * i / 24 for i in range(24)]]
            out += [(pts[i], pts[(i + 1) % 24]) for i in range(24)]
            out.append((o, tf.add(o, tf.scale(n, 3 * r))))
            if a.kind == "rail":  # axe du rail sur toute la largeur du composant
                out.append((tf.add(o, tf.scale(x, -size / 2.0)), tf.add(o, tf.scale(x, size / 2.0))))
            elif a.kind not in ("hole", "axis"):
                out.append((o, tf.add(o, tf.scale(x, 1.8 * r))))
        empty = [((0, 0, 0), (0, 0, 0))]
        self.overlay_mapper.SetInputData(lines_polydata(segs or empty))
        self.overlay.SetVisibility(bool(segs))
        self.overlay_holes.GetMapper().SetInputData(lines_polydata(hole_segs or empty))
        self.overlay_holes.SetVisibility(bool(hole_segs))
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
        d.anchors = [a.moved(m) for a in d.anchors]
        if d.cutout is not None or self.c_enable.isChecked():
            cut = self._cutout_from_table()
            if cut is not None:
                d.cutout = CutoutProfile(tf.apply_point(m, cut.origin), tf.normalize(tf.apply_vector(m, cut.normal)),
                                         tf.normalize(tf.apply_vector(m, cut.xdir)), cut.features, cut.auto)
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
    def _apply_color(self, rgba) -> None:
        if self.selected_faces:
            for f in self.selected_faces:
                self.d.face_colors[f] = tuple(rgba)
            self.selected_faces.clear()
        else:
            self.d.body_color = tuple(rgba)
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

    def _select_all_faces(self) -> None:
        self.selected_faces = set(range(len(self.topo.faces)))
        self._refresh_colors()

    def _select_smooth(self) -> None:
        if not self.selected_faces:
            self.color_info.setText("Cliquez d'abord une face : la sélection s'étend à partir d'elle.")
            return
        from ..core.face_select import extend_smooth

        try:
            self.selected_faces = extend_smooth(self.topo, self.selected_faces, float(self.smooth_angle.value()), self._crease_cache)
        except Exception as exc:
            crashlog.log_exception("Sélection par continuité", exc)
        self._refresh_colors()

    def _apply_opacity(self) -> None:
        alpha = self.opacity.value() / 100.0
        if self.selected_faces:
            for f in self.selected_faces:
                c = self.d.face_colors.get(f, self.d.body_color)
                self.d.face_colors[f] = (c[0], c[1], c[2], alpha)
            self.selected_faces.clear()
        else:
            c = self.d.body_color
            self.d.body_color = (c[0], c[1], c[2], alpha)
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
            kind = {"mount": "plaquage", "hole": "trou", "rail": "clip DIN", "axis": "axe", "custom": "perso"}.get(a.kind, a.kind)
            if a.diameter > 0:
                kind += f" Ø{a.diameter:g}".replace(".", ",")
            item = QListWidgetItem(icon("anchor"), f"{a.name}  [{kind}]  ({a.origin[0]:.1f}, {a.origin[1]:.1f}, {a.origin[2]:.1f})")
            item.setForeground(QColor.fromRgbF(*(ANCHOR_BLUE if a.kind in ("hole", "axis") else ANCHOR_GREEN)).darker(140))
            self.anchor_list.addItem(item)
        self.anchor_list.blockSignals(False)

    def _load_anchor(self, row: int) -> None:
        if not 0 <= row < len(self.d.anchors):
            return
        a = self.d.anchors[row]
        self.a_name.setText(a.name)
        self.a_kind.setCurrentIndex(max(0, self.a_kind.findData(a.kind)))
        self.a_dia.setValue(a.diameter)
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
        self.d.anchors[row] = Anchor(self.a_name.text() or a.name, tuple(s.value() for s in self.a_o), n, x, self.a_kind.currentData(),
                                     self.a_dia.value())
        self._refresh_anchors()
        self.anchor_list.setCurrentRow(row)
        self._refresh_overlays()

    def _anchor_from_face(self) -> None:
        info = self._selected_planar()
        if info is None:
            return
        self.d.anchors.append(Anchor(f"Point {len(self.d.anchors) + 1}", info.center, info.normal,
                                     info.xdir or tf.any_perpendicular(info.normal), "mount"))
        self._refresh_anchors()
        self._refresh_overlays()

    def _anchor_from_pick(self) -> None:
        if self.last_pick is None:
            QMessageBox.information(self, "Points d'ancrage", "Cliquez d'abord près d'un perçage, d'une arête ou d'un sommet.")
            return
        face, point = self.last_pick
        c = nearest(face_connectors(self.topo, face), point)
        if c is None:
            return
        kind = "hole" if c.kind == "hole_center" else "axis" if c.kind in ("circle_center", "axis") else "mount"
        dia = 2.0 * c.radius if kind == "hole" and c.radius > 0 else 0.0
        self.d.anchors.append(Anchor(f"{c.label or c.kind} {len(self.d.anchors) + 1}", c.origin, c.normal, c.xdir, kind, round(dia, 3)))
        self._refresh_anchors()
        self._refresh_overlays()

    def _anchor_base(self) -> None:
        b = geo.bounds(self.shape, False)
        c = geo.bounds_center(b)
        self.d.anchors.append(Anchor("Appui base", (c[0], c[1], b[2]), (0.0, 0.0, -1.0), (1.0, 0.0, 0.0), "mount"))
        self._refresh_anchors()
        self._refresh_overlays()

    def _detect(self) -> None:
        """Points d'ancrage et modes de pose proposés par :mod:`src.core.mount_detect` : remplace les points détectés,
        garde ceux de l'utilisateur."""
        from ..core.mount_detect import detect, is_detected

        try:
            det = detect(self.shape, self.topo)
        except Exception as exc:
            crashlog.log_exception("Détection des points et modes de pose", exc)
            self.detect_label.setText("Détection impossible sur ce modèle (détail dans crash.log).")
            return
        self.d.anchors = [a for a in self.d.anchors if not is_detected(a)] + det.anchors
        for key, cb in self.f_rules.items():
            cb.setChecked(key in det.rules)
        self.detect_label.setText(f"Détecté : {det.summary}. Ajustez ou supprimez les points ci-dessous.")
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
        it = QTableWidgetItem(feat.tolerance)
        self.c_table.setItem(r, TOL_COLUMN, it)
        self._check_tolerance(it)
        self.c_table.blockSignals(False)
        if refresh:
            self.c_enable.setChecked(True)
            self._cutout_changed()

    def _check_tolerance(self, it: QTableWidgetItem) -> None:
        """Écriture uniformisée (« +0.2 / 0 » → « +0,2/0 ») ; en rouge si elle n'est pas reconnue, sans bloquer la saisie."""
        it.setText(clean_tolerance(it.text()))
        good = valid_tolerance(it.text())
        it.setForeground(self.c_table.palette().text() if good else QColor("#c0392b"))
        it.setToolTip(TOLERANCE_TIP if good else "Tolérance non reconnue : écrivez « +0,2/0 », « ±0,1 » ou « H11 ».")

    @crashlog.guarded("Tableau de l'empreinte")
    def _cutout_item_changed(self, it) -> None:
        if it.column() == TOL_COLUMN:
            self.c_table.blockSignals(True)
            try:
                self._check_tolerance(it)
            finally:
                self.c_table.blockSignals(False)
            return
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
            it = self.c_table.item(r, TOL_COLUMN)
            feats[-1].tolerance = clean_tolerance(it.text()) if it is not None else ""
        a = self._mount_anchor()
        base = self.d.cutout
        auto = self.c_auto.isChecked()
        if base is not None:
            return CutoutProfile(base.origin, base.normal, base.xdir, feats, auto)
        return CutoutProfile(a.origin, tf.normalize(a.normal), a.xdir, feats, auto)

    def _cutout_changed(self, *_):
        self._refresh_overlays()

    def _auto_cutout(self) -> None:
        a = self._mount_anchor()
        F = tf.from_frame(a.origin, a.xdir, a.normal)  # z local = sens de pénétration
        inv = tf.inverse(F)
        leaves = bd.leaves(self.d.bodies)
        marked = [b.id for b in leaves if b.cutout]
        visible = [b.id for b in leaves if b.visible and not b.rear]  # l'écrou, plus large que le trou, est derrière la paroi
        shapes = [bd.shape_of(self.shape, self.d.bodies, [i]) for i in marked] or [
            bd.shape_of(self.shape, self.d.bodies, visible) if visible else self.shape]
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            features = footprint(geo.transformed_copy(s, inv) for s in shapes)
        finally:
            QApplication.restoreOverrideCursor()
        if not features:
            QMessageBox.information(self, "Empreinte", "Aucun des corps retenus ne traverse le plan d'appui (point d'ancrage de plaquage).")
            return
        self._set_features(features)

    def _set_features(self, features: list[CutoutFeature]) -> None:
        a = self._mount_anchor()
        # contour refait ou retouché : les tolérances saisies restent (élément par élément, ou la seule employée)
        old = [self.c_table.item(r, TOL_COLUMN).text() for r in range(self.c_table.rowCount())]
        if len(old) != len(features):
            old = old[:1] * len(features) if len(set(old)) == 1 else [""] * len(features)
        for f, tolerance in zip(features, old):
            f.tolerance = f.tolerance or tolerance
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
