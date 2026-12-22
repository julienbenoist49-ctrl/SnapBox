"""Fenêtre principale SnapBox : barres d'outils modulaires, arborescence, viewport 3D, inspecteur."""
from __future__ import annotations

import inspect
from pathlib import Path

from PySide6.QtCore import QByteArray, QPoint, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QActionGroup, QKeySequence
from PySide6.QtWidgets import (
    QDockWidget,
    QFileDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QToolBar,
    QToolButton,
    QWidget,
)

from ..core import commands as C
from ..core import crashlog
from ..core import geometry as geo
from ..core import layout_tools as lt
from ..core.analysis import find_collisions, format_mass
from ..core.assembly import Group, Part
from ..core.constraints import SupportRelation
from ..core.library import Library
from ..core.materials import all_materials
from ..core.paths import APP_VERSION
from ..core.project import SASM_EXT, SASMZ_EXT
from ..core.scmp import SCMP_EXT
from ..core.step_io import CAD_EXTENSIONS
from ..render.scene import DISPLAY_MODES
from .dialogs import CollisionsDialog, DuplicateDialog, MeasureDialog, MirrorDialog, PartsDialog, PatternDialog
from .export2d_dialog import Export2DDialog
from .export_dialog import FORMATS, FORMATS_2D, ExportDialog
from .icons import app_icon, icon
from .inspector import Inspector
from .layout_dialogs import EquipPanelDialog, ImplantListDialog
from .library_window import LibraryWindow
from .machining_panel import MachiningPanel
from .mouse_profiles import PROFILES
from .scene_tree import SceneTree
from .settings_dialog import SettingsDialog
from .viewport import Viewport

#: outils modaux du viewport : action <-> outil
TOOL_ACTIONS = ("move", "mate", "align_hole", "align_edge", "drill", "measure")

