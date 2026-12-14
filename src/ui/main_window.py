"""Fenêtre principale SnapBox : ruban métier, arborescence, viewport 3D, inspecteur."""
from __future__ import annotations

import inspect
from pathlib import Path

from PySide6.QtCore import QByteArray, QPoint, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QActionGroup, QCursor, QKeySequence
from PySide6.QtWidgets import (
    QDockWidget,
    QFileDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QSizePolicy,
    QToolBar,
    QToolButton,
    QWidget,
)

from ..core import commands as C
from ..core import crashlog
from ..core.analysis import find_collisions, format_mass
from ..core.assembly import Group, Part
from ..core.library import Library
from ..core.materials import all_materials
from ..core.paths import APP_VERSION
from ..core.project import SASM_EXT, SASMZ_EXT
from ..core.step_io import CAD_EXTENSIONS
from ..render.scene import DISPLAY_MODES
from .dialogs import CollisionsDialog, DuplicateDialog, MeasureDialog, MirrorDialog, PartsDialog, PatternDialog
from .export2d_dialog import Export2DDialog
from .export_dialog import FORMATS_2D, ExportDialog
from .icons import app_icon, icon
from .inspector import Inspector
from .library_window import LibraryWindow
from .machining_panel import MachiningPanel
from .mouse_profiles import PROFILES
from .scene_tree import SceneTree
from .settings_dialog import SettingsDialog
from .viewport import Viewport

#: outils modaux du viewport : action du ruban <-> outil
TOOL_ACTIONS = ("move", "mate", "align_hole", "align_edge", "drill", "measure")


def _safe_slot(context: str, slot):
    """Action protégée, appelée avec ou sans l'état coché selon ce qu'elle accepte."""
    try:
        params = [p for p in inspect.signature(slot).parameters.values()
                  if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.VAR_POSITIONAL)]
    except (TypeError, ValueError):
        params = []
    guarded = crashlog.guarded(context)(slot)
    if params and not all(p.default is not p.empty for p in params):
        return lambda checked=False: guarded(checked)
    return lambda _checked=False: guarded()


