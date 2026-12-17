"""Gestionnaire de bibliothèque de composants (workflow inspiré de Proteus ISIS).

Deux modes d'affichage : **Vignettes** (miniatures) et **Liste** (tableau dense : colonnes choisies, tri, un filtre par
colonne). Les propriétés personnalisées d'un composant (tension de bobine, courant de contact…) s'éditent dans le
panneau de droite et deviennent des colonnes de la liste.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QMimeData, QSize, QSortFilterProxyModel, Qt, QTimer, Signal
from PySide6.QtGui import QDrag, QIcon, QKeySequence, QPixmap, QShortcut, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTableView,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..core import crashlog
from ..core import library_table as lt
from ..core import transform as tf
from ..core.component import MOUNT_RULES, ComponentDefinition
from ..core.library import LibraryError, ReadOnlyLibraryError
from ..core.paths import is_network_path
from ..core.settings import save_settings
from ..core.step_io import import_cad
from .component_editor import ComponentEditor
from .icons import icon
from .properties_editor import PropertiesEditor

MIME = "application/x-snapbox-component"
UID_ROLE = Qt.UserRole + 1


def _drag_component(widget, uid: str | None, pixmap: QPixmap | None) -> None:
    if not uid:
        return
    mime = QMimeData()
    mime.setData(MIME, uid.encode("utf-8"))
    drag = QDrag(widget)
    drag.setMimeData(mime)
    if pixmap is not None and not pixmap.isNull():
        drag.setPixmap(pixmap.scaled(64, 64, Qt.KeepAspectRatio, Qt.SmoothTransformation))
    drag.exec(Qt.CopyAction)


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
        if it is not None:
            _drag_component(self, it.data(Qt.UserRole), it.icon().pixmap(64, 64))


class _ComponentTable(QTableView):
    """Mode Liste : une ligne par composant ; glisser une ligne la dépose dans la scène, comme une vignette."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("libraryTable")
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setSortingEnabled(True)
        self.setAlternatingRowColors(True)
        self.setDragEnabled(True)
        self.setWordWrap(False)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(24)
        self.setIconSize(QSize(20, 20))
        h = self.horizontalHeader()
        h.setSectionsMovable(True)
        h.setStretchLastSection(True)
        h.setContextMenuPolicy(Qt.CustomContextMenu)
        h.setSectionResizeMode(QHeaderView.Interactive)

    def current_uid(self) -> str | None:
        idx = self.currentIndex()
        return self.model().index(idx.row(), 0).data(UID_ROLE) if idx.isValid() else None

    def startDrag(self, actions):
        idx = self.currentIndex()
        if idx.isValid():
            ic = self.model().index(idx.row(), 0).data(Qt.DecorationRole)
            _drag_component(self, self.current_uid(), ic.pixmap(64, 64) if isinstance(ic, QIcon) else None)


