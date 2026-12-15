"""Fenêtre « Export 2D » : plan SVG ou DXF à l'échelle, image PNG. Pièces et sous-pièces à cocher, orientation, aperçu.

La fenêtre n'est pas modale : on peut changer de face, masquer ou déplacer une pièce dans la vue 3D. Rien n'est recalculé quand on
coche une case ou change un réglage : l'aperçu est marqué « périmé » et « Générer l'aperçu » (F5) lance un seul calcul pour tous les
réglages. Les calculs se font dans le processus de calcul (:mod:`src.core.worker`) : la fenêtre répond toujours, et « Annuler »
arrête vraiment. Les boutons « Enregistrer » utilisent toujours les réglages actuels, aperçu généré ou non.
"""
from __future__ import annotations

import copy
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..core import crashlog
from ..core import exporters as X
from ..core import transform as tf
from ..core.exporters.mesh_export import safe_filename
from ..core.exporters.projection import VIEWS, Drawing, add_axes, add_dimensions
from ..core.exporters.subset import Keep
from ..core.tasks import document_state
from ..render import gl_support
from ..render.camera import camera_frame
from .background import Job
from .drawing_view import DrawingView, drawing_to_image
from .export_tree import ExportTree, keep_label
from .icons import icon

#: orientation -> (libellé, icône, ligne, colonne) ; disposition en développé, comme un cube déplié
ORIENTATIONS = {
    "top": ("Dessus", "view_top", 0, 1),
    "left": ("Gauche", "view_left", 1, 0),
    "front": ("Face Avant", "view_front", 1, 1),
    "right": ("Droite", "view_right", 1, 2),
    "back": ("Face Arrière", "view_back", 1, 3),
    "bottom": ("Dessous", "view_bottom", 2, 1),
}
EXTRA_ORIENTATIONS = {
    "face": ("Face sélectionnée", "footprint"),
    "iso": ("Isométrique", "view_iso"),
    "camera": ("Vue actuelle", "camera"),
}
RESOLUTIONS = [("1280 × 720 (HD)", (1280, 720)), ("1920 × 1080 (Full HD)", (1920, 1080)), ("2560 × 1440 (2K)", (2560, 1440)),
               ("3840 × 2160 (4K)", (3840, 2160)), ("Personnalisée…", None)]
STYLES = [("Ombré + Arêtes (3D)", "3d"), ("Dessin technique vectoriel lissé (2D)", "2d")]
BACKGROUNDS = [("Transparent (alpha)", True), ("Blanc uni", False)]
PREVIEW_SIDE = 1100  # côté le plus long de l'aperçu d'une image 3D
PATIENCE = 2.0  # un calcul périmé plus vieux que cela est interrompu plutôt qu'attendu


@dataclass
class _Request:
    """Demande au processus de calcul."""

    key: tuple  # décrit entièrement le résultat : deux demandes de même clé donnent la même chose
    task: str
    payload: Callable[[], dict[str, Any]]
    received: Callable[[tuple, Any], None]
    saving: bool = False  # enregistrement : jamais remplacé par une demande plus récente

    @property
    def slow(self) -> bool:
        return self.key[0] == "plan" and self.key[-1]  # courbes exactes