class MainWindow(QMainWindow):
    def __init__(self, controller):
        super().__init__()
        self.ctl = controller
        self.setWindowIcon(app_icon())
        self.setWindowTitle(controller.window_title())
        self.resize(1500, 920)
        self.setDockOptions(QMainWindow.AnimatedDocks | QMainWindow.AllowNestedDocks)
        self.viewport = Viewport(controller, self)
        self.setCentralWidget(self.viewport)
        self.tree = SceneTree(controller)
        self.inspector = Inspector(controller)
        self.tree_dock = self._dock("Assemblage", self.tree, Qt.LeftDockWidgetArea, 290)
        self.insp_dock = self._dock("Propriétés", self.inspector, Qt.RightDockWidgetArea, 360)
        self.inspector.set_machining_panel(MachiningPanel(self.viewport.machining))
        self._dock_was_hidden = False
        self.library_window: LibraryWindow | None = None
        self.export2d: Export2DDialog | None = None
        self.measure_dialog = MeasureDialog(self)
        self.collisions_dialog = CollisionsDialog(self)
        self.collisions_dialog.pairSelected.connect(lambda ids: self.ctl.select(ids))
        self.collisions_dialog.finished.connect(lambda _r: self.viewport.set_collision_tints([]))
        self.actions: dict[str, QAction] = {}
        self._create_actions()
        self._create_ribbon()
        self._create_menus()
        self._create_status()
        self._connect()
        self._restore_state()
        QTimer.singleShot(0, self._post_show)

    # ================================================================ construction
    def _dock(self, title: str, widget: QWidget, area, width: int) -> QDockWidget:
        d = QDockWidget(title, self)
        d.setObjectName(f"dock_{title}")
        d.setWidget(widget)
        d.setFeatures(QDockWidget.DockWidgetMovable | QDockWidget.DockWidgetFloatable | QDockWidget.DockWidgetClosable)
        self.addDockWidget(area, d)
        widget.setMinimumWidth(width - 60)
        return d

    def _act(self, key: str, text: str, ic: str | None, slot, shortcut: str | None = None, tip: str | None = None,
             checkable: bool = False) -> QAction:
        a = QAction(icon(ic) if ic else None, text, self) if ic else QAction(text, self)
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
            a.setShortcutContext(Qt.WindowShortcut)
        tip_text = tip or text
        a.setToolTip(f"{tip_text}  ({QKeySequence(shortcut).toString(QKeySequence.NativeText)})" if shortcut else tip_text)
        a.setStatusTip(tip_text)
        a.setCheckable(checkable)
        if slot is not None:
            a.triggered.connect(_safe_slot(tip_text, slot))
        self.actions[key] = a
        self.addAction(a)
        return a

    def _create_actions(self) -> None:
        c = self.ctl
        A = self._act
        A("new", "Nouveau", "new", self.new_project, "Ctrl+N", "Nouveau projet")
        A("open", "Ouvrir", "open", self.open_project, "Ctrl+O", "Ouvrir un projet (.sasm / .sasmz)")
        A("save", "Enregistrer", "save", self.save_project, "Ctrl+S")
        A("save_as", "Enregistrer sous…", "save", self.save_project_as, "Ctrl+Shift+S")
        A("pack", "Pack && Go…", "pack", self.pack_and_go, None, "Archive autonome .sasmz (projet + composants)")
        A("import_cad", "Importer une pièce CAO…", "import", self.import_cad, "Ctrl+I", "Importer un STEP / IGES / BREP dans l'assemblage")
        A("library", "Bibliothèque", "library", self.show_library, "F3", "Ouvrir la bibliothèque de composants")
        A("fastener", "Visserie", "fastener", lambda: self.insert_parts(0), None, "Visserie ISO M2–M10, écrous, rondelles, entretoises")
        A("plate", "Platine…", "plate", lambda: self.insert_parts(1), None, "Platine / façade rectangulaire")
        A("din", "Rail DIN…", "din", lambda: self.insert_parts(2), None, "Rail DIN symétrique 35 mm (EN 60715)")
        A("exit_tool", "Retour", "back", self.viewport.exit_tool, None, "Quitter l'outil actif et revenir à la sélection (Échap)")
        A("move", "Déplacer", "move", lambda on: self.viewport.set_tool("move" if on else "select"), "T",
          "Déplacer / Transformer la pièce ou le groupe : flèches, rotations et saisie des valeurs", checkable=True)
        A("mate", "Aimant", "magnet", lambda on: self.viewport.set_tool("mate" if on else "select"), "M",
          "Aimant 2 clics : connecteur mobile puis connecteur cible", checkable=True)
        A("align_hole", "Trou sur trou (coaxialité)", "coaxial", lambda on: self.viewport.set_tool("align_hole" if on else "select"), "Shift+H",
          "Aligner les axes de deux trous ou cylindres en 2 clics", checkable=True)
        A("align_edge", "Bord sur bord (affleurement)", "coplanar", lambda on: self.viewport.set_tool("align_edge" if on else "select"), "Shift+B",
          "Mettre deux bords ou deux faces au même niveau en 2 clics", checkable=True)
        A("dims", "Cotes", "ruler", self.edit_dims, "C", "Recoter aux bords de la paroi (valeur modifiable à tout moment)")
        A("mirror", "Miroir…", "mirror", self.mirror, None, "Symétrie / miroir de la sélection")
        A("duplicate", "Dupliquer", "duplicate", lambda: c.duplicate(), "Ctrl+D", "Dupliquer la sélection")
        A("duplicate_offset", "Dupliquer avec décalage…", "duplicate", self.duplicate_offset)
        A("pattern", "Réseau…", "pattern", self.pattern, None, "Répétition linéaire")
        A("group", "Grouper", "group", c.group, "Ctrl+G", "Grouper en sous-assemblage rigide")
        A("ungroup", "Dissocier", "ungroup", c.ungroup, "Ctrl+Shift+G", "Dissocier le sous-assemblage")
        A("detach", "Démonter", "detach", c.detach, None, "Libérer / détacher les contraintes de la sélection")
        A("explode", "Éclaté", "explode", self.toggle_explode, "E", "Vue éclatée temporaire", checkable=True)
        A("drill", "Usinage", "drill", lambda on: self.viewport.set_tool("drill" if on else "select"), "P",
          "Usinage / Perçage sur une face plane : trous, rectangles, oblongs, polygones, encoches", checkable=True)
        A("footprint", "Empreinte", "footprint", c.drill_footprint, None, "Percer l'empreinte du composant dans sa paroi support")
        A("fastener_holes", "Perçage vis", "op_hole", lambda: c.drill_fastener(), None, "Percer les trous de passage d'une vis aimantée")
        A("measure", "Mesurer", "measure", lambda on: self.viewport.set_tool("measure" if on else "select"), "Shift+M",
          "Pied à coulisse : distance, entraxe, diamètres", checkable=True)
        A("mass", "Masse / CdG", "mass", self.show_mass, None, "Masse totale et centre de gravité")
        A("section", "Coupe", "section", lambda on: self.viewport.section_check.setChecked(on), None, "Plan de coupe dynamique", checkable=True)
        A("xray", "Rayons X", "xray", lambda: self.viewport.set_mode("shaded_edges" if self.viewport.scene.mode == "xray" else "xray"), "X")
        A("collisions", "Collisions", "collision", self.check_collisions, "F7", "Contrôle des collisions et zones Keep-Out")
        A("export", "Exporter", "export", lambda: self.export(), "Ctrl+E", "Exporter (STEP, SVG, DXF, 3MF, STL, GLB, PNG, BOM)")
        A("export2d", "Export 2D (SVG / DXF)…", "export2d", lambda: self.show_export2d(), "Ctrl+Shift+E",
          "Plan 2D à l'échelle 1:1 avec aperçu : pièces, orientation, cotes")
        A("undo", "Annuler", "undo", c.undo, "Ctrl+Z")
        A("redo", "Rétablir", "redo", c.redo, "Ctrl+Y")
        A("settings", "Paramètres", "settings", self.show_settings, "Ctrl+,", "Paramètres généraux")
        A("delete", "Supprimer", "delete", c.delete_selection, "Del")
        A("fit", "Centrer la vue", "fit", self.viewport.fit, None, "Cadrer la scène (F)")
        A("color", "Couleur…", "colors", self.pick_color)
        A("select_all", "Tout sélectionner", None, lambda: c.select(list(c.document.assembly.roots)), "Ctrl+A")
        self.tool_group = QActionGroup(self)
        self.tool_group.setExclusionPolicy(QActionGroup.ExclusionPolicy.ExclusiveOptional)
        for k in TOOL_ACTIONS:
            self.tool_group.addAction(self.actions[k])
        self.actions["exit_tool"].setEnabled(False)

    def _tool_button(self, bar: QToolBar, key: str, menu: QMenu | None = None, popup=QToolButton.MenuButtonPopup,
                     icon_only: bool = False, name: str = "") -> QToolButton:
        b = QToolButton()
        b.setObjectName(name)
        b.setDefaultAction(self.actions[key])
        b.setToolButtonStyle(Qt.ToolButtonIconOnly if icon_only else Qt.ToolButtonTextUnderIcon)
        b.setIconSize(QSize(24, 24))
        if menu is not None:
            b.setMenu(menu)
            b.setPopupMode(popup)
        bar.addWidget(b)
        # jamais de libellé tronqué : si la place manque, le bouton passe dans le menu d'extension du ruban
        b.ensurePolished()
        b.setMinimumWidth(b.sizeHint().width())
        return b

    def _create_ribbon(self) -> None:
        bar = QToolBar("Ruban")
        bar.setObjectName("ribbon")
        bar.setMovable(False)
        bar.setIconSize(QSize(24, 24))
        bar.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        self.addToolBar(Qt.TopToolBarArea, bar)
        proj = QMenu(self)
        for k in ("save_as", "pack", "import_cad"):
            proj.addAction(self.actions[k])
        self.recent_menu = QMenu("Projets récents", self)
        proj.addMenu(self.recent_menu)
        self._tool_button(bar, "new")
        self._tool_button(bar, "open")
        self._tool_button(bar, "save", proj)
        self._tool_button(bar, "undo", icon_only=True)  # à gauche : toujours visibles, même sur un petit écran
        self._tool_button(bar, "redo", icon_only=True)
        bar.addSeparator()
        self._tool_button(bar, "library")
        parts = QMenu(self)
        for k in ("fastener", "plate", "din"):
            parts.addAction(self.actions[k])
        self._tool_button(bar, "fastener", parts)
        bar.addSeparator()
        self._tool_button(bar, "exit_tool", name="exitTool")
        self._tool_button(bar, "move")
        self._tool_button(bar, "mate")
        self._tool_button(bar, "dims")
        align = QMenu(self)
        align.addAction(self.actions["align_hole"])
        align.addAction(self.actions["align_edge"])
        align.addSeparator()
        for axis in "xyz":
            sub = align.addMenu(f"Aligner en {axis.upper()}")
            for mode, label in (("min", "Bords min"), ("center", "Centres"), ("max", "Bords max")):
                sub.addAction(label, lambda a=axis, m=mode: self.ctl.run(C.Align(list(self.ctl.selection), a, m)))
        align.addSeparator()
        for axis in "xyz":
            align.addAction(icon("distribute"), f"Répartir en {axis.upper()}", lambda a=axis: self.ctl.run(C.Distribute(list(self.ctl.selection), a)))
        align.addSeparator()
        align.addAction(icon("center"), "Centrer sur la paroi support", self.center_on_support)
        align.addAction(self.actions["mirror"])
        self.actions["align"] = QAction(icon("align"), "Aligner", self)
        self.actions["align"].setToolTip("Trou sur trou, bord sur bord, aligner, répartir, centrer (Maj+clic pour multi-sélection)")
        self.actions["align"].triggered.connect(lambda: align.exec(QCursor.pos()))
        self._tool_button(bar, "align", align, QToolButton.InstantPopup)
        dup = QMenu(self)
        dup.addAction(self.actions["duplicate_offset"])
        dup.addAction(self.actions["pattern"])
        self._tool_button(bar, "duplicate", dup)
        bar.addSeparator()
        grp = QMenu(self)
        grp.addAction(self.actions["ungroup"])
        self._tool_button(bar, "group", grp)
        self._tool_button(bar, "detach")
        self._tool_button(bar, "explode")
        bar.addSeparator()
        drill = QMenu(self)
        drill.addAction(self.actions["footprint"])
        drill.addAction(self.actions["fastener_holes"])
        self._tool_button(bar, "drill", drill)
        bar.addSeparator()
        meas = QMenu(self)
        meas.addAction(self.actions["mass"])
        self._tool_button(bar, "measure", meas)
        bar.addSeparator()
        disp = QMenu(self)
        self.mode_actions = {}
        mg = QActionGroup(self)
        for k, label in DISPLAY_MODES.items():
            a = disp.addAction(label, lambda m=k: self.viewport.set_mode(m))
            a.setCheckable(True)
            mg.addAction(a)
            self.mode_actions[k] = a
        disp.addSeparator()
        disp.addAction(self.actions["section"])
        ko = disp.addAction("Zones Keep-Out", lambda: self.viewport.keepout_check.toggle())
        disp.addSeparator()
        views = disp.addMenu("Vues standards")
        for key, label, k in (("front", "Face avant", "1"), ("back", "Arrière", "2"), ("left", "Gauche", "3"), ("right", "Droite", "4"),
                              ("top", "Dessus", "5"), ("bottom", "Dessous", "6"), ("iso", "Isométrique", "0")):
            views.addAction(f"{label}\t{k}", lambda v=key: self.viewport.view(v))
        disp.addAction(self.actions["fit"])
        self.actions["display"] = QAction(icon("display"), "Affichage", self)
        self.actions["display"].triggered.connect(lambda: disp.exec(QCursor.pos()))
        self._tool_button(bar, "section", disp)
        colors = QMenu(self)
        colors.addAction(self.actions["color"])
        mats = colors.addMenu("Matière (MatLib)")
        for m in all_materials():
            mats.addAction(m.name, lambda n=m.name: self.ctl.selection and self.ctl.run(C.SetMaterial(list(self.ctl.selection), n)))
        colors.addAction("Réinitialiser couleurs et matière", lambda: self.ctl.selection and self.ctl.run(C.ResetOverrides(list(self.ctl.selection))))
        self.actions["colors"] = QAction(icon("colors"), "Couleurs", self)
        self.actions["colors"].setToolTip("Couleurs / matières MatLib de la sélection")
        self.actions["colors"].triggered.connect(lambda: colors.exec(QCursor.pos()))
        self._tool_button(bar, "colors", colors, QToolButton.InstantPopup)
        self._tool_button(bar, "collisions")
        exp = QMenu(self)
        from .export_dialog import FORMATS

        for code, label, ic, _f, _e in FORMATS:
            exp.addAction(icon(ic), label.replace("&", "&&"), lambda c=code: self.export(c))
        self._tool_button(bar, "export", exp)
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        bar.addWidget(spacer)
        self._tool_button(bar, "settings", icon_only=True)

    def _create_menus(self) -> None:
        mb = self.menuBar()
        f = mb.addMenu("&Fichier")
        for k in ("new", "open", "save", "save_as", "pack", "import_cad"):
            f.addAction(self.actions[k])
        f.addMenu(self.recent_menu)
        f.addSeparator()
        f.addAction(self.actions["export"])
        f.addAction(self.actions["export2d"])
        f.addSeparator()
        f.addAction(self.actions["settings"])
        f.addAction("Quitter", self.close)
        e = mb.addMenu("&Édition")
        for k in ("undo", "redo", "delete", "select_all", "duplicate", "duplicate_offset", "pattern", "mirror", "group", "ungroup", "detach"):
            e.addAction(self.actions[k])
        o = mb.addMenu("&Outils")
        for k in ("library", "fastener", "plate", "din", None, "move", "mate", "align_hole", "align_edge", "dims", None, "drill", "footprint",
                  "fastener_holes", None, "measure", "mass", "collisions", None, "exit_tool"):
            if k is None:
                o.addSeparator()
            else:
                o.addAction(self.actions[k])
        v = mb.addMenu("&Affichage")
        for k, label in DISPLAY_MODES.items():
            v.addAction(label, lambda m=k: self.viewport.set_mode(m))
        v.addSeparator()
        v.addAction(self.actions["xray"])
        v.addAction(self.actions["section"])
        v.addAction(self.actions["explode"])
        v.addAction(self.actions["fit"])
        v.addSeparator()
        v.addAction(self.tree_dock.toggleViewAction())
        v.addAction(self.insp_dock.toggleViewAction())
        h = mb.addMenu("&Aide")
        h.addAction("Raccourcis clavier", self.show_shortcuts)
        h.addAction("À propos de SnapBox", self.about)

    def _create_status(self) -> None:
        sb = self.statusBar()
        self.sel_label = QLabel()
        self.mass_label = QLabel()
        self.lib_label = QLabel()
        for w in (self.sel_label, self.mass_label, self.lib_label):
            w.setContentsMargins(8, 0, 8, 0)
            sb.addPermanentWidget(w)
        self._update_status()

    def _connect(self) -> None:
        c = self.ctl
        c.statusMessage.connect(self._show_status)
        c.alertRaised.connect(self._show_alert)
        self.statusBar().messageChanged.connect(lambda t: None if t else self._alert_style(False))
        crashlog.set_notifier(c.alert)  # erreurs imprévues : message discret, l'application continue
        c.errorRaised.connect(lambda title, msg: QMessageBox.warning(self, title, msg))
        c.titleChanged.connect(self.setWindowTitle)
        c.documentChanged.connect(lambda _p: self._update_status())
        c.documentReset.connect(self._update_status)
        c.selectionChanged.connect(lambda _s: self._update_status())
        c.libraryChanged.connect(lambda _s: self._update_status())
        v = self.viewport
        v.contextMenuRequested.connect(self.context_menu)
        v.floatingMenuRequested.connect(self.floating_menu)
        v.measureDone.connect(self.measure_dialog.show_lines)
        v.toolChanged.connect(self._on_tool)
        self.tree.contextMenuRequested.connect(self.context_menu)
        self.tree.opContextMenuRequested.connect(self.op_menu)
        self.inspector.editMasterRequested.connect(self.edit_master)
        self.inspector.exportPartRequested.connect(lambda ids: self.export("step", ids))
        self.inspector.editOpRequested.connect(self.edit_op)

    def _post_show(self) -> None:
        if not (self.ctl.settings.window_state or {}).get("state"):
            self.resizeDocks([self.tree_dock, self.insp_dock], [290, 380], Qt.Horizontal)
        self.viewport.ensure_initialized()
        self.viewport.set_mode(self.viewport.scene.mode)
        self.viewport.keepout_check.setChecked(self.ctl.settings.display.show_keepout)
        self.viewport.refresh(fit=True)
        self._update_recent()
        lib = self.ctl.library
        if lib.fallback_message:
            self.statusBar().showMessage(f"Bibliothèque : {lib.fallback_message}", 15000)
        from ..render import gl_support

        if gl_support.status_message():
            QMessageBox.information(self, "Affichage 3D", gl_support.status_message())

    # ================================================================ messages
    def _alert_style(self, on: bool) -> None:
        sb = self.statusBar()
        if bool(sb.property("alert")) != on:
            sb.setProperty("alert", on)
            sb.style().unpolish(sb)
            sb.style().polish(sb)

    def _show_status(self, text: str, ms: int) -> None:
        self._alert_style(False)
        self.statusBar().showMessage(text, ms)

    def _show_alert(self, text: str) -> None:
        """Alerte discrète : la barre d'état passe en rouge quelques secondes, rien ne bloque."""
        self.statusBar().showMessage(text if text.startswith("⚠") else f"⚠ {text}", 10000)
        self._alert_style(True)

    # ================================================================ état
    @crashlog.guarded("Barre d'état")
    def _update_status(self) -> None:
        c = self.ctl
        asm = c.document.assembly
        n = len(c.selection)
        if n == 1 and c.selection[0] in asm.nodes:
            node = asm.node(c.selection[0])
            self.sel_label.setText(f"Sélection : {node.name}")
        else:
            self.sel_label.setText(f"Sélection : {n} élément(s)" if n else "Aucune sélection")
        mass, _cog = c.document.total_mass()
        self.mass_label.setText(f"Masse : {format_mass(mass)}  ·  {sum(1 for _ in asm.parts())} pièce(s)")
        lib = c.library
        state = "lecture seule" if lib.read_only else "lecture/écriture"
        self.lib_label.setText(f"Bibliothèque : {len(lib)} composant(s), {state}")
        self.lib_label.setToolTip(str(lib.directory))
        st = c.document.stack
        self.actions["undo"].setEnabled(st.can_undo)
        self.actions["redo"].setEnabled(st.can_redo)
        self.actions["undo"].setToolTip(f"Annuler : {st.undo_label} (Ctrl+Z)" if st.can_undo else "Annuler (Ctrl+Z)")
        self.actions["redo"].setToolTip(f"Rétablir : {st.redo_label} (Ctrl+Y)" if st.can_redo else "Rétablir (Ctrl+Y)")
        if hasattr(self, "mode_actions") and self.viewport.scene.mode in self.mode_actions:
            self.mode_actions[self.viewport.scene.mode].setChecked(True)

    @crashlog.guarded("Changement d'outil")
    def _on_tool(self, tool: str) -> None:
        self.tool_group.blockSignals(True)
        for k in TOOL_ACTIONS:  # les signaux de l'action restent actifs : ses boutons se redessinent
            self.actions[k].setChecked(k == tool)
        self.tool_group.blockSignals(False)
        self.actions["exit_tool"].setEnabled(tool != "select")
        if tool == "drill":
            if not self.inspector.machining.isVisible():
                self._dock_was_hidden = self.insp_dock.isHidden()
            self.insp_dock.show()
            self.insp_dock.raise_()
            self.insp_dock.setWindowTitle("Usinage / Perçage")
        elif self._dock_was_hidden:
            self.insp_dock.hide()
            self._dock_was_hidden = False
        if tool != "drill":
            self.insp_dock.setWindowTitle("Propriétés")
        self.inspector.show_machining(tool == "drill")

    def _update_recent(self) -> None:
        self.recent_menu.clear()
        for p in self.ctl.settings.recent_projects:
            self.recent_menu.addAction(Path(p).name, lambda pp=p: self._open_path(Path(pp))).setToolTip(p)
        self.recent_menu.setEnabled(bool(self.ctl.settings.recent_projects))

    def _restore_state(self) -> None:
        ws = self.ctl.settings.window_state or {}
        try:
            if ws.get("geometry"):
                self.restoreGeometry(QByteArray.fromHex(ws["geometry"].encode()))
            if ws.get("state"):
                self.restoreState(QByteArray.fromHex(ws["state"].encode()))
        except Exception:
            pass

    def _save_state(self) -> None:
        self.ctl.settings.window_state = {
            "geometry": bytes(self.saveGeometry().toHex()).decode(),
            "state": bytes(self.saveState().toHex()).decode(),
        }
        self.ctl._save_settings()

    # ================================================================ fichiers
    def _project_dir(self) -> str:
        s = self.ctl.settings
        if s.projects_dir and Path(s.projects_dir).is_dir():
            return s.projects_dir
        if self.ctl.document.path:
            return str(self.ctl.document.path.parent)
        return str(Path.home())

    def maybe_save(self) -> bool:
        if not self.ctl.document.modified or not self.ctl.document.assembly.nodes:
            return True
        r = QMessageBox.question(self, "SnapBox", "Le projet a été modifié. Enregistrer les modifications ?",
                                 QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        if r == QMessageBox.Save:
            return self.save_project()
        return r == QMessageBox.Discard

    def new_project(self) -> None:
        if self.maybe_save():
            self.ctl.new_project()

    def open_project(self) -> None:
        if not self.maybe_save():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Ouvrir un projet", self._project_dir(),
                                              f"Projets SnapBox (*{SASM_EXT} *{SASMZ_EXT});;Tous (*.*)")
        if path:
            self._open_path(Path(path))

    def _open_path(self, path: Path) -> None:
        if path.suffix.lower() in CAD_EXTENSIONS:
            self.ctl.import_cad_file(path)
            return
        if self.ctl.open_project(path):
            self._update_recent()

    def save_project(self) -> bool:
        if self.ctl.document.path is None:
            return self.save_project_as()
        return self.ctl.save_project()

    def save_project_as(self) -> bool:
        name = self.ctl.document.path.name if self.ctl.document.path else f"{self.ctl.document.assembly.name}{SASM_EXT}"
        path, _ = QFileDialog.getSaveFileName(self, "Enregistrer le projet", str(Path(self._project_dir()) / name),
                                              f"Projet SnapBox (*{SASM_EXT})")
        if not path:
            return False
        ok = self.ctl.save_project(Path(path))
        self._update_recent()
        return ok

    def pack_and_go(self) -> None:
        base = self.ctl.document.path.stem if self.ctl.document.path else self.ctl.document.assembly.name
        path, _ = QFileDialog.getSaveFileName(self, "Pack & Go", str(Path(self._project_dir()) / f"{base}{SASMZ_EXT}"),
                                              f"Projet autonome (*{SASMZ_EXT})")
        if path:
            self.ctl.pack_and_go(Path(path))

    def import_cad(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Importer une pièce CAO", self._project_dir(),
                                              "Modèles CAO (*.step *.stp *.iges *.igs *.brep)")
        if path:
            self.ctl.import_cad_file(Path(path))

    # ================================================================ bibliothèque
    def show_library(self) -> LibraryWindow:
        if self.library_window is None:
            self.library_window = LibraryWindow(self.ctl, self)
            self.library_window.insertRequested.connect(self._insert_from_library)
            self.library_window.settingsRequested.connect(self.show_settings)
        self.library_window.show()
        self.library_window.raise_()
        self.library_window.activateWindow()
        return self.library_window

    def _insert_from_library(self, uid: str) -> None:
        if self.ctl.insert_library(uid):
            self.viewport.set_tool("mate")
            self.ctl.status("Composant inséré — Aimant actif : cliquez son ancre puis la face cible (Échap pour quitter)", 8000)
            self.activateWindow()

    def edit_master(self, uid: str) -> None:
        self.show_library().open_editor_for(uid)

    # ================================================================ outils
    def insert_parts(self, tab: int) -> None:
        dlg = PartsDialog(self.ctl.settings, self, tab)
        if dlg.exec() and dlg.result_value:
            gen, params = dlg.result_value
            created = []
            for i in range(dlg.qty.value()):
                pid = self.ctl.insert_generated(gen, params)
                if pid:
                    created.append(pid)
            if created:
                self.ctl.select(created)
                if gen == "fastener":
                    self.viewport.set_tool("mate")

    def edit_dims(self) -> None:
        sel = self.ctl.selection
        if len(sel) == 1 and sel[0] in self.ctl.document.assembly.nodes:
            rel = self.ctl.document.assembly.node(sel[0]).constraint
            from ..core.constraints import SupportRelation

            if isinstance(rel, SupportRelation) and self.viewport.dim_items:
                self.viewport._open_dim_editor(self.viewport.dim_items[0])
                self.ctl.status("Saisissez la cote puis Entrée — clic droit sur une cote : bord de référence / centre / bord extérieur", 8000)
                return
        self.ctl.status("Sélectionnez une pièce posée sur une face (aimant) pour afficher et modifier ses cotes aux bords", 6000)

    def center_on_support(self) -> None:
        for nid in self.ctl.selection:
            from ..core.constraints import SupportRelation

            if isinstance(self.ctl.document.assembly.node(nid).constraint, SupportRelation):
                self.ctl.run(C.CenterOnSupport(nid))

    def mirror(self) -> None:
        if not self.ctl.selection:
            self.ctl.status("Sélectionnez d'abord une pièce ou un sous-assemblage")
            return
        MirrorDialog(self.ctl, self).exec()

    def pattern(self) -> None:
        if not self.ctl.selection:
            self.ctl.status("Sélectionnez d'abord une pièce ou un sous-assemblage")
            return
        PatternDialog(self.ctl, self).exec()

    def duplicate_offset(self) -> None:
        if not self.ctl.selection:
            return
        dlg = DuplicateDialog(self)
        if dlg.exec():
            self.ctl.duplicate(dlg.offset())

    def toggle_explode(self, on: bool) -> None:
        self.viewport.explode_slider.setValue(60 if on else 0)

    @crashlog.guarded("Modifier l'usinage")
    def edit_op(self, part_id: str, op_id: str) -> None:
        asm = self.ctl.document.assembly
        if part_id not in asm.nodes or all(o.id != op_id for o in asm.part(part_id).ops):
            return
        if not self.viewport.edit_operation(part_id, op_id):
            self.ctl.opSelected.emit(part_id, op_id)  # empreinte liée à un composant : réglages dans l'inspecteur

    def show_mass(self) -> None:
        doc = self.ctl.document
        parts = self.ctl.selected_parts() or [p for p in doc.assembly.parts() if doc.assembly.is_visible(p.id)]
        lines = []
        total = 0.0
        cx = cy = cz = 0.0
        from ..core import transform as tf

        for p in parts:
            m = doc.provider.mass_grams(p)
            vol, c = doc.provider.volume(p)
            wc = tf.apply_point(doc.assembly.world(p.id), c)
            total += m
            cx += m * wc[0]
            cy += m * wc[1]
            cz += m * wc[2]
            lines.append(f"{p.name} : {format_mass(m)}  ({vol / 1000.0:.2f} cm³)")
        if total > 0:
            cog = (cx / total, cy / total, cz / total)
            head = [f"Masse totale : {format_mass(total)}", f"Centre de gravité : X {cog[0]:.2f}  Y {cog[1]:.2f}  Z {cog[2]:.2f} mm", ""]
        else:
            head = ["Aucune pièce"]
        self.measure_dialog.setWindowTitle("Masse & centre de gravité")
        self.measure_dialog.show_lines(head + lines)

    def check_collisions(self) -> None:
        from PySide6.QtWidgets import QApplication

        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            cols = find_collisions(self.ctl.document)
        finally:
            QApplication.restoreOverrideCursor()
        self.viewport.set_collision_tints(cols)
        self.collisions_dialog.set_collisions(cols)
        solid = sum(1 for c in cols if c.kind == "solid")
        self.ctl.status(f"Contrôle des collisions : {solid} collision(s), {sum(1 for c in cols if c.kind == 'keepout')} intrusion(s) Keep-Out", 8000)

    def pick_color(self) -> None:
        if not self.ctl.selection:
            return
        from PySide6.QtWidgets import QColorDialog

        c = QColorDialog.getColor(parent=self, title="Couleur", options=QColorDialog.ShowAlphaChannel)
        if c.isValid():
            self.ctl.run(C.SetColor(list(self.ctl.selection), (c.redF(), c.greenF(), c.blueF(), c.alphaF())))

    def export(self, preset: str | None = None, ids: list[str] | None = None) -> None:
        if preset in FORMATS_2D:
            self.show_export2d(ids)
            return
        dlg = ExportDialog(self.ctl, self.viewport, self, preset, ids)
        dlg.export2dRequested.connect(lambda chosen: self.show_export2d(chosen or None))
        dlg.exec()
        dlg.deleteLater()

    def show_export2d(self, ids: list[str] | None = None, view: str | None = None) -> Export2DDialog:
        """Fenêtre non modale : on peut choisir une face ou masquer une pièce pendant qu'elle est ouverte."""
        if self.export2d is None:
            self.export2d = Export2DDialog(self.ctl, self.viewport, self, ids)
        self.export2d.start(ids, view)
        self.export2d.show()
        self.export2d.raise_()
        self.export2d.activateWindow()
        return self.export2d

    def show_settings(self) -> None:
        dlg = SettingsDialog(self.ctl.settings, self)
        if not dlg.exec():
            return
        new = dlg.result_settings()
        old = self.ctl.settings
        lib_changed = (new.library_path, new.library_read_only) != (old.library_path, old.library_read_only)
        self.ctl.apply_settings(new)
        if lib_changed:
            lib = Library.from_settings(new)
            self.ctl.set_library(lib)
            if lib.fallback_message:
                QMessageBox.warning(self, "Bibliothèque", lib.fallback_message)
            if self.library_window is not None:
                self.library_window.populate(keep_categories=False)
        self._update_status()

    # ================================================================ menus contextuels
    def build_context_menu(self, menu: QMenu) -> None:
        c = self.ctl
        asm = c.document.assembly
        sel = [s for s in c.selection if s in asm.nodes]
        if not sel:
            menu.addAction(self.actions["library"])
            menu.addAction(self.actions["fastener"])
            menu.addAction(self.actions["plate"])
            menu.addAction(self.actions["import_cad"])
            menu.addSeparator()
            menu.addAction(self.actions["fit"])
            return
        menu.addAction(icon("move"), "Déplacer / Transformer l'objet", lambda: self.viewport.set_tool("move"))
        menu.addSeparator()
        menu.addAction(self.actions["group"])
        if any(isinstance(asm.nodes[s], Group) for s in sel):
            menu.addAction(self.actions["ungroup"])
        if any(asm.nodes[s].constraint is not None for s in sel):
            menu.addAction(self.actions["detach"])
        menu.addSeparator()
        menu.addAction(self.actions["duplicate"])
        menu.addAction(self.actions["mirror"])
        menu.addAction(self.actions["pattern"])
        menu.addSeparator()
        menu.addAction(self.actions["mate"])
        menu.addAction(self.actions["align_hole"])
        menu.addAction(self.actions["align_edge"])
        menu.addAction(self.actions["drill"])
        menu.addAction(self.actions["footprint"])
        vis = menu.addAction("Masquer" if all(asm.nodes[s].visible for s in sel) else "Afficher")
        vis.triggered.connect(lambda: c.run(C.SetVisible(sel, not all(asm.nodes[s].visible for s in sel))))
        menu.addAction("Isoler", lambda: self._isolate(sel))
        menu.addAction("Tout afficher", lambda: c.run(C.SetVisible(list(asm.nodes), True)))
        menu.addSeparator()
        menu.addAction(self.actions["color"])
        if len(sel) == 1 and isinstance(asm.nodes[sel[0]], Part) and asm.nodes[sel[0]].source.kind == "library":
            menu.addAction(icon("library"), "Éditer le modèle maître…", lambda: self.edit_master(asm.part(sel[0]).source.component_uuid))
        menu.addAction(icon("export"), "Exporter cette pièce usinée (STEP / IGES / BREP / 3MF / STL)…", lambda: self.export("step", sel))
        menu.addAction(icon("export2d"), "Export 2D de la sélection (SVG / DXF)…", lambda: self.show_export2d(sel))
        menu.addSeparator()
        menu.addAction(self.actions["delete"])

    def _isolate(self, sel) -> None:
        asm = self.ctl.document.assembly
        keep = set()
        for s in sel:
            keep.add(s)
            keep.update(asm.descendants(s))
            keep.update(asm.ancestors(s))
        hide = [n for n in asm.nodes if n not in keep]
        self.ctl.run(C.SetVisible(hide, False), quiet=True)

    def context_menu(self, global_pos: QPoint) -> None:
        menu = QMenu(self)
        self.build_context_menu(menu)
        menu.exec(global_pos)

    def floating_menu(self, global_pos: QPoint) -> None:
        """Menu flottant sous le curseur (S / Espace)."""
        menu = QMenu(self)
        menu.setStyleSheet("QMenu { font-size: 11pt; } QMenu::item { padding: 6px 24px 6px 12px; }")
        for k in ("move", "mate", "align_hole", "align_edge", "dims", "align", "duplicate", "detach", "footprint", "drill", "measure"):
            menu.addAction(self.actions[k])
        menu.addSeparator()
        menu.addAction(self.actions["library"])
        menu.addAction(self.actions["fastener"])
        menu.exec(global_pos)

    def op_menu(self, part_id: str, op_id: str, pos: QPoint) -> None:
        part = self.ctl.document.assembly.part(part_id)
        op = next((o for o in part.ops if o.id == op_id), None)
        if op is None:
            return
        menu = QMenu(self)
        menu.addAction(icon("edit"), "Modifier…", lambda: self.edit_op(part_id, op_id))
        menu.addAction("Désactiver" if op.enabled else "Activer",
                       lambda: self.ctl.run(C.UpdateOp(part_id, op_id, {"enabled": not op.enabled})))
        menu.addAction(icon("delete"), "Supprimer", lambda: self.ctl.run(C.RemoveOp(part_id, op_id)))
        menu.exec(pos)

    # ================================================================ aide
    def show_shortcuts(self) -> None:
        QMessageBox.information(self, "Raccourcis clavier", (
            "1 Face · 2 Arrière · 3 Gauche · 4 Droite · 5 Dessus · 6 Dessous · 0 Isométrique · F Centrer\n"
            "T Déplacer / Transformer · M Aimant 2 clics · R Pivoter 90° (aimant) · C Cotes aux bords\n"
            "Maj+H Trou sur trou · Maj+B Bord sur bord · P Usinage / Perçage (Entrée : valider) · Maj+M Mesurer\n"
            "X Rayons X · E Vue éclatée · S / Espace Menu flottant · Échap Quitter l'outil\n"
            "Flèches : déplacer la sélection d'un pas (Maj : pas fin)\n"
            "Ctrl+D Dupliquer · Ctrl+G Grouper · Ctrl+Maj+G Dissocier · Suppr Supprimer\n"
            "Ctrl+Z / Ctrl+Y Annuler / Rétablir · Ctrl+S Enregistrer · Ctrl+E Exporter · Ctrl+Maj+E Export 2D\n"
            "Ctrl+, Paramètres · F3 Bibliothèque · F7 Collisions\n\n"
            f"Souris — {PROFILES[self.ctl.settings.display.mouse_preset][0]} : {PROFILES[self.ctl.settings.display.mouse_preset][1]}\n\n"
            "Gizmo : glisser une flèche (axe), un carré (plan) ou un arc (rotation) ; pendant le glissement, tapez une valeur puis Entrée.\n"
            "Alt = déplacement libre, Maj = pas fin."))

    def about(self) -> None:
        QMessageBox.about(self, "À propos de SnapBox", (
            f"<h3>SnapBox {APP_VERSION}</h3>"
            "<p>Assemblage 3D léger de boîtiers, façades, platines et composants.</p>"
            "<p>Bibliothèque de composants intelligents partageable en réseau, assemblage par aimants, "
            "cotes aux bords persistantes, usinage non destructif et exports complets.</p>"
            "<p>Moteur : OpenCASCADE (OCP) · Rendu : VTK · Interface : Qt (PySide6)</p>"))

    # ================================================================ fermeture
    def closeEvent(self, ev) -> None:
        if not self.maybe_save():
            ev.ignore()
            return
        if self.viewport.tool != "select":
            self.viewport.set_tool("select")  # rend au panneau droit son état normal avant de le mémoriser
        self._save_state()
        for w in (self.library_window, self.export2d):
            if w is not None:
                w.close()
        crashlog.set_notifier(None)
        self.viewport.shutdown()
        ev.accept()
