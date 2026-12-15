"""Choix de ce qu'on exporte : pièces du projet et sous-pièces des composants composés, à cocher."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QHBoxLayout, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget

from ..core import bodies as bd
from ..core import crashlog
from ..core.assembly import Group
from ..core.exporters.subset import Keep, visible_keep
from .icons import icon
from .scene_tree import BODY_ICONS

ROLE_ID = Qt.UserRole
ROLE_KIND = Qt.UserRole + 1  # "group" | "part" | "body"
ROLE_BODY = Qt.UserRole + 2


class ExportTree(QWidget):
    """Arbre à cocher. Les sous-pièces d'un composant ne sont créées qu'à son ouverture : trois cents composants composés en
    compteraient des milliers."""

    changed = Signal()

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.ctl = controller
        self._filling = False
        self._partial: dict[str, set[str]] = {}  # sous-pièces retenues d'un composant dont l'arbre n'est pas encore créé
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setUniformRowHeights(True)
        self.tree.itemChanged.connect(self._on_changed)
        self.tree.itemExpanded.connect(self._on_expanded)
        lay.addWidget(self.tree, 1)
        row = QHBoxLayout()
        for text, tip, fn in (("Tout", "Tout ce que montre la vue 3D", lambda: self.check(None)), ("Aucune", "", lambda: self.check([])),
                              ("Sélection 3D", "Pièces ou sous-pièce sélectionnées dans la vue 3D", self.check_selection)):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.setAutoDefault(False)
            b.clicked.connect(lambda _c=False, f=fn: f())
            row.addWidget(b)
        lay.addLayout(row)
        self._signal = QTimer(self)  # cocher un groupe modifie des dizaines de lignes : un seul avis
        self._signal.setSingleShot(True)
        self._signal.setInterval(0)
        self._signal.timeout.connect(self.changed)

    # ---------------------------------------------------------------- contenu
    def set_keep(self, keep: Keep) -> None:
        """Reconstruit l'arbre et coche exactement ``keep``."""
        doc = self.ctl.document
        asm = doc.assembly
        opened = {it.data(0, ROLE_ID) for it in self._items("part") if it.isExpanded()}
        self._filling = True
        self._partial = {}
        try:
            self.tree.clear()

            def add(nid: str, parent) -> None:
                node = asm.nodes[nid]
                it = QTreeWidgetItem(parent, [node.name])
                it.setData(0, ROLE_ID, nid)
                group = isinstance(node, Group)
                it.setData(0, ROLE_KIND, "group" if group else "part")
                it.setIcon(0, icon("group" if group else "part_gen" if node.source.kind == "generated" else "part_lib"))
                it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable | Qt.ItemIsSelectable | Qt.ItemIsAutoTristate)
                if group:
                    for c in node.children:
                        add(c, it)
                    it.setExpanded(True)
                    return
                if not node.block and doc.provider.bodies(node):
                    it.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
                wanted = keep.get(nid, [])
                if wanted is None:
                    it.setCheckState(0, Qt.Checked)
                elif not wanted:
                    it.setCheckState(0, Qt.Unchecked)
                else:
                    self._partial[nid] = {b.id for w in wanted for b in bd.leaves(doc.provider.bodies(node), w)}
                    it.setCheckState(0, Qt.PartiallyChecked)
                if nid in opened or (wanted and len(keep) == 1):  # une sous-pièce demandée seule se voit tout de suite
                    self._fill_bodies(it)
                    it.setExpanded(True)

            for nid in asm.roots:
                add(nid, self.tree.invisibleRootItem())
        finally:
            self._filling = False
        self._signal.start()

    def _fill_bodies(self, item: QTreeWidgetItem) -> None:
        if item.childCount():
            return
        pid, doc = item.data(0, ROLE_ID), self.ctl.document
        part = doc.assembly.part(pid)
        bodies = doc.provider.bodies(part)
        state = item.checkState(0)
        kept = self._partial.pop(pid, set()) if state == Qt.PartiallyChecked else None

        def add(body: bd.SubBody, parent) -> None:
            it = QTreeWidgetItem(parent, [body.name])
            it.setIcon(0, icon(BODY_ICONS.get(body.kind, "body_solid")))
            it.setData(0, ROLE_ID, pid)
            it.setData(0, ROLE_KIND, "body")
            it.setData(0, ROLE_BODY, body.id)
            flags = Qt.ItemIsEnabled | Qt.ItemIsUserCheckable | Qt.ItemIsSelectable
            it.setFlags(flags if body.is_leaf else flags | Qt.ItemIsAutoTristate)
            if body.is_leaf:
                on = body.id in kept if kept is not None else state == Qt.Checked
                it.setCheckState(0, Qt.Checked if on else Qt.Unchecked)
                return
            it.setExpanded(True)
            for child in bd.children(bodies, body.id):
                add(child, it)

        filling, self._filling = self._filling, True
        try:
            for body in bd.children(bodies, None):
                add(body, item)
        finally:
            self._filling = filling

    @crashlog.guarded("Sous-pièces à exporter")
    def _on_expanded(self, item: QTreeWidgetItem) -> None:
        if not self._filling and item.data(0, ROLE_KIND) == "part":
            self._fill_bodies(item)

    def _on_changed(self, _item, _column: int) -> None:
        if not self._filling:
            self._signal.start()

    def _items(self, kind: str, top: QTreeWidgetItem | None = None) -> list[QTreeWidgetItem]:
        out, stack = [], [top or self.tree.invisibleRootItem()]
        while stack:
            it = stack.pop()
            if it.data(0, ROLE_KIND) == kind:
                out.append(it)
            stack += [it.child(i) for i in range(it.childCount())]
        return out

    # ---------------------------------------------------------------- choix
    def keep(self) -> Keep:
        """Pièces et sous-pièces cochées, dans l'ordre du projet."""
        found: Keep = {}
        for it in self._items("part"):
            pid, state = it.data(0, ROLE_ID), it.checkState(0)
            if state == Qt.Checked:
                found[pid] = None
            elif state == Qt.PartiallyChecked:
                if it.childCount():
                    leaves = [b.data(0, ROLE_BODY) for b in self._items("body", it) if not b.childCount() and b.checkState(0) == Qt.Checked]
                else:
                    leaves = list(self._partial.get(pid, ()))
                if leaves:
                    found[pid] = sorted(leaves)
        return {p.id: found[p.id] for p in self.ctl.document.assembly.parts() if p.id in found}

    def known(self) -> set[str]:
        return {it.data(0, ROLE_ID) for it in self._items("part")}

    def check(self, ids: list[str] | None) -> None:
        """Coche les pièces de ``ids`` (groupes compris) ; ``None`` = tout ce qui est visible dans la vue 3D."""
        self.set_keep(visible_keep(self.ctl.document, ids))

    def check_selection(self) -> None:
        body = self.ctl.current_body()
        self.set_keep({body[0]: [body[1]]} if body else visible_keep(self.ctl.document, list(self.ctl.selection)))

    def follow_document(self) -> None:
        """Le projet a changé : les cases sont conservées, une pièce ajoutée entre-temps est cochée si elle est visible."""
        known, keep = self.known(), self.keep()
        doc = self.ctl.document
        fresh = {pid: bodies for pid, bodies in visible_keep(doc).items() if pid not in known}
        self.set_keep({**keep, **fresh})


def keep_label(document, keep: Keep) -> str:
    """Nom proposé pour le fichier : la pièce ou la sous-pièce si elle est seule, sinon le projet."""
    if len(keep) == 1:
        pid, wanted = next(iter(keep.items()))
        part = document.assembly.part(pid)
        if wanted is not None:
            bodies = document.provider.bodies(part)
            leaves = {b.id for w in wanted for b in bd.leaves(bodies, w)}
            alone = next((b for b in bodies if {f.id for f in bd.leaves(bodies, b.id)} == leaves), None)
            if alone is not None:
                return alone.name
        if sum(1 for _ in document.assembly.parts()) > 1:
            return part.name
    return document.path.stem if document.path else document.assembly.name
