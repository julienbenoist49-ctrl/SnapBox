"""Viewport 3D interactif : navigation, sélection, aimant 2 clics, Gizmo, cotes aux bords, coupe, éclaté."""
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
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from vtkmodules.qt.QVTKRenderWindowInteractor import QVTKRenderWindowInteractor  # noqa: E402
from vtkmodules.vtkInteractionStyle import vtkInteractorStyleUser  # noqa: E402
from vtkmodules.vtkInteractionWidgets import vtkCameraOrientationWidget, vtkOrientationMarkerWidget  # noqa: E402
from vtkmodules.vtkRenderingAnnotation import vtkAxesActor  # noqa: E402
from vtkmodules.vtkRenderingCore import (  # noqa: E402
    vtkActor,
    vtkCellPicker,
    vtkLightKit,
    vtkPolyDataMapper,
    vtkRenderer,
    vtkTextActor,
)

from ..core import commands as C  # noqa: E402
from ..core import transform as tf  # noqa: E402
from ..core.assembly import Part  # noqa: E402
from ..core.connectors import Connector, anchor_connectors, face_connectors, nearest  # noqa: E402
from ..core.constraints import SupportRelation  # noqa: E402
from ..core.exploded import explosion_offsets  # noqa: E402
from ..render.camera import (  # noqa: E402
    STANDARD_VIEWS,
    closest_on_axis,
    display_ray,
    ray_plane,
    set_view,
    world_per_pixel,
    world_to_display,
)
from ..render import gl_support  # noqa: E402
from ..render.scene import COLLISION_COLOR, DISPLAY_MODES, KEEPOUT_COLOR, SceneView, apply_background  # noqa: E402
from ..render.vtk_utils import from_vtk_matrix, lines_polydata  # noqa: E402
from .gizmo import AXES, Gizmo  # noqa: E402
from .icons import icon  # noqa: E402

TOOL_HINTS = {
    "select": "Clic : sélectionner · Maj+clic : multi-sélection · Glisser le Gizmo pour déplacer · S / Espace : menu rapide",
    "mate": "Aimant : clic 1 sur le connecteur de la pièce à déplacer, clic 2 sur le connecteur cible · Échap : quitter",
    "drill": "Perçage : cliquez sur une face plane pour placer un trou · Échap : quitter",
    "measure": "Pied à coulisse : cliquez sur deux faces/entités · Échap : quitter",
}


class _VtkWidget(QVTKRenderWindowInteractor):
    """Widget VTK dont les événements souris/clavier sont routés vers le Viewport."""

    def __init__(self, owner: "Viewport"):
        super().__init__(owner)
        self.owner = owner
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAcceptDrops(True)

    def mousePressEvent(self, ev):
        if self.owner.in_widget_zone(ev.position()):
            return super().mousePressEvent(ev)
        self.owner.on_press(ev)

    def mouseReleaseEvent(self, ev):
        super().mouseReleaseEvent(ev)
        self.owner.on_release(ev)

    def mouseMoveEvent(self, ev):
        super().mouseMoveEvent(ev)
        self.owner.on_move(ev)

    def mouseDoubleClickEvent(self, ev):
        self.owner.on_double_click(ev)

    def wheelEvent(self, ev):
        self.owner.on_wheel(ev)

    def keyPressEvent(self, ev):  # ne pas transmettre à VTK ('e'/'q' fermeraient l'application)
        self.owner.on_key(ev)

    def keyReleaseEvent(self, ev):
        pass

    def contextMenuEvent(self, ev):
        ev.accept()

    def dragEnterEvent(self, ev):
        if ev.mimeData().hasFormat("application/x-snapbox-component"):
            ev.acceptProposedAction()

    def dragMoveEvent(self, ev):
        if ev.mimeData().hasFormat("application/x-snapbox-component"):
            ev.acceptProposedAction()

    def dropEvent(self, ev):
        data = ev.mimeData().data("application/x-snapbox-component")
        if data:
            ev.acceptProposedAction()
            self.owner.on_drop(bytes(data).decode("utf-8"), ev.position())


