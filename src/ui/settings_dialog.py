"""Paramètres généraux (Ctrl+,) : bibliothèque & réseau, assemblage, navigation & affichage, fabrication."""
from __future__ import annotations

import copy
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.materials import all_materials
from ..core.paths import check_dir_access, get_app_root, get_default_library_dir, is_network_path, resolve_user_path
from ..core.settings import Settings
from .icons import icon
from .mouse_profiles import DEFAULT_PROFILE, PROFILES
from .numeric import NumberSpin


def _dspin(value, lo, hi, dec=2, suffix="", step=1.0) -> QDoubleSpinBox:
    s = NumberSpin()
    s.setRange(lo, hi)
    s.setDecimals(dec)
    s.setSuffix(suffix)
    s.setSingleStep(step)
    s.setValue(value)
    return s


class SettingsDialog(QDialog):
    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Paramètres généraux")
        self.setWindowIcon(icon("settings"))
        self.setMinimumWidth(620)
        self.settings = copy.deepcopy(settings)
        lay = QVBoxLayout(self)
        tabs = QTabWidget()
        tabs.addTab(self._library_tab(), icon("library"), "Bibliothèque && réseau")
        tabs.addTab(self._assembly_tab(), icon("magnet"), "Assemblage && aimantation")
        tabs.addTab(self._display_tab(), icon("display"), "Navigation 3D && affichage")
        tabs.addTab(self._fab_tab(), icon("drill"), "Fabrication && sauvegarde")
        lay.addWidget(tabs)
        lay.addWidget(QLabel(f"<span style='color:#64748b'>Fichier : {get_app_root() / 'settings.json'}</span>"))
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Enregistrer")
        bb.button(QDialogButtonBox.Ok).setObjectName("primary")
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    # ---------------------------------------------------------------- onglets
    def _library_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        g = QGroupBox("Répertoire de la bibliothèque de composants")
        f = QVBoxLayout(g)
        row = QHBoxLayout()
        self.lib_path = QLineEdit(self.settings.library_path)
        self.lib_path.setPlaceholderText(r"./lib  —  ou  \\serveur\CAO\SnapBox_Lib  —  ou  Z:\SnapBox_Lib")
        row.addWidget(self.lib_path, 1)
        browse = QPushButton("Parcourir…")
        browse.clicked.connect(self._browse_lib)
        row.addWidget(browse)
        f.addLayout(row)
        row = QHBoxLayout()
        test = QPushButton("Tester l'accès / Synchroniser maintenant")
        test.setIcon(icon("refresh"))
        test.clicked.connect(self._test_access)
        row.addWidget(test)
        reset = QPushButton("Réinitialiser par défaut (./lib/)")
        reset.clicked.connect(lambda: (self.lib_path.setText("./lib"), self._test_access()))
        row.addWidget(reset)
        row.addStretch(1)
        f.addLayout(row)
        self.access = QLabel()
        self.access.setWordWrap(True)
        f.addWidget(self.access)
        self.read_only = QCheckBox("Ouvrir la bibliothèque réseau en lecture seule (protection des composants validés par l'équipe)")
        self.read_only.setChecked(self.settings.library_read_only)
        f.addWidget(self.read_only)
        f.addWidget(QLabel("<span style='color:#64748b'>Les composants (.scmp) sont écrits de façon atomique (fichier .tmp puis "
                           "remplacement) pour éviter toute corruption lors d'accès simultanés.</span>"))
        v.addWidget(g)
        g2 = QGroupBox("Dossiers par défaut")
        f2 = QFormLayout(g2)
        self.projects_dir = self._dir_row(self.settings.projects_dir)
        self.exports_dir = self._dir_row(self.settings.exports_dir)
        f2.addRow("Projets (.sasm)", self.projects_dir[0])
        f2.addRow("Exports", self.exports_dir[0])
        v.addWidget(g2)
        g3 = QGroupBox("Recherche web des références (dans votre navigateur)")
        f3 = QFormLayout(g3)
        self.custom_search = QLineEdit(self.settings.lookup.custom_search)
        self.custom_search.setPlaceholderText("https://www.monfournisseur.fr/recherche?q={ref}")
        self.custom_search.setToolTip("{ref} est remplacé par la référence du composant")
        f3.addRow("Site personnel", self.custom_search)
        note = QLabel("<span style='color:#64748b'>Ajouté à Google, Octopart, Mouser, DigiKey, Farnell et RS dans "
                      "« Récupérer métadonnées » et « Vérifier obsolescence ». SnapBox n'accède pas lui-même à internet : "
                      "ni API, ni clé.</span>")
        note.setWordWrap(True)
        f3.addRow(note)
        v.addWidget(g3)
        v.addWidget(self._assoc_box())
        v.addStretch(1)
        self._test_access()
        return w

    def _assoc_box(self) -> QGroupBox:
        """Double-clic sur un .sasm, .sasmz ou .scmp dans l'Explorateur : ouverture dans ce SnapBox (sans droits administrateur)."""
        from ..core import file_assoc as fa

        g = QGroupBox("Fichiers Windows (.sasm, .sasmz, .scmp)")
        v = QVBoxLayout(g)
        row = QHBoxLayout()
        self.assoc_button = QPushButton("Associer les fichiers à SnapBox")
        self.assoc_button.setIcon(icon("open"))
        self.assoc_button.clicked.connect(self._associate)
        row.addWidget(self.assoc_button)
        row.addStretch(1)
        v.addLayout(row)
        self.assoc_check = QCheckBox("Vérifier automatiquement au démarrage (dossier portable déplacé, nouvelle version)")
        self.assoc_check.setChecked(self.settings.check_file_associations)
        v.addWidget(self.assoc_check)
        self.assoc_state = QLabel()
        self.assoc_state.setObjectName("hint")
        self.assoc_state.setWordWrap(True)
        v.addWidget(self.assoc_state)
        self._exe = fa.portable_exe()
        if self._exe is None:
            self.assoc_button.setEnabled(False)
            self.assoc_state.setText("Disponible dans SnapBox.exe (version portable) : lancé depuis Python, SnapBox ne s'associe pas aux fichiers.")
        else:
            self._show_assoc()
        return g

    def _show_assoc(self) -> None:
        from ..core import file_assoc as fa

        try:
            self.assoc_state.setText(fa.describe(fa.WinRegistry(), self._exe))
        except Exception as exc:
            self.assoc_state.setText(f"Registre illisible : {exc}")

    def _associate(self) -> None:
        from ..core import crashlog
        from ..core import file_assoc as fa
        from ..core.paths import APP_VERSION

        try:
            fa.register(fa.WinRegistry(), self._exe, APP_VERSION)
            fa.notify_shell()
        except Exception as exc:
            crashlog.log_exception("Association des fichiers", exc, notify=False)
            self.assoc_state.setText(f"⚠ Association impossible : {crashlog.summary(exc)}")
            return
        self._show_assoc()

    def _dir_row(self, value: str):
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        le = QLineEdit(value)
        h.addWidget(le, 1)
        b = QPushButton("…")
        b.setFixedWidth(30)
        b.clicked.connect(lambda: (d := QFileDialog.getExistingDirectory(self, "Choisir un dossier", le.text())) and le.setText(d))
        h.addWidget(b)
        return row, le

    def _browse_lib(self) -> None:
        start = str(resolve_user_path(self.lib_path.text(), get_default_library_dir()))
        d = QFileDialog.getExistingDirectory(self, "Répertoire de la bibliothèque", start)
        if d:
            self.lib_path.setText(d)
            self._test_access()

    def _test_access(self) -> None:
        path = resolve_user_path(self.lib_path.text() or "./lib", get_default_library_dir())
        is_default = path == get_default_library_dir()
        rep = check_dir_access(path, create=is_default)
        kind = "Partage réseau" if is_network_path(path) else "Dossier local"
        if rep.ok:
            n = len(list(path.glob("**/*.scmp")))
            self.access.setText(f"<span style='color:#1b6b3a'>✔ {kind} — {rep.message} — {n} composant(s)</span><br>{path}")
        else:
            self.access.setText(f"<span style='color:#b42318'>✖ {kind} — {rep.message}</span><br>{path}<br>"
                                "SnapBox se repliera sur ./lib si ce dossier reste inaccessible.")

    def _assembly_tab(self) -> QWidget:
        a = self.settings.assembly
        w = QWidget()
        f = QFormLayout(w)
        self.t_steps = QLineEdit(", ".join(f"{s:g}" for s in a.translate_steps))
        self.t_step = QComboBox()
        for s in a.translate_steps:
            self.t_step.addItem(f"{s:g} mm", s)
        self.t_step.setCurrentIndex(max(0, self.t_step.findData(a.translate_step)))
        self.r_step = QComboBox()
        for s in a.rotate_steps:
            self.r_step.addItem(f"{s:g}°", s)
        self.r_step.setCurrentIndex(max(0, self.r_step.findData(a.rotate_step)))
        self.dim_mode = QComboBox()
        self.dim_mode.addItem("Centre du composant", "center")
        self.dim_mode.addItem("Bord extérieur", "edge")
        self.dim_mode.setCurrentIndex(0 if a.edge_dim_mode == "center" else 1)
        self.magnet = QSpinBox()
        self.magnet.setRange(4, 80)
        self.magnet.setSuffix(" px")
        self.magnet.setValue(a.magnet_radius_px)
        f.addRow("Pas de translation du Gizmo", self.t_step)
        f.addRow("Pas de rotation du Gizmo", self.r_step)
        f.addRow("Cotation aux bords par défaut", self.dim_mode)
        f.addRow("Rayon de détection magnétique", self.magnet)
        self.gizmo_rotation = QCheckBox("Gizmo : arcs de rotation affichés (sinon touche R ou bouton « Rotation »)")
        self.gizmo_rotation.setChecked(bool(a.gizmo_rotation))
        self.gizmo_planes = QCheckBox("Gizmo : poignées planaires XY / XZ / YZ (glisser sur une paroi)")
        self.gizmo_planes.setChecked(bool(a.gizmo_planes))
        f.addRow(self.gizmo_rotation)
        f.addRow(self.gizmo_planes)
        f.addRow(QLabel("<span style='color:#64748b'>Pendant un glissement : Alt = déplacement libre, Maj = pas fin.</span>"))
        self.snap_slide = QCheckBox("Aimant auto actif (bouton de la barre Assemblage, touche G)")
        self.snap_slide.setChecked(bool(a.snap_slide))
        self.slide_gap = _dspin(a.slide_gap, 0.0, 20.0, 2, " mm", 0.1)
        self.u_snap = QCheckBox("Crans de 1U (44,45 mm) dans les baies 19\"")
        self.u_snap.setChecked(bool(a.rack_u_snap))
        self.edges_first = QCheckBox("Arêtes d'abord (sinon trou > arête > face ; Alt pendant le glissement)")
        self.edges_first.setChecked(bool(a.snap_edges_first))
        self.live_dims = QCheckBox("Cotes en direct pendant le glissement (bouton Cotes, touche C)")
        self.live_dims.setChecked(bool(a.live_dims))
        f.addRow(self.snap_slide)
        f.addRow("Jeu entre modules juxtaposés", self.slide_gap)
        f.addRow(self.u_snap)
        f.addRow(self.edges_first)
        f.addRow(self.live_dims)
        return w

    def _display_tab(self) -> QWidget:
        d = self.settings.display
        w = QWidget()
        f = QFormLayout(w)
        self.mouse = QComboBox()
        for key, (label, _help) in PROFILES.items():
            self.mouse.addItem(f"{label} — par défaut" if key == DEFAULT_PROFILE else label, key)
        self.mouse.setCurrentIndex(max(0, self.mouse.findData(d.mouse_preset)))
        self.mouse_help = QLabel()
        self.mouse_help.setObjectName("hint")
        self.mouse_help.setWordWrap(True)
        self.mouse_help.setMinimumWidth(380)

        def describe_mouse(*_):
            self.mouse_help.setText(PROFILES[self.mouse.currentData()][1].replace(" · ", "\n"))

        self.mouse.currentIndexChanged.connect(describe_mouse)
        describe_mouse()
        self.invert = QCheckBox("Inverser le sens du zoom molette")
        self.invert.setChecked(d.invert_zoom)
        self.bg = QComboBox()
        self.bg.addItem("Dégradé clair", "gradient_light")
        self.bg.addItem("Sombre", "dark")
        self.bg.addItem("Blanc studio", "studio_white")
        self.bg.setCurrentIndex(max(0, self.bg.findData(d.background)))
        self.lin = _dspin(d.linear_deflection, 0.005, 5.0, 3, " mm", 0.01)
        self.ang = _dspin(d.angular_deflection, 0.05, 1.5, 2, " rad", 0.05)
        self.keepout = QCheckBox("Afficher automatiquement les zones Keep-Out")
        self.keepout.setChecked(d.show_keepout)
        f.addRow("Profil de navigation souris", self.mouse)
        f.addRow("", self.mouse_help)
        f.addRow("", self.invert)
        f.addRow("Arrière-plan du viewport", self.bg)
        f.addRow("Finesse de tessellation (flèche)", self.lin)
        f.addRow("Déviation angulaire", self.ang)
        f.addRow("", self.keepout)
        from ..render import gl_support

        self.backend = QComboBox()
        self.backend.addItem("Automatique (repli si le pilote plante)", "auto")
        self.backend.addItem("Carte graphique, anticrénelage MSAA", "gpu")
        self.backend.addItem("Carte graphique sans MSAA", "gpu_nomsaa")
        self.backend.addItem("Logiciel (compatibilité, plus lent)", "software")
        self.backend.setCurrentIndex(max(0, self.backend.findData(d.render_backend)))
        self.backend.setToolTip("Pris en compte au prochain démarrage. « Automatique » efface le repli mémorisé.")
        f.addRow("Moteur de rendu", self.backend)
        active = gl_support.MODE_LABELS.get(gl_support.current_mode(), gl_support.current_mode())
        note = QLabel(f"Moteur actif : {active} — changement appliqué au redémarrage.")
        note.setObjectName("hint")
        f.addRow("", note)
        return w

    def _fab_tab(self) -> QWidget:
        fab = self.settings.fabrication
        w = QWidget()
        f = QFormLayout(w)
        self.clearance = _dspin(fab.cutout_clearance, 0.0, 5.0, 2, " mm", 0.05)
        self.fmat = QComboBox()
        self.pmat = QComboBox()
        for m in all_materials():
            self.fmat.addItem(m.name, m.name)
            self.pmat.addItem(m.name, m.name)
        self.fmat.setCurrentIndex(max(0, self.fmat.findData(fab.fastener_material)))
        self.pmat.setCurrentIndex(max(0, self.pmat.findData(fab.plate_material)))
        self.fit = QComboBox()
        self.fit.addItem("Fin (H12)", "fine")
        self.fit.addItem("Moyen (H13)", "medium")
        self.fit.addItem("Large (H14)", "coarse")
        self.fit.setCurrentIndex(max(0, self.fit.findData(fab.hole_fit)))
        self.autosave = QSpinBox()
        self.autosave.setRange(0, 120)
        self.autosave.setSuffix(" min")
        self.autosave.setSpecialValueText("désactivée")
        self.autosave.setValue(fab.autosave_minutes)
        self.undo = QSpinBox()
        self.undo.setRange(10, 1000)
        self.undo.setValue(fab.undo_limit)
        self.stl = _dspin(fab.stl_deflection, 0.005, 2.0, 3, " mm", 0.01)
        self.delim = QComboBox()
        self.delim.addItem("Point-virgule ( ; ) — Excel FR", ";")
        self.delim.addItem("Virgule ( , )", ",")
        self.delim.addItem("Tabulation", "\t")
        self.delim.setCurrentIndex(max(0, self.delim.findData(fab.bom_delimiter)))
        f.addRow("Jeu radial des empreintes", self.clearance)
        f.addRow("Matière par défaut de la visserie", self.fmat)
        f.addRow("Matière par défaut des platines", self.pmat)
        f.addRow("Ajustement des trous de passage", self.fit)
        f.addRow("Flèche de maillage STL/3MF", self.stl)
        f.addRow("Séparateur CSV (BOM)", self.delim)
        f.addRow("Sauvegarde automatique", self.autosave)
        f.addRow("Étapes d'annulation (Ctrl+Z)", self.undo)
        return w

    # ---------------------------------------------------------------- validation
    def _accept(self) -> None:
        s = self.settings
        s.library_path = self.lib_path.text().strip() or "./lib"
        s.library_read_only = self.read_only.isChecked()
        s.projects_dir = self.projects_dir[1].text().strip()
        s.exports_dir = self.exports_dir[1].text().strip()
        s.check_file_associations = self.assoc_check.isChecked()
        s.lookup.custom_search = self.custom_search.text().strip()
        a = s.assembly
        a.translate_step = float(self.t_step.currentData())
        a.rotate_step = float(self.r_step.currentData())
        a.edge_dim_mode = self.dim_mode.currentData()
        a.magnet_radius_px = int(self.magnet.value())
        a.snap_slide = self.snap_slide.isChecked()
        a.slide_gap = float(self.slide_gap.value())
        a.rack_u_snap = self.u_snap.isChecked()
        a.snap_edges_first = self.edges_first.isChecked()
        a.live_dims = self.live_dims.isChecked()
        a.gizmo_rotation = self.gizmo_rotation.isChecked()
        a.gizmo_planes = self.gizmo_planes.isChecked()
        d = s.display
        d.mouse_preset = self.mouse.currentData()
        d.invert_zoom = self.invert.isChecked()
        d.background = self.bg.currentData()
        d.linear_deflection = self.lin.value()
        d.angular_deflection = self.ang.value()
        d.show_keepout = self.keepout.isChecked()
        backend = self.backend.currentData()
        if backend == "auto":
            d.gl_fallback = ""  # réessayer la carte graphique au prochain démarrage
        d.render_backend = backend
        fab = s.fabrication
        fab.cutout_clearance = self.clearance.value()
        fab.fastener_material = self.fmat.currentData()
        fab.plate_material = self.pmat.currentData()
        fab.hole_fit = self.fit.currentData()
        fab.autosave_minutes = int(self.autosave.value())
        fab.undo_limit = int(self.undo.value())
        fab.stl_deflection = self.stl.value()
        fab.bom_delimiter = self.delim.currentData()
        self.accept()

    def result_settings(self) -> Settings:
        return self.settings
