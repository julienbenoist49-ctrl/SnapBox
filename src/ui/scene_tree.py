"""Arborescence d'assemblage : groupes rigides, visibilité, visserie regroupée, historique d'usinage."""
from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core import commands as C
from ..core import crashlog
from ..core.assembly import Group, Part
from .icons import icon

ROLE_ID = Qt.UserRole
ROLE_KIND = Qt.UserRole + 1
ROLE_OP = Qt.UserRole + 2
FASTENER_FOLDER = "__fasteners__"


class _Tree(QTreeWidget):
    dropped = Signal(list, object)  # ids, parent (None = racine)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDefaultDropAction(Qt.MoveAction)

    @crashlog.guarded("Dépôt dans l'arborescence")
    def dropEvent(self, event):
        target = self.itemAt(event.position().toPoint())
        ids = [it.data(0, ROLE_ID) for it in self.selectedItems() if it.data(0, ROLE_KIND) in ("part", "group")]
        parent = None
        if target is not None:
            kind = target.data(0, ROLE_KIND)
            if kind == "group":
                parent = target.data(0, ROLE_ID)
            elif kind == "part" and target.parent() is not None and target.parent().data(0, ROLE_KIND) == "group":
                parent = target.parent().data(0, ROLE_ID)
        event.ignore()  # le modèle est modifié par commande puis l'arbre est reconstruit
        if ids:
            self.dropped.emit(ids, parent)