#: barres d'outils indépendantes : (identifiant, titre, actions) ; ``None`` = séparateur. Une commande = un clic.
TOOLBARS: tuple[tuple[str, str, tuple], ...] = (
    ("project", "Fichier && Projet", ("new", "open", "save", "import_cad", "pack", None, "undo", "redo", None, "settings")),
    ("library", "Bibliothèque && Générateurs", ("library", "fastener", "plate", "din", "duct")),
    ("assembly", "Assemblage && Aimantation", ("exit_tool", "move", "snap_slide", "lock", "mate", "dims", None, "duplicate", "pattern", "group",
                                              "ungroup", None, "detach", "explode")),
    ("align", "Alignement && Implantation", ("align_hole", "align_edge", "center_x", "center_y", "center_z", "distribute", "mirror", None,
                                            "panel_layout", "bom_layout")),
    ("machining", "Usinage && Mesure", ("drill", "shape_editor", "footprint", "fastener_holes", None, "measure", "mass", "collisions")),
    ("display", "Affichage, Coupe && Exports", ("mode_shaded_edges", "mode_wireframe", "mode_xray", "section", "fit", None,
                                               "export", "export2d")),
)
TOOLBAR_BREAK = "align"  # disposition d'origine sur deux rangées : celle-ci commence la seconde
LAYOUT_VERSION = 5  # v0.8 : goulotte, gabarit, implantation ; une disposition enregistrée par une autre version (ruban unique) est ignorée, pas mélangée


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
        self._create_menus()
        self._create_toolbars()
        self._create_status()
        self._connect()
        self._sync_lock_action()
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
             checkable: bool = False, short: str | None = None) -> QAction:
        """``short`` : libellé sous l'icône dans les barres d'outils (le texte complet reste dans les menus)."""
        a = QAction(icon(ic) if ic else None, text, self) if ic else QAction(text, self)
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
            a.setShortcutContext(Qt.WindowShortcut)
        tip_text = tip or text
        a.setToolTip(f"{tip_text}  ({QKeySequence(shortcut).toString(QKeySequence.NativeText)})" if shortcut else tip_text)
        a.setStatusTip(tip_text)
        a.setIconText(short or text.rstrip("…").replace("&&", "&"))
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
        A("pack", "Pack && Go…", "pack", self.pack_and_go, None, "Archive autonome .sasmz (projet + composants)", short="Pack")
        A("import_cad", "Importer une pièce CAO…", "import", self.import_cad, "Ctrl+I", "Importer un STEP / IGES / BREP dans l'assemblage", short="Importer")
        A("library", "Bibliothèque", "library", self.show_library, "F3", "Ouvrir la bibliothèque de composants")
        A("fastener", "Visserie", "fastener", lambda: self.insert_parts(0), None, "Visserie ISO M2–M10, écrous, rondelles, entretoises")
        A("plate", "Platine…", "plate", lambda: self.insert_parts(1), None, "Platine / façade rectangulaire")
        A("din", "Rail DIN…", "din", lambda: self.insert_parts(2), None, "Rail DIN symétrique 35 mm (EN 60715) : TH 35-7,5 ou TH 35-15")
        A("duct", "Goulotte…", "duct", lambda: self.insert_parts(3), None, "Goulotte de câblage à peigne, 25 × 40 à 100 × 100 mm")
        A("panel_layout", "Équiper la platine…", "panel_layout", self.equip_panel, None,
          "Rails DIN et goulottes posés d'un coup sur la platine sélectionnée (gabarit d'armoire)", short="Équiper")
        A("bom_layout", "Implanter une liste…", "bom_layout", self.implant_list, None,
          "Coller une nomenclature (référence, quantité, repère) : les composants de la bibliothèque sont clipsés sur les rails DIN",
          short="Implanter")
        A("exit_tool", "Retour", "back", self.viewport.exit_tool, None, "Quitter l'outil actif et revenir à la sélection (Échap)")
        A("move", "Déplacer", "move", lambda on: self.viewport.set_tool("move" if on else "select"), "T",
          "Déplacer / Transformer la pièce ou le groupe : flèches, rotations et saisie des valeurs", checkable=True)
        A("mate", "Aimant 2 clics", "magnet", lambda on: self.viewport.set_tool("mate" if on else "select"), "M",
          "Aimant 2 clics (pose précise) : connecteur de la pièce à déplacer, puis connecteur cible", checkable=True)
        A("snap_slide", "Aimant auto", "snap_slide", c.set_snap_slide, "G",
          "Aimant auto : aide au placement, sans rien bloquer.\n"
          "1. Glissez une pièce : à l'approche, elle se colle bord à bord contre ses voisines et s'aligne sur leurs arêtes "
          "(zone de contact en vert clair) ; près d'un rail DIN, elle s'y cale et coulisse le long du rail (flèche verte).\n"
          "   Continuez de tirer : elle se décroche et redevient libre.\n"
          "2. C'est bon ? Cliquez le cadenas « Figer » (L) : elle ne bougera plus, même par erreur.\n"
          "Coupé : placement libre (Gizmo et aimant 2 clics)", checkable=True)
        self.actions["snap_slide"].setChecked(bool(c.settings.assembly.snap_slide))
        A("lock", "Figer", "unlock", self.toggle_lock, "L",
          "Figer / Déverrouiller (cadenas) : la pièce figée ne peut plus être déplacée, pivotée ni sortir de son rail DIN "
          "par erreur ; elle suit seulement son support. Un clic sur le cadenas la libère.", checkable=True)
        A("rot_minus", "Pivoter −90°", "rot_cw", lambda: self.quarter_turn(-90.0), None,
          "Pivoter la sélection de −90° autour de la verticale (sens horaire vu de dessus ; une pièce posée reste sur sa paroi)",
          short="−90°")
        A("rot_plus", "Pivoter +90°", "rot_ccw", lambda: self.quarter_turn(90.0), None,
          "Pivoter la sélection de +90° autour de la verticale (sens trigonométrique vu de dessus ; une pièce posée reste sur sa paroi)",
          short="+90°")
        A("align_hole", "Trou sur trou (coaxialité)", "coaxial", lambda on: self.viewport.set_tool("align_hole" if on else "select"), "Shift+H",
          "Aligner Trou-Trou : axes de deux trous ou cylindres confondus, en 2 clics", checkable=True, short="Trou-Trou")
        A("align_edge", "Bord sur bord (affleurement)", "coplanar", lambda on: self.viewport.set_tool("align_edge" if on else "select"), "Shift+B",
          "Aligner Bord-Bord : deux bords ou deux faces au même niveau, en 2 clics", checkable=True, short="Bord-Bord")
        for k in "xyz":
            A(f"center_{k}", f"Centrer en {k.upper()}", f"center_{k}", lambda _c=False, a=k: self.center_selection(a), None,
              f"Centrer {k.upper()} : la pièce (même dans un sous-assemblage) au milieu de sa paroi selon {k.upper()}, ou de la paroi "
              "de référence choisie dans l'inspecteur (Centrage ▸ Autre paroi…) ; plusieurs pièces : centres alignés sur la première",
              short=f"Centrer {k.upper()}")
        A("distribute", "Répartir", "distribute", self.distribute_selection, None,
          "Répartir : écarts égaux entre les pièces sélectionnées (3 au minimum), dans leur direction d'étalement")
        A("dims", "Cotes", "ruler", c.set_live_dims, "C",
          "Cotes en direct (C) : pendant un glissement Aimant auto ou un dépôt depuis la bibliothèque, affiche les distances "
          "X / Y aux bords de la face support, le décollement Z et l'écart à la voisine la plus proche.\n"
          "Une pièce posée et sélectionnée garde ses cotes aux bords : cliquez une valeur pour la modifier "
          "(ou « Recoter aux bords » dans le menu flottant).", checkable=True)
        self.actions["dims"].setChecked(bool(c.settings.assembly.live_dims))
        A("redim", "Recoter aux bords", "ruler", self.edit_dims, None, "Modifier la cote aux bords de la pièce posée sélectionnée")
        A("mirror", "Miroir…", "mirror", self.mirror, None, "Symétrie / miroir de la sélection")
        A("duplicate", "Dupliquer", "duplicate", lambda: c.duplicate(), "Ctrl+D", "Dupliquer la sélection")
        A("duplicate_offset", "Dupliquer avec décalage…", "duplicate", self.duplicate_offset)
        A("pattern", "Réseau…", "pattern", self.pattern, None, "Répétition linéaire")
        A("group", "Grouper", "group", lambda: c.group(), "Ctrl+G", "Grouper en sous-assemblage rigide")
        A("ungroup", "Dissocier", "ungroup", c.ungroup, "Ctrl+Shift+G", "Dissocier le sous-assemblage")
        A("detach", "Démonter", "detach", c.detach, None, "Libérer / détacher les contraintes de la sélection")
        A("explode", "Éclaté", "explode", self.toggle_explode, "E", "Vue éclatée temporaire", checkable=True)
        A("drill", "Usinage", "drill", lambda on: self.viewport.set_tool("drill" if on else "select"), "P",
          "Usinage / Perçage sur une face plane : trous, rectangles, oblongs, polygones, encoches", checkable=True)
        A("shape_editor", "Créateur de formes…", "shape_editor", self.open_shape_creator, None,
          "Créateur d'empreinte / forme spécifique : tracé, import DXF / SVG, découpes normalisées", short="Formes")
        A("footprint", "Empreinte", "footprint", c.drill_footprint, None, "Percer l'empreinte du composant dans sa paroi support")
        A("fastener_holes", "Perçage vis", "op_hole", lambda: c.drill_fastener(), None, "Percer les trous de passage d'une vis aimantée", short="Trous vis")
        A("measure", "Mesurer", "measure", lambda on: self.viewport.set_tool("measure" if on else "select"), "Shift+M",
          "Pied à coulisse : distance, entraxe, diamètres", checkable=True)
        A("mass", "Masse / CdG", "mass", self.show_mass, None, "Masse totale et centre de gravité", short="Masse")
        A("section", "Coupe", "section", lambda on: self.viewport.section_check.setChecked(on), None, "Plan de coupe dynamique", checkable=True)
        self.mode_actions = {}
        modes = QActionGroup(self)
        for mode, ic, short in (("shaded_edges", "display", "Ombré"), ("shaded", "display", "Sans arêtes"), ("wireframe", "wireframe", "Filaire"),
                                ("xray", "xray", "Rayons X")):
            a = A(f"mode_{mode}", DISPLAY_MODES[mode], ic, lambda m=mode: self.viewport.set_mode(m), None, f"Affichage : {DISPLAY_MODES[mode]}",
                  checkable=True, short=short)
            modes.addAction(a)
            self.mode_actions[mode] = a
        A("xray", "Basculer en rayons X", "xray", self.toggle_xray, "X")
        A("keepout", "Zones Keep-Out", "keepout", lambda on: self.viewport.keepout_check.setChecked(on), None, "Afficher les zones d'encombrement",
          checkable=True)
        A("collisions", "Collisions", "collision", self.check_collisions, "F7", "Contrôle des collisions et zones Keep-Out")
        A("export", "Exporter", "export", lambda: self.export(), "Ctrl+E", "Exporter (STEP, SVG, DXF, 3MF, STL, GLB, PNG, BOM)")
        A("export2d", "Export 2D (SVG / DXF / PNG)…", "export2d", lambda: self.show_export2d(), "Ctrl+Shift+E",
          "Plan 2D à l'échelle 1:1 ou image PNG, avec aperçu : pièces, sous-pièces, orientation, cotes", short="Plan 2D")
        A("undo", "Annuler", "undo", c.undo, "Ctrl+Z")
        A("redo", "Rétablir", "redo", c.redo, "Ctrl+Y")
        A("settings", "Paramètres", "settings", self.show_settings, "Ctrl+,", "Paramètres généraux")
        A("delete", "Supprimer", "delete", c.delete_selection, "Del")
        A("fit", "Centrer la vue", "fit", self.viewport.fit, None, "Cadrer la scène (F)", short="Cadrer")
        A("select_all", "Tout sélectionner", None, lambda: c.select(list(c.document.assembly.roots)), "Ctrl+A")
        self.tool_group = QActionGroup(self)
        self.tool_group.setExclusionPolicy(QActionGroup.ExclusionPolicy.ExclusiveOptional)
        for k in TOOL_ACTIONS:
            self.tool_group.addAction(self.actions[k])
        self.actions["exit_tool"].setEnabled(False)

    # ---------------------------------------------------------------- barres d'outils
    def _create_toolbars(self) -> None:
        """Barres indépendantes : déplaçables, ancrables sur les quatre bords, flottantes ; disposition mémorisée."""
        self.toolbars: dict[str, QToolBar] = {}
        for key, title, content in TOOLBARS:
            bar = QToolBar(title.replace("&&", "&"), self)
            bar.setObjectName(f"toolbar_{key}")
            bar.setIconSize(QSize(24, 24))
            bar.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
            for name in content:
                bar.addSeparator() if name is None else bar.addAction(self.actions[name])
            if key == TOOLBAR_BREAK:
                self.addToolBarBreak(Qt.TopToolBarArea)
            self.addToolBar(Qt.TopToolBarArea, bar)
            back = bar.widgetForAction(self.actions["exit_tool"])
            if back is not None:
                back.setObjectName("exitTool")
            self.toolbars[key] = bar
            self.bars_menu.addAction(bar.toggleViewAction())
        # largeur qu'il faut aux deux rangées d'origine avec leurs libellés : en dessous, les icônes seules, toutes visibles
        rows: list[int] = [0]
        for key, bar in self.toolbars.items():
            if key == TOOLBAR_BREAK:
                rows.append(0)
            bar.ensurePolished()
            rows[-1] += bar.sizeHint().width() + 6
        self._labels_width = max(rows)
        self.bars_menu.addSeparator()
        self.labels_action = self.bars_menu.addAction("Libellés sous les icônes")
        self.labels_action.setCheckable(True)
        self.labels_action.setChecked(True)
        self.labels_action.toggled.connect(lambda _on: self._apply_labels())
        self.bars_menu.addAction("Réinitialiser la disposition", self.reset_layout)

    def createPopupMenu(self) -> QMenu:
        """Clic droit sur une barre d'outils : afficher, masquer, réinitialiser (et les deux panneaux)."""
        menu = QMenu(self)
        menu.addActions(self.bars_menu.actions())
        menu.addSeparator()
        menu.addAction(self.tree_dock.toggleViewAction())
        menu.addAction(self.insp_dock.toggleViewAction())
        return menu

    def _apply_labels(self) -> None:
        style = Qt.ToolButtonTextUnderIcon if self.labels_action.isChecked() and self.width() >= self._labels_width else Qt.ToolButtonIconOnly
        for bar in self.toolbars.values():
            if bar.toolButtonStyle() != style:
                bar.setToolButtonStyle(style)

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        if hasattr(self, "labels_action"):
            self._apply_labels()

    def reset_layout(self) -> None:
        self.labels_action.setChecked(True)
        self.restoreState(self._default_layout, LAYOUT_VERSION)
        self.resizeDocks([self.tree_dock, self.insp_dock], [290, 380], Qt.Horizontal)

    # ---------------------------------------------------------------- menus
    def _create_menus(self) -> None:
        mb = self.menuBar()
        f = mb.addMenu("&Fichier")
        for k in ("new", "open", "save", "save_as", "pack", "import_cad"):
            f.addAction(self.actions[k])
        self.recent_menu = f.addMenu("Projets récents")
        f.addSeparator()
        f.addAction(self.actions["export"])
        formats = f.addMenu("Exporter au format")
        for code, label, ic, _f, _e in FORMATS:
            formats.addAction(icon(ic), label.replace("&", "&&"), lambda c=code: self.export(c))
        f.addAction(self.actions["export2d"])
        f.addSeparator()
        f.addAction(self.actions["settings"])
        f.addAction("Quitter", self.close)
        e = mb.addMenu("&Édition")
        for k in ("undo", "redo", "delete", "select_all", None, "duplicate", "duplicate_offset", "pattern", "mirror", None, "group", "ungroup",
                  "detach"):
            e.addSeparator() if k is None else e.addAction(self.actions[k])
        mats = e.addMenu(icon("palette"), "Matière (MatLib)")
        for m in all_materials():
            mats.addAction(m.name, lambda n=m.name: self.ctl.selection and self.ctl.run(C.SetMaterial(list(self.ctl.selection), n)))
        e.addAction("Réinitialiser couleurs et matière", lambda: self.ctl.selection and self.ctl.run(C.ResetOverrides(list(self.ctl.selection))))
        o = mb.addMenu("&Outils")
        self.align_menu = self._build_align_menu()
        for k in ("library", "fastener", "plate", "din", "duct", "panel_layout", "bom_layout", None, "move", "snap_slide", "lock", "mate", "rot_minus", "rot_plus", "align_hole", "align_edge",
                  "dims", "redim", "align", None, "drill",
                  "shape_editor", "footprint", "fastener_holes", None, "measure", "mass", "collisions", None, "exit_tool"):
            if k is None:
                o.addSeparator()
            elif k == "align":
                o.addMenu(self.align_menu)
            else:
                o.addAction(self.actions[k])
        v = mb.addMenu("&Affichage")
        for a in self.mode_actions.values():
            v.addAction(a)
        v.addSeparator()
        for k in ("xray", "section", "keepout", "explode"):
            v.addAction(self.actions[k])
        views = v.addMenu(icon("view_iso"), "Vues standards")
        for key, label, k in (("front", "Face avant", "1"), ("back", "Arrière", "2"), ("left", "Gauche", "3"), ("right", "Droite", "4"),
                              ("top", "Dessus", "5"), ("bottom", "Dessous", "6"), ("iso", "Isométrique", "0")):
            views.addAction(icon(f"view_{key}"), f"{label}\t{k}", lambda v=key: self.viewport.view(v))
        v.addAction(self.actions["fit"])
        v.addSeparator()
        self.bars_menu = v.addMenu("Barres d'outils")
        v.addAction(self.tree_dock.toggleViewAction())
        v.addAction(self.insp_dock.toggleViewAction())
        h = mb.addMenu("&Aide")
        h.addAction("Raccourcis clavier", self.show_shortcuts)
        h.addAction("À propos de SnapBox", self.about)

    def _build_align_menu(self) -> QMenu:
        """Alignements moins courants (bords, axe Z) : les principaux ont leur bouton dans la barre « Alignement Direct »."""
        menu = QMenu("Aligner / Répartir", self)
        menu.setIcon(icon("align"))
        for axis in "xyz":
            for mode, label, ic in (("min", "bords min", "align_min"), ("center", "centres", "align"), ("max", "bords max", "align_max")):
                menu.addAction(icon(ic), f"Aligner en {axis.upper()} : {label}",
                               lambda a=axis, m=mode: self._on_selection_of(2, lambda ids: C.Align(ids, a, m)))
            menu.addAction(icon("distribute"), f"Répartir en {axis.upper()}", lambda a=axis: self._on_selection_of(3, lambda ids: C.Distribute(ids, a)))
            menu.addSeparator()
        menu.addAction(icon("center"), "Centrer sur la paroi support", self.center_on_support)
        return menu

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
        c.selectionChanged.connect(lambda _s: self._sync_lock_action())
        c.documentChanged.connect(lambda _p: self._sync_lock_action())
        c.documentReset.connect(self._sync_lock_action)
        c.libraryChanged.connect(lambda _s: self._update_status())
        c.settingsChanged.connect(self._sync_assembly_actions)
        v = self.viewport
        v.contextMenuRequested.connect(self.context_menu)
        v.floatingMenuRequested.connect(self.floating_menu)
        v.toolChanged.connect(self._on_tool)
        for signal in (v.mode_combo.currentIndexChanged, v.section_check.toggled, v.keepout_check.toggled, v.explode_slider.valueChanged):
            signal.connect(lambda _v: self._sync_display_actions())
        self.tree.contextMenuRequested.connect(self.context_menu)
        self.tree.opContextMenuRequested.connect(self.op_menu)
        self.tree.bodyContextMenuRequested.connect(self.body_menu)
        self.inspector.editMasterRequested.connect(self.edit_master)
        self.inspector.pickCenterFaceRequested.connect(self.viewport.start_face_pick)
        self.inspector.exportPartRequested.connect(lambda ids: self.export("step", ids))
        self.inspector.editOpRequested.connect(self.edit_op)

    def _post_show(self) -> None:
        if not self._layout_restored:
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
        self._sync_display_actions()

    def _sync_display_actions(self) -> None:
        """Boutons d'affichage et réglages au pied de la vue 3D : deux accès au même état."""
        v = self.viewport
        for key, on in ((f"mode_{v.scene.mode}", True), ("section", v.section_check.isChecked()), ("keepout", v.keepout_check.isChecked()),
                        ("explode", v.explode_slider.value() > 0)):
            if key in self.actions:
                self.actions[key].setChecked(on)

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
        self._default_layout = self.saveState(LAYOUT_VERSION)
        self._layout_restored = False
        ws = self.ctl.settings.window_state or {}
        try:
            if ws.get("geometry"):
                self.restoreGeometry(QByteArray.fromHex(ws["geometry"].encode()))
            if ws.get("state"):
                self._layout_restored = self.restoreState(QByteArray.fromHex(ws["state"].encode()), LAYOUT_VERSION)
        except Exception as exc:  # réglages abîmés : disposition d'origine
            crashlog.log_exception("Disposition de la fenêtre", exc)
        self.labels_action.setChecked(bool(ws.get("labels", True)))
        self._apply_labels()

    def _save_state(self) -> None:
        self.ctl.settings.window_state = {
            "geometry": bytes(self.saveGeometry().toHex()).decode(),
            "state": bytes(self.saveState(LAYOUT_VERSION).toHex()).decode(),
            "labels": self.labels_action.isChecked(),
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
        if path.suffix.lower() == SCMP_EXT:
            self.open_component_file(path)
            return
        if path.suffix.lower() in CAD_EXTENSIONS:
            self.ctl.import_cad_file(path)
            return
        if self.ctl.open_project(path):
            self._update_recent()

    def open_component_file(self, path: Path, ask=None) -> str | None:
        """Double-clic sur un ``.scmp`` : ouvert dans l'éditeur s'il est dans la bibliothèque active ; sinon copié dedans, sur
        accord, puis ouvert. Retourne l'UUID du composant ouvert."""
        import os
        import shutil

        from ..core.scmp import read_manifest

        ask = ask or (lambda text: QMessageBox.question(self, "Composant SnapBox", text) == QMessageBox.Yes)
        lib = self.ctl.library
        try:
            d = read_manifest(path)
        except Exception as exc:
            QMessageBox.warning(self, "Composant SnapBox", f"{path.name} est illisible : {crashlog.summary(exc)}")
            return None
        if lib.get(d.uuid) is None:
            if lib.read_only:
                QMessageBox.information(self, "Composant SnapBox", f"« {d.name} » n'est pas dans la bibliothèque active, ouverte en "
                                        "lecture seule : impossible de l'y ajouter.")
                return None
            if not ask(f"« {d.name} » n'est pas dans la bibliothèque active :\n{lib.directory}\n\nL'y copier pour l'utiliser ?"):
                return None
            target = lib.directory / path.name
            n = 1
            while target.exists():
                target = lib.directory / f"{path.stem}_{n}{SCMP_EXT}"
                n += 1
            try:
                tmp = target.with_name(target.name + ".tmp")
                shutil.copy2(path, tmp)
                os.replace(tmp, target)  # écriture atomique : bibliothèque réseau partagée
            except OSError as exc:
                QMessageBox.warning(self, "Composant SnapBox", f"Copie impossible dans la bibliothèque : {exc}")
                return None
            self.ctl.refresh_library()
        w = self.show_library()
        w.populate(keep_categories=False)
        w.open_editor_for(d.uuid)
        return d.uuid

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
            self.ctl.status("Composant inséré — Aimant actif : cliquez son point d'ancrage puis la face cible (Échap pour quitter)", 8000)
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

    # ---------------------------------------------------------------- implantation (v0.8)
    def _run_placed(self, items: list[dict], label: str) -> list[str]:
        from PySide6.QtWidgets import QApplication

        cmd = C.InsertPlacedParts(items, label=label)
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            ok = self.ctl.run(cmd, quiet=True)
        finally:
            QApplication.restoreOverrideCursor()
        if ok:
            self.ctl.select(cmd.created)
        return cmd.created if ok else []

    def equip_panel(self) -> None:
        """Rails DIN et goulottes sur la platine sélectionnée, en une commande."""
        asm = self.ctl.document.assembly
        sel = [s for s in self.ctl.selection if isinstance(asm.nodes.get(s), Part)]
        if len(sel) != 1:
            self.ctl.alert("Équiper la platine : sélectionnez d'abord la platine (une seule pièce).")
            return
        dlg = EquipPanelDialog(self.ctl, sel[0], self)
        if not dlg.exec():
            return
        try:
            plan = lt.equip_plan(self.ctl.document, sel[0], **dlg.options())
        except lt.LayoutError as exc:
            self.ctl.alert(f"Équiper la platine : {exc}")
            return
        if self._run_placed(plan.items, "Équiper la platine"):
            self.ctl.status(f"Platine équipée : {plan.summary()}", 8000)

    def implant_list(self) -> None:
        """Nomenclature collée -> modules de la bibliothèque clipsés sur les rails DIN."""
        doc = self.ctl.document
        picked = [s for s in self.ctl.selection if s in doc.assembly.nodes]
        rails = [r.id for r in lt.find_rails(doc, picked)] if picked else []
        dlg = ImplantListDialog(self.ctl, rails, self)
        if not dlg.exec() or not dlg.items:
            return
        created = self._run_placed(dlg.items, "Implanter une liste")
        if created:
            text = f"{len(created)} module(s) clipsé(s) sur les rails"
            if dlg.skipped:
                self.ctl.alert(f"{text} ; {len(dlg.skipped)} ligne(s) non posée(s) : " + " ; ".join(dlg.skipped[:3])
                               + (" ; …" if len(dlg.skipped) > 3 else ""))
            else:
                self.ctl.status(text, 8000)

    def _sync_assembly_actions(self) -> None:
        a = self.ctl.settings.assembly
        for action, on in ((self.actions["snap_slide"], a.snap_slide), (self.actions["dims"], a.live_dims)):
            if action.isChecked() != bool(on):
                action.blockSignals(True)
                action.setChecked(bool(on))
                action.blockSignals(False)

    # ---------------------------------------------------------------- cadenas et quart de tour
    def _selected_roots(self) -> list[str]:
        asm = self.ctl.document.assembly
        return asm.top_level([s for s in self.ctl.selection if s in asm.nodes])

    def _sync_lock_action(self) -> None:
        """Le cadenas montre l'état de la sélection : fermé (coché) si tout est figé."""
        asm = self.ctl.document.assembly
        ids = self._selected_roots()
        frozen = bool(ids) and all(asm.is_frozen(i) for i in ids)
        a = self.actions["lock"]
        a.setEnabled(bool(ids))
        if a.isChecked() != frozen:
            a.setChecked(frozen)
        a.setIcon(icon("lock" if frozen else "unlock"))
        a.setText("Déverrouiller" if frozen else "Figer")
        a.setIconText("Figée" if frozen else "Figer")
        for k in ("rot_minus", "rot_plus"):
            self.actions[k].setEnabled(bool(ids))

    def toggle_lock(self, on: bool) -> None:
        ids = self._selected_roots()
        if not ids:
            self.ctl.alert("Figer : sélectionnez d'abord la pièce ou le groupe à figer")
        elif self.ctl.run(C.SetLocked(ids, bool(on))):
            names = ", ".join(self.ctl.document.assembly.node(i).name for i in ids[:3]) + (" …" if len(ids) > 3 else "")
            self.ctl.status(f"Figée : {names} — cliquez le cadenas pour la libérer" if on else f"Libérée : {names}", 6000)
        self._sync_lock_action()

    def quarter_turn(self, degrees: float) -> None:
        self.ctl.quarter_turn(degrees)

    def edit_dims(self) -> None:
        sel = self.ctl.selection
        if len(sel) == 1 and sel[0] in self.ctl.document.assembly.nodes:
            if self.viewport.dim_items:  # pièce posée, ou élément d'un sous-assemblage posé
                self.viewport._open_dim_editor(self.viewport.dim_items[0])
                self.ctl.status("Saisissez la cote puis Entrée — clic droit sur une cote : bord de référence / centre / bord extérieur", 8000)
                return
        self.ctl.status("Sélectionnez une pièce posée sur une face (aimant) pour afficher et modifier ses cotes aux bords", 6000)

    def _on_selection_of(self, count: int, command) -> bool:
        """Lance ``command(ids)`` si assez d'éléments sont sélectionnés, sinon dit ce qu'il manque."""
        ids = [i for i in self.ctl.selection if i in self.ctl.document.assembly.nodes]
        if len(ids) < count:
            self.ctl.status(f"Sélectionnez au moins {count} pièces (Maj+clic) ; la première sert de référence", 5000)
            return False
        return bool(self.ctl.run(command(ids)))

    def center_selection(self, axis: str) -> None:
        """Un clic : une pièce (même dans un sous-assemblage) se centre selon cet axe sur sa paroi ou sur la paroi de
        référence choisie ; plusieurs pièces alignent leur centre sur la première."""
        self.ctl.center_axis(axis.upper())

    def distribute_selection(self) -> None:
        """Répartit dans la direction où les pièces sont le plus étalées : aucun choix d'axe à faire."""
        asm, prov = self.ctl.document.assembly, self.ctl.document.provider

        def command(ids):
            centers = [geo.bounds_center(prov.node_world_bounds(asm, i)) for i in ids]
            spread = [max(c[k] for c in centers) - min(c[k] for c in centers) for k in range(3)]
            return C.Distribute(ids, "xyz"[spread.index(max(spread))])

        self._on_selection_of(3, command)

    def center_on_support(self) -> None:
        for nid in self.ctl.selection:
            if isinstance(self.ctl.document.assembly.node(nid).constraint, SupportRelation):
                self.ctl.run(C.CenterOnSupport(nid))

    def open_shape_creator(self) -> None:
        """Créateur d'empreinte / forme spécifique ; la forme validée s'ouvre dans l'atelier d'usinage."""
        self.viewport.machining.open_creator()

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

    def toggle_xray(self) -> None:
        self.viewport.set_mode("shaded_edges" if self.viewport.scene.mode == "xray" else "xray")
        self._sync_display_actions()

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

    def export(self, preset: str | None = None, ids: list[str] | None = None, keep: dict | None = None) -> None:
        """``ids`` : pièces ou groupes ; ``keep`` : pièces et sous-pièces (voir ``core.exporters.subset``)."""
        if preset in FORMATS_2D:
            self.show_export2d(ids, keep=keep, output=preset)
            return
        dlg = ExportDialog(self.ctl, self.viewport, self, preset, ids, keep)
        dlg.export2dRequested.connect(lambda chosen, fmt: self.show_export2d(keep=chosen, output=fmt))
        dlg.exec()
        dlg.deleteLater()
        if self.export2d is None or not self.export2d.isVisible():
            self.ctl.worker.stop()  # rend sa mémoire ; il redémarre à la prochaine demande

    def show_export2d(self, ids: list[str] | None = None, view: str | None = None, keep: dict | None = None, output: str | None = None) -> Export2DDialog:
        """Fenêtre non modale : on peut choisir une face ou masquer une pièce pendant qu'elle est ouverte."""
        if self.export2d is None:
            self.export2d = Export2DDialog(self.ctl, self.viewport, self)
        self.export2d.start(ids, view, keep, output)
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
            menu.addAction(self.actions["din"])
            menu.addAction(self.actions["duct"])
            menu.addAction(self.actions["bom_layout"])
            menu.addAction(self.actions["import_cad"])
            menu.addSeparator()
            menu.addAction(self.actions["fit"])
            return
        menu.addAction(icon("move"), "Déplacer / Transformer l'objet", lambda: self.viewport.set_tool("move"))
        menu.addAction(self.actions["lock"])
        menu.addAction(self.actions["rot_minus"])
        menu.addAction(self.actions["rot_plus"])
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
        self._add_block_actions(menu, sel)
        if len(sel) == 1 and isinstance(asm.nodes[sel[0]], Part) and asm.nodes[sel[0]].source.kind == "library":
            menu.addAction(icon("library"), "Éditer le modèle maître…", lambda: self.edit_master(asm.part(sel[0]).source.component_uuid))
        body = c.current_body()
        if body is not None:
            self._add_body_export(menu, *body)
        menu.addAction(icon("export"), "Exporter cette pièce usinée (STEP / IGES / BREP / 3MF / STL)…", lambda: self.export("step", sel))
        menu.addAction(icon("export2d"), "Export 2D de la sélection (SVG / DXF / PNG)…", lambda: self.show_export2d(sel))
        menu.addSeparator()
        menu.addAction(self.actions["delete"])

    def _add_block_actions(self, menu: QMenu, sel: list[str]) -> None:
        """Composant STEP composé : figé en un bloc, ou déplié en sous-éléments dans l'arborescence."""
        doc = self.ctl.document
        parts = [p for s in sel for p in doc.assembly.parts_under(s) if doc.provider.bodies(p)]
        if not parts:
            return
        ids = [p.id for p in parts]
        if any(not p.block for p in parts):
            menu.addAction(icon("body_part"), "Réunir en un bloc (masquer les sous-éléments)", lambda: self.ctl.run(C.SetBlock(ids, True)))
        if any(p.block for p in parts):
            menu.addAction(icon("body_assembly"), "Inspecter les sous-éléments", lambda: self.ctl.run(C.SetBlock(ids, False, label="Inspecter les sous-éléments")))

    def _add_body_export(self, menu: QMenu, part_id: str, body_id: str) -> None:
        menu.addAction(icon("export"), "Exporter uniquement cette sous-pièce (STEP / SVG / DXF / STL)…",
                       lambda: self.export("step", keep={part_id: [body_id]}))

    def body_menu(self, part_id: str, body_id: str, pos: QPoint) -> None:
        if part_id in self.ctl.document.assembly.nodes:
            menu = QMenu(self)
            self.build_body_menu(menu, part_id, body_id)
            menu.exec(pos)

    def build_body_menu(self, menu: QMenu, part_id: str, body_id: str) -> None:
        """Clic droit sur un sous-élément : l'afficher, le masquer, l'isoler, l'exporter ; le modèle maître n'est pas modifié."""
        doc = self.ctl.document
        part = doc.assembly.part(part_id)
        tops = [b.id for b in doc.provider.bodies(part) if not b.parent]
        if body_id:
            menu.addAction(icon("eye"), "Afficher", lambda: self.ctl.run(C.SetBodiesVisible(part_id, [body_id], True)))
            menu.addAction(icon("eye_off"), "Masquer", lambda: self.ctl.run(C.SetBodiesVisible(part_id, [body_id], False)))
            menu.addAction("Isoler ce sous-élément", lambda: self._isolate_body(part_id, tops, body_id))
        menu.addAction("Tout afficher", lambda: self.ctl.run(C.SetBodiesVisible(part_id, tops, True)))
        menu.addSeparator()
        if body_id:
            self._add_body_export(menu, part_id, body_id)
            menu.addSeparator()
        self._add_block_actions(menu, [part_id])
        if part.source.kind == "library":
            menu.addAction(icon("library"), "Éditer le modèle maître…", lambda: self.edit_master(part.source.component_uuid))

    def _isolate_body(self, part_id: str, tops: list[str], body_id: str) -> None:
        self.ctl.run(C.SetBodiesVisible(part_id, tops, False), quiet=True)
        self.ctl.run(C.SetBodiesVisible(part_id, [body_id], True, label="Isoler un sous-élément"))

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
        for k in ("move", "lock", "rot_minus", "rot_plus", "mate", "align_hole", "align_edge", "center_x", "center_y", "center_z", "redim",
                  "duplicate", "detach", "footprint", "drill", "measure"):
            menu.addAction(self.actions[k])
        menu.addMenu(self.align_menu)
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
            "T Déplacer / Transformer (R : afficher la rotation) · G Aimant auto (Alt : arêtes d'abord) · L Figer / Déverrouiller\n"
            "M Aimant 2 clics (R : pivoter 90°) · C Cotes en direct\n"
            "Maj+H Trou sur trou · Maj+B Bord sur bord · P Usinage / Perçage (Entrée : valider) · Maj+M Mesurer\n"
            "X Rayons X · E Vue éclatée · S / Espace Menu flottant · Échap Quitter l'outil\n"
            "Flèches : déplacer la sélection d'un pas (Maj : pas fin)\n"
            "Ctrl+D Dupliquer · Ctrl+G Grouper · Ctrl+Maj+G Dissocier · Suppr Supprimer\n"
            "Ctrl+Z / Ctrl+Y Annuler / Rétablir · Ctrl+S Enregistrer · Ctrl+E Exporter · Ctrl+Maj+E Export 2D\n"
            "Ctrl+, Paramètres · F3 Bibliothèque · F7 Collisions\n\n"
            f"Souris — {PROFILES[self.ctl.settings.display.mouse_preset][0]} : {PROFILES[self.ctl.settings.display.mouse_preset][1]}\n\n"
            "Gizmo : glisser une flèche (axe) ; R ou « Rotation » ajoute les arcs ; −90° / +90° pivotent d'un clic. Pendant le glissement, "
            "tapez une valeur puis Entrée.\n"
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
        try:
            self.ctl.library.locks.release_all()  # aucun collègue ne reste bloqué par un éditeur fermé de force
        except Exception as exc:
            crashlog.log_exception("Verrous de la bibliothèque", exc, notify=False)
        self.ctl.worker.stop()
        self.viewport.shutdown()
        ev.accept()
