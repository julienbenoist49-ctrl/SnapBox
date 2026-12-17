"""Viewport 3D interactif : navigation, sélection, aimant et alignements 2 clics, Gizmo, usinage, cotes, coupe, éclaté.

Tout événement Qt ou VTK entre par une méthode protégée (``crashlog.guarded``) : une erreur est écrite dans
``crash.log`` et signalée dans la barre d'état, sans jamais fermer l'application.
"""
from __future__ import annotations

import math
import time

import vtkmodules.qt

vtkmodules.qt.PyQtImpl = "PySide6"

from PySide6.QtCore import QPoint, Qt, QTimer, Signal  # noqa: E402
from PySide6.QtGui import QAction, QCursor  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QSizePolicy,
    QSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from vtkmodules.qt.QVTKRenderWindowInteractor import QVTKRenderWindowInteractor  # noqa: E402
from vtkmodules.vtkInteractionStyle import vtkInteractorStyleUser  # noqa: E402
from vtkmodules.vtkInteractionWidgets import vtkOrientationMarkerWidget  # noqa: E402
from vtkmodules.vtkRenderingAnnotation import vtkAxesActor  # noqa: E402
from vtkmodules.vtkRenderingCore import (  # noqa: E402
    vtkActor,
    vtkLightKit,
    vtkPolyDataMapper,
    vtkRenderer,
    vtkTextActor,
)

from ..core import caliper  # noqa: E402
from ..core import commands as C  # noqa: E402
from ..core import crashlog  # noqa: E402
from ..core import placement  # noqa: E402
from ..core import transform as tf  # noqa: E402
from ..core.alignment import Reference, axis_reference, plane_reference  # noqa: E402
from ..core.connectors import Connector, anchor_connectors, face_connectors, nearest  # noqa: E402
from ..core.constraints import SupportRelation  # noqa: E402
from ..core.exploded import explosion_offsets  # noqa: E402
from ..core.workshop import EDGE_NAMES  # noqa: E402
from ..render.camera import (  # noqa: E402
    STANDARD_VIEWS,
    closest_on_axis,
    display_ray,
    frame_depth,
    ray_plane,
    set_view,
    view_segment,
    world_per_pixel,
    world_to_display,
)
from ..render import gl_support  # noqa: E402
from ..render.scene import COLLISION_COLOR, DISPLAY_MODES, KEEPOUT_COLOR, SceneView, apply_background  # noqa: E402
from ..render.vtk_utils import lines_polydata, text_hit  # noqa: E402
from .gizmo import AXES, AXIS_COLORS, Gizmo  # noqa: E402
from .icons import icon  # noqa: E402
from .machining_mode import MachiningMode  # noqa: E402
from .mouse_profiles import is_drag  # noqa: E402
from .navigation import CameraNavigator  # noqa: E402
from .snap_slide import SnapSlide  # noqa: E402
from .tool_hud import ToolHud  # noqa: E402
from .viewcube import ViewCube, describe, rotated_view, view_for  # noqa: E402

TOOL_HINTS = {
    "select": "Clic : sélectionner · Maj+clic : multi-sélection · Glisser une pièce : Aimant auto (G) · L : figer · S / Espace : menu rapide",
    "move": "Glissez une flèche ou saisissez ΔX ΔY ΔZ · R : rotation · −90° / +90° : quart de tour · Clic : une autre pièce ou un groupe",
    "mate": "Clic 1 : connecteur de la pièce à déplacer. Clic 2 : connecteur cible",
    "align_hole": "Clic 1 : trou ou cylindre de la pièce à déplacer. Clic 2 : trou ou cylindre de référence",
    "align_edge": "Clic 1 : bord ou face latérale de la pièce à déplacer. Clic 2 : bord ou face de référence",
    "drill": "Cliquez la face plane à usiner",
    "measure": "Cliquez un sommet, un milieu ou un centre de trou (accroche jaune), une arête ou une face, puis une seconde entité",
}

#: outils à deux clics : le premier désigne la pièce mobile
TWO_CLICK_TOOLS = ("mate", "align_hole", "align_edge")
#: outils où le Gizmo et les cotes aux bords restent manipulables
GIZMO_TOOLS = ("select", "move")

#: cadence maximale des images (60 par seconde) et délai d'inactivité avant l'image définitive, en ms
FRAME_MS = 15
SETTLE_MS = 180


class _VtkWidget(QVTKRenderWindowInteractor):
    """Widget VTK dont les événements souris/clavier sont routés vers le Viewport (jamais vers VTK)."""

    def __init__(self, owner: "Viewport"):
        super().__init__(owner)
        self.owner = owner
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAcceptDrops(True)

    @crashlog.guarded("Clic dans la vue 3D")
    def mousePressEvent(self, ev):
        self.owner.on_press(ev)

    @crashlog.guarded("Clic dans la vue 3D")
    def mouseReleaseEvent(self, ev):
        self.owner.on_release(ev)

    @crashlog.guarded("Déplacement de la souris dans la vue 3D")
    def mouseMoveEvent(self, ev):
        self.owner.on_move(ev)

    @crashlog.guarded("Double-clic dans la vue 3D")
    def mouseDoubleClickEvent(self, ev):
        self.owner.on_double_click(ev)

    @crashlog.guarded("Zoom")
    def wheelEvent(self, ev):
        self.owner.on_wheel(ev)

    @crashlog.guarded("Raccourci clavier dans la vue 3D")
    def keyPressEvent(self, ev):  # ne pas transmettre à VTK ('e'/'q' fermeraient l'application)
        self.owner.on_key(ev)

    @crashlog.guarded("Sortie du pointeur de la vue 3D")
    def leaveEvent(self, ev):
        self.owner.on_leave()

    def enterEvent(self, ev):
        pass

    @crashlog.guarded("Rendu 3D")
    def paintEvent(self, ev):
        self.owner.request_render(moving=self.owner.refining)  # étiquette déplacée, menu fermé : regroupé avec l'image suivante

    @crashlog.guarded("Redimensionnement de la vue 3D")
    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self.owner.on_resize()

    def keyReleaseEvent(self, ev):
        pass

    def contextMenuEvent(self, ev):
        ev.accept()

    def dragEnterEvent(self, ev):
        if ev.mimeData().hasFormat("application/x-snapbox-component"):
            ev.acceptProposedAction()

    @crashlog.guarded("Aperçu du dépôt d'un composant")
    def dragMoveEvent(self, ev):
        data = ev.mimeData().data("application/x-snapbox-component")
        if data:
            ev.acceptProposedAction()
            self.owner.slider.drag_move(bytes(data).decode("utf-8"), ev.position())

    @crashlog.guarded("Aperçu du dépôt d'un composant")
    def dragLeaveEvent(self, ev):
        self.owner.slider.drag_leave()

    @crashlog.guarded("Dépôt d'un composant")
    def dropEvent(self, ev):
        data = ev.mimeData().data("application/x-snapbox-component")
        if data:
            ev.acceptProposedAction()
            self.owner.on_drop(bytes(data).decode("utf-8"), ev.position())


class _DimEdit(QLineEdit):
    """Champ flottant de saisie d'une cote : Échap annule sans quitter l'outil actif."""

    cancelled = Signal()

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key_Escape:
            ev.accept()
            self.cancelled.emit()
            return
        super().keyPressEvent(ev)