class Viewport(QWidget):
    contextMenuRequested = Signal(QPoint)
    floatingMenuRequested = Signal(QPoint)
    drillRequested = Signal(str, int, tuple)   # part_id, face, point local
    measureDone = Signal(list)
    toolChanged = Signal(str)

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.ctl = controller
        self.tool = "select"
        self.vtk = _VtkWidget(self)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.vtk, 1)
        lay.addWidget(self._build_bar())

        self.renwin = self.vtk.GetRenderWindow()
        self.renwin.SetNumberOfLayers(2)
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
        self.picker = vtkCellPicker()
        self.picker.SetTolerance(0.0008)
        self.picker.PickFromListOn()

        # marqueur de connecteur
        self.marker = vtkActor()
        self.marker_mapper = vtkPolyDataMapper()
        self.marker.SetMapper(self.marker_mapper)
        self.marker.GetProperty().SetLineWidth(3.0)
        self.marker.GetProperty().LightingOff()
        self.marker.SetVisibility(False)
        self.overlay.AddActor(self.marker)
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

        self._init_widgets()

        # états d'interaction
        self.press = None
        self.drag = None
        self.cam_op = None
        self.mate_first = None
        self.measure_first = None
        self.hud_node: str | None = None
        self.last_face: tuple[str, int] | None = None
        self.explode_factor = 0.0
        self._hover_pos = None
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(25)
        self._hover_timer.timeout.connect(self._do_hover)
        self._build_hud()
        self._build_editors()

        cam.AddObserver("ModifiedEvent", self._on_camera_modified)
        self.ctl.documentChanged.connect(lambda _p: self.refresh())
        self.ctl.documentReset.connect(lambda: self.refresh(fit=True))
        self.ctl.selectionChanged.connect(self._on_selection)
        self.ctl.settingsChanged.connect(self.apply_settings)
        self._initialized = False

    # ================================================================ construction
    def _init_widgets(self) -> None:
        axes = vtkAxesActor()
        axes.SetShaftTypeToCylinder()
        axes.SetTotalLength(1.0, 1.0, 1.0)
        self.axes_widget = vtkOrientationMarkerWidget()
        self.axes_widget.SetOrientationMarker(axes)
        self.axes_widget.SetInteractor(self.iren)
        self.axes_widget.SetViewport(0.0, 0.0, 0.13, 0.2)
        self.axes_widget.SetEnabled(1)
        self.axes_widget.InteractiveOff()
        self.cube = vtkCameraOrientationWidget()
        self.cube.SetParentRenderer(self.renderer)
        self.cube.SetInteractor(self.iren)
        rep = self.cube.GetRepresentation()
        try:
            rep.AnchorToUpperRight()
            rep.SetSize(110, 110)
        except AttributeError:  # pragma: no cover - selon version VTK
            pass
        self.cube.SetAnimate(True)
        self.cube.SetAnimatorTotalFrames(12)
        self.cube.On()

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
        h.addWidget(QLabel("Affichage"))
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
        self.section_slider.setFixedWidth(150)
        self.section_flip = QToolButton()
        self.section_flip.setIcon(icon("flip"))
        self.section_flip.setCheckable(True)
        self.section_flip.setToolTip("Inverser le côté conservé")
        self.section_value = QLabel("")
        self.section_value.setMinimumWidth(70)
        for w in (self.section_check, self.section_axis, self.section_slider, self.section_flip, self.section_value):
            h.addWidget(w)
        self.section_check.toggled.connect(self._update_section)
        self.section_axis.currentIndexChanged.connect(self._update_section)
        self.section_slider.valueChanged.connect(self._update_section)
        self.section_flip.toggled.connect(self._update_section)
        h.addWidget(_vsep())
        h.addWidget(QLabel("Vue éclatée"))
        self.explode_slider = QSlider(Qt.Horizontal)
        self.explode_slider.setRange(0, 100)
        self.explode_slider.setFixedWidth(140)
        self.explode_slider.setToolTip("Écarte temporairement les pièces selon leurs normales de montage")
        self.explode_slider.valueChanged.connect(self._update_explode)
        h.addWidget(self.explode_slider)
        btn = QToolButton()
        btn.setText("Assembler")
        btn.setToolTip("Revenir en position assemblée")
        btn.clicked.connect(lambda: self.explode_slider.setValue(0))
        h.addWidget(btn)
        h.addStretch(1)
        self.tool_label = QLabel("")
        self.tool_label.setObjectName("hint")
        h.addWidget(self.tool_label)
        return bar

    def _build_hud(self) -> None:
        self.hud = QFrame(self)
        self.hud.setObjectName("hud")
        self.hud.setAttribute(Qt.WA_NativeWindow)
        hl = QHBoxLayout(self.hud)
        hl.setContentsMargins(8, 4, 8, 4)
        hl.setSpacing(4)
        self.hud_title = QLabel("Aimant")
        self.hud_title.setStyleSheet("font-weight:600;color:#1f3b70;")
        hl.addWidget(self.hud_title)
        b_flip = QToolButton()
        b_flip.setIcon(icon("flip"))
        b_flip.setText("Inverser")
        b_flip.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        b_flip.setToolTip("Inverser la normale de plaquage")
        b_flip.clicked.connect(self.hud_flip)
        b_rot = QToolButton()
        b_rot.setIcon(icon("rotate"))
        b_rot.setText("Pivoter 90° (R)")
        b_rot.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        b_rot.clicked.connect(self.hud_rotate)
        hl.addWidget(b_flip)
        hl.addWidget(b_rot)
        hl.addWidget(QLabel("Décalage"))
        self.hud_offset = QDoubleSpinBox()
        self.hud_offset.setRange(-1000, 1000)
        self.hud_offset.setDecimals(2)
        self.hud_offset.setSuffix(" mm")
        self.hud_offset.setKeyboardTracking(False)
        self.hud_offset.valueChanged.connect(self.hud_set_offset)
        hl.addWidget(self.hud_offset)
        b_det = QToolButton()
        b_det.setIcon(icon("detach"))
        b_det.setToolTip("Libérer / démonter")
        b_det.clicked.connect(self.hud_detach)
        b_ok = QToolButton()
        b_ok.setIcon(icon("check"))
        b_ok.setToolTip("Terminer")
        b_ok.clicked.connect(self.hide_hud)
        hl.addWidget(b_det)
        hl.addWidget(b_ok)
        self.hud.hide()
        self.drag_label = QLabel(self)
        self.drag_label.setAttribute(Qt.WA_NativeWindow)
        self.drag_label.setStyleSheet("background:#1f2937;color:white;border-radius:4px;padding:3px 6px;font-weight:600;")
        self.drag_label.hide()

    def _build_editors(self) -> None:
        self.dim_edit = QLineEdit(self)
        self.dim_edit.setAttribute(Qt.WA_NativeWindow)
        self.dim_edit.setFixedWidth(90)
        self.dim_edit.setAlignment(Qt.AlignCenter)
        self.dim_edit.setStyleSheet("border:2px solid #1a56db;border-radius:4px;font-weight:600;background:white;")
        self.dim_edit.hide()
        self.dim_edit.returnPressed.connect(self._commit_dim_edit)
        self.dim_edit.editingFinished.connect(lambda: self.dim_edit.hide())
        self._dim_edit_item = None

    # ================================================================ outils
    @property
    def doc(self):
        return self.ctl.document

    def set_tool(self, tool: str) -> None:
        if tool not in TOOL_HINTS:
            tool = "select"
        self.tool = tool
        self.mate_first = None
        self.measure_first = None
        self.marker.SetVisibility(False)
        self.scene.set_ghosted([])
        if tool != "measure":
            self.measure_actor.SetVisibility(False)
        self.tool_label.setText(TOOL_HINTS[tool])
        self.ctl.status(TOOL_HINTS[tool], 6000)
        self.vtk.setCursor(Qt.CrossCursor if tool != "select" else Qt.ArrowCursor)
        self._update_gizmo()
        self.toolChanged.emit(tool)
        self.render()

    # ================================================================ rafraîchissement
    def ensure_initialized(self) -> None:
        if not self._initialized:
            gl_support.begin_gl_init()  # témoin : un plantage natif du pilote déclenchera un repli au prochain lancement
            self.vtk.Initialize()
            self.vtk.Start()
            self._initialized = True
            self.renwin.Render()
            gl_support.end_gl_init()

    def render(self) -> None:
        self.gizmo.update_scale(self.renderer)
        self._update_dim_labels()
        self.renderer.ResetCameraClippingRange()
        self.renwin.Render()

    def refresh(self, fit: bool = False) -> None:
        try:
            self.scene.sync(self.doc)
        except Exception as exc:  # pragma: no cover - géométrie défaillante
            self.ctl.status(f"Erreur d'affichage : {exc}", 8000)
        self.scene.set_selection(self.ctl.selection)
        if self.explode_factor > 0:
            self.scene.set_offsets(self.doc, explosion_offsets(self.doc, self.explode_factor))
        self._update_section()
        self._update_gizmo()
        self._update_dims()
        if self.hud_node and (self.hud_node not in self.doc.assembly.nodes or self.doc.assembly.node(self.hud_node).constraint is None):
            self.hide_hud()
        if fit:
            self.fit()
        else:
            self.render()

    def apply_settings(self) -> None:
        d = self.ctl.settings.display
        apply_background(self.renderer, d.background)
        if (d.linear_deflection, d.angular_deflection) != (self.scene.linear, self.scene.angular):
            self.scene.set_tessellation(d.linear_deflection, d.angular_deflection)
        self.refresh()

    def _on_selection(self, ids: list) -> None:
        self.scene.set_selection(ids)
        self._update_gizmo()
        self._update_dims()
        self.render()

    def _on_camera_modified(self, *_):
        if not getattr(self, "_in_cam_update", False):
            self._in_cam_update = True
            try:
                self.gizmo.update_scale(self.renderer)
                self._update_dim_labels()
            finally:
                self._in_cam_update = False

    # ================================================================ caméra
    def view(self, name: str) -> None:
        d, up, label, _k = STANDARD_VIEWS[name]
        set_view(self.renderer.GetActiveCamera(), d, up, self.scene.visible_bounds())
        self.ctl.status(f"Vue : {label}", 1500)
        self.render()

    def fit(self) -> None:
        cam = self.renderer.GetActiveCamera()
        b = self.scene.visible_bounds()
        if b is None:
            set_view(cam, STANDARD_VIEWS["iso"][0], (0, 0, 1), (-50, 50, -50, 50, -10, 10))
        else:
            d = tf.normalize(tf.sub(cam.GetPosition(), cam.GetFocalPoint()))
            if self.renderer.GetActiveCamera().GetDistance() < 1e-6:
                d = STANDARD_VIEWS["iso"][0]
            set_view(cam, d, cam.GetViewUp(), b)
        self.render()

    def view_normal_to(self, normal_world: tf.Vec, xdir_world: tf.Vec, bounds=None) -> None:
        up = tf.cross(normal_world, xdir_world)
        set_view(self.renderer.GetActiveCamera(), normal_world, up, bounds or self.scene.visible_bounds())
        self.render()

    def camera_state(self) -> dict:
        cam = self.renderer.GetActiveCamera()
        return {"position": cam.GetPosition(), "focal": cam.GetFocalPoint(), "up": cam.GetViewUp(),
                "parallel": bool(cam.GetParallelProjection()), "scale": cam.GetParallelScale(), "angle": cam.GetViewAngle()}

    def _orbit(self, dx: float, dy: float) -> None:
        cam = self.renderer.GetActiveCamera()
        cam.Azimuth(-dx * 0.35)
        cam.Elevation(dy * 0.35)
        cam.OrthogonalizeViewUp()

    def _pan(self, dx: float, dy: float) -> None:
        cam = self.renderer.GetActiveCamera()
        wpp = world_per_pixel(self.renderer, cam.GetFocalPoint()) * self._ratio()
        up = tf.normalize(cam.GetViewUp())
        d = tf.normalize(cam.GetDirectionOfProjection())
        right = tf.cross(d, up)
        move = tf.add(tf.scale(right, -dx * wpp), tf.scale(up, dy * wpp))
        cam.SetFocalPoint(*tf.add(cam.GetFocalPoint(), move))
        cam.SetPosition(*tf.add(cam.GetPosition(), move))

    def _zoom_at(self, x: float, y: float, factor: float) -> None:
        cam = self.renderer.GetActiveCamera()
        before = self._focal_plane_point(x, y)
        if cam.GetParallelProjection():
            cam.SetParallelScale(max(1e-3, cam.GetParallelScale() / factor))
        else:
            cam.Dolly(factor)
        after = self._focal_plane_point(x, y)
        if before is not None and after is not None:
            shift = tf.sub(before, after)
            cam.SetFocalPoint(*tf.add(cam.GetFocalPoint(), shift))
            cam.SetPosition(*tf.add(cam.GetPosition(), shift))

    def _focal_plane_point(self, x: float, y: float):
        cam = self.renderer.GetActiveCamera()
        o, d = display_ray(self.renderer, x, y)
        return ray_plane(o, d, cam.GetFocalPoint(), tf.normalize(cam.GetDirectionOfProjection()))

    # ================================================================ conversions
    def _ratio(self) -> float:
        return float(self.vtk.devicePixelRatioF() or 1.0)

    def _display(self, pos) -> tuple[float, float]:
        r = self._ratio()
        return pos.x() * r, (self.vtk.height() - pos.y() - 1) * r

    def _qt_point(self, display_xy) -> QPoint:
        r = self._ratio()
        return QPoint(int(display_xy[0] / r), int(self.vtk.height() - 1 - display_xy[1] / r))

    def in_widget_zone(self, pos) -> bool:
        """Zone du ViewCube (coin supérieur droit) : événements laissés au widget VTK."""
        return pos.x() > self.vtk.width() - 125 and pos.y() < 125

    # ================================================================ sélection 3D
    def pick(self, pos) -> dict | None:
        x, y = self._display(pos)
        self.picker.InitializePickList()
        for a in self.scene.surface_actors():
            self.picker.AddPickList(a)
        if not self.picker.Pick(x, y, 0.0, self.renderer):
            return None
        actor = self.picker.GetActor()
        pid = self.scene.part_of_actor(actor)
        if pid is None or pid not in self.doc.assembly.nodes:
            return None
        ds = self.picker.GetDataSet()
        cell = self.picker.GetCellId()
        face = -1
        if ds is not None and cell >= 0:
            arr = ds.GetCellData().GetArray("face_id")
            if arr is not None:
                face = int(arr.GetValue(cell))
        world = tuple(self.picker.GetPickPosition())
        m = from_vtk_matrix(actor.GetUserMatrix()) if actor.GetUserMatrix() is not None else tf.identity()
        local = tf.apply_point(tf.inverse(m), world)
        return {"part_id": pid, "face": face, "world": world, "local": local, "matrix": m}

    def _connector_at(self, hit: dict) -> Connector | None:
        part = self.doc.assembly.part(hit["part_id"])
        prov = self.doc.provider
        topo = prov.topology(part)
        cands = []
        if hit["face"] >= 0:
            cands += face_connectors(topo, hit["face"])
        cands += anchor_connectors(prov.info(part).anchors)
        radius = self.ctl.settings.assembly.magnet_radius_px * world_per_pixel(self.renderer, hit["world"]) * self._ratio()
        c = nearest(cands, hit["local"], radius)
        if c is not None:
            return c
        if hit["face"] >= 0:
            info = topo.face_infos()[hit["face"]]
            if info.kind == "plane":
                return Connector("point", hit["local"], info.normal, info.xdir or tf.any_perpendicular(info.normal), "Point", hit["face"])
            fc = [c for c in face_connectors(topo, hit["face"])]
            if fc:
                return nearest(fc, hit["local"])
        return None

    # ================================================================ événements souris
    def on_press(self, ev) -> None:
        self.vtk.setFocus()
        pos = ev.position()
        self.press = {"pos": pos, "button": ev.button(), "mods": ev.modifiers(), "moved": False, "t": time.time()}
        x, y = self._display(pos)
        if ev.button() == Qt.LeftButton and self.tool == "select":
            item = self._dim_item_at(x, y)
            if item is not None:
                self.press["dim"] = item
                return
            handle = self.gizmo.hit(self.overlay, x, y)
            if handle is not None:
                self._start_drag(handle, x, y)
                return
        if ev.button() == Qt.RightButton and self.tool == "select":
            self.press["dim_menu"] = self._dim_item_at(x, y)
        action = self._camera_action(ev.button(), ev.modifiers())
        self.cam_op = action
        self.press["last"] = pos

    def _camera_action(self, button, mods) -> str | None:
        preset = self.ctl.settings.display.mouse_preset
        if preset == "solidworks":
            if button == Qt.MiddleButton:
                return "pan" if mods & Qt.ControlModifier else "orbit"
            return None
        if preset == "fusion":
            if button == Qt.MiddleButton:
                return "orbit" if mods & Qt.ShiftModifier else "pan"
            return None
        if button == Qt.LeftButton:
            return "orbit"
        if button in (Qt.MiddleButton, Qt.RightButton):
            return "pan"
        return None

    def on_move(self, ev) -> None:
        pos = ev.position()
        if self.drag is not None:
            self._update_drag(*self._display(pos))
            return
        if self.press is not None:
            last = self.press.get("last", self.press["pos"])
            dx, dy = pos.x() - last.x(), pos.y() - last.y()
            total = abs(pos.x() - self.press["pos"].x()) + abs(pos.y() - self.press["pos"].y())
            if total > 3:
                self.press["moved"] = True
            if self.cam_op and self.press["moved"]:
                if self.cam_op == "orbit":
                    self._orbit(dx, dy)
                else:
                    self._pan(dx, dy)
                self.press["last"] = pos
                self.render()
            return
        self._hover_pos = pos
        if not self._hover_timer.isActive():
            self._hover_timer.start()

    def on_release(self, ev) -> None:
        if self.drag is not None:
            self._finish_drag()
            self.press = None
            return
        press = self.press
        self.press = None
        self.cam_op = None
        if press is None:
            return
        if press.get("dim") is not None and not press["moved"]:
            self._open_dim_editor(press["dim"])
            return
        if press["moved"]:
            return
        if press.get("dim_menu") is not None:
            self.dim_context_menu(press["dim_menu"], self.vtk.mapToGlobal(press["pos"].toPoint()))
            return
        if press["button"] == Qt.RightButton:
            self._right_click(press["pos"], ev)
            return
        if press["button"] != Qt.LeftButton:
            return
        hit = self.pick(press["pos"])
        if self.tool == "mate":
            self._mate_click(hit)
        elif self.tool == "drill":
            if hit is not None:
                self.drillRequested.emit(hit["part_id"], hit["face"], tuple(hit["local"]))
        elif self.tool == "measure":
            self._measure_click(hit)
        else:
            add = bool(press["mods"] & (Qt.ShiftModifier | Qt.ControlModifier))
            if hit is None:
                if not add:
                    self.ctl.select([])
                return
            target = self.ctl.pick_target(hit["part_id"])
            if hit["face"] >= 0:
                self.last_face = (hit["part_id"], hit["face"])
            self.ctl.select([target], add=add)

    def _right_click(self, pos, ev) -> None:
        if self.tool != "select":
            self.set_tool("select")
            return
        hit = self.pick(pos)
        if hit is not None:
            target = self.ctl.pick_target(hit["part_id"])
            if target not in self.ctl.selection:
                self.ctl.select([target])
        self.contextMenuRequested.emit(self.vtk.mapToGlobal(pos.toPoint()))

    def on_double_click(self, ev) -> None:
        hit = self.pick(ev.position())
        if hit is None or hit["face"] < 0:
            self.fit()
            return
        part = self.doc.assembly.part(hit["part_id"])
        info = self.doc.provider.topology(part).face_infos()[hit["face"]]
        if info.kind != "plane":
            return
        self.last_face = (part.id, hit["face"])
        m = hit["matrix"]
        n = tf.normalize(tf.apply_vector(m, info.normal))
        x = tf.normalize(tf.apply_vector(m, info.xdir or tf.any_perpendicular(info.normal)))
        b = self.doc.provider.world_bounds(self.doc.assembly, part)
        self.view_normal_to(n, x, (b[0], b[3], b[1], b[4], b[2], b[5]))
        self.ctl.status("Vue perpendiculaire à la face (double-clic) — prêt pour le perçage", 4000)

    def on_wheel(self, ev) -> None:
        steps = ev.angleDelta().y() / 120.0
        if self.ctl.settings.display.invert_zoom:
            steps = -steps
        x, y = self._display(ev.position())
        self._zoom_at(x, y, 1.18 ** steps)
        self.render()

    def _do_hover(self) -> None:
        pos = self._hover_pos
        if pos is None or self.press is not None:
            return
        x, y = self._display(pos)
        changed = False
        if self.tool == "select" and self.gizmo.visible:
            changed |= self.gizmo.set_hover(self.gizmo.hit(self.overlay, x, y))
        hit = self.pick(pos)
        changed |= self.scene.set_hover(hit["part_id"] if hit else None)
        if self.tool in ("mate", "drill", "measure"):
            self._update_marker(hit)
            changed = True
        if changed:
            self.render()

    # ================================================================ glisser-déposer depuis la bibliothèque
    def on_drop(self, uid: str, pos) -> None:
        """Dépose un composant : s'il tombe sur une face plane, il y est aimanté directement (cotes aux bords)."""
        hit = self.pick(pos)
        new_id = self.ctl.insert_library(uid)
        if new_id is None or hit is None or hit["face"] < 0:
            return
        part = self.doc.assembly.part(hit["part_id"])
        info = self.doc.provider.topology(part).face_infos()[hit["face"]]
        if info.kind != "plane":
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
        if self.tool == "mate":
            c = self._connector_at(hit)
        else:
            part = self.doc.assembly.part(hit["part_id"])
            info = self.doc.provider.topology(part).face_infos()[hit["face"]] if hit["face"] >= 0 else None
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
        label = {"anchor": "Ancre", "face_center": "Centre de face", "hole_center": "Centre de perçage", "circle_center": "Centre de cercle",
                 "edge_mid": "Milieu d'arête", "vertex": "Sommet", "axis": "Axe", "point": "Point"}.get(c.kind, c.kind)
        self.tool_label.setText(f"{TOOL_HINTS[self.tool]}   —   {label}{(' : ' + c.label) if c.label and c.kind == 'anchor' else ''}")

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
            self.mate_first = {"node": node_id, "frame": frame}
            self.scene.set_ghosted([])
            self.ctl.select([node_id])
            self.ctl.status(f"Pièce mobile : {asm.node(node_id).name} — cliquez maintenant le connecteur cible", 6000)
            return
        node_id = self.mate_first["node"]
        if part_id == node_id or part_id in asm.descendants(node_id):
            self.ctl.status("Choisissez un connecteur sur une autre pièce", 4000)
            return
        part = asm.part(part_id)
        support = None
        if c.face is not None and c.face >= 0:
            info = self.doc.provider.topology(part).face_infos()[c.face]
            if info.kind == "plane" and abs(tf.dot(tf.normalize(info.normal), tf.normalize(c.normal))) > 0.9999:
                support = (info.center, info.normal, info.xdir or tf.any_perpendicular(info.normal), info.uv_bounds)
        elif hit["face"] >= 0:
            info = self.doc.provider.topology(part).face_infos()[hit["face"]]
            if info.kind == "plane" and abs(tf.dot(tf.normalize(info.normal), tf.normalize(c.normal))) > 0.9999:
                support = (info.center, info.normal, info.xdir or tf.any_perpendicular(info.normal), info.uv_bounds)
        cmd = C.MateNodes(node_id, self.mate_first["frame"], part_id, (c.origin, c.normal, c.xdir), support=support,
                          dim_mode=self.ctl.settings.assembly.edge_dim_mode)
        self.mate_first = None
        if self.ctl.run(cmd):
            self.ctl.select([node_id])
            self.show_hud(node_id)

    def show_hud(self, node_id: str) -> None:
        self.hud_node = node_id
        rel = self.doc.assembly.node(node_id).constraint
        self.hud_title.setText(f"Aimant : {self.doc.assembly.node(node_id).name}")
        self.hud_offset.blockSignals(True)
        self.hud_offset.setValue(rel.offset if rel is not None else 0.0)
        self.hud_offset.blockSignals(False)
        self.hud.adjustSize()
        self.hud.move(max(8, (self.vtk.width() - self.hud.width()) // 2), 10)
        self.hud.show()
        self.hud.raise_()

    def hide_hud(self) -> None:
        self.hud_node = None
        self.hud.hide()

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
    def _measure_click(self, hit) -> None:
        if hit is None or hit["face"] < 0:
            return
        from ..core import geometry as geo
        from ..core.analysis import measure

        part = self.doc.assembly.part(hit["part_id"])
        face = self.doc.provider.topology(part).faces[hit["face"]]
        shape = geo.moved(face, hit["matrix"])
        if self.measure_first is None:
            self.measure_first = {"shape": shape, "name": part.name}
            self.ctl.status(f"Entité A : face de {part.name} — cliquez l'entité B", 5000)
            return
        try:
            m = measure(self.measure_first["shape"], shape)
        except Exception as exc:
            self.ctl.error("Mesure", str(exc))
            self.measure_first = None
            return
        segs = [(m.point_a, m.point_b)]
        self.measure_mapper.SetInputData(lines_polydata(segs))
        self.measure_actor.SetVisibility(True)
        lines = [f"A : {self.measure_first['name']}   B : {part.name}"] + m.lines()
        self.measure_first = None
        self.measureDone.emit(lines)
        self.render()

    # ================================================================ Gizmo
    def _selection_center(self):
        ids = [i for i in self.ctl.selection if i in self.doc.assembly.nodes]
        if not ids:
            return None
        from ..core import geometry as geo

        b = geo.bounds_union(filter(None, (self.doc.provider.node_world_bounds(self.doc.assembly, i) for i in ids)))
        return geo.bounds_center(b) if b else None

    def _update_gizmo(self) -> None:
        center = self._selection_center() if self.tool == "select" else None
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
        self.drag = {
            "handle": handle,
            "ids": ids,
            "center": center,
            "parts": {p.id: asm.world(p.id) for nid in ids for p in asm.parts_under(nid)},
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

    def _update_drag(self, x: float, y: float) -> None:
        dr = self.drag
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
        self.drag_label.setText(text + "   (saisie clavier : valeur + Entrée)")
        self.drag_label.adjustSize()
        qp = self._qt_point((x, y))
        self.drag_label.move(qp.x() + 18, qp.y() + 18)
        self.drag_label.show()
        self.drag_label.raise_()
        self.render()

    def _finish_drag(self, cancel: bool = False) -> None:
        dr = self.drag
        self.drag = None
        self.gizmo.active = None
        self.drag_label.hide()
        if dr is None:
            return
        if not cancel and not tf.is_close(dr["delta"], tf.identity()):
            label = "Pivoter" if dr["handle"][0] == "ring" else "Déplacer"
            self.ctl.run(C.MoveBy(dr["ids"], dr["delta"], label=label))
        else:
            self.scene.update_matrices(self.doc)
            if self.explode_factor > 0:
                self.scene.set_offsets(self.doc, explosion_offsets(self.doc, self.explode_factor))
            self._update_gizmo()
            self.render()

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
        sel = self.ctl.selection
        if len(sel) != 1 or sel[0] not in self.doc.assembly.nodes:
            return
        node = self.doc.assembly.node(sel[0])
        rel = node.constraint
        if not isinstance(rel, SupportRelation) or rel.target not in self.doc.assembly.nodes:
            return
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
            self.dim_items.append({"axis": dl["axis"], "value": dl["value"], "mid": mid, "actor": ta, "node": node.id,
                                   "tooltip": f"Bord {ref} ({'centre' if mode == 'center' else 'bord extérieur'})"})
        self.dim_mapper.SetInputData(lines_polydata(segs))
        self.dim_actor.SetVisibility(True)
        self._update_dim_labels()

    def _update_dim_labels(self) -> None:
        for it in self.dim_items:
            d = world_to_display(self.renderer, it["mid"])
            it["actor"].SetPosition(d[0], d[1])

    def _dim_item_at(self, x: float, y: float):
        for it in self.dim_items:
            bb = [0.0, 0.0, 0.0, 0.0]
            it["actor"].GetBoundingBox(self.overlay, bb)
            if bb[0] - 3 <= x <= bb[1] + 3 and bb[2] - 3 <= y <= bb[3] + 3:
                return it
        return None

    def _open_dim_editor(self, item) -> None:
        self._dim_edit_item = item
        d = world_to_display(self.renderer, item["mid"])
        qp = self._qt_point((d[0], d[1]))
        self.dim_edit.setText(f"{item['value']:.2f}")
        self.dim_edit.move(qp.x() - 45, qp.y() - 12)
        self.dim_edit.show()
        self.dim_edit.raise_()
        self.dim_edit.setFocus()
        self.dim_edit.selectAll()

    def _commit_dim_edit(self) -> None:
        item = self._dim_edit_item
        self.dim_edit.hide()
        if item is None:
            return
        try:
            value = float(self.dim_edit.text().replace(",", ".").replace("mm", "").strip())
        except ValueError:
            self.ctl.status("Valeur de cote invalide", 3000)
            return
        key = "du" if item["axis"] == "u" else "dv"
        self.ctl.run(C.SetRelation(item["node"], {key: value}, label="Cote au bord"))

    def dim_context_menu(self, item, global_pos) -> None:
        node = self.doc.assembly.node(item["node"])
        rel = node.constraint
        axis = item["axis"]
        menu = QMenu(self)
        names = ("Bord gauche", "Bord droit") if axis == "u" else ("Bord bas", "Bord haut")
        for ref, label in zip(("min", "max"), names):
            a = QAction(label, menu)
            a.setCheckable(True)
            a.setChecked((rel.ref_u if axis == "u" else rel.ref_v) == ref)
            a.triggered.connect(lambda _c=False, r=ref: self.ctl.run(C.SetEdgeReference(node.id, axis, ref=r)))
            menu.addAction(a)
        menu.addSeparator()
        for mode, label in (("center", "Coter le centre du composant"), ("edge", "Coter le bord extérieur")):
            a = QAction(label, menu)
            a.setCheckable(True)
            a.setChecked((rel.mode_u if axis == "u" else rel.mode_v) == mode)
            a.triggered.connect(lambda _c=False, m=mode: self.ctl.run(C.SetEdgeReference(node.id, axis, mode=m)))
            menu.addAction(a)
        menu.addSeparator()
        menu.addAction("Centrer sur la paroi", lambda: self.ctl.run(C.CenterOnSupport(node.id, axis)))
        menu.exec(global_pos)

    # ================================================================ clavier
    def on_key(self, ev) -> None:
        key = ev.key()
        text = ev.text()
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
                self.drag_label.setText(f"Valeur : {t or '…'}   (Entrée pour appliquer, Échap pour annuler)")
                self.drag_label.adjustSize()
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
        elif key == Qt.Key_Escape:
            if self.tool != "select":
                self.set_tool("select")
            else:
                self.hide_hud()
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
        self.render()

    def _toggle_keepout(self, on: bool) -> None:
        self.scene.set_keepout_visible(self.doc, on)
        self.render()

    def _update_section(self, *_):
        on = self.section_check.isChecked()
        if not on:
            self.scene.set_section(False)
            self.section_value.setText("")
            self.renwin.Render()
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
        self.renwin.Render()

    def _update_explode(self, value: int) -> None:
        self.explode_factor = value / 100.0
        self.scene.set_offsets(self.doc, explosion_offsets(self.doc, self.explode_factor))
        self.render()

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
        self.render()

    def grab_image(self, path) -> None:
        """Capture du rendu courant (vérifications automatiques, --selftest)."""
        from vtkmodules.vtkIOImage import vtkPNGWriter
        from vtkmodules.vtkRenderingCore import vtkWindowToImageFilter

        self.renwin.Render()
        w2i = vtkWindowToImageFilter()
        w2i.SetInput(self.renwin)
        w2i.ReadFrontBufferOff()
        w2i.Update()
        wr = vtkPNGWriter()
        wr.SetFileName(str(path))
        wr.SetInputConnection(w2i.GetOutputPort())
        wr.Write()

    def shutdown(self) -> None:
        try:
            self.cube.Off()
            self.axes_widget.SetEnabled(0)
            self.renwin.Finalize()
        except Exception:
            pass


def _vsep() -> QFrame:
    f = QFrame()
    f.setFrameShape(QFrame.VLine)
    f.setStyleSheet("color:#d9dee6;")
    return f