class _Proxy(QSortFilterProxyModel):
    """Recherche globale, filtres par colonne et tri naturel (nombres, cases vides à la fin), sans Qt dans la logique."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.words = ""
        self.filters: dict[str, str] = {}
        self.columns: list[lt.Column] = []
        self.entries: dict[str, object] = {}

    def _entry(self, row: int):
        return self.entries.get(self.sourceModel().index(row, 0).data(UID_ROLE))

    def filterAcceptsRow(self, row, parent) -> bool:
        e = self._entry(row)
        return e is not None and lt.matches(e, self.words, self.filters)

    def lessThan(self, left, right) -> bool:
        if not 0 <= left.column() < len(self.columns):
            return super().lessThan(left, right)
        a, b = self._entry(left.row()), self._entry(right.row())
        if a is None or b is None:
            return False
        col = self.columns[left.column()]
        return lt.sort_key(a, col) < lt.sort_key(b, col)


class _FilterBar(QWidget):
    """Un champ de filtre au-dessus de chaque colonne visible de la liste, aligné sur l'en-tête."""

    changed = Signal()

    def __init__(self, table: QTableView, parent=None):
        super().__init__(parent)
        self.setObjectName("columnFilters")
        self.table = table
        self.editors: dict[str, QLineEdit] = {}
        self.values: dict[str, str] = {}
        self.keys: list[str] = []
        self.setFixedHeight(QLineEdit().sizeHint().height())
        h = table.horizontalHeader()
        for sig in (h.sectionResized, h.sectionMoved):
            sig.connect(lambda *_a: self.relayout())
        h.geometriesChanged.connect(self.relayout)
        table.horizontalScrollBar().valueChanged.connect(lambda _v: self.relayout())

    def rebuild(self, columns: list[lt.Column]) -> None:
        for ed in self.editors.values():
            ed.hide()
            ed.deleteLater()
        self.editors = {}
        self.keys = [c.key for c in columns]
        self.values = {k: v for k, v in self.values.items() if k in self.keys}
        for c in columns:
            ed = QLineEdit(self)
            ed.setObjectName(f"filter:{c.key}")
            ed.setPlaceholderText("Filtrer…")
            ed.setClearButtonEnabled(True)
            ed.setToolTip(f"Filtrer « {c.title} » : texte contenu" + (", ou un nombre : >10, <=24, =5" if c.numeric else ""))
            ed.setText(self.values.get(c.key, ""))
            ed.textChanged.connect(lambda text, k=c.key: self._on_text(k, text))
            self.editors[c.key] = ed
            ed.show()
        self.relayout()

    def _on_text(self, key: str, text: str) -> None:
        if text.strip():
            self.values[key] = text
        else:
            self.values.pop(key, None)
        self.changed.emit()

    def clear(self) -> None:
        for ed in self.editors.values():
            ed.clear()

    def relayout(self) -> None:
        h = self.table.horizontalHeader()
        offset = self.table.frameWidth() + (self.table.verticalHeader().width() if self.table.verticalHeader().isVisible() else 0)
        for logical, key in enumerate(self.keys):
            ed = self.editors.get(key)
            if ed is None:
                continue
            if h.isSectionHidden(logical):
                ed.hide()
                continue
            x = h.sectionViewportPosition(logical) + offset
            ed.setGeometry(x, 0, max(24, h.sectionSize(logical) - 1), self.height())
            ed.setVisible(x < self.width())

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self.relayout()