class Export2DDialog(QDialog):
    def __init__(self, controller, viewport, parent=None):
        super().__init__(parent)
        self.ctl = controller
        self.viewport = viewport
        self.setWindowTitle("Export 2D (SVG / DXF / PNG)")
        self.setWindowIcon(icon("export2d"))
        self.setWindowFlag(Qt.WindowMaximizeButtonHint, True)
        self.resize(1240, min(900, self.screen().availableSize().height() - 60))
        self._revision = 0  # change avec le projet : un plan calculé avant n'est plus valable
        self._plan: tuple | None = None  # (clé, projection sans axes ni cotes)
        self._shot: tuple | None = None  # (clé, aperçu de l'image 3D)
        self._drawing: Drawing | None = None
        self._job: Job | None = None
        self._current: _Request | None = None
        self._started = 0.0
        self._queued: _Request | None = None  # prochain aperçu : seul le dernier demandé compte
        self._saves: list[_Request] = []  # images à enregistrer, toutes honorées
        self._after: Callable | None = None  # enregistrement du plan demandé avant la fin de son calcul
        self._stopped = False
        self._dirty = False  # réglages changés depuis le dernier aperçu
        self._generated: tuple | None = None  # réglages du dernier aperçu demandé
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(120)
        self._timer.timeout.connect(self.update_preview)
        lay = QHBoxLayout(self)
        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.addWidget(self._parts_box(), 1)
        left.addWidget(self._orientation_box())
        left.addWidget(self._output_tabs())
        side = QWidget()
        side.setLayout(left)
        side.setFixedWidth(360)
        lay.addWidget(side)
        lay.addLayout(self._right_side(), 1)
        QShortcut(QKeySequence(Qt.Key_F5), self, activated=self.update_preview)
        controller.documentChanged.connect(lambda _p: self._on_document())
        controller.documentReset.connect(self._on_document)
        viewport.facePicked.connect(lambda _p, _f: self._on_face())
        self._sync_fit()
        self._update_buttons()

    # ---------------------------------------------------------------- construction
    def _right_side(self) -> QVBoxLayout:
        right = QVBoxLayout()
        head = QHBoxLayout()
        self.size_label = QLabel()
        self.size_label.setObjectName("title")
        head.addWidget(self.size_label, 1)
        fit = QToolButton()
        fit.setIcon(icon("fit"))
        fit.setToolTip("Voir toute la feuille (double-clic)")
        head.addWidget(fit)
        right.addLayout(head)
        self.preview = DrawingView()
        fit.clicked.connect(lambda: self.preview.fit())
        right.addWidget(self.preview, 1)
        running = QHBoxLayout()
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(True)
        self.cancel_button = QPushButton("Annuler")
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.clicked.connect(lambda: self.cancel() if self._job is not None else self._retry())
        for w in (self.progress, self.cancel_button):
            policy = w.sizePolicy()
            policy.setRetainSizeWhenHidden(True)
            w.setSizePolicy(policy)
            w.hide()
        running.addWidget(self.progress, 1)
        running.addWidget(self.cancel_button)
        right.addLayout(running)
        self.info = QLabel()
        self.info.setObjectName("hint")
        self.info.setWordWrap(True)
        right.addWidget(self.info)
        row = QHBoxLayout()
        close = QPushButton("Fermer")
        close.setAutoDefault(False)
        close.clicked.connect(lambda: self.close())
        row.addWidget(close)
        row.addStretch(1)
        self.generate_button = QPushButton("Générer l'aperçu")
        self.generate_button.setIcon(icon("refresh"))
        self.generate_button.setToolTip("Calcule l'aperçu avec tous les réglages actuels, en une fois (F5).\n"
                                        "Cocher des cases ou changer l'orientation ne lance aucun calcul.")
        self.generate_button.setAutoDefault(False)
        self.generate_button.clicked.connect(self.update_preview)
        row.addWidget(self.generate_button)
        self.dxf_button = QPushButton("Enregistrer en DXF")
        self.svg_button = QPushButton("Enregistrer en SVG (1:1 mm)")
        self.png_button = QPushButton("Enregistrer en PNG")
        for b, fmt in ((self.dxf_button, "dxf"), (self.svg_button, "svg"), (self.png_button, "png")):
            primary = fmt != "dxf"
            b.setObjectName("primary" if primary else "")
            b.setIcon(icon("export", "#ffffff" if primary else None))
            b.setAutoDefault(False)
            b.clicked.connect(lambda _c=False, f=fmt: self.save(f))
            row.addWidget(b)
        right.addLayout(row)
        return right

    def _parts_box(self) -> QGroupBox:
        g = QGroupBox("Pièces et sous-pièces à exporter")
        v = QVBoxLayout(g)
        self.parts = ExportTree(self.ctl)
        self.parts.changed.connect(self._stale)
        v.addWidget(self.parts)
        return g

    def _orientation_box(self) -> QGroupBox:
        g = QGroupBox("Orientation")
        v = QVBoxLayout(g)
        grid = QGridLayout()
        grid.setSpacing(4)
        self.view_group = QButtonGroup(self)
        self.view_buttons: dict[str, QToolButton] = {}
        for code, (label, ic, r, c) in ORIENTATIONS.items():
            grid.addWidget(self._view_button(code, label, ic, Qt.ToolButtonTextUnderIcon, QSize(22, 22)), r, c)
        for c in range(4):
            grid.setColumnStretch(c, 1)
        v.addLayout(grid)
        row = QGridLayout()
        row.setSpacing(4)
        for i, (code, (label, ic)) in enumerate(EXTRA_ORIENTATIONS.items()):
            b = self._view_button(code, label, ic, Qt.ToolButtonTextBesideIcon, QSize(18, 18))
            row.addWidget(b, *((0, 0, 1, 2) if i == 0 else (1, i - 1)))
        v.addLayout(row)
        self.view_buttons["face"].setToolTip("Face plane cliquée en dernier dans la vue 3D (cette fenêtre reste ouverte)")
        return g

    def _view_button(self, code: str, label: str, ic: str, style, size: QSize) -> QToolButton:
        b = QToolButton()
        b.setText(label)
        b.setIcon(icon(ic))
        b.setIconSize(size)
        b.setToolButtonStyle(style)
        b.setCheckable(True)
        b.setObjectName("choice")
        b.setSizePolicy(b.sizePolicy().Policy.Expanding, b.sizePolicy().Policy.Fixed)
        b.clicked.connect(lambda _c=False, k=code: self.set_view(k))
        self.view_group.addButton(b)
        self.view_buttons[code] = b
        return b

    def _output_tabs(self) -> QTabWidget:
        self.tabs = QTabWidget()
        plan = QWidget()
        v = QVBoxLayout(plan)
        self.hidden = QCheckBox("Arêtes cachées en pointillés")
        self.axes = QCheckBox("Croix d'axes sur les perçages")
        self.dims = QCheckBox("Cotes (encombrement L × H et diamètres)")
        self.layers = QCheckBox("Calques groupés pour Visio (SVG)")
        self.layers.setToolTip("Un groupe par nature de trait : contours, perçages, axes, arêtes cachées, cotes")
        self.exact = QCheckBox("Haute précision courbes exactes (plus lent)")
        self.exact.setToolTip("Cercles et droites sont toujours exacts. Cette option ne change que les ellipses et les courbes libres,\n"
                              "approchées sinon à 0,05 mm près. Sur un modèle fournisseur, compter jusqu'à cent fois plus de temps.")
        for c in (self.axes, self.dims, self.layers):
            c.setChecked(True)
        for c in (self.hidden, self.axes, self.dims, self.layers, self.exact):
            c.toggled.connect(lambda _on: self._stale())
            v.addWidget(c)
        v.addStretch(1)
        self.tabs.addTab(plan, icon("ruler"), "Plan SVG / DXF")
        picture = QWidget()
        f = QFormLayout(picture)
        self.resolution = QComboBox()
        for label, size in RESOLUTIONS:
            self.resolution.addItem(label, size)
        self.resolution.setCurrentIndex(1)
        f.addRow("Résolution", self.resolution)
        self.width_px, self.height_px = QSpinBox(), QSpinBox()
        for s, value in ((self.width_px, 1920), (self.height_px, 1080)):
            s.setRange(64, 8192)
            s.setSuffix(" px")
            s.setValue(value)
            s.valueChanged.connect(lambda _v: self._stale())
        size_row = QHBoxLayout()
        size_row.addWidget(self.width_px)
        size_row.addWidget(QLabel("×"))
        size_row.addWidget(self.height_px)
        f.addRow("L × H", size_row)
        self.style_box, self.background = QComboBox(), QComboBox()
        for box, choices, label in ((self.style_box, STYLES, "Style"), (self.background, BACKGROUNDS, "Fond")):
            for text, value in choices:
                box.addItem(text, value)
            box.currentIndexChanged.connect(lambda _i: (self._sync_fit(), self._stale()))
            f.addRow(label, box)
        self.fit_all = QPushButton("Cadrer l'ensemble")
        self.fit_all.setIcon(icon("fit"))
        self.fit_all.setCheckable(True)
        self.fit_all.setAutoDefault(False)
        self.fit_all.toggled.connect(lambda _on: self._stale())
        f.addRow("Cadrage", self.fit_all)
        note = QLabel("En style 2D, arêtes cachées, axes et cotes suivent l'onglet « Plan ».")
        note.setObjectName("hint")
        note.setWordWrap(True)
        f.addRow(note)
        self.resolution.currentIndexChanged.connect(lambda _i: self._on_resolution())
        self._on_resolution()
        self.tabs.addTab(picture, icon("png"), "Image PNG")
        self.tabs.currentChanged.connect(lambda _i: self._on_tab())
        return self.tabs

    # ---------------------------------------------------------------- état
    def start(self, ids: list[str] | None = None, view: str | None = None, keep: Keep | None = None, output: str | None = None) -> None:
        """(Ré)ouvre la fenêtre sur des pièces (``ids``) ou des sous-pièces (``keep``) ; rien = tout ce qui est visible."""
        if output is not None:
            self.tabs.setCurrentIndex(1 if output == "png" else 0)
        if keep is not None:
            self.parts.set_keep(keep)
        else:
            self.parts.check(ids)
        self.set_view(view or self.view)
        self._timer.start()  # demande explicite (menu, clic droit) : un premier aperçu, comme à l'ouverture

    def check(self, ids: list[str] | None) -> None:
        self.parts.check(ids)

    def checked_ids(self) -> list[str]:
        return list(self.parts.keep())

    @property
    def image_mode(self) -> bool:
        return self.tabs.currentIndex() == 1

    @property
    def needs_plan(self) -> bool:
        return not self.image_mode or self.style_box.currentData() == "2d"

    def pixels(self) -> tuple[int, int]:
        return self.resolution.currentData() or (self.width_px.value(), self.height_px.value())

    def _on_resolution(self) -> None:
        size = self.resolution.currentData()
        for s, v in zip((self.width_px, self.height_px), size or (None, None)):
            s.setEnabled(size is None)
            if v is not None:
                s.setValue(v)
        self._stale()

    def _on_tab(self) -> None:
        self.preview._zoomed = False
        self._update_buttons()
        self._stale()

    @crashlog.guarded("Export 2D")
    def _on_document(self) -> None:
        self._revision += 1
        if self.isVisible():  # fermée, elle sera remplie à sa réouverture
            self.parts.follow_document()
            self._stale()

    def _stale(self) -> None:
        """Un réglage a changé : rien n'est recalculé avant « Générer l'aperçu ». On peut tout cocher tranquillement."""
        if not self.isVisible() or not hasattr(self, "generate_button"):
            return
        if self._signature() == self._generated:  # signal sans changement réel (rafraîchissement de la liste…)
            return
        self._dirty = True
        self._mark_generate(True)
        self.info.setText("Réglages modifiés : « Générer l'aperçu » (F5) recalcule l'aperçu en une fois. "
                          "Les boutons « Enregistrer » utilisent toujours les réglages actuels.")
        self._update_buttons()

    def _signature(self) -> tuple:
        """Tous les réglages qui changent l'aperçu (la caméra de la « Vue actuelle » est relue à chaque génération)."""
        try:
            scene = self._scene_key()
        except ValueError as exc:
            scene = ("?", str(exc))
        return (scene, self.image_mode, self.hidden.isChecked(), self.axes.isChecked(), self.dims.isChecked(), self.layers.isChecked(),
                self.exact.isChecked(), self.pixels(), self.style_box.currentData(), self.background.currentData(), self.fit_all.isChecked())

    def _mark_generate(self, stale: bool) -> None:
        b = self.generate_button
        if (b.objectName() == "primary") != stale:
            b.setObjectName("primary" if stale else "")
            b.setIcon(icon("refresh", "#ffffff" if stale else None))
            b.style().unpolish(b)
            b.style().polish(b)

    def _sync_fit(self) -> None:
        """« Cadrer l'ensemble » ne change que la « Vue actuelle » en image 3D : les autres orientations le sont toujours."""
        camera = self.view == "camera" and self.style_box.currentData() == "3d"
        self.fit_all.setEnabled(camera)
        self.fit_all.setToolTip("Recentre l'image sur toutes les pièces cochées (8 % de marge), dans l'orientation de la vue 3D.\n"
                                "Sans lui, l'image reprend le cadrage de la vue 3D, sans rien couper." if camera else
                                "Les vues standard, isométrique et face sélectionnée sont toujours cadrées sur l'ensemble (8 % de marge).\n"
                                "Ce bouton sert à l'orientation « Vue actuelle » en style 3D.")

    # ---------------------------------------------------------------- orientation
    @property
    def view(self) -> str:
        return next((k for k, b in self.view_buttons.items() if b.isChecked()), "front")

    def set_view(self, code: str) -> None:
        self.view_buttons[code if code in self.view_buttons else "front"].setChecked(True)
        self.preview._zoomed = False
        self._sync_fit()
        self._stale()

    def _on_face(self) -> None:
        if self.isVisible() and self.view == "face":
            self._stale()

    def _frame(self) -> tuple[tf.Vec, tf.Vec, str]:
        """(direction vers l'observateur, axe horizontal de la feuille, titre)."""
        view = self.view
        if view in VIEWS:
            return VIEWS[view]
        if view == "camera":
            d, x = camera_frame(self.viewport.renderer.GetActiveCamera())
            return d, x, "Vue actuelle"
        from ..core.workshop import FaceFrame

        face = self.viewport.last_face
        doc = self.ctl.document
        if face is None or face[0] not in doc.assembly.nodes:
            raise ValueError("Cliquez d'abord une face plane dans la vue 3D : cette fenêtre peut rester ouverte.")
        part = doc.assembly.part(face[0])
        infos = doc.provider.topology(part).face_infos()
        info = infos[face[1]] if face[1] < len(infos) else None
        if info is None or info.kind != "plane":
            raise ValueError("La face sélectionnée n'est pas plane : cliquez une face plane dans la vue 3D.")
        W = doc.assembly.world(part.id)
        fr = FaceFrame.from_face(info, W)
        return tf.normalize(tf.apply_vector(W, fr.normal)), tf.normalize(tf.apply_vector(W, fr.xdir)), f"{part.name} — face sélectionnée"

    # ---------------------------------------------------------------- calculs en arrière-plan
    def _scene_key(self) -> tuple:
        keep = self.parts.keep()
        if not keep:
            raise ValueError("Cochez au moins une pièce à exporter.")
        d, x, title = self._frame()
        return (self._revision, tuple((k, None if v is None else tuple(v)) for k, v in keep.items()), tuple(round(c, 9) for c in (*d, *x)), title)

    def _plan_request(self) -> _Request:
        """Projection demandée par les réglages actuels."""
        scene = self._scene_key()
        d, x, title = self._frame()
        hidden, exact = self.hidden.isChecked(), self.exact.isChecked()
        key = ("plan", *scene, hidden, exact)
        return _Request(key, "project", lambda: {"state": document_state(self.ctl.document, self.parts.keep()), "dir": d, "xdir": x,
                                                 "hidden": hidden, "title": title, "exact": exact}, self._receive_plan)

    def _image_request(self, width: int, height: int, path: Path, received, saving: bool = False) -> _Request:
        key = ("image", *self._scene_key(), width, height, self.background.currentData(), str(path))
        d, x, _title = self._frame()
        options = {"width": width, "height": height, "transparent": bool(self.background.currentData()), "direction": d, "up": tf.cross(d, x)}
        if self.view == "camera":
            options["camera_state"] = self.viewport.camera_state()
            options["fit"] = self.fit_all.isChecked()
            key += (repr(options["camera_state"]), options["fit"])
        payload = {"path": str(path), "gl": gl_support.current_mode(), "options": options}
        if saving:  # le projet peut changer avant que son tour n'arrive
            payload["state"] = document_state(self.ctl.document, self.parts.keep())
            return _Request(key, "image", lambda: payload, received, True)
        return _Request(key, "image", lambda: {**payload, "state": document_state(self.ctl.document, self.parts.keep())}, received)

    def _launch(self, request: _Request) -> None:
        if self._job is not None:
            if self._current.key == request.key:
                self._queued = None
            elif request.saving:
                self._saves.append(request)
            else:
                self._queued = request
                self._drop_stale()
                QTimer.singleShot(int(PATIENCE * 1000) + 50, self, self._drop_stale)
            return
        self._stopped = False
        job = Job(self.ctl.worker, request.task, request.payload(), self)
        self._job, self._current, self._started = job, request, time.monotonic()
        job.progressed.connect(self._on_progress)
        job.succeeded.connect(lambda result: self._on_result(request, result))
        job.failed.connect(self._on_failed)
        job.stopped.connect(self._on_stopped)
        job.finished.connect(lambda: self._on_job_end(job))
        self.cancel_button.setText("Annuler")
        self.progress.setValue(0)
        self.progress.setFormat("Préparation…")
        self.progress.show()
        self.cancel_button.show()
        self._update_buttons()
        job.start()

    def _drop_stale(self) -> None:
        """Interrompt un aperçu qui n'intéresse plus personne, s'il est long ; un calcul bref se termine plus vite qu'on ne le relance."""
        if self._job is not None and self._queued is not None and not self._current.saving:
            if self._current.slow or time.monotonic() - self._started > PATIENCE:
                self._job.cancel()

    @crashlog.guarded("Export 2D")
    def _on_result(self, request: _Request, result) -> None:
        request.received(request.key, result)

    def _on_progress(self, fraction: float, text: str) -> None:
        if self._job is not None:
            self.progress.setValue(int(1000 * fraction))
            self.progress.setFormat(f"{text} — %p %")

    def _on_failed(self, message: str) -> None:
        if self._queued is None:
            self._after = None
            self._nothing(f"⚠ {message}")

    def _on_stopped(self) -> None:
        if self._queued is None:
            self._after = None
            self._stopped = True
            self._nothing("Calcul annulé. « Relancer » ou « Générer l'aperçu » le reprend.")

    @crashlog.guarded("Export 2D")
    def _on_job_end(self, job: Job) -> None:
        """Le fil est terminé : la demande suivante, s'il y en a une, peut partir."""
        if job is not self._job:
            return
        self._job = None
        job.deleteLater()
        self.progress.hide()
        self.cancel_button.setVisible(self._stopped and self._queued is None)
        self.cancel_button.setText("Relancer")
        if self._saves:
            self._launch(self._saves.pop(0))
        elif self._queued is not None:
            queued, self._queued = self._queued, None
            self._launch(queued)
        self._update_buttons()

    def cancel(self) -> None:
        self._queued = self._after = None
        self._saves.clear()
        if self._job is not None:
            self._job.cancel()

    def _retry(self) -> None:
        self._stopped = False
        self.update_preview()

    def wait(self, seconds: float = 120.0) -> None:
        """Laisse tourner l'interface jusqu'à la fin des calculs (auto-test et scénarios de test)."""
        limit = time.monotonic() + seconds
        QApplication.processEvents()
        while (self._job is not None or self._timer.isActive()) and time.monotonic() < limit:
            QApplication.processEvents()
            time.sleep(0.005)

    # ---------------------------------------------------------------- aperçu
    def _receive_plan(self, key: tuple, result: Drawing) -> None:
        self._plan = (key, result)
        if self._queued is None:
            self._deliver()

    def _deliver(self) -> None:
        after, self._after = self._after, None
        if not self._dirty:  # réglages changés pendant le calcul : on attend « Générer l'aperçu »
            self.update_preview()
        if after is not None:
            after()

    def _receive_shot(self, key: tuple, path: str) -> None:
        pixmap = QPixmap(path)
        Path(path).unlink(missing_ok=True)
        self._shot = (key, pixmap)
        if self._queued is None:
            self._deliver()

    def drawing(self) -> Drawing | None:
        """Plan complet selon les réglages ; ``None`` si sa projection reste à calculer."""
        if self._plan is None or self._plan[0] != self._plan_request().key:
            return None
        dr = copy.copy(self._plan[1])
        dr.entities = list(dr.entities)
        if not dr.entities:
            raise ValueError("Rien à dessiner pour cette orientation.")
        self._extent = dr.bounds()
        if self.axes.isChecked():
            add_axes(dr)
        if self.dims.isChecked():
            add_dimensions(dr)
        return dr

    @crashlog.guarded("Aperçu de l'export 2D")
    def update_preview(self) -> None:
        if not self.isVisible():
            return
        self._timer.stop()
        self._dirty = False
        self._mark_generate(False)
        self._generated = self._signature()
        try:
            if self.needs_plan:
                self._preview_plan()
            else:
                self._preview_shot()
        except ValueError as exc:
            self._queued = None
            self._nothing(str(exc))
        except Exception as exc:
            crashlog.log_exception("Aperçu de l'export 2D", exc)
            self._nothing(f"Aperçu indisponible : {crashlog.summary(exc)}")
        self._update_buttons()

    def _preview_plan(self) -> None:
        dr = self.drawing()
        if dr is None:
            self._launch(self._plan_request())
            return
        self._drawing = dr
        x0, y0, x1, y1 = self._extent
        self.size_label.setText(f"{dr.title} — {x1 - x0:.2f} × {y1 - y0:.2f} mm")
        keep = self.parts.keep()
        holes = len({(round(e.cx, 3), round(e.cy, 3)) for e in dr.layer("percages")})
        if self.image_mode:
            w, h = self.pixels()
            k = min(1.0, PREVIEW_SIDE / max(w, h))
            self.preview.show_image(QPixmap.fromImage(drawing_to_image(dr, max(1, round(w * k)), max(1, round(h * k)), self.background.currentData())))
            self.info.setText(f"Image de {w} × {h} pixels · {len(keep)} pièce(s)")
        else:
            self.preview.show_svg(X.drawing_to_svg(dr))
            self.info.setText(f"Échelle 1:1 en millimètres · {len(keep)} pièce(s) · {holes} perçage(s) circulaire(s) · "
                              "Molette : zoom · Glisser : déplacer · Double-clic : tout voir")

    def _preview_shot(self) -> None:
        w, h = self.pixels()
        k = min(1.0, PREVIEW_SIDE / max(w, h))
        path = Path(tempfile.gettempdir()) / f"snapbox_apercu_{os.getpid()}.png"
        request = self._image_request(max(1, round(w * k)), max(1, round(h * k)), path, self._receive_shot)
        if self._shot is None or self._shot[0] != request.key:
            self._launch(request)
            return
        self._drawing = None
        self.preview.show_image(self._shot[1])
        self.size_label.setText(f"{self._frame()[2]} — vue 3D")
        self.info.setText(f"Image de {w} × {h} pixels · {len(self.parts.keep())} pièce(s)")

    def _nothing(self, message: str) -> None:
        self._drawing = None
        self.preview.clear()
        self.size_label.setText("Aucun aperçu")
        self.info.setText(message)
        self._update_buttons()

    def _update_buttons(self) -> None:
        self.svg_button.setVisible(not self.image_mode)
        self.dxf_button.setVisible(not self.image_mode)
        self.png_button.setVisible(self.image_mode)
        current = self._drawing is not None if self.needs_plan else self._shot is not None
        ready = self._job is not None or (bool(self.parts.keep()) and (current or self._dirty))  # périmé : l'enregistrement recalcule
        for b in (self.svg_button, self.dxf_button, self.png_button):
            b.setEnabled(ready)

    # ---------------------------------------------------------------- fenêtre
    def showEvent(self, ev) -> None:
        super().showEvent(ev)
        self._timer.start()

    def shutdown(self) -> None:
        """Interrompt le calcul et attend la fin du fil : un QThread détruit en marche ferait planter Qt."""
        self._timer.stop()
        self.cancel()
        if self._job is not None:
            self._job.wait(10_000)

    def closeEvent(self, ev) -> None:
        self.shutdown()
        self.ctl.worker.stop()  # rend sa mémoire ; il redémarre à la prochaine demande
        super().closeEvent(ev)

    # ---------------------------------------------------------------- enregistrement
    def _default_dir(self) -> str:
        s, path = self.ctl.settings, self.ctl.document.path
        if s.exports_dir and os.path.isdir(s.exports_dir):
            return s.exports_dir
        return str(path.parent if path else Path.home())

    def _ask_path(self, fmt: str) -> Path | None:
        label = {**ORIENTATIONS, **EXTRA_ORIENTATIONS}[self.view][0].lower().replace(" ", "_")
        name = safe_filename(f"{keep_label(self.ctl.document, self.parts.keep())}_{label}")
        chosen, _f = QFileDialog.getSaveFileName(self, f"Enregistrer en {fmt.upper()}", str(Path(self._default_dir()) / f"{name}.{fmt}"),
                                                 f"{fmt.upper()} (*.{fmt})")
        return Path(chosen) if chosen else None

    def save(self, fmt: str, path: Path | str | None = None) -> Path | None:
        """Enregistre le plan ou l'image. Si le calcul n'est pas fini, l'enregistrement se fait dès qu'il l'est."""
        path = self._ask_path(fmt) if path is None else Path(path)
        if path is None:
            return None
        if path.suffix.lower() != f".{fmt}":
            path = path.with_name(f"{path.name}.{fmt}")
        try:
            if fmt == "png" and not self.needs_plan:
                w, h = self.pixels()
                self._launch(self._image_request(w, h, path, lambda _key, written: self._saved(Path(written)), saving=True))
                return path
            dr = self.drawing()
            if dr is None:
                self._launch(self._plan_request())
                self._after = lambda: self.save(fmt, path)
                return path
            if fmt == "svg":
                X.export_svg(dr, path, grouped=self.layers.isChecked())
            elif fmt == "dxf":
                X.export_dxf(dr, path)
            elif not drawing_to_image(dr, *self.pixels(), self.background.currentData()).save(str(path), "PNG"):
                raise OSError("écriture refusée")
        except ValueError as exc:
            self.info.setText(f"⚠ {exc}")
            return None
        except Exception as exc:
            crashlog.log_exception("Export 2D", exc, notify=False)
            self.info.setText(f"⚠ {path.name} n'a pas pu être enregistré : {crashlog.summary(exc)}")
            return None
        self._saved(path)
        return path

    def _saved(self, path: Path) -> None:
        self.info.setText(f"✔ Enregistré : {path}")
        self.ctl.status(f"Export terminé : {path}", 8000)
