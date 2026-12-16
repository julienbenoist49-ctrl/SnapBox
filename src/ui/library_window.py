"""Gestionnaire de bibliothèque de composants (workflow inspiré de Proteus ISIS)."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QMimeData, QSize, Qt, Signal
from PySide6.QtGui import QDrag, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..core import transform as tf
from ..core.component import MOUNT_RULES, ComponentDefinition
from ..core.library import ReadOnlyLibraryError
from ..core.paths import is_network_path
from ..core.step_io import import_cad
from .component_editor import ComponentEditor
from .icons import icon

MIME = "application/x-snapbox-component"


class _ComponentList(QListWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setViewMode(QListWidget.IconMode)
        self.setIconSize(QSize(112, 112))
        self.setGridSize(QSize(148, 160))
        self.setResizeMode(QListWidget.Adjust)
        self.setMovement(QListWidget.Static)
        self.setWordWrap(True)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setDragEnabled(True)
        self.setSpacing(4)

    def startDrag(self, actions):
        it = self.currentItem()
        if it is None:
            return
        mime = QMimeData()
        mime.setData(MIME, it.data(Qt.UserRole).encode("utf-8"))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.setPixmap(it.icon().pixmap(64, 64))
        drag.exec(Qt.CopyAction)


class LibraryWindow(QWidget):
    insertRequested = Signal(str)
    settingsRequested = Signal()

    def __init__(self, controller, parent=None):
        super().__init__(parent, Qt.Window)
        self.ctl = controller
        self.setWindowTitle("Bibliothèque de composants — SnapBox")
        self.setWindowIcon(icon("library"))
        self.resize(1100, 700)
        lay = QVBoxLayout(self)
        # barre source
        top = QHBoxLayout()
        self.source_icon = QLabel()
        top.addWidget(self.source_icon)
        self.source = QLabel()
        self.source.setTextInteractionFlags(Qt.TextSelectableByMouse)
        top.addWidget(self.source, 1)
        self.badge = QLabel()
        top.addWidget(self.badge)
        for text, ic, fn, tip in (
            ("Actualiser", "refresh", self.refresh, "Recharger les composants créés ou modifiés par vos collègues (F5)"),
            ("Paramètres…", "settings", self.settingsRequested.emit, "Changer le répertoire (local ou réseau)"),
        ):
            b = QToolButton()
            b.setText(text)
            b.setIcon(icon(ic))
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            top.addWidget(b)
        lay.addLayout(top)
        # recherche + actions
        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Rechercher par nom, référence, catégorie, fabricant, fournisseur…")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icon("search"), QLineEdit.LeadingPosition)
        self.search.textChanged.connect(lambda _t: self.populate())
        bar.addWidget(self.search, 1)
        self.actions = {}
        for key, text, ic, fn in (
            ("import", "Nouveau depuis STEP…", "import", self.import_step),
            ("edit", "Éditer", "edit", self.edit_selected),
            ("dup", "Dupliquer", "duplicate", self.duplicate_selected),
            ("delete", "Supprimer", "delete", self.delete_selected),
            ("insert", "Insérer dans l'assemblage", "check", self.insert_selected),
        ):
            b = QPushButton(text)
            b.setIcon(icon(ic, "#ffffff" if key == "insert" else None))
            if key == "insert":
                b.setObjectName("primary")
            b.clicked.connect(fn)
            bar.addWidget(b)
            self.actions[key] = b
        lay.addLayout(bar)
        split = QSplitter()
        self.categories = QListWidget()
        self.categories.setMaximumWidth(200)
        self.categories.currentRowChanged.connect(lambda _r: self.populate())
        split.addWidget(self.categories)
        self.list = _ComponentList()
        self.list.itemDoubleClicked.connect(lambda it: self.insertRequested.emit(it.data(Qt.UserRole)))
        self.list.currentItemChanged.connect(lambda _c, _p: self.show_details())
        split.addWidget(self.list)
        det = QWidget()
        dv = QVBoxLayout(det)
        self.preview = QLabel()
        self.preview.setFixedSize(256, 256)
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setStyleSheet("background:white;border:1px solid #d9dee6;border-radius:6px;")
        dv.addWidget(self.preview, 0, Qt.AlignHCenter)
        self.details = QFormLayout()
        dv.addLayout(self.details)
        dv.addStretch(1)
        det.setMinimumWidth(300)
        split.addWidget(det)
        split.setSizes([180, 600, 320])
        lay.addWidget(split, 1)
        self.footer = QLabel()
        self.footer.setObjectName("hint")
        lay.addWidget(self.footer)
        QShortcut(QKeySequence("F5"), self, self.refresh)
        QShortcut(QKeySequence.Find, self, self.search.setFocus)
        self.ctl.libraryChanged.connect(lambda _c: self.populate(keep_categories=False))
        self.populate(keep_categories=False)

    # ---------------------------------------------------------------- affichage
    @property
    def library(self):
        return self.ctl.library

    def _update_source(self) -> None:
        lib = self.library
        net = is_network_path(lib.directory)
        self.source_icon.setPixmap(icon("link" if net else "folder").pixmap(20, 20))
        self.source.setText(f"<b>{'Bibliothèque réseau' if net else 'Bibliothèque locale'}</b> : {lib.directory}")
        if lib.read_only:
            self.badge.setText("Lecture seule")
            self.badge.setObjectName("badge")
        else:
            self.badge.setText("Lecture/écriture")
            self.badge.setObjectName("badgeOk")
        self.badge.setStyleSheet("")
        for k in ("import", "edit", "dup", "delete"):
            self.actions[k].setEnabled(not lib.read_only)
        msg = lib.fallback_message
        errs = "; ".join(lib.errors[:3])
        self.footer.setText(" — ".join(filter(None, [f"{len(lib)} composant(s)", msg, errs and f"Fichiers illisibles : {errs}"])))

    def populate(self, keep_categories: bool = True) -> None:
        self._update_source()
        if not keep_categories:
            current = self.categories.currentItem().text() if self.categories.currentItem() else None
            self.categories.blockSignals(True)
            self.categories.clear()
            self.categories.addItem(QListWidgetItem(icon("library"), "Toutes"))
            for c in self.library.categories():
                self.categories.addItem(QListWidgetItem(icon("folder"), c))
            items = self.categories.findItems(current, Qt.MatchExactly) if current else []
            self.categories.setCurrentItem(items[0] if items else self.categories.item(0))
            self.categories.blockSignals(False)
        cat = self.categories.currentItem().text() if self.categories.currentItem() else "Toutes"
        selected = self.current_uid()
        self.list.clear()
        for e in self.library.search(self.search.text(), None if cat == "Toutes" else cat):
            d = e.definition
            it = QListWidgetItem(d.name)
            it.setData(Qt.UserRole, e.uuid)
            png = self.library.thumbnail(e.uuid)
            if png:
                pm = QPixmap()
                pm.loadFromData(png)
                it.setIcon(pm)
            else:
                it.setIcon(icon("part_lib"))
            it.setToolTip(f"{d.name}\n{d.reference}\n{d.category} — {d.manufacturer}\n{e.path.name}"
                          + ("\n(composant d'un Pack & Go)" if e.origin == "pack" else ""))
            self.list.addItem(it)
            if e.uuid == selected:
                self.list.setCurrentItem(it)
        if self.list.currentItem() is None and self.list.count():
            self.list.setCurrentRow(0)
        self.show_details()

    def current_uid(self) -> str | None:
        it = self.list.currentItem()
        return it.data(Qt.UserRole) if it else None

    def show_details(self) -> None:
        while self.details.rowCount():
            self.details.removeRow(0)
        uid = self.current_uid()
        if uid is None or self.library.get(uid) is None:
            self.preview.clear()
            return
        e = self.library.get(uid)
        d = e.definition
        png = self.library.thumbnail(uid)
        if png:
            pm = QPixmap()
            pm.loadFromData(png)
            self.preview.setPixmap(pm.scaled(248, 248, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        b = d.bbox
        rows = [
            ("Nom", f"<b>{d.name}</b>"),
            ("Référence", d.reference),
            ("Catégorie", d.category),
            ("Fabricant", d.manufacturer),
            ("Fournisseur", d.supplier),
            ("URL", f"<a href='{d.url}'>{d.url}</a>" if d.url else ""),
            ("Matériau", f"{d.material} — {d.density:g} g/cm³"),
            ("Encombrement", f"{b[3] - b[0]:.1f} × {b[4] - b[1]:.1f} × {b[5] - b[2]:.1f} mm" if len(b) == 6 else ""),
            ("Ancres", ", ".join(a.name for a in d.anchors) or "—"),
            ("Accroches", ", ".join(MOUNT_RULES[r] for r in d.mount_rules if r in MOUNT_RULES) or "Libre (Gizmo et aimants)"),
            ("Empreinte", f"{len(d.cutout.features)} élément(s)" if d.cutout else "—"),
            ("Keep-Out", d.keepout.label if d.keepout else "—"),
            ("Révision", f"r{d.revision} — {d.modified[:16].replace('T', ' ')}"),
            ("Fichier", e.path.name),
        ]
        for k, v in rows:
            lb = QLabel(v)
            lb.setWordWrap(True)
            lb.setOpenExternalLinks(True)
            lb.setTextInteractionFlags(Qt.TextBrowserInteraction)
            self.details.addRow(k, lb)
        if d.description:
            lb = QLabel(d.description)
            lb.setWordWrap(True)
            self.details.addRow("Description", lb)

    # ---------------------------------------------------------------- actions
    def refresh(self) -> None:
        self.ctl.refresh_library()
        self.populate(keep_categories=False)

    def insert_selected(self) -> None:
        uid = self.current_uid()
        if uid:
            self.insertRequested.emit(uid)

    def import_step(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Importer un modèle fournisseur", "",
                                              "Modèles CAO (*.step *.stp *.iges *.igs *.brep);;Tous (*.*)")
        if not path:
            return
        try:
            res = import_cad(Path(path))
        except Exception as exc:
            QMessageBox.critical(self, "Import", f"Lecture impossible : {exc}")
            return
        d = ComponentDefinition(name=res.name or Path(path).stem, source_file=Path(path).name)
        d.face_colors = dict(res.face_colors)
        d.bodies = list(res.bodies)
        if res.face_colors:
            from collections import Counter

            d.body_color = Counter(res.face_colors.values()).most_common(1)[0][0]
        if res.warnings:
            QMessageBox.information(self, "Import", "\n".join(res.warnings))
        self._open_editor(res.shape, d, True)

    def open_editor_for(self, uid: str) -> None:
        if self.library.get(uid) is None:
            QMessageBox.warning(self, "Bibliothèque", "Ce composant n'est pas dans la bibliothèque active.")
            return
        if self.library.read_only:
            QMessageBox.information(self, "Bibliothèque", "La bibliothèque est en lecture seule : modification impossible.\n"
                                                         "Décochez l'option dans les Paramètres généraux (Ctrl+,).")
            return
        self._open_editor(self.library.shape(uid), self.library.definition(uid), False)

    def edit_selected(self) -> None:
        uid = self.current_uid()
        if uid:
            self.open_editor_for(uid)

    def _open_editor(self, shape, definition, is_new: bool) -> None:
        ed = ComponentEditor(self.library, shape, definition, is_new, self.ctl, self)
        if ed.exec():
            self.ctl.refresh_library()
            rebased = 0
            if not is_new and not tf.is_close(ed.moved, tf.identity()):  # recalé : ses instances restent où elles sont
                rebased = self.ctl.rebase_component(ed.d.uuid, ed.moved)
            self.ctl.document.provider.invalidate_components({ed.d.uuid})
            self.ctl.document.solve()
            self.ctl.document.notify("changed", None)
            self.populate(keep_categories=False)
            items = [self.list.item(i) for i in range(self.list.count()) if self.list.item(i).data(Qt.UserRole) == ed.d.uuid]
            if items:
                self.list.setCurrentItem(items[0])
            self.ctl.status(f"Composant compilé : {ed.saved_path}" + (f" — {rebased} instance(s) mise(s) à jour, à leur place" if rebased else ""),
                            6000)

    def duplicate_selected(self) -> None:
        uid = self.current_uid()
        if not uid:
            return
        d = self.library.definition(uid).copy()
        from ..core.component import new_uuid

        d.uuid = new_uuid()
        d.name = d.name + " (copie)"
        d.revision = 1
        try:
            self.library.save(d, self.library.shape(uid))
        except ReadOnlyLibraryError as exc:
            QMessageBox.warning(self, "Bibliothèque", str(exc))
            return
        self.populate(keep_categories=False)

    def delete_selected(self) -> None:
        uid = self.current_uid()
        if not uid:
            return
        d = self.library.definition(uid)
        used = [p.name for p in self.ctl.document.assembly.parts() if p.source.kind == "library" and p.source.component_uuid == uid]
        msg = f"Supprimer définitivement « {d.name} » de la bibliothèque ?\nLe fichier .scmp sera effacé (action irréversible)."
        if used:
            msg += f"\n\nAttention : {len(used)} instance(s) du projet ouvert l'utilisent."
        if QMessageBox.question(self, "Supprimer", msg) != QMessageBox.Yes:
            return
        try:
            self.library.delete(uid)
        except Exception as exc:
            QMessageBox.warning(self, "Supprimer", str(exc))
            return
        self.ctl.refresh_library()
        self.populate(keep_categories=False)