class LibraryWindow(QWidget):
    insertRequested = Signal(str)
    settingsRequested = Signal()

    def __init__(self, controller, parent=None):
        super().__init__(parent, Qt.Window)
        self.ctl = controller
        self.setWindowTitle("Bibliothèque de composants — SnapBox")
        self.setWindowIcon(icon("library"))
        self.resize(1180, 720)
        self._pixmaps: dict[str, QPixmap] = {}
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
        # recherche, affichage + actions
        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Rechercher par nom, référence, catégorie, fabricant, fournisseur, propriété…")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icon("search"), QLineEdit.LeadingPosition)
        self.search.textChanged.connect(lambda _t: self._on_search())
        bar.addWidget(self.search, 1)
        self.view_buttons = QButtonGroup(self)
        self.view_buttons.setExclusive(True)
        self.mode_buttons: dict[str, QToolButton] = {}
        for mode, text, ic, tip in (("grid", "Vignettes", "view_grid", "Mode Vue : miniatures des composants"),
                                    ("list", "Liste", "view_list", "Mode Liste : tableau dense, colonnes au choix, tri et filtres par colonne")):
            b = QToolButton()
            b.setObjectName(f"view_{mode}")
            b.setText(text)
            b.setIcon(icon(ic))
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.setCheckable(True)
            b.setToolTip(tip)
            self.view_buttons.addButton(b)
            b.toggled.connect(lambda on, m=mode: on and self.set_view_mode(m))
            bar.addWidget(b)
            self.mode_buttons[mode] = b
        self.columns_button = QToolButton()
        self.columns_button.setObjectName("columnsButton")
        self.columns_button.setText("Colonnes")
        self.columns_button.setIcon(icon("columns"))
        self.columns_button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.columns_button.setToolTip("Choisir les colonnes affichées (aussi : clic droit sur l'en-tête de la liste)")
        self.columns_button.clicked.connect(lambda: self.columns_menu().exec(self.columns_button.mapToGlobal(self.columns_button.rect().bottomLeft())))
        bar.addWidget(self.columns_button)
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
        # vues : vignettes ou liste
        self.stack = QStackedWidget()
        self.list = _ComponentList()
        self.list.itemDoubleClicked.connect(lambda it: self.insertRequested.emit(it.data(Qt.UserRole)))
        self.list.currentItemChanged.connect(lambda _c, _p: self.show_details())
        self.stack.addWidget(self.list)
        table_page = QWidget()
        tv = QVBoxLayout(table_page)
        tv.setContentsMargins(0, 0, 0, 0)
        tv.setSpacing(2)
        self.table = _ComponentTable()
        self.model = QStandardItemModel(self)
        self.proxy = _Proxy(self)
        self.proxy.setSourceModel(self.model)
        self.table.setModel(self.proxy)
        self.filter_bar = _FilterBar(self.table)
        self.filter_bar.changed.connect(self._on_filters)
        tv.addWidget(self.filter_bar)
        tv.addWidget(self.table, 1)
        self.table.doubleClicked.connect(lambda idx: self.insertRequested.emit(self.proxy.index(idx.row(), 0).data(UID_ROLE)))
        self.table.selectionModel().currentRowChanged.connect(lambda _c, _p: self.show_details())
        self.table.horizontalHeader().customContextMenuRequested.connect(
            lambda pos: self.columns_menu().exec(self.table.horizontalHeader().mapToGlobal(pos)))
        self.table.horizontalHeader().sectionResized.connect(lambda *_a: self._remember_layout.start())
        self.table.horizontalHeader().sectionMoved.connect(lambda *_a: self._remember_layout.start())
        self.stack.addWidget(table_page)
        split.addWidget(self.stack)
        # détails + propriétés personnalisées
        det = QWidget()
        dv = QVBoxLayout(det)
        self.preview = QLabel()
        self.preview.setFixedSize(256, 256)
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setStyleSheet("background:white;border:1px solid #d9dee6;border-radius:6px;")
        dv.addWidget(self.preview, 0, Qt.AlignHCenter)
        self.details = QFormLayout()
        dv.addLayout(self.details)
        self.props_box = QGroupBox("Propriétés personnalisées")
        pb = QVBoxLayout(self.props_box)
        self.props = PropertiesEditor(lambda: self.library.property_names(), lambda cat: self.library.property_names(cat))
        self.props.changed.connect(lambda: self._save_props.start())
        pb.addWidget(self.props)
        self.props_hint = QLabel("Enregistrées aussitôt dans le composant ; chaque propriété devient une colonne de la Liste.")
        self.props_hint.setObjectName("hint")
        self.props_hint.setWordWrap(True)
        pb.addWidget(self.props_hint)
        dv.addWidget(self.props_box)
        # recherche de la référence dans le navigateur + relevé noté en propriétés (ni API, ni clé)
        self.lookup_box = QGroupBox("Recherche web de la référence")
        lk = QVBoxLayout(self.lookup_box)
        self.lookup_buttons: dict[str, QPushButton] = {}
        for mode, text, ic, tip in (
                ("metadata", "Récupérer métadonnées", "search",
                 "Cherche la référence dans votre navigateur (Google, Octopart, distributeurs…), puis notez fabricant, "
                 "référence fabricant, description, URL et fiche technique"),
                ("status", "Vérifier obsolescence / disponibilité", "warning",
                 "Cherche la référence dans votre navigateur, puis notez cycle de vie, disponibilité et remplacement ; "
                 "la vérification est datée (propriété « Vérifié le »)")):
            b = QPushButton(text)
            b.setObjectName(f"lookup_{mode}")
            b.setIcon(icon(ic))
            b.setToolTip(tip)
            b.clicked.connect(lambda _c=False, m=mode: self.open_lookup(m))
            lk.addWidget(b)
            self.lookup_buttons[mode] = b
        hint = QLabel("La recherche s'ouvre dans votre navigateur : SnapBox n'accède pas lui-même à internet.")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        lk.addWidget(hint)
        dv.addWidget(self.lookup_box)
        self.lookup_dialog = None
        dv.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)  # les textes se replient, le panneau défile en hauteur
        scroll.setWidget(det)
        scroll.setMinimumWidth(320)
        split.addWidget(scroll)
        split.setSizes([170, 620, 390])
        lay.addWidget(split, 1)
        self.footer = QLabel()
        self.footer.setObjectName("hint")
        lay.addWidget(self.footer)
        # enregistrements différés : jamais depuis le signal d'un widget qui va être reconstruit
        self._props_uid: str | None = None
        self._save_props = QTimer(self)
        self._save_props.setSingleShot(True)
        self._save_props.setInterval(0)
        self._save_props.timeout.connect(self._store_properties)
        self._remember_layout = QTimer(self)
        self._remember_layout.setSingleShot(True)
        self._remember_layout.setInterval(600)
        self._remember_layout.timeout.connect(self._store_layout)
        self._columns: list[lt.Column] = []
        QShortcut(QKeySequence("F5"), self, self.refresh)
        QShortcut(QKeySequence.Find, self, self.search.setFocus)
        self.ctl.libraryChanged.connect(lambda _c: self.populate(keep_categories=False))
        mode = self.ctl.settings.library_view.mode
        self.mode_buttons["list" if mode == "list" else "grid"].setChecked(True)
        self.populate(keep_categories=False)

    # ---------------------------------------------------------------- affichage
    @property
    def library(self):
        return self.ctl.library

    @property
    def view(self):
        return self.ctl.settings.library_view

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

    def _update_footer(self) -> None:
        lib = self.library
        shown = self.proxy.rowCount() if self.list_mode else self.list.count()
        msg = lib.fallback_message
        errs = "; ".join(lib.errors[:3])
        self.footer.setText(" — ".join(filter(None, [f"{shown} affiché(s) sur {len(lib)} composant(s)", msg,
                                                     errs and f"Fichiers illisibles : {errs}"])))

    @property
    def list_mode(self) -> bool:
        return self.stack.currentIndex() == 1

    def set_view_mode(self, mode: str) -> None:
        """Vignettes ou Liste ; la sélection suit, le choix est mémorisé dans ``settings.json``."""
        uid = self.current_uid()
        self.stack.setCurrentIndex(1 if mode == "list" else 0)
        self.columns_button.setVisible(mode == "list")
        if not self.mode_buttons[mode].isChecked():
            self.mode_buttons[mode].setChecked(True)
        if self.view.mode != mode:
            self.view.mode = mode
            self._save_settings()
        self._select_uid(uid)
        self._update_footer()

    def _pixmap(self, uid: str) -> QPixmap | None:
        if uid not in self._pixmaps:
            png = self.library.thumbnail(uid)
            pm = QPixmap()
            self._pixmaps[uid] = pm if png and pm.loadFromData(png) else None
        return self._pixmaps[uid]

    def populate(self, keep_categories: bool = True) -> None:
        self._update_source()
        if not keep_categories:
            self._pixmaps.clear()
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
        cat = None if cat == "Toutes" else cat
        selected = self.current_uid()
        self._fill_grid(cat)
        self._fill_table(cat)
        self._select_uid(selected)
        if self.current_uid() is None:
            self._select_first()
        self.show_details()
        self._update_footer()

    def _fill_grid(self, cat: str | None) -> None:
        self.list.blockSignals(True)
        self.list.clear()
        for e in self.library.search(self.search.text(), cat):
            d = e.definition
            it = QListWidgetItem(d.name)
            it.setData(Qt.UserRole, e.uuid)
            pm = self._pixmap(e.uuid)
            it.setIcon(QIcon(pm) if pm is not None else icon("part_lib"))
            it.setToolTip(f"{d.name}\n{d.reference}\n{d.category} — {d.manufacturer}\n{e.path.name}"
                          + ("\n(composant d'un Pack & Go)" if e.origin == "pack" else ""))
            self.list.addItem(it)
        self.list.blockSignals(False)

    # ---------------------------------------------------------------- mode Liste
    def visible_columns(self) -> list[lt.Column]:
        """Colonnes choisies (dans l'ordre mémorisé) parmi celles qui existent ; le nom est toujours là, en premier."""
        known = {c.key: c for c in lt.available_columns(self.library)}
        keys = [k for k in self.view.columns if k in known and k != "name"]
        return [known["name"]] + [known[k] for k in keys]

    def _fill_table(self, cat: str | None) -> None:
        entries = [e for e in self.library.entries() if cat is None or e.definition.category == cat]
        cols = self.visible_columns()
        h = self.table.horizontalHeader()
        sort_key = self._columns[h.sortIndicatorSection()].key if 0 <= h.sortIndicatorSection() < len(self._columns) else "name"
        order = h.sortIndicatorOrder()
        self._columns = cols
        self.proxy.columns = cols
        self.proxy.entries = {e.uuid: e for e in entries}
        self.proxy.words = self.search.text()
        self.table.setSortingEnabled(False)
        self.model.clear()
        self.model.setHorizontalHeaderLabels([c.title for c in cols])
        for e in entries:
            row = []
            for i, c in enumerate(cols):
                it = QStandardItem(lt.cell_text(e, c.key))
                it.setEditable(False)
                if c.numeric:
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if i == 0:
                    it.setData(e.uuid, UID_ROLE)
                    pm = self._pixmap(e.uuid)
                    it.setIcon(QIcon(pm) if pm is not None else icon("part_lib"))
                    if e.origin == "pack":
                        it.setToolTip("Composant d'un Pack & Go")
                row.append(it)
            self.model.appendRow(row)
        for i, c in enumerate(cols):
            self.table.setColumnWidth(i, int(self.view.widths.get(c.key, 220 if c.key == "name" else 130)))
        self.filter_bar.rebuild(cols)
        self.proxy.filters = dict(self.filter_bar.values)
        self.table.setSortingEnabled(True)
        keys = [c.key for c in cols]
        self.table.sortByColumn(keys.index(sort_key) if sort_key in keys else 0, order)
        self.proxy.invalidate()

    def _on_search(self) -> None:
        self.proxy.words = self.search.text()
        self.proxy.invalidateFilter()
        self.populate()

    def _on_filters(self) -> None:
        uid = self.current_uid()
        self.proxy.filters = dict(self.filter_bar.values)
        self.proxy.invalidateFilter()
        self._select_uid(uid)
        if self.current_uid() is None:
            self._select_first()
        self.show_details()
        self._update_footer()

    def columns_menu(self) -> QMenu:
        """Colonnes à afficher : de base, puis les propriétés personnalisées de la bibliothèque."""
        menu = QMenu(self)
        shown = {c.key for c in self.visible_columns()}
        props = False
        for c in lt.available_columns(self.library):
            if c.key.startswith(lt.PROP_PREFIX) and not props:
                menu.addSection("Propriétés personnalisées")
                props = True
            a = menu.addAction(c.title)
            a.setCheckable(True)
            a.setChecked(c.key in shown)
            a.setEnabled(c.key != "name")
            a.setData(c.key)
            a.toggled.connect(lambda on, k=c.key: self.set_column_visible(k, on))
        menu.addSeparator()
        menu.addAction("Colonnes par défaut", self.reset_columns)
        return menu

    def set_column_visible(self, key: str, on: bool) -> None:
        cols = [k for k in self.view.columns if k != key]
        if on:
            cols.append(key)
        self.view.columns = cols
        self._save_settings()
        QTimer.singleShot(0, self.populate)  # pas depuis le menu qui a émis le signal

    def reset_columns(self) -> None:
        self.view.columns = list(lt.DEFAULT_COLUMNS)
        self._save_settings()
        QTimer.singleShot(0, self.populate)

    def _store_layout(self) -> None:
        """Largeurs et ordre des colonnes, tels que l'utilisateur les a réglés à la souris."""
        h = self.table.horizontalHeader()
        if not self._columns:
            return
        order = sorted(range(len(self._columns)), key=h.visualIndex)
        self.view.widths.update({self._columns[i].key: h.sectionSize(i) for i in range(len(self._columns))})
        self.view.columns = [self._columns[i].key for i in order]
        self._save_settings()

    def _save_settings(self) -> None:
        try:
            save_settings(self.ctl.settings)
        except OSError as exc:
            crashlog.log_exception("Réglages de la bibliothèque", exc, notify=False)

    # ---------------------------------------------------------------- sélection
    def current_uid(self) -> str | None:
        if self.list_mode:
            return self.table.current_uid()
        it = self.list.currentItem()
        return it.data(Qt.UserRole) if it else None

    def _select_uid(self, uid: str | None) -> None:
        if uid is None:
            return
        for i in range(self.list.count()):
            if self.list.item(i).data(Qt.UserRole) == uid:
                self.list.setCurrentItem(self.list.item(i))
                break
        for r in range(self.proxy.rowCount()):
            if self.proxy.index(r, 0).data(UID_ROLE) == uid:
                self.table.setCurrentIndex(self.proxy.index(r, 0))
                break

    def _select_first(self) -> None:
        if self.list_mode:
            if self.proxy.rowCount():
                self.table.setCurrentIndex(self.proxy.index(0, 0))
        elif self.list.count():
            self.list.setCurrentRow(0)

    def show_details(self) -> None:
        while self.details.rowCount():
            self.details.removeRow(0)
        uid = self.current_uid()
        e = self.library.get(uid) if uid else None
        self._props_uid = e.uuid if e is not None else None
        self.props_box.setEnabled(e is not None)
        self.lookup_box.setEnabled(e is not None)
        if e is None:
            self.preview.clear()
            self.props.set_properties({}, "")
            return
        d = e.definition
        pm = self._pixmap(uid)
        if pm is not None:
            self.preview.setPixmap(pm.scaled(248, 248, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            self.preview.clear()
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
            ("Modes de pose", ", ".join(MOUNT_RULES[r] for r in d.mount_rules if r in MOUNT_RULES) or "Pose libre (Gizmo et aimants)"),
            ("Points d'ancrage", ", ".join(a.name for a in d.anchors) or "—"),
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
            lb.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)  # un nom de fichier sans espace n'élargit pas le panneau
            lb.setToolTip(v if "<" not in v else "")  # texte complet au survol s'il est coupé
            self.details.addRow(k, lb)
        if d.description:
            lb = QLabel(d.description)
            lb.setWordWrap(True)
            lb.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            self.details.addRow("Description", lb)
        self.props.set_properties(d.properties, d.category)
        locked = self.library.read_only or e.origin != "main"
        self.props.set_read_only(locked)
        self.props_hint.setText("Lecture seule : décochez l'option dans les Paramètres généraux (Ctrl+,)." if self.library.read_only else
                                "Composant d'un Pack & Go : copiez-le dans la bibliothèque pour le modifier." if e.origin != "main" else
                                "Enregistrées aussitôt dans le composant ; chaque propriété devient une colonne de la Liste.")

    def _store_properties(self) -> None:
        """Propriétés modifiées dans le panneau : écrites dans le .scmp (géométrie et miniature inchangées)."""
        uid = self._props_uid
        if uid is None or self.library.get(uid) is None:
            return
        d = self.library.definition(uid).copy()
        new = self.props.properties()
        if new == d.properties:
            return
        d.properties = new
        try:
            self.library.update_definition(d, keep_thumbnail=True)
        except (ReadOnlyLibraryError, LibraryError, OSError) as exc:
            QMessageBox.warning(self, "Propriétés", f"Enregistrement impossible : {exc}")
            self.show_details()
            return
        self.ctl.master_updated({uid})
        self.ctl.status(f"Propriétés de « {d.name} » enregistrées", 4000)

    def open_lookup(self, mode: str) -> None:
        """« Récupérer métadonnées » / « Vérifier obsolescence / disponibilité » du composant sélectionné."""
        from .part_lookup_dialog import PartLookupDialog

        uid = self.current_uid()
        e = self.library.get(uid) if uid else None
        if e is None:
            return
        if self.lookup_dialog is not None:
            self.lookup_dialog.close()
            self.lookup_dialog.deleteLater()
        locked = self.library.read_only or e.origin != "main"
        dlg = PartLookupDialog(self.library.definition(uid), self.ctl.settings.lookup.custom_search, mode, locked, parent=self)
        dlg.saved.connect(lambda nd, u=uid: self._store_lookup(u, nd))
        self.lookup_dialog = dlg
        dlg.open()

    def _store_lookup(self, uid: str, new: ComponentDefinition) -> None:
        """Relevé de la fenêtre de recherche : écrit dans le .scmp (géométrie et miniature inchangées)."""
        if self.library.get(uid) is None:
            return
        try:
            self.library.update_definition(new, keep_thumbnail=True)
        except (ReadOnlyLibraryError, LibraryError, OSError) as exc:
            QMessageBox.warning(self, "Recherche web", f"Enregistrement impossible : {exc}")
            return
        self.ctl.master_updated({uid})
        self._select_uid(uid)
        self.ctl.status(f"Informations de « {new.name} » enregistrées", 4000)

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
            self._select_uid(ed.d.uuid)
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