class SceneTree(QWidget):
    contextMenuRequested = Signal(QPoint)
    opContextMenuRequested = Signal(str, str, QPoint)

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.ctl = controller
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(4)
        top = QHBoxLayout()
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filtrer les pièces…")
        self.filter.setClearButtonEnabled(True)
        self.filter.addAction(icon("search"), QLineEdit.LeadingPosition)
        self.filter.textChanged.connect(self._apply_filter)
        top.addWidget(self.filter, 1)
        self.group_fasteners = QCheckBox("Visserie groupée")
        self.group_fasteners.setToolTip("Regrouper les vis, écrous, rondelles et entretoises dans un dossier")
        self.group_fasteners.setChecked(True)
        self.group_fasteners.toggled.connect(lambda _v: self.rebuild())
        top.addWidget(self.group_fasteners)
        lay.addLayout(top)
        self.tree = _Tree()
        self.tree.setColumnCount(2)
        self.tree.setHeaderHidden(True)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.Fixed)
        self.tree.setColumnWidth(1, 24)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setEditTriggers(QAbstractItemView.EditKeyPressed | QAbstractItemView.SelectedClicked)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._context_menu)
        self.tree.itemSelectionChanged.connect(self._on_tree_selection)
        self.tree.itemChanged.connect(self._on_item_changed)
        self.tree.itemExpanded.connect(lambda it: self._expanded_state(it, True))
        self.tree.itemCollapsed.connect(lambda it: self._expanded_state(it, False))
        self.tree.dropped.connect(lambda ids, parent: self._later(C.Reparent(ids, parent)))
        lay.addWidget(self.tree, 1)
        self._items: dict[str, QTreeWidgetItem] = {}
        self._updating = False
        self._selecting = False
        self._collapsed: set[str] = set()
        self.ctl.documentChanged.connect(lambda _p: self.rebuild())
        self.ctl.documentReset.connect(self.rebuild)
        self.ctl.selectionChanged.connect(self._sync_selection)
        self.ctl.libraryChanged.connect(lambda _c: self.rebuild())
        self.rebuild()

    def _later(self, command, quiet: bool = False) -> None:
        """Exécute la commande au prochain tour de boucle : elle reconstruit l'arbre, ce qui détruirait l'élément dont
        Qt est justement en train de traiter la modification ou le glisser-déposer (plantage natif)."""
        QTimer.singleShot(0, self, lambda: self.ctl.run(command, quiet=quiet))

    # ---------------------------------------------------------------- construction
    @crashlog.guarded("Arborescence")
    def rebuild(self) -> None:
        self._updating = True
        try:
            scroll = self.tree.verticalScrollBar().value()
            self.tree.clear()
            self._items = {}
            asm = self.ctl.document.assembly
            prov = self.ctl.document.provider
            folder = None
            fasteners_root: list[str] = []
            if self.group_fasteners.isChecked():
                for nid in asm.roots:
                    n = asm.nodes[nid]
                    if isinstance(n, Part) and prov.info(n).is_fastener:
                        fasteners_root.append(nid)
            for nid in asm.roots:
                if nid in fasteners_root:
                    continue
                self._add_node(nid, self.tree.invisibleRootItem())
            if fasteners_root:
                folder = QTreeWidgetItem([f"Visserie ({len(fasteners_root)})", ""])
                folder.setIcon(0, icon("folder"))
                folder.setData(0, ROLE_KIND, "folder")
                folder.setData(0, ROLE_ID, FASTENER_FOLDER)
                folder.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.tree.addTopLevelItem(folder)
                for nid in fasteners_root:
                    self._add_node(nid, folder)
                folder.setExpanded(FASTENER_FOLDER not in self._collapsed)
            self._sync_selection(self.ctl.selection)
            self._apply_filter(self.filter.text())
            self.tree.verticalScrollBar().setValue(scroll)
        finally:
            self._updating = False

    def _add_node(self, nid: str, parent_item) -> None:
        asm = self.ctl.document.assembly
        prov = self.ctl.document.provider
        node = asm.nodes[nid]
        item = QTreeWidgetItem([node.name, ""])
        item.setData(0, ROLE_ID, nid)
        flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsEditable | Qt.ItemIsUserCheckable | Qt.ItemIsDragEnabled
        if isinstance(node, Group):
            flags |= Qt.ItemIsDropEnabled
            item.setData(0, ROLE_KIND, "group")
            item.setIcon(0, icon("group"))
            item.setToolTip(0, f"Sous-assemblage rigide — {len(asm.parts_under(nid))} pièce(s)")
        else:
            item.setData(0, ROLE_KIND, "part")
            info = prov.info(node)
            if info.missing:
                ic = "part_missing"
            elif info.is_fastener:
                ic = "fastener"
            else:
                ic = {"library": "part_lib", "generated": "part_gen", "imported": "part_imp"}.get(node.source.kind, "part_lib")
            item.setIcon(0, icon(ic))
            tip = [f"{info.name}", f"Source : {info.source_label}"]
            if info.reference:
                tip.append(f"Référence : {info.reference}")
            if node.ops:
                tip.append(f"{len(node.ops)} opération(s) d'usinage")
            errors = prov.machining_errors(node) if node.ops else []
            if errors:
                tip.append("⚠ " + " ; ".join(errors))
                item.setForeground(0, Qt.darkRed)
            item.setToolTip(0, "\n".join(tip))
        item.setFlags(flags)
        item.setCheckState(0, Qt.Checked if node.visible else Qt.Unchecked)
        if node.constraint is not None:
            item.setIcon(1, icon("magnet", "#1a56db"))
            item.setToolTip(1, node.constraint.describe())
        parent_item.addChild(item)
        self._items[nid] = item
        if isinstance(node, Group):
            for cid in node.children:
                self._add_node(cid, item)
            item.setExpanded(nid not in self._collapsed)
        elif node.ops:
            for op in node.ops:
                sub = QTreeWidgetItem([op.describe(), ""])
                sub.setIcon(0, icon("op_hole" if op.kind == "hole" else "op_cutout", "#475569" if op.enabled else "#b0b7c3"))
                sub.setData(0, ROLE_KIND, "op")
                sub.setData(0, ROLE_ID, nid)
                sub.setData(0, ROLE_OP, op.id)
                sub.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                if not op.enabled:
                    sub.setForeground(0, Qt.gray)
                if op.linked_instance:
                    sub.setIcon(1, icon("link", "#64748b"))
                    sub.setToolTip(1, "Empreinte associative : suit la position du composant")
                item.addChild(sub)
            item.setExpanded(nid not in self._collapsed)

    def _expanded_state(self, item, expanded: bool) -> None:
        if self._updating:
            return
        nid = item.data(0, ROLE_ID)
        if not nid:
            return
        if expanded:
            self._collapsed.discard(nid)
        else:
            self._collapsed.add(nid)

    # ---------------------------------------------------------------- synchronisation
    @crashlog.guarded("Sélection dans l'arborescence")
    def _on_tree_selection(self) -> None:
        if self._updating:
            return
        items = self.tree.selectedItems()
        ids = []
        op = None
        for it in items:
            kind = it.data(0, ROLE_KIND)
            if kind in ("part", "group"):
                ids.append(it.data(0, ROLE_ID))
            elif kind == "op":
                op = (it.data(0, ROLE_ID), it.data(0, ROLE_OP))
                ids.append(it.data(0, ROLE_ID))
            elif kind == "folder":
                for i in range(it.childCount()):
                    ids.append(it.child(i).data(0, ROLE_ID))
        seen = []
        for i in ids:
            if i not in seen:
                seen.append(i)
        self._selecting = True
        try:
            self.ctl.select([i for i in seen if i in self.ctl.document.assembly.nodes])
        finally:
            self._selecting = False
        if op is not None and len(items) == 1:
            self.ctl.opSelected.emit(*op)  # après la sélection de la pièce, qui affiche sinon ses propriétés

    @crashlog.guarded("Sélection dans l'arborescence")
    def _sync_selection(self, ids) -> None:
        if self._selecting:
            return
        self.tree.blockSignals(True)
        try:
            self.tree.clearSelection()
            first = None
            for nid in ids:
                it = self._items.get(nid)
                if it is not None:
                    it.setSelected(True)
                    first = first or it
                    p = it.parent()
                    while p is not None:
                        p.setExpanded(True)
                        p = p.parent()
            if first is not None:
                self.tree.scrollToItem(first)
        finally:
            self.tree.blockSignals(False)

    @crashlog.guarded("Modification dans l'arborescence")
    def _on_item_changed(self, item, column: int) -> None:
        if self._updating or column != 0:
            return
        nid = item.data(0, ROLE_ID)
        kind = item.data(0, ROLE_KIND)
        if kind not in ("part", "group") or nid not in self.ctl.document.assembly.nodes:
            return
        node = self.ctl.document.assembly.node(nid)
        visible = item.checkState(0) == Qt.Checked
        if visible != node.visible:
            self._later(C.SetVisible([nid], visible), quiet=True)
            return
        name = item.text(0).strip()
        if name and name != node.name:
            self._later(C.Rename(nid, name))

    def _apply_filter(self, text: str) -> None:
        text = text.strip().lower()

        def visit(item) -> bool:
            match = not text or text in item.text(0).lower()
            child_match = False
            for i in range(item.childCount()):
                child_match |= visit(item.child(i))
            item.setHidden(not (match or child_match))
            return match or child_match

        for i in range(self.tree.topLevelItemCount()):
            visit(self.tree.topLevelItem(i))

    def _context_menu(self, pos) -> None:
        item = self.tree.itemAt(pos)
        if item is not None and item.data(0, ROLE_KIND) == "op":
            self.opContextMenuRequested.emit(item.data(0, ROLE_ID), item.data(0, ROLE_OP), self.tree.viewport().mapToGlobal(pos))
            return
        self.contextMenuRequested.emit(self.tree.viewport().mapToGlobal(pos))