class Viewport(QWidget):
    contextMenuRequested = Signal(QPoint)
    floatingMenuRequested = Signal(QPoint)
    measureDone = Signal(list)
    toolChanged = Signal(str)
    facePicked = Signal(str, int)  # face désignée dans la vue (pièce, indice) : « Face sélectionnée » de l'export 2D

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.ctl = controller
        self.tool = "select"
        self.closed = False
        self._ready = False  # widgets et renderers construits (les premiers redimensionnements arrivent avant)
        self.vtk = _VtkWidget(self)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.vtk, 1)
        lay.addWidget(self._build_bar())

        self.renwin = self.vtk.GetRenderWindow()
        self.renwin.SetNumberOfLayers(3)  # scène, surimpression (Gizmo, cotes, usinage), ViewCube
        self.renwin.SetMultiSamples(gl_support.multisamples(4))
        self.renderer = vtkRenderer()
        self.renderer.SetLayer(0)
        self.renderer.SetUseFXAA(True)
        self.overlay = vtkRenderer()
        self.overlay.SetLayer(1)
        self.overlay.InteractiveOff()
        self.renwin.AddRenderer(self.renderer)
        self.renwin.AddRenderer(self.overlay)
        self.overlay.SetActiveCamera(self.renderer.GetActiveCamera())
        kit = vtkLightKit()
        kit.SetKeyLightIntensity(0.85)
        kit.AddLightsToRenderer(self.renderer)
        self.iren = self.renwin.GetInteractor()
        self.iren.SetInteractorStyle(vtkInteractorStyleUser())
        cam = self.renderer.GetActiveCamera()
        cam.SetParallelProjection(True)

        self.scene = SceneView(self.renderer)
        disp = self.ctl.settings.display
        self.scene.linear = disp.linear_deflection
        self.scene.angular = disp.angular_deflection
        self.scene.mode = disp.display_mode if disp.display_mode in DISPLAY_MODES else "shaded_edges"
        self.scene.show_keepout = disp.show_keepout
        apply_background(self.renderer, disp.background)

        self.gizmo = Gizmo(self.overlay)

        # marqueur de connecteur
        self.marker = vtkActor()
        self.marker_mapper = vtkPolyDataMapper()
        self.marker.SetMapper(self.marker_mapper)
        self.marker.GetProperty().SetLineWidth(3.0)
        self.marker.GetProperty().LightingOff()
        self.marker.SetVisibility(False)
        self.overlay.AddActor(self.marker)
        # référence retenue au premier clic (aimant, alignements)
        self.first_marker = vtkActor()
        self.first_mapper = vtkPolyDataMapper()
        self.first_marker.SetMapper(self.first_mapper)
        self.first_marker.GetProperty().SetLineWidth(4.0)
        self.first_marker.GetProperty().SetColor(0.10, 0.62, 0.28)
        self.first_marker.GetProperty().LightingOff()
        self.first_marker.SetVisibility(False)
        self.overlay.AddActor(self.first_marker)
        # cotes aux bords
        self.dim_actor = vtkActor()
        self.dim_mapper = vtkPolyDataMapper()
        self.dim_actor.SetMapper(self.dim_mapper)
        self.dim_actor.GetProperty().SetColor(0.05, 0.35, 0.85)
        self.dim_actor.GetProperty().SetLineWidth(2.0)
        self.dim_actor.GetProperty().LightingOff()
        self.dim_actor.SetVisibility(False)
        self.overlay.AddActor(self.dim_actor)
        self.dim_items: list[dict] = []
        # mesure
        self.measure_actor = vtkActor()
        self.measure_mapper = vtkPolyDataMapper()
        self.measure_actor.SetMapper(self.measure_mapper)
        self.measure_actor.GetProperty().SetColor(0.85, 0.10, 0.55)
        self.measure_actor.GetProperty().SetLineWidth(2.5)
        self.measure_actor.GetProperty().LightingOff()
        self.measure_actor.SetVisibility(False)
        self.overlay.AddActor(self.measure_actor)
        self.measure_text = vtkTextActor()  # « d = 25.00 mm » au milieu du segment mesuré
        tp = self.measure_text.GetTextProperty()
        tp.SetFontSize(15)
        tp.SetBold(True)
        tp.SetColor(1.0, 1.0, 1.0)
        tp.SetBackgroundColor(0.72, 0.08, 0.47)
        tp.SetBackgroundOpacity(0.92)
        tp.SetJustificationToCentered()
        tp.SetVerticalJustificationToCentered()
        self.measure_text.SetVisibility(False)
        self.overlay.AddActor2D(self.measure_text)
        self.measure_mid: tf.Vec | None = None
        self.measure_axes: list[vtkActor] = []  # projections ΔX / ΔY / ΔZ, couleurs des axes (rouge, vert, bleu)
        for k in range(3):
            a = vtkActor()
            m = vtkPolyDataMapper()
            m.SetInputData(lines_polydata([((0.0, 0.0, 0.0), (0.0, 0.0, 0.0))]))
            a.SetMapper(m)
            p = a.GetProperty()
            p.SetColor(*AXIS_COLORS[k])
            p.SetLineWidth(1.6)
            p.SetOpacity(0.85)
            p.LightingOff()
            a.SetVisibility(False)
            self.overlay.AddActor(a)
            self.measure_axes.append(a)
        # ΔX / ΔY / ΔZ écrits au milieu de leur projection, dans la couleur du trait (rouge, vert, bleu)
        self.measure_deltas: list[vtkTextActor] = []
        self.measure_delta_mids: list[tf.Vec | None] = [None, None, None]
        for k in range(3):
            t = vtkTextActor()
            tp = t.GetTextProperty()
            tp.SetFontSize(14)
            tp.SetBold(True)
            tp.SetColor(*AXIS_COLORS[k])
            tp.SetBackgroundColor(1.0, 1.0, 1.0)
            tp.SetBackgroundOpacity(0.85)
            tp.SetJustificationToCentered()
            tp.SetVerticalJustificationToCentered()
            t.SetVisibility(False)
            self.overlay.AddActor2D(t)
            self.measure_deltas.append(t)

        self._init_widgets()

        # états d'interaction
        self.press = None
        self._face_pick = False  # « Autre paroi… » : le prochain clic désigne la paroi de référence du centrage
        self.drag = None
        self.nav = CameraNavigator(self.renderer, self._ratio, lambda: self.ctl.settings.display.mouse_preset)
        self.mate_first = None
        self.measure_first = None
        self.align_first: dict | None = None
        self.align_last = None  # dernier alignement exécuté, modifiable depuis la mini-barre
        self._replacing = False
        self.hud_node: str | None = None
        self.last_face: tuple[str, int] | None = None
        self.explode_factor = 0.0
        self._hover_pos = None
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(25)
        self._hover_timer.timeout.connect(self._do_hover)
        self._frame_timer = self._timer(0, self._frame)
        self._settle_timer = self._timer(SETTLE_MS, self._settle)
        self._detail_timer = self._timer(30, self._build_details)
        self._frame_start = 0.0
        self._still_wanted = False
        self._drag_pos: tuple[float, float] | None = None  # position du pointeur à appliquer à la prochaine image
        self._build_hud()
        self._build_editors()
        self.machining = MachiningMode(self)
        self.slider = SnapSlide(self)
        self._op_selected: tuple[str, str] | None = None  # usinage désigné dans l'arborescence
        self._hand = False  # curseur « main » : cote ou arête de référence sous le pointeur
        self.machining.changed.connect(self._sync_machining_hud)
        self.ctl.opSelected.connect(self._on_op_selected)
        self.ctl.bodySelected.connect(self._on_body_selected)
        self._ready = True

        self.ctl.documentChanged.connect(lambda _p: self.on_document_changed())
        self.ctl.documentReset.connect(lambda: self.on_document_changed(fit=True))
        self.ctl.selectionChanged.connect(self._on_selection)
        self.ctl.settingsChanged.connect(self.apply_settings)
        self._initialized = False

    def _timer(self, ms: int, slot) -> QTimer:
        t = QTimer(self)
        t.setSingleShot(True)
        t.setInterval(ms)
        t.timeout.connect(slot)
        return t

    # ================================================================ construction
    def _init_widgets(self) -> None:
        axes = vtkAxesActor()
        axes.SetShaftTypeToCylinder()
        axes.SetTotalLength(1.0, 1.0, 1.0)
        self.axes_widget = vtkOrientationMarkerWidget()
        self.axes_widget.SetOrientationMarker(axes)
        self.axes_widget.SetInteractor(self.iren)
        self.axes_widget.SetViewport(0.0, 0.0, 0.10, 0.14)  # discret : l'orientation se lit sur le ViewCube
        self.axes_widget.SetEnabled(1)
        self.axes_widget.InteractiveOff()
        self.cube = ViewCube(self.renwin, 2)
        self.cube.sync(self.renderer.GetActiveCamera())

    def _build_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("viewBar")
        h = QHBoxLayout(bar)
        h.setContentsMargins(6, 3, 6, 3)
        h.setSpacing(6)
        self.mode_combo = QComboBox()
        for k, v in DISPLAY_MODES.items():
            self.mode_combo.addItem(v, k)
        self.mode_combo.setToolTip("Mode d'affichage (X : Rayons X)")
        self.mode_combo.currentIndexChanged.connect(lambda _i: self.set_mode(self.mode_combo.currentData()))
        h.addWidget(self.mode_combo)
        self.keepout_check = QCheckBox("Keep-Out")
        self.keepout_check.setToolTip("Afficher les zones d'encombrement des composants")
        self.keepout_check.toggled.connect(self._toggle_keepout)
        h.addWidget(self.keepout_check)
        h.addWidget(_vsep())
        self.section_check = QCheckBox("Coupe")
        self.section_check.setToolTip("Plan de coupe dynamique")
        self.section_axis = QComboBox()
        self.section_axis.addItems(["X", "Y", "Z"])
        self.section_slider = QSlider(Qt.Horizontal)
        self.section_slider.setRange(0, 1000)
        self.section_slider.setValue(500)
        self.section_slider.setMinimumWidth(70)
        self.section_slider.setMaximumWidth(150)
        self.section_flip = QToolButton()
        self.section_flip.setIcon(icon("flip"))
        self.section_flip.setCheckable(True)
        self.section_flip.setToolTip("Inverser le côté conservé")
        self.section_value = QLabel("")
        self.section_value.setMinimumWidth(70)
        for w in (self.section_check, self.section_axis, self.section_slider, self.section_flip, self.section_value):
            h.addWidget(w)
        self.section_controls = (self.section_axis, self.section_slider, self.section_flip, self.section_value)
        for w in self.section_controls:  # affichés à la demande : la fenêtre tient ainsi sur un écran de portable
            w.setVisible(False)
            self.section_check.toggled.connect(w.setVisible)
        self.section_check.toggled.connect(self._update_section)
        self.section_axis.currentIndexChanged.connect(self._update_section)
        self.section_slider.valueChanged.connect(self._update_section)
        self.section_flip.toggled.connect(self._update_section)
        h.addWidget(_vsep())
        h.addWidget(QLabel("Vue éclatée"))
        self.explode_slider = QSlider(Qt.Horizontal)
        self.explode_slider.setRange(0, 100)
        self.explode_slider.setMinimumWidth(60)
        self.explode_slider.setMaximumWidth(140)
        self.explode_slider.setToolTip("Écarte temporairement les pièces selon leurs normales de montage")
        self.explode_slider.valueChanged.connect(self._update_explode)
        h.addWidget(self.explode_slider)
        btn = QToolButton()
        btn.setText("Assembler")
        btn.setToolTip("Revenir en position assemblée")
        btn.clicked.connect(lambda: self.explode_slider.setValue(0))
        h.addWidget(btn)
        self.tool_label = QLabel("")
        self.tool_label.setObjectName("hint")
        self.tool_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.tool_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)  # ne doit jamais élargir la fenêtre
        h.addWidget(self.tool_label, 1)
        return bar

    def _build_hud(self) -> None:
        h = self.hud = ToolHud(self)
        h.exitRequested.connect(self.exit_tool)
        h.mateFlip.connect(self.hud_flip)
        h.mateRotate.connect(self.hud_rotate)
        h.mateOffset.connect(self.hud_set_offset)
        h.mateDetach.connect(self.hud_detach)
        h.moveApplied.connect(self.apply_move)
        h.rotationToggled.connect(self.set_gizmo_rotation)
        h.quarterTurn.connect(lambda deg: self.ctl.quarter_turn(deg))
        h.holeOptions.connect(self._replay_alignment)
        h.edgeOptions.connect(self._replay_alignment)
        h.shapeChosen.connect(self._choose_shape)
        h.measureFrom.connect(lambda border: self.machining.measure_from(border))
        h.machiningApply.connect(lambda: self.machining.apply())
        # valeur du déplacement sous le pointeur : dessinée par VTK, un widget natif déplacé à chaque image coûte 4 ms
        self.drag_text = vtkTextActor()
        tp = self.drag_text.GetTextProperty()
        tp.SetFontSize(int(14 * self._ratio()))
        tp.SetBold(True)
        tp.SetColor(1.0, 1.0, 1.0)
        tp.SetBackgroundColor(0.12, 0.16, 0.22)
        tp.SetBackgroundOpacity(0.92)
        self.drag_text.SetVisibility(False)
        self.overlay.AddActor2D(self.drag_text)

    def _build_editors(self) -> None:
        self.dim_edit = _DimEdit(self)
        self.dim_edit.setAttribute(Qt.WA_NativeWindow)
        self.dim_edit.setFixedWidth(90)
        self.dim_edit.setAlignment(Qt.AlignCenter)
        self.dim_edit.setStyleSheet("border:2px solid #1a56db;border-radius:4px;font-weight:600;background:white;")
        self.dim_edit.hide()
        self.dim_edit.returnPressed.connect(self._commit_dim_edit)
        self.dim_edit.editingFinished.connect(self._cancel_dim_edit)  # après Entrée il n'y a plus rien à annuler
        self.dim_edit.cancelled.connect(lambda: (self._cancel_dim_edit(), self.vtk.setFocus()))
        self.dim_edit.textEdited.connect(self._preview_dim_edit)
        self._dim_edit_item: dict | None = None  # cote d'une pièce posée, ou {"edge": …} pour l'usinage en cours

    # ================================================================ outils
    @property
    def doc(self):
        return self.ctl.document

    @crashlog.guarded("Changement d'outil")
    def set_tool(self, tool: str) -> None:
        """Active un outil ; tout état transitoire du précédent (glissement, premier clic, usinage) est abandonné."""
        if tool not in TOOL_HINTS:
            tool = "select"
        if self.drag is not None:
            self._finish_drag(cancel=True)
        self.press = None
        self.nav.reset()
        self._cancel_dim_edit()
        self._clear_first_click()
        self.align_last = None
        self.hud_node = None
        self._face_pick = False
        self.tool = tool
        self.machining.stop()
        if tool != "measure":
            self._show_measure([], None, None)
        self.tool_label.setText(TOOL_HINTS[tool] if tool == "select" else "")  # sinon la consigne est dans la mini-barre
        self.ctl.status("", 0)
        self._hand = False
        self.vtk.setCursor(Qt.ArrowCursor if tool in GIZMO_TOOLS else Qt.CrossCursor)
        if tool in GIZMO_TOOLS and self._op_selected is not None:  # fin d'une modification : les cotes restent affichées
            self.machining.peek(*self._op_selected)
        if tool == "select":
            self.hud.hide()
        else:
            self.hud.reset_options()
            self.hud.set_rotation(bool(self.ctl.settings.assembly.gizmo_rotation))
            self.hud.set_measure("", "")
            self.hud.present(tool, TOOL_HINTS[tool], options=tool in ("move", "drill", "measure"))
        self._update_gizmo()
        self._update_dims()
        self.toolChanged.emit(tool)
        if tool == "move" and not self.ctl.selection:
            self.hud.set_hint("Cliquez la pièce ou le groupe à déplacer")
        if tool == "drill":
            self._machine_selected_face()
        self.request_render()

    def exit_tool(self) -> None:
        """Flèche « Quitter » et Échap : retour à la sélection standard."""
        if self._face_pick:
            self._end_face_pick()
        self.hide_hud()
        if self.tool != "select":
            self.set_tool("select")
        self.vtk.setFocus()

    def _clear_first_click(self) -> None:
        self.mate_first = None
        self.align_first = None
        self.measure_first = None
        self.marker.SetVisibility(False)
        self.first_marker.SetVisibility(False)

    # ================================================================ rafraîchissement
    def ensure_initialized(self) -> None:
        if not self._initialized:
            gl_support.begin_gl_init()  # témoin : un plantage natif du pilote déclenchera un repli au prochain lancement
            self.vtk.Initialize()
            self.vtk.Start()
            self._initialized = True
            self.renwin.Render()
            gl_support.end_gl_init()

    @property
    def refining(self) -> bool:
        """Image intermédiaire à l'écran, définitive à venir."""
        return self._ready and (self._in_gesture() or self._settle_timer.isActive())

    def _in_gesture(self) -> bool:
        return self.drag is not None or self.nav.engaged

    def request_render(self, moving: bool = False) -> None:
        """Redessine à la prochaine image (60 par seconde au plus) : dix changements d'affilée ne font qu'un rendu.

        ``moving`` : image intermédiaire (navigation, glissement, survol) ; la finesse définitive revient à l'arrêt.
        """
        if self.closed or not self._ready:
            return
        self._still_wanted = self._still_wanted or not moving
        if not self._frame_timer.isActive():
            elapsed = (time.perf_counter() - self._frame_start) * 1000.0
            self._frame_timer.start(max(0, int(FRAME_MS - elapsed)))

    def render(self) -> None:
        """Redessine tout de suite, en pleine finesse."""
        self._draw(False)

    def flush_render(self) -> None:
        """Dessine sans attendre l'image demandée, s'il y en a une : ce qui est testé au clic est ce qui est affiché."""
        if self._frame_timer.isActive():
            self._frame()

    def _frame(self) -> None:
        self._draw(self._in_gesture() or not self._still_wanted)

    def _settle(self) -> None:
        if self._in_gesture():
            self._settle_timer.start()  # bouton encore enfoncé : rien de lourd avant le relâchement
        else:
            self.request_render()

    @crashlog.guarded("Niveaux de détail")
    def _build_details(self) -> None:
        """Prépare les maillages allégés quand l'utilisateur ne fait rien, par tranches de quelques centièmes de seconde."""
        if self.closed:
            return
        if self._in_gesture() or self._frame_timer.isActive():
            self._detail_timer.start(60)
        elif self.scene.build_details():
            self._detail_timer.start(0)

    @crashlog.guarded("Rendu 3D")
    def _draw(self, moving: bool) -> None:
        self._frame_timer.stop()
        self._still_wanted = False
        if self.closed:
            return
        self._frame_start = time.perf_counter()
        self._apply_drag_pos()
        self._layout_overlays()
        self.gizmo.update_scale(self.renderer)
        self._update_dim_labels()
        coarse = self.scene.prepare(moving)
        frame_depth(self.renderer, self.overlay)
        start = time.perf_counter()
        self.renwin.Render()
        if moving:
            self.scene.frame_took((time.perf_counter() - start) * 1000.0)
        if coarse:
            self._settle_timer.start()
        else:
            self._settle_timer.stop()

    def _layout_overlays(self) -> None:
        w, h = self.renwin.GetSize()
        self.cube.layout(w, h, self._ratio())
        self.cube.sync(self.renderer.GetActiveCamera())

    def on_resize(self) -> None:
        if not self._ready or self.closed:
            return
        self._layout_overlays()
        self.hud.place()

    def on_document_changed(self, fit: bool = False) -> None:
        """Un changement du modèle invalide tout ce qui désigne l'ancienne géométrie (clics en attente, survol)."""
        if self.drag is not None:
            if self.drag.get("slide"):
                self.slider.abort()
            self.drag = None
            self.gizmo.active = None
            self.drag_text.SetVisibility(False)
        self.press = None
        pending = self.mate_first or self.align_first or self.measure_first
        self._clear_first_click()
        self.dim_edit.hide()
        self._dim_edit_item = None
        if self.last_face is not None and self.last_face[0] not in self.doc.assembly.nodes:
            self.last_face = None
        if not self._replacing and self.align_last is not None and self.doc.stack.last_command is not self.align_last:
            self.align_last = None
            if self.tool in ("align_hole", "align_edge"):
                self.hud.present(self.tool, TOOL_HINTS[self.tool], options=False)
        if pending and self.tool in TWO_CLICK_TOOLS:
            self.hud.set_hint("La scène a changé : recommencez au premier clic")
        self.refresh(fit)
        self.machining.on_document_changed()

    @crashlog.guarded("Affichage de la scène")
    def refresh(self, fit: bool = False) -> None:
        if self.closed:
            return
        try:
            self.scene.sync(self.doc)
        except Exception as exc:  # géométrie défaillante : les autres pièces restent affichées
            crashlog.log_exception("Affichage de la scène", exc)
        self._highlight_selection()
        if self.explode_factor > 0:
            self.scene.set_offsets(self.doc, explosion_offsets(self.doc, self.explode_factor))
        self._apply_section()
        self._detail_timer.start()
        self._update_gizmo()
        self._update_dims()
        if self.hud_node and self._hud_rel() is None:
            self.hide_hud()
        if fit:
            self.fit()
        else:
            self.request_render()

    def _highlight_selection(self) -> None:
        """Pendant l'usinage, la pièce garde sa couleur : l'empreinte et ses cotes restent lisibles."""
        machining = (self.tool == "drill" and self.machining.active) or self.machining.peeked is not None
        self.scene.set_selection([] if machining else self._block_parts(self.ctl.selection))

    def _block_parts(self, ids) -> list[str]:
        """Pièces affichées d'une sélection : un groupe est mis en évidence en entier."""
        asm = self.doc.assembly
        return [p.id for i in ids if i in asm.nodes for p in asm.parts_under(i)]

    def _target(self, part_id: str) -> str:
        """Nœud désigné par un clic sur une pièce ; l'outil Déplacer prend toujours le groupe entier."""
        return self.doc.assembly.rigid_root(part_id) if self.tool in ("move", *TWO_CLICK_TOOLS) else self.ctl.pick_target(part_id)

    def apply_settings(self) -> None:
        d = self.ctl.settings.display
        apply_background(self.renderer, d.background)
        if (d.linear_deflection, d.angular_deflection) != (self.scene.linear, self.scene.angular):
            self.scene.set_tessellation(d.linear_deflection, d.angular_deflection)
        self.refresh()

    @crashlog.guarded("Cotes de l'usinage sélectionné")
    def _on_op_selected(self, part_id: str, op_id: str) -> None:
        """Usinage choisi dans l'arborescence : ses cotes X et Y s'affichent et restent modifiables."""
        if self.closed:
            return
        self._op_selected = (part_id, op_id) if op_id else None
        if self.tool in GIZMO_TOOLS:
            self._cancel_dim_edit()
            self.machining.peek(part_id, op_id)
            self._update_gizmo()
            self._update_dims()
            self.request_render()

    def _linked_component(self) -> str | None:
        """Une empreinte associative suit son composant : ce sont les cotes de celui-ci qui la positionnent."""
        if self._op_selected is None or self._op_selected[0] not in self.doc.assembly.nodes:
            return None
        op = next((o for o in self.doc.assembly.part(self._op_selected[0]).ops if o.id == self._op_selected[1]), None)
        return op.linked_instance if op is not None and op.linked_instance in self.doc.assembly.nodes else None

    @crashlog.guarded("Sous-élément sélectionné")
    def _on_body_selected(self, part_id: str, body_id: str) -> None:
        """Sous-corps choisi dans l'arborescence : lui seul est mis en évidence dans la pièce."""
        if self.closed:
            return
        asm = self.doc.assembly
        known = body_id and part_id in asm.nodes
        self.scene.set_focus(part_id if known else None, self.doc.provider.body_faces(asm.part(part_id), body_id) if known else ())
        self._update_gizmo()
        self.request_render()

    @crashlog.guarded("Sélection")
    def _on_selection(self, ids: list) -> None:
        if self.closed:
            return
        self._op_selected = None
        self.scene.set_focus(None)
        self.machining.unpeek()
        self._highlight_selection()
        self._update_gizmo()
        self._update_dims()
        if self.tool == "move":
            names = [self.doc.assembly.node(i).name for i in ids if i in self.doc.assembly.nodes]
            self.hud.set_hint(f"Bloc déplacé : {', '.join(names[:3])}{'…' if len(names) > 3 else ''} — {TOOL_HINTS['move']}" if names
                              else "Cliquez la pièce ou le groupe à déplacer")
            self.hud.place()
        self.request_render()

    # ================================================================ caméra
    @crashlog.guarded("Vue standard")
    def view(self, name: str) -> None:
        d, up, label, _k = STANDARD_VIEWS[name]
        set_view(self.renderer.GetActiveCamera(), d, up, self.scene.visible_bounds())
        self.ctl.status(f"Vue : {label}", 1500)
        self.request_render()

    def apply_cube_hit(self, hit) -> None:
        """Clic sur le ViewCube : face, arête, coin, flèche de rotation à 90° ou bouton « maison »."""
        kind, value = hit
        cam = self.renderer.GetActiveCamera()
        if kind == "cube":
            d, up = view_for(value)
            set_view(cam, d, up, self.scene.visible_bounds())
            self.ctl.status(describe(hit), 1500)
        elif value == "home":
            self.view("iso")
            return
        else:  # rotation autour du point visé, sans changer le zoom
            focal, distance = cam.GetFocalPoint(), cam.GetDistance()
            d, up = rotated_view(tf.sub(cam.GetPosition(), focal), cam.GetViewUp(), value)
            cam.SetPosition(*tf.add(focal, tf.scale(d, distance)))
            cam.SetViewUp(*up)
            cam.OrthogonalizeViewUp()
        self.request_render()

    @crashlog.guarded("Cadrage de la vue")
    def fit(self, *_) -> None:
        cam = self.renderer.GetActiveCamera()
        b = self.scene.visible_bounds()
        if b is None:
            set_view(cam, STANDARD_VIEWS["iso"][0], (0, 0, 1), (-50, 50, -50, 50, -10, 10))
        else:
            d = tf.normalize(tf.sub(cam.GetPosition(), cam.GetFocalPoint()))
            if self.renderer.GetActiveCamera().GetDistance() < 1e-6:
                d = STANDARD_VIEWS["iso"][0]
            set_view(cam, d, cam.GetViewUp(), b)
        self.request_render()

    def view_normal_to(self, normal_world: tf.Vec, xdir_world: tf.Vec, bounds=None) -> None:
        up = tf.cross(normal_world, xdir_world)
        set_view(self.renderer.GetActiveCamera(), normal_world, up, bounds or self.scene.visible_bounds())
        self.request_render()

    def camera_state(self) -> dict:
        cam = self.renderer.GetActiveCamera()
        w, h = self.renderer.GetSize()
        return {"position": cam.GetPosition(), "focal": cam.GetFocalPoint(), "up": cam.GetViewUp(),
                "parallel": bool(cam.GetParallelProjection()), "scale": cam.GetParallelScale(), "angle": cam.GetViewAngle(),
                "aspect": (w / h) if w > 0 and h > 0 else None}  # proportions de la vue : une image d'autres proportions n'est pas coupée

    # ================================================================ conversions
    def _ratio(self) -> float:
        return float(self.vtk.devicePixelRatioF() or 1.0)

    def _display(self, pos) -> tuple[float, float]:
        r = self._ratio()
        return pos.x() * r, (self.vtk.height() - pos.y() - 1) * r

    def _qt_point(self, display_xy) -> QPoint:
        r = self._ratio()
        return QPoint(int(display_xy[0] / r), int(self.vtk.height() - 1 - display_xy[1] / r))

    # ================================================================ sélection 3D
    def pick(self, pos, ghosts: bool = False) -> dict | None:
        """Pièce et face sous le pointeur. Une pièce estompée (usinage) ne gêne pas le clic, sauf si ``ghosts``."""
        hit = self.scene.pick(*view_segment(self.renderer, *self._display(pos)), ghosts)
        return hit if hit is not None and hit["part_id"] in self.doc.assembly.nodes else None

    def _face_info(self, hit):
        """Description de la face touchée ; ``None`` sur le vide ou si la géométrie a changé entre-temps."""
        if hit is None or hit["face"] < 0 or hit["part_id"] not in self.doc.assembly.nodes:
            return None
        infos = self.doc.provider.topology(self.doc.assembly.part(hit["part_id"])).face_infos()
        return infos[hit["face"]] if hit["face"] < len(infos) else None

    def _magnet_radius(self, hit) -> float:
        return self.ctl.settings.assembly.magnet_radius_px * world_per_pixel(self.renderer, hit["world"]) * self._ratio()

    def _reference_at(self, hit) -> Reference | None:
        """Axe (trou sur trou) ou plan (bord sur bord) désigné sous le pointeur, dans le repère de la pièce."""
        if self._face_info(hit) is None:
            return None
        topo = self.doc.provider.topology(self.doc.assembly.part(hit["part_id"]))
        fn = axis_reference if self.tool == "align_hole" else plane_reference
        return fn(topo, hit["face"], hit["local"], self._magnet_radius(hit))

    def _connector_at(self, hit: dict) -> Connector | None:
        part = self.doc.assembly.part(hit["part_id"])
        prov = self.doc.provider
        topo = prov.topology(part)
        cands = []
        info = self._face_info(hit)
        if info is not None:
            cands += face_connectors(topo, hit["face"])
        cands += anchor_connectors(prov.info(part).anchors)
        c = nearest(cands, hit["local"], self._magnet_radius(hit))
        if c is not None:
            return c
        if info is not None:
            if info.kind == "plane":
                return Connector("point", hit["local"], info.normal, info.xdir or tf.any_perpendicular(info.normal), "Point", hit["face"])
            fc = [c for c in face_connectors(topo, hit["face"])]
            if fc:
                return nearest(fc, hit["local"])
        return None

    # ================================================================ événements souris
    def on_press(self, ev) -> None:
        """Les gestes de caméra passent en premier : ni sélection 3D, ni minuteur, ni seuil avant le premier mouvement."""
        if self.drag is not None:
            return  # second bouton pendant un glissement du Gizmo : le geste en cours continue
        pos, button, buttons, mods = ev.position(), ev.button(), ev.buttons() | ev.button(), ev.modifiers()
        self._hover_timer.stop()
        if button != Qt.LeftButton or self.nav.engaged or buttons != button:
            if self.nav.press(buttons, pos, mods):
                self.press = None if self.nav.chord else {"pos": pos, "button": button, "mods": mods, "moved": False}
                self.vtk.setFocus()
                return
        if self.press is not None and buttons != button:
            return  # un seul clic à la fois
        self.vtk.setFocus()
        self.press = {"pos": pos, "button": button, "mods": mods, "moved": False}
        if button != Qt.LeftButton:
            return
        x, y = self._display(pos)
        cube = self.cube.hit(x, y)
        if cube is not None:
            self.press["cube"] = cube
            return
        if self._face_pick:
            return  # un simple clic : ni Gizmo, ni glissement, ni cote
        self.flush_render()
        if self.machining.shown is not None:  # cotes et arêtes de l'usinage : au-dessus de tout le reste
            edge = self.machining.label_at(x, y)
            reference = None if edge is not None else self.machining.edge_at(x, y)
            if edge is not None or reference is not None:
                self.press["edge" if edge is not None else "reference"] = edge or reference
                return
        if self.tool in GIZMO_TOOLS:
            item = self._dim_item_at(x, y)
            if item is not None:
                self.press["dim"] = item
                return
        if self.tool in GIZMO_TOOLS:
            handle = self.gizmo.hit(self.overlay, x, y)  # poignée visible du Gizmo : déplacement libre et précis
            if handle is not None:
                self._start_drag(handle, x, y)
                return
            if self.slider.enabled() and self.machining.peeked is None and self.explode_factor <= 0:
                slide = self.slider.candidate(self.pick(pos))
                if slide is not None:
                    self.press["slide"] = slide  # glissement guidé dès que le pointeur bouge ; un clic reste un clic
                    return
        elif self.tool == "drill" and self.machining.active:
            if self.machining.footprint_contains(x, y):
                self.press["footprint"] = True  # empreinte déjà posée : on peut la faire glisser
                return
        if self.ctl.settings.display.mouse_preset == "classic" and self.pick(pos) is None:
            self.nav.press(buttons, pos, mods, background=True)

    def on_move(self, ev) -> None:
        pos, buttons = ev.position(), ev.buttons()
        if buttons == Qt.NoButton and (self.drag is not None or self.press is not None or self.nav.engaged):
            self._release_lost()  # bouton relâché hors de la fenêtre (menu, boîte de dialogue)
        if self.drag is not None:
            self._drag_pos = self._display(pos)  # appliqué une seule fois par image, quelle que soit la souris
            self.request_render(moving=True)
            return
        if self.nav.engaged:
            if self.nav.move(buttons, pos):
                self.request_render(moving=True)
            return
        if self.press is not None:
            self.press["moved"] = self.press["moved"] or is_drag(self.press["pos"], pos)
            if self.press["moved"] and self.press.get("slide"):
                self._start_slide(self.press, pos)
                return
            if self.press["moved"] and self.press.get("footprint"):
                self.machining.follow(*self._display(pos), free=bool(self._mods() & Qt.AltModifier))
            return
        self._hover_pos = pos
        if not self._hover_timer.isActive():
            self._hover_timer.start()

    def _release_lost(self) -> None:
        if self.drag is not None:
            self._finish_drag()
        self.press = None
        self.nav.reset()

    def on_release(self, ev) -> None:
        if self.drag is not None:
            if ev.button() == Qt.LeftButton:
                self.press = None
                self._finish_drag()
            return
        press = self.press
        if self.nav.engaged:
            result = self.nav.release(ev.buttons(), ev.modifiers())
            if result is None:
                self.press = None
                return
            self.request_render(moving=True)  # programme l'image définitive dès que la main se pose
            if result == "gesture" or press is None:  # orbite ou panoramique : jamais de clic ni de menu
                self.press = None
                return
        elif press is None or ev.button() != press["button"]:
            return
        self.press = None
        if press["moved"]:
            return
        self._click(press)

    def _click(self, press: dict) -> None:
        """Clic bref (≤ 4 px) : seul endroit où la sélection 3D est consultée."""
        pos = press["pos"]
        x, y = self._display(pos)
        if press["button"] == Qt.RightButton:
            if self._face_pick:
                self._end_face_pick()
                self.ctl.status("Choix de la paroi de référence annulé", 3000)
                return
            item = self._dim_item_at(x, y) if self.tool in GIZMO_TOOLS else None
            if item is not None and "node" in item:
                self.dim_context_menu(item, self.vtk.mapToGlobal(pos.toPoint()))
            else:
                self._right_click(pos)
            return
        if press["button"] != Qt.LeftButton or press.get("footprint"):
            return
        if press.get("cube") is not None:
            if self.cube.hit(x, y) == press["cube"]:
                self.apply_cube_hit(press["cube"])
            return
        if self._face_pick:
            self.flush_render()
            self._face_pick_click(self.pick(pos))
            return
        if press.get("dim") is not None:
            self._open_value_editor(press["dim"], pos)
            return
        if press.get("edge") is not None:
            self._open_edge_editor(press["edge"], pos)
            return
        if press.get("reference") is not None:
            self.machining.choose_edge(press["reference"])
            return
        self.flush_render()
        hit = self.pick(pos)
        if self.tool == "mate":
            self._mate_click(hit)
        elif self.tool in ("align_hole", "align_edge"):
            self._align_click(hit)
        elif self.tool == "drill":
            if hit is None and self.machining.active and self.machining.session.op_id is None:
                hit = self.pick(pos, ghosts=True)  # rien sur la pièce en cours : on passe à l'autre pièce cliquée
            self._machining_click(hit, x, y)
        elif self.tool == "measure":
            self._measure_click(hit)
        else:
            add = bool(press["mods"] & (Qt.ShiftModifier | Qt.ControlModifier))
            if hit is None:
                if not add:
                    self.ctl.select([])
                return
            detail = self._op_selected is not None or self.scene.focus is not None
            target = self._target(hit["part_id"])
            body = self._body_at(hit, target) if not add and not detail else None
            if body is not None:
                self.ctl.bodySelected.emit(target, body.id)
            else:
                self.ctl.select([target], add=add, again=detail and not add)
            if hit["face"] >= 0:
                self._pick_face(hit["part_id"], hit["face"])

    def _body_at(self, hit: dict, target: str):
        """Deuxième clic sur une pièce composée déjà sélectionnée : la sous-pièce sous le pointeur (un troisième clic
        revient à la pièce entière). ``None`` pour une pièce simple, un groupe ou un composant figé en bloc."""
        if self.ctl.selection != [target] or target != hit["part_id"] or hit["subpart"] < 0:
            return None
        part = self.doc.assembly.part(target)
        return None if part.block else self.doc.provider.body_of_face(part, hit["face"])

    def _pick_face(self, part_id: str, face: int) -> None:
        self.last_face = (part_id, face)
        self.facePicked.emit(part_id, face)

    def _right_click(self, pos) -> None:
        """Clic droit bref (sans glissement) : quitte l'outil actif, sinon ouvre le menu contextuel."""
        if self.tool != "select":
            self.exit_tool()
            return
        hit = self.pick(pos)
        if hit is not None:
            target = self.ctl.pick_target(hit["part_id"])
            if target not in self.ctl.selection:
                self.ctl.select([target])
        self.contextMenuRequested.emit(self.vtk.mapToGlobal(pos.toPoint()))

    def on_double_click(self, ev) -> None:
        x, y = self._display(ev.position())
        if ev.button() != Qt.LeftButton or self.cube.hit(x, y) is not None:
            self.on_press(ev)  # deux clics rapides sur une flèche du ViewCube = deux rotations
            return
        if self.tool == "drill" and self.machining.active:
            if self.machining.footprint_contains(x, y):
                self.machining.apply()
            return
        hit = self.pick(ev.position())
        info = self._face_info(hit)
        if info is None:
            self.fit()
            return
        if info.kind != "plane":
            return
        part = self.doc.assembly.part(hit["part_id"])
        self._pick_face(part.id, hit["face"])
        m = hit["matrix"]
        n = tf.normalize(tf.apply_vector(m, info.normal))
        x = tf.normalize(tf.apply_vector(m, info.xdir or tf.any_perpendicular(info.normal)))
        b = self.doc.provider.world_bounds(self.doc.assembly, part)
        self.view_normal_to(n, x, (b[0], b[3], b[1], b[4], b[2], b[5]))
        self.ctl.status("Vue perpendiculaire à la face — touche P pour l'usiner", 4000)

    def on_leave(self) -> None:
        """Le pointeur quitte la vue : plus de survol ni de marqueur résiduel."""
        self._hover_timer.stop()
        self._hover_pos = None
        if self.press is not None or self.drag is not None or self.nav.engaged:
            return
        changed = self.cube.set_hover(None) | self.scene.set_hover(None) | self.gizmo.set_hover(None)
        if self.marker.GetVisibility():
            self.marker.SetVisibility(False)
            changed = True
        if changed:
            self.request_render()

    def on_wheel(self, ev) -> None:
        steps = ev.angleDelta().y() / 120.0
        if self.ctl.settings.display.invert_zoom:
            steps = -steps
        x, y = self._display(ev.position())
        self.nav.zoom_at(x, y, 1.18 ** steps)
        self.request_render(moving=True)

    def _hover_machining(self, x: float, y: float) -> bool:
        """Cotes et arêtes de référence cliquables : main sous le pointeur, arête mise en évidence. Vrai si l'une est visée."""
        m = self.machining
        if m.shown is None:
            return False
        label = m.label_at(x, y)
        edge = None if label is not None else m.edge_at(x, y)
        changed = m.set_hover(edge)
        over = label is not None or edge is not None
        if over != self._hand:
            self._hand = over
            self.vtk.setCursor(Qt.PointingHandCursor if over else Qt.ArrowCursor if self.tool in GIZMO_TOOLS else Qt.CrossCursor)
        if over:
            self.vtk.setToolTip("Cliquez pour saisir la cote (mm)" if label is not None
                                else f"Mesurer depuis l'arête : {EDGE_NAMES[edge].lower()}")
        elif changed:
            self.request_render()
        return over

    @crashlog.guarded("Survol de la vue 3D")
    def _do_hover(self) -> None:
        pos = self._hover_pos
        if pos is None or self.press is not None or self.drag is not None or self.nav.engaged or self.closed:
            return
        x, y = self._display(pos)
        cube = self.cube.hit(x, y)
        changed = self.cube.set_hover(cube)
        self.vtk.setToolTip(describe(cube))
        if cube is not None:
            changed |= self.scene.set_hover(None)
            if changed:
                self.request_render()
            return
        if self._hover_machining(x, y):
            changed |= self.scene.set_hover(None)
            self.request_render()
            return
        if self.tool == "drill" and self.machining.active:
            changed |= self.scene.set_hover(None)
            if not self.machining.session.placed and self.machining.follow(x, y, free=bool(self._mods() & Qt.AltModifier)):
                return  # l'aperçu vient d'être redessiné
            if changed:
                self.request_render()
            return
        if self.gizmo.visible:
            changed |= self.gizmo.set_hover(self.gizmo.hit(self.overlay, x, y))
        hit = self.pick(pos)
        if hit is None:
            changed |= self.scene.set_hover(None)
        elif self.tool in ("drill", "measure"):
            changed |= self.scene.set_hover([hit["part_id"]])
        else:
            changed |= self.scene.set_hover(self._block_parts([self._target(hit["part_id"])]))
        if self.tool not in GIZMO_TOOLS:
            self._update_marker(hit)
            changed = True
        if changed:
            self.request_render(moving=True)

    # ================================================================ glisser-déposer depuis la bibliothèque
    def on_drop(self, uid: str, pos) -> None:
        """Dépose un composant : Snap & Slide le pose sur son guide (rail DIN, baie, paroi, contre ses voisins) ; sinon,
        s'il tombe sur une face plane, il y est aimanté directement (cotes aux bords)."""
        if self.slider.drop(uid, pos):
            return
        hit = self.pick(pos)
        new_id = self.ctl.insert_library(uid)
        if new_id is None or hit is None or hit["face"] < 0:
            return
        part = self.doc.assembly.part(hit["part_id"])
        info = self._face_info(hit)
        if info is None or info.kind != "plane":
            return
        pinfo = self.doc.provider.info(self.doc.assembly.part(new_id))
        anchor = next((a for a in pinfo.anchors if a.kind == "mount"), None)
        if anchor is None:
            b = self.doc.provider.local_bounds(self.doc.assembly.part(new_id))
            frame = (((b[0] + b[3]) / 2, (b[1] + b[4]) / 2, b[2]), (0.0, 0.0, -1.0), (1.0, 0.0, 0.0))
        else:
            frame = (anchor.origin, anchor.normal, anchor.xdir)
        x = info.xdir or tf.any_perpendicular(info.normal)
        cmd = C.MateNodes(new_id, frame, part.id, (tuple(hit["local"]), info.normal, x),
                          support=(info.center, info.normal, x, info.uv_bounds), dim_mode=self.ctl.settings.assembly.edge_dim_mode)
        if self.ctl.run(cmd):
            self.ctl.select([new_id])
            self.show_hud(new_id)

    # ================================================================ marqueur de connecteur
    def _update_marker(self, hit) -> None:
        if hit is None:
            self.marker.SetVisibility(False)
            return
        if self.tool == "measure":
            self._measure_marker(hit)
            return
        if self.tool in ("align_hole", "align_edge"):
            ref = self._reference_at(hit)
            self.marker.SetVisibility(ref is not None)
            if ref is not None:
                self.marker_mapper.SetInputData(lines_polydata(self._reference_segments(ref, hit["matrix"])))
                self.marker.GetProperty().SetColor(*((1.0, 0.55, 0.0) if self.align_first is None else (0.1, 0.75, 0.3)))
                self.tool_label.setText(ref.label)
            return
        if self.tool == "mate":
            c = self._connector_at(hit)
        else:
            info = self._face_info(hit)
            if info is None or (self.tool == "drill" and info.kind != "plane"):
                self.marker.SetVisibility(False)
                return
            normal = info.normal or (0.0, 0.0, 1.0)
            c = Connector("point", hit["local"], normal, info.xdir or tf.any_perpendicular(normal), "Point")
        if c is None:
            self.marker.SetVisibility(False)
            return
        m = hit["matrix"]
        o = tf.apply_point(m, c.origin)
        n = tf.normalize(tf.apply_vector(m, c.normal))
        x = tf.normalize(tf.apply_vector(m, c.xdir))
        y = tf.cross(n, x)
        r = 9.0 * world_per_pixel(self.renderer, o) * self._ratio()
        segs = []
        pts = [tf.add(o, tf.add(tf.scale(x, r * math.cos(t)), tf.scale(y, r * math.sin(t)))) for t in [2 * math.pi * i / 32 for i in range(32)]]
        segs += [(pts[i], pts[(i + 1) % 32]) for i in range(32)]
        segs.append((o, tf.add(o, tf.scale(n, 3 * r))))
        segs.append((o, tf.add(o, tf.scale(x, 1.6 * r))))
        self.marker_mapper.SetInputData(lines_polydata(segs))
        color = (1.0, 0.55, 0.0) if (self.tool != "mate" or self.mate_first is None) else (0.1, 0.75, 0.3)
        if c.kind in ("anchor",):
            color = (0.85, 0.1, 0.75)
        self.marker.GetProperty().SetColor(*color)
        self.marker.SetVisibility(True)
        label = {"anchor": "Point d'ancrage", "face_center": "Centre de face", "hole_center": "Centre de perçage", "circle_center": "Centre de cercle",
                 "edge_mid": "Milieu d'arête", "vertex": "Sommet", "axis": "Axe", "point": "Point"}.get(c.kind, c.kind)
        self.tool_label.setText(f"{label}{(' : ' + c.label) if c.label and c.kind == 'anchor' else ''}")

    def _reference_segments(self, ref: Reference, m) -> list:
        """Contour à surligner et, pour un axe, sa direction (longueur constante à l'écran)."""
        segs = [(tf.apply_point(m, a), tf.apply_point(m, b)) for a, b in ref.segments]
        o, n = ref.in_frame(m)
        r = 22.0 * world_per_pixel(self.renderer, o) * self._ratio()
        if ref.kind == "axis":
            segs.append((tf.sub(o, tf.scale(n, 2.0 * r)), tf.add(o, tf.scale(n, 2.0 * r))))
        else:
            segs.append((o, tf.add(o, tf.scale(n, r))))
        return segs

    # ================================================================ alignements 2 clics
    def _align_click(self, hit) -> None:
        if hit is None:
            return
        ref = self._reference_at(hit)
        if ref is None:
            self.hud.set_hint("Aucun trou ni cylindre à cet endroit" if self.tool == "align_hole" else "Cliquez un bord droit ou une face plane")
            self.hud.place()
            return
        asm = self.doc.assembly
        part_id = hit["part_id"]
        if self.align_first is None:
            node_id = asm.rigid_root(part_id)  # un groupe bouge d'un bloc, même si on clique une de ses pièces
            to_node = tf.mul(tf.inverse(asm.world(node_id)), asm.world(part_id))
            self.ctl.select([node_id])
            self.align_last = None
            self.align_first = {"node": node_id, "ref": ref.in_frame(to_node)}
            self.first_mapper.SetInputData(lines_polydata(self._reference_segments(ref, hit["matrix"])))
            self.first_marker.SetVisibility(True)
            self.hud.reset_options()
            self.hud.present(self.tool, f"Pièce mobile : {asm.node(node_id).name} ({ref.label.lower()}). Cliquez maintenant la référence", options=False)
            self.request_render()
            return
        node_id = self.align_first["node"]
        if part_id == node_id or part_id in asm.descendants(node_id):
            self.hud.set_hint("Choisissez la référence sur une autre pièce que celle à déplacer")
            self.hud.place()
            return
        make = C.AlignAxes if self.tool == "align_hole" else C.AlignPlanes
        cmd = make(node_id, self.align_first["ref"], part_id, (ref.origin, ref.normal))
        tool = self.tool
        self._clear_first_click()
        changed = self.ctl.run(cmd)
        if not changed and self.doc.stack.last_command is not cmd:
            self.hud.present(tool, f"Déjà aligné, ou alignement impossible. {TOOL_HINTS[tool]}", options=False)
            self.request_render()
            return
        self._alignment_done(cmd, tool)

    def _alignment_done(self, cmd, tool: str) -> None:
        self.align_last = cmd
        name = self.doc.assembly.node(cmd.moving_id).name
        note = " (la pièce a été redressée)" if getattr(cmd, "rotated", False) else ""
        self.hud.present(tool, f"{name} aligné{note}. Ajustez ci-dessus, ou cliquez une autre pièce à aligner")
        self.request_render()

    def _replay_alignment(self) -> None:
        """Option changée dans la mini-barre : l'alignement est rejoué depuis la position d'origine."""
        old = self.align_last
        if old is None:
            return
        if isinstance(old, C.AlignAxes):
            cmd = C.AlignAxes(old.moving_id, old.moving_axis, old.target_id, old.target_axis, invert=self.hud.hole_invert.isChecked(),
                              face_to_face=self.hud.hole_face.isChecked(), offset=self.hud.hole_offset.value())
        else:
            cmd = C.AlignPlanes(old.moving_id, old.moving_plane, old.target_id, old.target_plane, offset=self.hud.edge_offset.value())
        self._replacing = True
        try:
            done = self.ctl.replace_last(old, cmd)
        finally:
            self._replacing = False
        if done:
            self._alignment_done(cmd, self.tool)

    # ================================================================ déplacer / transformer
    def apply_move(self, delta: tuple, axis: int, angle: float) -> None:
        """Saisie directe de la mini-barre : rotation autour du centre du bloc, puis translation."""
        ids = self.doc.assembly.top_level(self.ctl.selection)
        center = self._selection_center()
        if not ids or center is None:
            self.ctl.alert("Déplacer : cliquez d'abord la pièce ou le groupe à déplacer")
            return
        m = tf.mul(tf.translation(*delta), tf.rotation(AXES[axis], angle, center))
        if not tf.is_close(m, tf.identity()):
            self.ctl.run(C.MoveBy(ids, m, label="Déplacer" if abs(angle) < 1e-12 else "Déplacer / pivoter"))

    def nudge(self, key, mods) -> bool:
        """Flèches du clavier : translation d'un pas selon l'axe de la scène le plus proche de la direction écran."""
        ids = self.doc.assembly.top_level(self.ctl.selection)
        if not ids:
            return False
        cam = self.renderer.GetActiveCamera()
        up = tf.normalize(cam.GetViewUp())
        right = tf.normalize(tf.cross(cam.GetDirectionOfProjection(), up))
        wanted = {Qt.Key_Right: right, Qt.Key_Left: tf.scale(right, -1.0), Qt.Key_Up: up, Qt.Key_Down: tf.scale(up, -1.0)}[key]
        k = max(range(3), key=lambda i: abs(wanted[i]))
        step = self.ctl.settings.assembly.translate_step * (0.1 if mods & Qt.ShiftModifier else 1.0)
        self.ctl.run(C.MoveBy(ids, tf.translation(*tf.scale(AXES[k], math.copysign(step, wanted[k])))))
        return True

    # ================================================================ usinage
    def _machine_selected_face(self) -> None:
        """Perçage activé alors qu'une face plane de la pièce sélectionnée vient d'être cliquée : on l'ouvre aussitôt."""
        if self.last_face is None or not any(p.id == self.last_face[0] for p in self.ctl.selected_parts()):
            return
        pid, face = self.last_face
        infos = self.doc.provider.topology(self.doc.assembly.part(pid)).face_infos()
        if face < len(infos) and infos[face].kind == "plane":
            self.machining.start(pid, face)

    def edit_operation(self, part_id: str, op_id: str) -> bool:
        """Rouvre un usinage dans l'atelier ; ``False`` s'il se règle dans l'inspecteur (empreinte de composant)."""
        self.last_face = None
        self.set_tool("drill")
        if self.machining.edit(part_id, op_id):
            return True
        self.set_tool("select")
        return False

    def _machining_click(self, hit, x: float, y: float) -> None:
        m = self.machining
        info = self._face_info(hit)
        if not m.active or (info is not None and info.kind == "plane" and not m.same_face(hit["part_id"], info)
                            and (m.session.op_id is None)):
            if info is None or info.kind != "plane":
                self.ctl.status("L'usinage se fait sur une face plane", 4000)
                return
            m.start(hit["part_id"], hit["face"])
            return
        if m.follow(x, y, free=bool(self._mods() & Qt.AltModifier)):
            m.session.placed = True
            m.update()

    def _choose_shape(self, shape: str) -> None:
        m = self.machining
        m.set_tool_values(shape=shape)
        if shape == "profile" and not (m.session.spec if m.session is not None else m.spec).profile:
            m.open_creator()

    def _sync_machining_hud(self) -> None:
        m = self.machining
        if self.tool != "drill":
            return
        self.hud.sync_machining(m.spec.shape if m.session is None else m.session.spec.shape, m.measured, m.ready)
        self.hud.machining_apply.setText("Appliquer" if m.session is not None and m.session.op_id else "Valider")
        errors = m.errors()
        if m.session is None:
            text = TOOL_HINTS["drill"]
        elif errors:
            text = "Réglage impossible : " + " ; ".join(errors)
        elif not m.session.placed:
            text = f"{m.session.spec.describe()} — cliquez pour poser. Alt : sans accrochage"
        else:
            text = m.session.notice() or "Glissez l'empreinte ou cliquez une cote pour l'ajuster, puis validez (Entrée)"
        if text != self.hud.hint.text() or not self.hud.isVisible():
            self.hud.set_hint(text)
            self.hud.show()
            self.hud.place()

    def _open_edge_editor(self, edge: str, pos=None) -> None:
        p = self.machining._label_points.get(edge)
        if p is not None:
            self._open_value_editor({"edge": edge, "mid": p, "value": self.machining.edge_value(edge),
                                     "state": self.machining.position_state()}, pos)

    # ================================================================ aimant 2 clics
    def _mate_click(self, hit) -> None:
        if hit is None:
            return
        asm = self.doc.assembly
        c = self._connector_at(hit)
        if c is None:
            return
        part_id = hit["part_id"]
        if self.mate_first is None:
            node_id = asm.rigid_root(part_id)
            to_node = tf.mul(tf.inverse(asm.world(node_id)), asm.world(part_id))
            frame = (tf.apply_point(to_node, c.origin), tf.normalize(tf.apply_vector(to_node, c.normal)),
                     tf.normalize(tf.apply_vector(to_node, c.xdir)))
            self.hud_node = None
            self.ctl.select([node_id])
            self.mate_first = {"node": node_id, "frame": frame}
            self.hud.present("mate", f"Pièce mobile : {asm.node(node_id).name}. Cliquez maintenant le connecteur cible", options=False)
            return
        node_id = self.mate_first["node"]
        if part_id == node_id or part_id in asm.descendants(node_id):
            self.ctl.status("Choisissez un connecteur sur une autre pièce", 4000)
            return
        support = None
        face = c.face if c.face is not None and c.face >= 0 else hit["face"]
        info = self._face_info({**hit, "face": face})
        if info is not None and info.kind == "plane" and abs(tf.dot(tf.normalize(info.normal), tf.normalize(c.normal))) > 0.9999:
            support = (info.center, info.normal, info.xdir or tf.any_perpendicular(info.normal), info.uv_bounds)
        cmd = C.MateNodes(node_id, self.mate_first["frame"], part_id, (c.origin, c.normal, c.xdir), support=support,
                          dim_mode=self.ctl.settings.assembly.edge_dim_mode)
        self._clear_first_click()
        if self.ctl.run(cmd):
            self.ctl.select([node_id])
            self.show_hud(node_id)

    def show_hud(self, node_id: str) -> None:
        """Réglages de l'aimant qui vient d'être posé (inverser, pivoter, décaler, libérer)."""
        self.hud_node = node_id
        rel = self._hud_rel()
        self.hud.set_mate_offset(rel.offset if rel is not None else 0.0)
        self.hud.present("mate", "Ajustez la pose, ou cliquez le connecteur d'une autre pièce" if self.tool == "mate" else "",
                         title=f"Aimant : {self.doc.assembly.node(node_id).name}")

    def hide_hud(self) -> None:
        self.hud_node = None
        if self.tool == "select":
            self.hud.hide()
        elif self.tool == "mate":
            self.hud.present("mate", TOOL_HINTS["mate"], options=False)

    def _hud_rel(self):
        if not self.hud_node or self.hud_node not in self.doc.assembly.nodes:
            return None
        return self.doc.assembly.node(self.hud_node).constraint

    def hud_flip(self) -> None:
        rel = self._hud_rel()
        if rel is not None:
            self.ctl.run(C.SetRelation(self.hud_node, {"flip": not rel.flip}, label="Inverser l'aimant"))

    def hud_rotate(self) -> None:
        rel = self._hud_rel()
        if rel is not None:
            self.ctl.run(C.SetRelation(self.hud_node, {"angle": (rel.angle + 90.0) % 360.0}, label="Pivoter 90°"))

    def hud_set_offset(self, value: float) -> None:
        rel = self._hud_rel()
        if rel is not None and abs(rel.offset - value) > 1e-9:
            self.ctl.run(C.SetRelation(self.hud_node, {"offset": float(value)}, label="Décalage d'aimant"))

    def hud_detach(self) -> None:
        if self.hud_node:
            self.ctl.run(C.Detach([self.hud_node]))
        self.hide_hud()

    # ================================================================ mesure
    # ================================================================ pied à coulisse
    def _measure_topology(self, e):
        return self.doc.provider.topology(self.doc.assembly.part(e.part_id))

    def _measure_entity(self, hit):
        """Point remarquable, arête ou face sous le pointeur (:mod:`src.core.caliper`)."""
        if self._face_info(hit) is None:
            return None
        part = self.doc.assembly.part(hit["part_id"])
        return caliper.pick(self.doc.provider.topology(part), hit["face"], hit["local"], self._magnet_radius(hit), hit["matrix"],
                            part.id, part.name)

    def _screen_cross(self, p, px: float = 7.0) -> list:
        """Petit cercle et croix face à la caméra, de taille constante à l'écran."""
        cam = self.renderer.GetActiveCamera()
        n = tf.normalize(cam.GetDirectionOfProjection())
        x = tf.normalize(tf.cross(n, cam.GetViewUp()))
        y = tf.cross(x, n)
        r = px * world_per_pixel(self.renderer, p) * self._ratio()
        pts = [tf.add(p, tf.add(tf.scale(x, r * math.cos(t)), tf.scale(y, r * math.sin(t)))) for t in [2 * math.pi * i / 24 for i in range(24)]]
        segs = [(pts[i], pts[(i + 1) % 24]) for i in range(24)]
        segs += [(tf.sub(p, tf.scale(x, 1.6 * r)), tf.add(p, tf.scale(x, 1.6 * r))), (tf.sub(p, tf.scale(y, 1.6 * r)), tf.add(p, tf.scale(y, 1.6 * r)))]
        return segs

    def _measure_segments(self, e) -> list:
        if e.kind == "edge":
            return caliper.polyline(self._measure_topology(e), e)
        if e.kind == "point":
            return self._screen_cross(e.point)
        return []

    def _measure_marker(self, hit) -> None:
        """Survol : cercle et croix jaunes sur un point accroché, arête surlignée en jaune ; une face n'a que la surbrillance de la pièce."""
        e = self._measure_entity(hit)
        segs = self._measure_segments(e) if e is not None else []
        self.marker.SetVisibility(bool(segs))
        if segs:
            self.marker_mapper.SetInputData(lines_polydata(segs))
            self.marker.GetProperty().SetColor(1.0, 0.82, 0.0)
        self.tool_label.setText(e.describe if e is not None else "")

    def _show_measure(self, segs: list, label: str | None, anchor, axes=(), deltas=()) -> None:
        """Segment mesuré, étiquette principale et projections ΔX / ΔY / ΔZ en rouge, vert et bleu, chacune avec sa valeur
        écrite dans la couleur de son trait."""
        self.measure_actor.SetVisibility(bool(segs))
        if segs:
            self.measure_mapper.SetInputData(lines_polydata(segs))
        texts = dict(deltas) if axes else {}
        for k, actor in enumerate(self.measure_axes):
            mine = [seg for i, seg in axes if i == k]
            actor.SetVisibility(bool(mine))
            if mine:
                actor.GetMapper().SetInputData(lines_polydata(mine))
            shown = bool(mine) and k in texts
            self.measure_deltas[k].SetVisibility(shown)
            self.measure_delta_mids[k] = tf.scale(tf.add(*mine[0]), 0.5) if shown else None
            if shown:
                self.measure_deltas[k].SetInput(f" {texts[k]} ")
        self.measure_mid = anchor
        self.measure_text.SetVisibility(bool(label) and anchor is not None)
        if label:
            self.measure_text.SetInput(f" {label} ")
        self._update_dim_labels()

    def _measure_click(self, hit) -> None:
        """Clic 1 : entité A (une arête donne aussitôt sa longueur) ; clic 2 : distance, ΔX/ΔY/ΔZ, étiquette 3D et panneau."""
        e = self._measure_entity(hit)
        if e is None:
            return
        if self.measure_first is None:
            self.measure_first = e
            res = caliper.single(e)
            anchor = tf.scale(tf.add(*res.segment), 0.5) if res is not None else e.point
            label, banner, copied = caliper.readout(res) if res is not None else (None, "", "")
            self._show_measure(self._measure_segments(e), label, anchor, self._measure_axes(res), caliper.delta_labels(res))
            if res is not None:
                self.measureDone.emit(res.lines)
            self.hud.present("measure", f"A : {e.describe}. Cliquez l'entité B", options=True)
            self.hud.set_measure(banner, copied)
            self.request_render()
            return
        a, self.measure_first = self.measure_first, None
        from ..core import geometry as geo

        def min_distance(x, y):
            return geo.min_distance(caliper.shape_of(self._measure_topology(x), x), caliper.shape_of(self._measure_topology(y), y))

        try:
            res = caliper.between(a, e, min_distance)
        except Exception as exc:  # pièce A supprimée entre les deux clics, géométrie dégénérée
            crashlog.log_exception("Mesure", exc)
            self.hud.present("measure", TOOL_HINTS["measure"], options=True)
            self.hud.set_measure("", "")
            return
        segs = [res.segment] + self._measure_segments(a) + self._measure_segments(e)
        label, banner, copied = caliper.readout(res)
        self._show_measure(segs, label, tf.scale(tf.add(*res.segment), 0.5), self._measure_axes(res), caliper.delta_labels(res))
        self.hud.present("measure", TOOL_HINTS["measure"], options=True)
        self.hud.set_measure(banner, copied)
        self.measureDone.emit(res.lines)
        self.request_render()

    @staticmethod
    def _measure_axes(res) -> list:
        """Projections colorées, seulement quand la mesure n'est pas déjà parallèle à un axe."""
        if res is None or not res.has_delta:
            return []
        axes = caliper.projections(*res.segment)
        return axes if len(axes) >= 2 else []

    # ================================================================ Gizmo
    def _selection_center(self):
        ids = [i for i in self.ctl.selection if i in self.doc.assembly.nodes]
        if not ids:
            return None
        from ..core import geometry as geo

        b = geo.bounds_union(filter(None, (self.doc.provider.node_world_bounds(self.doc.assembly, i) for i in ids)))
        return geo.bounds_center(b) if b else None

    def set_gizmo_rotation(self, on: bool) -> None:
        """Bouton « Rotation » de la mini-barre ou touche R : arcs de rotation du Gizmo et saisie d'un angle."""
        self.ctl.set_gizmo_rotation(on)
        self.hud.set_rotation(bool(on))
        self._update_gizmo()
        self.request_render()

    def _update_gizmo(self) -> None:
        a = self.ctl.settings.assembly
        self.gizmo.show_rotation, self.gizmo.show_planes = bool(a.gizmo_rotation), bool(a.gizmo_planes)
        center = self._selection_center() if self.tool in GIZMO_TOOLS and self.machining.peeked is None else None
        if center is not None and self.doc.assembly.frozen_in(self.ctl.selection):
            center = None  # pièce figée (cadenas) : aucune poignée à saisir par erreur
        self.gizmo.show(center)
        self.gizmo.update_scale(self.renderer)

    def _start_drag(self, handle, x, y) -> None:
        asm = self.doc.assembly
        ids = asm.top_level(self.ctl.selection)
        if not ids:
            return
        kind, k = handle
        o, d = display_ray(self.renderer, x, y)
        center = self.gizmo.center
        # tout le bloc suit pendant l'aperçu : pièces des groupes sélectionnés et pièces aimantées dessus
        followers = [*ids, *self.doc.dependents_closure(ids)]
        self.drag = {
            "handle": handle,
            "ids": ids,
            "center": center,
            "parts": {p.id: asm.world(p.id) for nid in followers for p in asm.parts_under(nid)},
            "delta": tf.identity(),
            "typed": "",
            "value": 0.0,
        }
        if kind == "axis":
            self.drag["s0"] = closest_on_axis(o, d, center, AXES[k])
        else:
            p0 = ray_plane(o, d, center, AXES[k])
            if p0 is None:
                self.drag = None
                return
            self.drag["p0"] = p0
        self.gizmo.active = handle
        self.gizmo.set_hover(handle)
        self._drag_pos = None
        for it in self.dim_items:  # les cotes seraient fausses pendant le mouvement : elles reviennent au relâchement
            it["actor"].SetVisibility(False)
        self.dim_actor.SetVisibility(False)

    def _start_slide(self, press: dict, pos) -> None:
        """Snap & Slide : la pièce glissée suit le pointeur sur sa paroi, son rail ou dans sa baie."""
        node = press.pop("slide")
        self.press = None
        if node not in self.doc.assembly.nodes:
            return
        if self.doc.assembly.frozen_in([node]):
            if self.ctl.selection != [node]:
                self.ctl.select([node])
            self.ctl.alert(f"« {self.doc.assembly.node(node).name} » est figée : cliquez le cadenas (Figer, L) pour la libérer")
            return
        if self.ctl.selection != [node]:
            self.ctl.select([node])
        self.slider.start(node, press["pos"])
        self.drag = {"slide": True, "typed": ""}
        self.gizmo.show(None)
        for it in self.dim_items:  # cotes fausses pendant le mouvement : elles reviennent au relâchement
            it["actor"].SetVisibility(False)
        self.dim_actor.SetVisibility(False)
        self._drag_pos = self._display(pos)
        self.request_render(moving=True)

    def _snap(self, value: float, rotate: bool) -> float:
        mods = self._mods()
        if mods & Qt.AltModifier:
            return value
        a = self.ctl.settings.assembly
        step = a.rotate_step if rotate else a.translate_step
        if mods & Qt.ShiftModifier:
            step = step / 10.0 if not rotate else 1.0
        return C.angle_snap(value, step) if rotate else C.distance_snap(value, step)

    @staticmethod
    def _mods():
        from PySide6.QtWidgets import QApplication

        return QApplication.keyboardModifiers()

    def _apply_drag_pos(self) -> None:
        pos, self._drag_pos = self._drag_pos, None
        if pos is not None and self.drag is not None:
            self._update_drag(*pos)

    def _update_drag(self, x: float, y: float) -> None:
        dr = self.drag
        if dr.get("slide"):
            self.slider.update(x, y)
            return
        if dr["typed"]:
            return
        kind, k = dr["handle"]
        o, d = display_ray(self.renderer, x, y)
        c = dr["center"]
        if kind == "axis":
            s = self._snap(closest_on_axis(o, d, c, AXES[k]) - dr["s0"], False)
            dr["value"] = s
            delta = tf.translation(*tf.scale(AXES[k], s))
            text = f"Δ{'XYZ'[k]} {s:+.2f} mm"
        elif kind == "plane":
            p = ray_plane(o, d, c, AXES[k])
            if p is None:
                return
            v = tf.sub(p, dr["p0"])
            v = tuple(0.0 if i == k else self._snap(v[i], False) for i in range(3))
            delta = tf.translation(*v)
            i, j = [a for a in range(3) if a != k]
            text = f"Δ{'XYZ'[i]} {v[i]:+.2f}   Δ{'XYZ'[j]} {v[j]:+.2f} mm"
        else:
            p = ray_plane(o, d, c, AXES[k])
            if p is None:
                return
            a0 = tf.sub(dr["p0"], c)
            a1 = tf.sub(p, c)
            ang = math.degrees(math.atan2(tf.dot(AXES[k], tf.cross(a0, a1)), tf.dot(a0, a1)))
            ang = self._snap(ang, True)
            dr["value"] = ang
            delta = tf.rotation(AXES[k], ang, c)
            text = f"Rotation {'XYZ'[k]} {ang:+.1f}°"
        self._preview_delta(delta, text, x, y)

    def _preview_delta(self, delta, text: str, x: float, y: float) -> None:
        dr = self.drag
        dr["delta"] = delta
        for pid, w in dr["parts"].items():
            self.scene.set_part_matrix(pid, tf.mul(delta, w))
        kind = dr["handle"][0]
        if kind != "ring":
            self.gizmo.center = tf.apply_point(delta, dr["center"])
        self.drag_text.SetInput(f" {text}   (ou tapez la valeur, puis Entrée) ")
        left = x > 0.55 * self.renwin.GetSize()[0]  # pointeur à droite de la vue : l'étiquette passe de l'autre côté
        tp = self.drag_text.GetTextProperty()
        tp.SetJustificationToRight() if left else tp.SetJustificationToLeft()
        self.drag_text.SetPosition(x - 18 if left else x + 18, max(4.0, y - 34))
        self.drag_text.SetVisibility(True)

    def _finish_drag(self, cancel: bool = False) -> None:
        self._apply_drag_pos()  # dernier mouvement reçu avant le relâchement
        dr = self.drag
        self.drag = None
        self.gizmo.active = None
        self.drag_text.SetVisibility(False)
        if dr is None:
            return
        if dr.get("slide"):
            self.slider.finish(cancel)
            self._update_gizmo()
            self._update_dims()
            self.request_render()
            return
        if not cancel and not tf.is_close(dr["delta"], tf.identity()):
            label = "Pivoter" if dr["handle"][0] == "ring" else "Déplacer"
            if not self.ctl.run(C.MoveBy(dr["ids"], dr["delta"], label=label)):
                self.scene.update_matrices(self.doc)  # refusé (pièce figée…) : l'aperçu revient en place
                self._update_gizmo()
                self.request_render()
        else:
            self.scene.update_matrices(self.doc)
            if self.explode_factor > 0:
                self.scene.set_offsets(self.doc, explosion_offsets(self.doc, self.explode_factor))
            self._update_gizmo()
            self._update_dims()
            self.request_render()

    def _apply_typed(self) -> None:
        dr = self.drag
        try:
            value = float(dr["typed"].replace(",", "."))
        except ValueError:
            dr["typed"] = ""
            return
        kind, k = dr["handle"]
        c = dr["center"]
        if kind == "ring":
            delta = tf.rotation(AXES[k], value, c)
        elif kind == "axis":
            delta = tf.translation(*tf.scale(AXES[k], value))
        else:
            # plan : valeur appliquée sur le premier axe du plan
            i = [a for a in range(3) if a != k][0]
            delta = tf.translation(*tf.scale(AXES[i], value))
        dr["delta"] = delta
        self._finish_drag()

    # ================================================================ cotes aux bords
    def _update_dims(self) -> None:
        for it in self.dim_items:
            self.overlay.RemoveActor2D(it["actor"])
        self.dim_items = []
        self.dim_actor.SetVisibility(False)
        linked = self._linked_component()
        sel = [linked] if linked else self.ctl.selection
        if self.tool not in (*GIZMO_TOOLS, "mate") or len(sel) != 1 or sel[0] not in self.doc.assembly.nodes:
            return
        node = self.doc.assembly.node(sel[0])
        try:
            rel = placement.placement_relation(self.doc, node.id)  # la sienne, ou celle de son sous-assemblage
        except Exception as exc:
            crashlog.log_exception("Cotes aux bords", exc, notify=False)
            return
        if rel is None or rel.target not in self.doc.assembly.nodes:
            return
        virtual = rel is not node.constraint
        try:
            lines = rel.dimension_lines(self.doc.assembly.world(rel.target), self.doc.node_extents(node, rel))
        except Exception:
            return
        segs = []
        for dl in lines:
            s, e = dl["start"], dl["end"]
            segs.append((s, e))
            segs.append((dl["edge_a"], dl["edge_b"]))
            v = tf.sub(e, s)
            if tf.norm(v) > 1e-6:
                n = tf.normalize(v)
                side = tf.normalize(tf.cross(n, tf.normalize(tf.apply_vector(self.doc.assembly.world(rel.target), rel.plane_normal))))
                tick = max(1.0, 0.03 * tf.norm(v))
                for p in (s, e):
                    segs.append((tf.add(p, tf.scale(side, tick)), tf.sub(p, tf.scale(side, tick))))
            ta = vtkTextActor()
            ref = ("gauche" if rel.ref_u == "min" else "droite") if dl["axis"] == "u" else ("bas" if rel.ref_v == "min" else "haut")
            mode = rel.mode_u if dl["axis"] == "u" else rel.mode_v
            ta.SetInput(f" {dl['value']:.2f} mm ")
            tp = ta.GetTextProperty()
            tp.SetFontSize(14)
            tp.SetBold(True)
            tp.SetColor(1.0, 1.0, 1.0)
            tp.SetBackgroundColor(0.10, 0.34, 0.86)
            tp.SetBackgroundOpacity(0.92)
            tp.SetJustificationToCentered()
            tp.SetVerticalJustificationToCentered()
            self.overlay.AddActor2D(ta)
            mid = tuple((a + b) / 2.0 for a, b in zip(s, e))
            self.dim_items.append({"axis": dl["axis"], "value": dl["value"], "mid": mid, "actor": ta, "node": node.id, "virtual": virtual,
                                   "ref": rel.ref_u if dl["axis"] == "u" else rel.ref_v, "mode": mode,
                                   "tooltip": f"Bord {ref} ({'centre' if mode == 'center' else 'bord extérieur'})"
                                              + (" — élément du sous-assemblage" if virtual else "")})
        self.dim_mapper.SetInputData(lines_polydata(segs))
        self.dim_actor.SetVisibility(True)
        self._update_dim_labels()

    def _update_dim_labels(self) -> None:
        for it in self.dim_items:
            d = world_to_display(self.renderer, it["mid"])
            it["actor"].SetPosition(d[0], d[1])
        if self.measure_mid is not None and self.measure_text.GetVisibility():
            d = world_to_display(self.renderer, self.measure_mid)
            self.measure_text.SetPosition(d[0], d[1] + 16.0 * self._ratio())
        for t, mid in zip(self.measure_deltas, self.measure_delta_mids):
            if mid is not None and t.GetVisibility():
                d = world_to_display(self.renderer, mid)
                t.SetPosition(d[0], d[1] - 12.0 * self._ratio())
        self.machining.update_labels()

    def _dim_item_at(self, x: float, y: float):
        return next((it for it in self.dim_items if text_hit(it["actor"], self.overlay, x, y)), None)

    def _open_dim_editor(self, item) -> None:
        self._open_value_editor(item)

    def _open_value_editor(self, item, pos=None) -> None:
        """Petit champ flottant sous le curseur (à défaut, sur la cote) : valeur en mm, Entrée pour valider."""
        self._dim_edit_item = item
        if pos is not None:
            qp = self.mapFromGlobal(self.vtk.mapToGlobal(pos.toPoint()))
        else:
            d = world_to_display(self.renderer, item["mid"])
            qp = self._qt_point((d[0], d[1]))
        self.dim_edit.setText(f"{item['value']:.2f}")
        self.dim_edit.move(max(2, min(qp.x() - 45, self.width() - 92)), max(2, qp.y() - 12))
        self.dim_edit.show()
        self.dim_edit.raise_()
        self.dim_edit.setFocus()
        self.dim_edit.selectAll()

    def _dim_edit_value(self) -> float | None:
        try:
            value = float(self.dim_edit.text().replace(",", ".").replace("mm", "").strip())
        except ValueError:
            return None
        return value if abs(value) < 1e6 else None

    @crashlog.guarded("Aperçu de la cote")
    def _preview_dim_edit(self, _text: str) -> None:
        """L'empreinte suit la valeur en cours de frappe ; rien n'est enregistré avant Entrée."""
        item, value = self._dim_edit_item, self._dim_edit_value()
        if item is not None and "edge" in item and value is not None:
            self.machining.preview_edge_distance(item["edge"], value)

    @crashlog.guarded("Annulation de la cote")
    def _cancel_dim_edit(self) -> None:
        """Échap ou clic ailleurs : la position d'avant la frappe est rétablie."""
        item, self._dim_edit_item = self._dim_edit_item, None
        self.dim_edit.hide()
        if item is not None and "edge" in item:
            self.machining.restore_position(item["state"])

    @crashlog.guarded("Saisie de la cote")
    def _commit_dim_edit(self) -> None:
        item, value = self._dim_edit_item, self._dim_edit_value()
        if item is None:
            return
        if value is None:
            self._cancel_dim_edit()
            self.ctl.status("Valeur de cote invalide", 3000)
            return
        self._dim_edit_item = None
        self.dim_edit.hide()
        self.vtk.setFocus()
        if "edge" in item:
            self.machining.set_edge_distance(item["edge"], value)
            return
        if item["node"] not in self.doc.assembly.nodes:
            return
        key = "du" if item["axis"] == "u" else "dv"
        if item.get("virtual"):
            self.ctl.run(C.SetVirtualDims(item["node"], {key: value}))
        else:
            self.ctl.run(C.SetRelation(item["node"], {key: value}, label="Cote au bord"))

    def dim_context_menu(self, item, global_pos) -> None:
        menu = self.build_dim_menu(item)
        if menu is not None:
            menu.exec(global_pos)

    def build_dim_menu(self, item) -> QMenu | None:
        """Clic droit sur une cote : bord de référence, centre / bord extérieur, centrer sur la paroi selon cet axe."""
        if item["node"] not in self.doc.assembly.nodes:
            return None
        node_id, axis = item["node"], item["axis"]

        def change(ref=None, mode=None):
            if item.get("virtual"):
                key = {k: v for k, v in ((f"ref_{axis}", ref), (f"mode_{axis}", mode)) if v}
                return self.ctl.run(C.SetVirtualDims(node_id, key, label="Référence de cote"))
            return self.ctl.run(C.SetEdgeReference(node_id, axis, ref=ref, mode=mode))

        menu = QMenu(self)
        names = ("Bord gauche", "Bord droit") if axis == "u" else ("Bord bas", "Bord haut")
        for ref, label in zip(("min", "max"), names):
            a = QAction(label, menu)
            a.setCheckable(True)
            a.setChecked(item.get("ref") == ref)
            a.triggered.connect(lambda _c=False, r=ref: change(ref=r))
            menu.addAction(a)
        menu.addSeparator()
        for mode, label in (("center", "Coter le centre du composant"), ("edge", "Coter le bord extérieur")):
            a = QAction(label, menu)
            a.setCheckable(True)
            a.setChecked(item.get("mode") == mode)
            a.triggered.connect(lambda _c=False, m=mode: change(mode=m))
            menu.addAction(a)
        menu.addSeparator()
        menu.addAction("Centrer sur la paroi selon cet axe", lambda: self.ctl.run(C.CenterOnSupport(node_id, axis)))
        return menu

    # ================================================================ paroi de référence du centrage
    def start_face_pick(self) -> None:
        """« Autre paroi… » : le prochain clic sur une face plane devient la paroi de référence du centrage."""
        self._face_pick = True
        self.hud.present("pick_face", "Cliquez la face plane sur laquelle centrer — Échap ou clic droit : annuler", options=False,
                         title="Paroi de référence")
        self.vtk.setCursor(Qt.PointingHandCursor)
        self.vtk.setFocus()

    def _end_face_pick(self) -> None:
        self._face_pick = False
        self.vtk.setCursor(Qt.ArrowCursor if self.tool in GIZMO_TOOLS else Qt.CrossCursor)
        if self.tool == "select":
            self.hud.hide()
        else:
            self.hud.present(self.tool, TOOL_HINTS[self.tool], options=self.tool in ("move", "drill", "measure"))

    def _face_pick_click(self, hit) -> None:
        info = self._face_info(hit)
        if info is None or info.kind != "plane":
            self.ctl.status("Cliquez une face plane : paroi, platine, fond de boîtier… (Échap : annuler)", 4000)
            return
        self._end_face_pick()
        x = info.xdir or tf.any_perpendicular(info.normal)
        self.ctl.set_center_face((hit["part_id"], tuple(info.center), tuple(info.normal), tuple(x), tuple(info.uv_bounds)))

    # ================================================================ clavier
    def on_key(self, ev) -> None:
        key = ev.key()
        text = ev.text()
        if self.drag is not None and self.drag.get("slide"):
            if key == Qt.Key_Escape:
                self._finish_drag(cancel=True)
            return
        if self._face_pick and key == Qt.Key_Escape:
            self._end_face_pick()
            self.ctl.status("Choix de la paroi de référence annulé", 3000)
            return
        if self.drag is not None:
            if key in (Qt.Key_Return, Qt.Key_Enter):
                self._apply_typed()
                return
            if key == Qt.Key_Escape:
                self._finish_drag(cancel=True)
                return
            if key == Qt.Key_Backspace:
                self.drag["typed"] = self.drag["typed"][:-1]
            elif text and text in "0123456789.,-+":
                self.drag["typed"] += text
            if self.drag is not None:
                t = self.drag["typed"]
                self.drag_text.SetInput(f" Valeur : {t or '...'}   (Entrée : appliquer, Échap : annuler) ")
                self.drag_text.SetVisibility(True)
                self.request_render(moving=True)
            return
        views = {Qt.Key_1: "front", Qt.Key_2: "back", Qt.Key_3: "left", Qt.Key_4: "right", Qt.Key_5: "top",
                 Qt.Key_6: "bottom", Qt.Key_0: "iso"}
        if key in views and not ev.modifiers() & Qt.ControlModifier:
            self.view(views[key])
        elif key == Qt.Key_F:
            self.fit()
        elif key == Qt.Key_X and not ev.modifiers():
            self.set_mode("shaded_edges" if self.scene.mode == "xray" else "xray")
        elif key in (Qt.Key_S, Qt.Key_Space) and not ev.modifiers():
            self.floatingMenuRequested.emit(QCursor.pos())
        elif key == Qt.Key_R and self.hud_node:
            self.hud_rotate()
        elif key == Qt.Key_R and not ev.modifiers() and self.tool in GIZMO_TOOLS:
            self.set_gizmo_rotation(not self.ctl.settings.assembly.gizmo_rotation)
        elif key in (Qt.Key_Return, Qt.Key_Enter) and self.tool == "drill":
            self.machining.apply()
        elif key in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down) and self.tool in GIZMO_TOOLS:
            if not self.nudge(key, ev.modifiers()):
                ev.ignore()
        elif key == Qt.Key_Escape:
            if self.tool != "select" or self.hud_node:
                self.exit_tool()
            else:
                self.ctl.select([])
        elif key == Qt.Key_Delete:
            self.ctl.delete_selection()
        else:
            ev.ignore()

    # ================================================================ barre de vue
    def set_mode(self, mode: str) -> None:
        self.scene.set_mode(mode, self.doc)
        i = self.mode_combo.findData(mode)
        if i >= 0 and self.mode_combo.currentIndex() != i:
            self.mode_combo.blockSignals(True)
            self.mode_combo.setCurrentIndex(i)
            self.mode_combo.blockSignals(False)
        self.ctl.settings.display.display_mode = mode
        self.request_render()

    def _toggle_keepout(self, on: bool) -> None:
        self.scene.set_keepout_visible(self.doc, on)
        self.request_render()

    @crashlog.guarded("Plan de coupe")
    def _update_section(self, *_):
        if not self.closed:
            self._apply_section()
            self.request_render()

    def _apply_section(self) -> None:
        on = self.section_check.isChecked()
        if not on:
            self.scene.set_section(False)
            self.section_value.setText("")
            return
        b = self.scene.visible_bounds() or (-50, 50, -50, 50, -50, 50)
        k = self.section_axis.currentIndex()
        lo, hi = b[2 * k], b[2 * k + 1]
        v = lo + (hi - lo) * self.section_slider.value() / 1000.0
        origin = [0.0, 0.0, 0.0]
        origin[k] = v
        normal = [0.0, 0.0, 0.0]
        normal[k] = 1.0 if self.section_flip.isChecked() else -1.0
        self.scene.set_section(True, tuple(origin), tuple(normal))
        self.section_value.setText(f"{'XYZ'[k]} = {v:.1f}")

    @crashlog.guarded("Vue éclatée")
    def _update_explode(self, value: int) -> None:
        self.explode_factor = value / 100.0
        self.scene.set_offsets(self.doc, explosion_offsets(self.doc, self.explode_factor))
        self.request_render()

    def set_collision_tints(self, collisions) -> None:
        tints = {}
        for c in collisions:
            color = KEEPOUT_COLOR if c.kind == "keepout" else COLLISION_COLOR
            if c.kind == "thread":
                continue
            tints[c.b] = color
            if c.kind == "solid":
                tints[c.a] = color
        self.scene.set_tints(tints)
        self.request_render()

    def grab_image(self, path) -> None:
        """Capture du rendu courant (vérifications automatiques, --selftest)."""
        from vtkmodules.vtkIOImage import vtkPNGWriter
        from vtkmodules.vtkRenderingCore import vtkWindowToImageFilter

        self.render()
        w2i = vtkWindowToImageFilter()
        w2i.SetInput(self.renwin)
        w2i.ReadFrontBufferOff()
        w2i.Update()
        wr = vtkPNGWriter()
        wr.SetFileName(str(path))
        wr.SetInputConnection(w2i.GetOutputPort())
        wr.Write()

    def shutdown(self) -> None:
        """Arrêt du rendu : plus aucun appel VTK n'est accepté une fois le contexte OpenGL libéré."""
        if self.closed:
            return
        for t in (self._hover_timer, self._frame_timer, self._settle_timer, self._detail_timer):
            t.stop()
        self.closed = True
        try:
            self.axes_widget.SetEnabled(0)
            self.renwin.Finalize()
        except Exception as exc:
            crashlog.log_exception("Fermeture de la vue 3D", exc, notify=False)


def _vsep() -> QFrame:
    f = QFrame()
    f.setFrameShape(QFrame.VLine)
    f.setStyleSheet("color:#d9dee6;")
    return f
