"""Arborescence d'assemblage : groupes rigides, visibilité, visserie regroupée, sous-éléments des composants STEP,
historique d'usinage."""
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

from ..core import bodies as bd
from ..core import commands as C
from ..core import crashlog
from ..core.assembly import Group, Part
from .icons import icon

ROLE_ID = Qt.UserRole
ROLE_KIND = Qt.UserRole + 1
ROLE_OP = Qt.UserRole + 2  # usinage, ou sous-corps d'un composant composé
BODY_ICONS = {"assembly": "body_assembly", "part": "body_part", "solid": "body_solid", "surface": "body_surface"}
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
    bodyContextMenuRequested = Signal(str, str, QPoint)  # pièce, sous-corps (vide : le dossier « Sous-éléments »)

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
        self._opened: set[str] = set()  # dossiers « Sous-éléments » dépliés (repliés au départ)
        self._sub: dict[tuple[str, str, str], QTreeWidgetItem] = {}
        self._current: tuple[str, str, str] | None = None  # usinage ou sous-corps désigné : (genre, pièce, identifiant)
        self._shown: tuple | None = None  # contenu affiché : l'arbre n'est refait que s'il change
        self.ctl.documentChanged.connect(lambda _p: self.refresh())
        self.ctl.documentReset.connect(self.rebuild)
        self.ctl.selectionChanged.connect(self._on_external_selection)
        self.ctl.bodySelected.connect(self._on_external_body)
        self.ctl.libraryChanged.connect(lambda _c: self.rebuild())
        self.rebuild()

    def _later(self, command, quiet: bool = False) -> None:
        """Exécute la commande au prochain tour de boucle : elle reconstruit l'arbre, ce qui détruirait l'élément dont
        Qt est justement en train de traiter la modification ou le glisser-déposer (plantage natif)."""
        QTimer.singleShot(0, self, lambda: self.ctl.run(command, quiet=quiet))

    # ---------------------------------------------------------------- construction
    @crashlog.guarded("Arborescence")
    def refresh(self) -> None:
        """Après une commande : déplacer une pièce ne change rien à l'arbre, inutile de recréer ses centaines de lignes."""
        if self._shown is None or self._content() != self._shown:
            self.rebuild()

    def _content(self) -> tuple:
        asm, prov = self.ctl.document.assembly, self.ctl.document.provider

        def describe(nid: str) -> tuple:
            n = asm.nodes[nid]
            base = (nid, n.name, n.visible, n.locked, n.constraint.describe() if n.constraint is not None else "")
            if isinstance(n, Group):
                return (*base, tuple(describe(c) for c in n.children))
            ops = tuple((op.id, op.describe(), op.enabled, op.linked_instance) for op in n.ops)
            errors = tuple(prov.machining_errors(n)) if ops else ()
            return (*base, id(prov.info(n)), n.block, tuple(sorted(n.body_visibility.items())), ops, errors)

        return (id(asm), *(describe(r) for r in asm.roots))

    @crashlog.guarded("Arborescence")
    def rebuild(self) -> None:
        self._updating = True
        self._shown = None
        try:
            scroll = self.tree.verticalScrollBar().value()
            self.tree.clear()
            self._items, self._sub = {}, {}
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
            self._shown = self._content()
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
        if node.locked:
            item.setIcon(1, icon("lock"))
            item.setToolTip(1, "Figée (cadenas) : ni déplacement ni décrochage" + (f"\n{node.constraint.describe()}" if node.constraint else ""))
        elif node.constraint is not None:
            item.setIcon(1, icon("magnet"))
            item.setToolTip(1, node.constraint.describe())
        parent_item.addChild(item)
        self._items[nid] = item
        if isinstance(node, Group):
            for cid in node.children:
                self._add_node(cid, item)
            item.setExpanded(nid not in self._collapsed)
        else:
            self._add_bodies(node, item)
            for op in node.ops:
                sub = QTreeWidgetItem([op.describe(), ""])
                sub.setIcon(0, icon("op_hole" if op.kind == "hole" else "op_cutout", None if op.enabled else "#b0b7c3"))
                sub.setData(0, ROLE_KIND, "op")
                sub.setData(0, ROLE_ID, nid)
                sub.setData(0, ROLE_OP, op.id)
                sub.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                if not op.enabled:
                    sub.setForeground(0, Qt.gray)
                if op.linked_instance:
                    sub.setIcon(1, icon("link"))
                    sub.setToolTip(1, "Empreinte associative : suit la position du composant")
                item.addChild(sub)
                self._sub[("op", nid, op.id)] = sub
            item.setExpanded(nid not in self._collapsed)

    # ---------------------------------------------------------------- sous-éléments d'un composant composé
    def _add_bodies(self, node: Part, item) -> None:
        """Dossier « Sous-éléments », absent si la pièce est figée en bloc. Son contenu n'est créé qu'à l'ouverture : un
        sous-ensemble fournisseur peut compter des centaines de corps."""
        bodies = [] if node.block else self.ctl.document.provider.bodies(node)
        if not bodies:
            return
        hidden = sum(1 for b in bd.leaves(bodies) if not node.body_visibility.get(b.id, b.visible))
        folder = QTreeWidgetItem([f"Sous-éléments ({len(bd.leaves(bodies))})" + (f" — {hidden} masqué(s)" if hidden else ""), ""])
        folder.setIcon(0, icon("body_assembly"))
        folder.setData(0, ROLE_KIND, "bodies")
        folder.setData(0, ROLE_ID, node.id)
        folder.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        folder.setToolTip(0, "Pièces et solides du fichier STEP d'origine. Clic droit sur la pièce : « Réunir en un bloc »")
        folder.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
        item.addChild(folder)
        if node.id in self._opened:
            self._fill_bodies(folder)
            folder.setExpanded(True)

    def _fill_bodies(self, folder) -> None:
        part = self.ctl.document.assembly.part(folder.data(0, ROLE_ID))
        bodies = self.ctl.document.provider.bodies(part)

        def add(body: bd.SubBody, parent) -> None:
            sub = QTreeWidgetItem([body.name, ""])
            sub.setIcon(0, icon(BODY_ICONS.get(body.kind, "body_solid")))
            sub.setData(0, ROLE_KIND, "body")
            sub.setData(0, ROLE_ID, part.id)
            sub.setData(0, ROLE_OP, body.id)
            sub.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
            shown = [part.body_visibility.get(b.id, b.visible) for b in bd.leaves(bodies, body.id)]
            sub.setCheckState(0, Qt.Checked if all(shown) else Qt.PartiallyChecked if any(shown) else Qt.Unchecked)
            sub.setToolTip(0, f"{bd.KINDS.get(body.kind, 'Corps')} : {body.name}")
            parent.addChild(sub)
            self._sub[("body", part.id, body.id)] = sub
            for child in bd.children(bodies, body.id):
                add(child, sub)
            if not body.is_leaf:
                sub.setExpanded(f"{part.id}/{body.id}" not in self._collapsed)

        updating, self._updating = self._updating, True
        try:
            for body in bd.children(bodies, None):
                add(body, folder)
        finally:
            self._updating = updating

    @crashlog.guarded("Dépliage de l'arborescence")
    def _expanded_state(self, item, expanded: bool) -> None:
        if self._updating:
            return
        nid, kind = item.data(0, ROLE_ID), item.data(0, ROLE_KIND)
        if not nid:
            return
        if kind == "bodies":
            if expanded:
                self._opened.add(nid)
                if item.childCount() == 0:
                    self._fill_bodies(item)
            else:
                self._opened.discard(nid)
            return
        if kind == "body":
            nid = f"{nid}/{item.data(0, ROLE_OP)}"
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
        self._current = None
        for it in items:
            kind = it.data(0, ROLE_KIND)
            if kind in ("part", "group"):
                ids.append(it.data(0, ROLE_ID))
            elif kind in ("op", "body", "bodies"):
                if kind != "bodies" and len(items) == 1:
                    self._current = (kind, it.data(0, ROLE_ID), it.data(0, ROLE_OP))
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
        # après la sélection de la pièce, qui affiche sinon ses propriétés ; vide : plus aucun usinage désigné
        kind, *target = self._current or ("", "", "")
        self.ctl.opSelected.emit(*(target if kind == "op" else ("", "")))
        self.ctl.bodySelected.emit(*(target if kind == "body" else ("", "")))

    def _on_external_selection(self, ids) -> None:
        if not self._selecting:
            self._current = None
        self._sync_selection(ids)

    @crashlog.guarded("Sous-pièce désignée dans la vue 3D")
    def _on_external_body(self, part_id: str, body_id: str) -> None:
        """Sous-pièce cliquée dans la vue : son dossier s'ouvre et elle y est sélectionnée."""
        target = ("body", part_id, body_id)
        if not body_id or self._current == target or part_id not in self._items:
            return
        item = self._items[part_id]
        folder = next((item.child(i) for i in range(item.childCount()) if item.child(i).data(0, ROLE_KIND) == "bodies"), None)
        if folder is None:
            return
        folder.setExpanded(True)
        self._current = target
        self._sync_selection([part_id])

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
                if self._current is not None and self._current[1] == nid and list(ids) == [nid]:
                    it = self._sub.get(self._current, it)  # l'usinage désigné le reste après la reconstruction de l'arbre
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
        if nid not in self.ctl.document.assembly.nodes:
            return
        if kind == "body":
            if item.checkState(0) != Qt.PartiallyChecked:
                self._later(C.SetBodiesVisible(nid, [item.data(0, ROLE_OP)], item.checkState(0) == Qt.Checked), quiet=True)
            return
        if kind not in ("part", "group"):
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
        if item is not None and item.data(0, ROLE_KIND) in ("body", "bodies"):
            self.bodyContextMenuRequested.emit(item.data(0, ROLE_ID), item.data(0, ROLE_OP) or "", self.tree.viewport().mapToGlobal(pos))
            return
        self.contextMenuRequested.emit(self.tree.viewport().mapToGlobal(pos))
