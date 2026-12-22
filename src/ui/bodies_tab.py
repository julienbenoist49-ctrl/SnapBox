"""Onglet « Sous-pièces » de l'éditeur de composants : arborescence d'un STEP composé, corps par corps.

Masquer (réversible, la géométrie reste dans le ``.scmp``), supprimer (avant la première compilation seulement : les
instances déjà posées désignent les faces par leur rang), recolorer, renommer, ou choisir les corps qui percent la paroi.
"""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QColorDialog,
    QGridLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core import bodies as bd
from ..core import crashlog
from ..core import geometry as geo
from .icons import icon

NAME, COLOR, CUTOUT, REAR = 0, 1, 2, 3
REAR_TIP = ("Rondelle, écrou, contre-écrou… : dès que le composant est posé sur une paroi, SnapBox mesure l'épaisseur de celle-ci,\n"
            "plaque ces pièces contre sa face arrière et les empile dans leur ordre d'origine.\n"
            "Le point d'ancrage de plaquage doit être sous la collerette, là où elle touche la paroi (onglet Aimantation).")
KIND_ICONS = {"assembly": "body_assembly", "part": "body_part", "solid": "body_solid", "surface": "body_surface"}


def _merged(states) -> Qt.CheckState:
    states = set(states)
    return Qt.PartiallyChecked if len(states) > 1 else Qt.Checked if states == {True} else Qt.Unchecked


def _swatch(rgba) -> QIcon:
    pm = QPixmap(34, 14)
    pm.fill(QColor("#8a94a6"))
    p = QPainter(pm)
    p.fillRect(1, 1, 32, 12, QColor.fromRgbF(*rgba[:3]))
    p.end()
    return QIcon(pm)


class BodiesTab(QWidget):
    def __init__(self, editor):
        super().__init__()
        self.ed = editor
        self.items: dict[str, QTreeWidgetItem] = {}
        self._removed: list[tuple] = []  # géométries d'avant chaque suppression
        self._syncing = False
        v = QVBoxLayout(self)
        hint = QLabel("Choisissez une sous-pièce dans la liste ou en cliquant une de ses faces. Case du nom : visible dans les "
                      "assemblages. « Empreinte » : ce corps perce la paroi. « Derrière » : rondelle ou écrou, plaqué tout seul "
                      "contre l'arrière de la paroi une fois le composant posé.")
        hint.setWordWrap(True)
        hint.setObjectName("hint")
        v.addWidget(hint)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(4)
        self.tree.setHeaderLabels(["Sous-pièce", "Couleur", "Empreinte", "Derrière"])
        self.tree.headerItem().setToolTip(REAR, REAR_TIP)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setEditTriggers(QAbstractItemView.EditKeyPressed)
        self.tree.setIconSize(QSize(34, 18))
        head = self.tree.header()
        head.setStretchLastSection(False)
        head.setSectionResizeMode(NAME, QHeaderView.Stretch)
        for c in (COLOR, CUTOUT, REAR):
            head.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        self.tree.itemSelectionChanged.connect(self._on_selection)
        self.tree.itemChanged.connect(self._on_changed)
        self.tree.itemDoubleClicked.connect(self._on_double_click)
        v.addWidget(self.tree, 1)
        grid = QGridLayout()
        self.buttons: dict[str, QPushButton] = {}
        for n, (key, text, ic, tip, slot) in enumerate((
            ("hide", "Masquer / Afficher", "eye", "Le corps reste dans le composant, mais n'est plus dessiné", self.toggle_visible),
            ("isolate", "Isoler", "eye", "Ne laisse visibles que les corps choisis (une seconde fois : tout réafficher)", self.isolate),
            ("color", "Recolorer…", "palette", "Couleur de toutes les faces des corps choisis", self.recolor),
            ("original", "Couleur d'origine", "undo", "Reprend la couleur lue dans le fichier STEP", self.original_color),
            ("delete", "Supprimer", "delete", "Retire définitivement les corps choisis de la géométrie du composant", self.delete),
            ("restore", "Rétablir", "undo", "Remet les derniers corps supprimés", self.restore),
        )):
            b = QPushButton(text)
            b.setIcon(icon(ic))
            b.setToolTip(tip)
            b.clicked.connect(slot)
            self.buttons[key] = b
            grid.addWidget(b, n // 2, n % 2)
        v.addLayout(grid)
        cut = QPushButton("Générer l'empreinte depuis les corps cochés")
        cut.setIcon(icon("footprint"))
        cut.clicked.connect(editor._auto_cutout)
        v.addWidget(cut)
        self.info = QLabel()
        self.info.setObjectName("hint")
        self.info.setWordWrap(True)
        v.addWidget(self.info)

    # ---------------------------------------------------------------- arborescence
    @property
    def bodies(self) -> list[bd.SubBody]:
        return self.ed.d.bodies

    def populate(self) -> None:
        self._syncing = True
        try:
            self.tree.clear()
            self.items = {}

            def add(parent_item, parent_id, depth=0):
                for b in bd.children(self.bodies, parent_id) if depth < 64 else ():
                    it = QTreeWidgetItem([b.name, "", "", ""])
                    it.setToolTip(REAR, REAR_TIP)
                    it.setData(NAME, Qt.UserRole, b.id)
                    it.setIcon(NAME, icon(KIND_ICONS.get(b.kind, "body_solid")))
                    it.setToolTip(NAME, f"{b.name}\n{bd.KINDS.get(b.kind, '')} — {len(bd.faces_of(self.bodies, b.id))} face(s)\nF2 : renommer")
                    it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable | Qt.ItemIsEditable)
                    (parent_item.addChild if parent_item is not None else self.tree.addTopLevelItem)(it)
                    self.items[b.id] = it
                    add(it, b.id, depth + 1)

            add(None, None)
            self.tree.expandToDepth(2)
        finally:
            self._syncing = False
        self.sync()

    def sync(self) -> None:
        """Cases, couleurs et boutons d'après le composant, sans reconstruire les lignes."""
        self._syncing = True
        try:
            colors, body = self.ed.d.face_colors, self.ed.d.body_color
            for uid, it in self.items.items():
                under = bd.leaves(self.bodies, uid)
                it.setCheckState(NAME, _merged(b.visible for b in under))
                it.setCheckState(CUTOUT, _merged(b.cutout for b in under))
                it.setCheckState(REAR, _merged(b.rear for b in under))
                used = {tuple(colors.get(f, body)) for b in under for f in b.faces}
                one = next(iter(used)) if len(used) == 1 else None
                it.setText(COLOR, "" if one else "plusieurs")
                it.setIcon(COLOR, _swatch(one) if one else QIcon())
        finally:
            self._syncing = False
        ids = self.selected()
        new = self.ed.is_new
        for key in ("hide", "isolate", "color"):
            self.buttons[key].setEnabled(bool(ids))
        self.buttons["original"].setEnabled(any(b.color is not None for i in ids for b in bd.leaves(self.bodies, i)))
        self.buttons["delete"].setEnabled(new and bool(ids))
        self.buttons["restore"].setEnabled(bool(self._removed))
        if not new:
            self.buttons["delete"].setToolTip("La géométrie d'un modèle maître est immuable (instances existantes) : masquez le corps")
        shown = sum(b.visible for b in bd.leaves(self.bodies))
        marked = sum(b.cutout for b in bd.leaves(self.bodies))
        behind = sum(b.rear for b in bd.leaves(self.bodies))
        self.info.setText(f"{len(bd.leaves(self.bodies))} corps, {shown} visible(s), "
                          + (f"{marked} pour l'empreinte" if marked else "empreinte calculée sur tous les corps visibles")
                          + (f", {behind} derrière la paroi" if behind else ""))

    def _refresh_checks(self) -> None:
        text = self.info.text()
        self.sync()
        self.info.setText(text)

    def selected(self) -> list[str]:
        return [it.data(NAME, Qt.UserRole) for it in self.tree.selectedItems()]

    def select_face(self, face: int, add: bool = False) -> None:
        """Face cliquée dans l'aperçu : choisit le corps qui la porte."""
        b = bd.body_of_face(self.bodies, face)
        it = self.items.get(b.id) if b is not None else None
        self._syncing = True
        try:
            if not add:
                self.tree.clearSelection()
            if it is not None:
                it.setSelected(not (add and it.isSelected()))
                self.tree.scrollToItem(it)
        finally:
            self._syncing = False
        self._on_selection()

    def _leaves(self) -> list[bd.SubBody]:
        ids = {b.id for i in self.selected() for b in bd.leaves(self.bodies, i)}
        return [b for b in self.bodies if b.id in ids]

    @crashlog.guarded("Sélection d'une sous-pièce")
    def _on_selection(self) -> None:
        if self._syncing:
            return
        self.ed.selected_faces = {f for b in self._leaves() for f in b.faces}
        self.sync()
        self.ed._refresh_colors()

    @crashlog.guarded("Modification d'une sous-pièce")
    def _on_changed(self, item, column: int) -> None:
        if self._syncing:
            return
        uid = item.data(NAME, Qt.UserRole)
        under = bd.leaves(self.bodies, uid)
        if column == CUTOUT:
            on = item.checkState(CUTOUT) == Qt.Checked
            for b in under:
                b.cutout = on
        elif column == REAR:
            on = item.checkState(REAR) == Qt.Checked
            if on and all(b.rear or b in under for b in bd.leaves(self.bodies)):  # il faut au moins un corps qui reste devant
                self.info.setText("⚠ Cochez seulement la rondelle, l'écrou… : le corps du composant reste devant la paroi")
                QTimer.singleShot(0, self._refresh_checks)
                return
            for b in under:
                b.rear = on
        elif column == NAME:
            body = next(b for b in self.bodies if b.id == uid)
            body.name = item.text(NAME).strip() or body.name
            state = item.checkState(NAME)
            if state != _merged(b.visible for b in under):
                for b in under:
                    b.visible = state == Qt.Checked
                self.ed.refresh_visibility()
        self.sync()

    def _on_double_click(self, item, column: int) -> None:
        if column == COLOR:
            self.recolor()
        elif column == NAME:
            self.tree.editItem(item, NAME)

    # ---------------------------------------------------------------- actions
    @crashlog.guarded("Visibilité d'une sous-pièce")
    def toggle_visible(self, _checked: bool = False) -> None:
        under = self._leaves()
        show = not any(b.visible for b in under)
        for b in under:
            b.visible = show
        self.ed.refresh_visibility()
        self.sync()

    @crashlog.guarded("Isoler une sous-pièce")
    def isolate(self, _checked: bool = False) -> None:
        keep = {b.id for b in self._leaves()}
        if not keep:
            return
        already = {b.id for b in bd.leaves(self.bodies) if b.visible} == keep
        for b in bd.leaves(self.bodies):
            b.visible = already or b.id in keep
        self.ed.refresh_visibility()
        self.sync()

    @crashlog.guarded("Couleur d'une sous-pièce")
    def recolor(self, _checked: bool = False) -> None:
        under = self._leaves()
        if not under:
            return
        now = self.ed.d.face_color(under[0].faces[0]) if under[0].faces else self.ed.d.body_color
        c = QColorDialog.getColor(QColor.fromRgbF(*now[:3]), self, "Couleur de la sous-pièce", QColorDialog.ShowAlphaChannel)
        if c.isValid():
            self.paint((c.redF(), c.greenF(), c.blueF(), c.alphaF()))

    def paint(self, rgba) -> None:
        for b in self._leaves():
            for f in b.faces:
                self.ed.d.face_colors[f] = tuple(rgba)
        self._show_result()

    @crashlog.guarded("Couleur d'origine")
    def original_color(self, _checked: bool = False) -> None:
        for b in self._leaves():
            for f in b.faces if b.color is not None else ():
                self.ed.d.face_colors[f] = tuple(b.color)
        self._show_result()

    def _show_result(self) -> None:
        """La surbrillance bleue cacherait la nouvelle couleur : la sélection est levée."""
        self._syncing = True
        self.tree.clearSelection()
        self._syncing = False
        self._on_selection()

    @crashlog.guarded("Suppression d'une sous-pièce")
    def delete(self, _checked: bool = False) -> None:
        ids = self.selected()
        ed = self.ed
        if not ids or not ed.is_new:
            return
        before = (ed.original_shape, list(self.bodies), dict(ed.d.face_colors))
        try:
            original, _bodies, _map = bd.remove(ed.original_shape, self.bodies, ids)
            shape, bodies, fmap = bd.remove(ed.shape, self.bodies, ids)
        except geo.GeometryError as exc:
            self.info.setText(f"⚠ {str(exc)[:1].upper()}{str(exc)[1:]}")
            return
        self._removed.append((*before, fmap))
        ed.original_shape, ed.shape = original, shape
        ed.d.bodies = bodies
        ed.d.face_colors = {fmap[f]: c for f, c in ed.d.face_colors.items() if f in fmap}
        self._geometry_changed()

    @crashlog.guarded("Rétablissement d'une sous-pièce")
    def restore(self, _checked: bool = False) -> None:
        if not self._removed:
            return
        ed = self.ed
        original, bodies, colors, fmap = self._removed.pop()
        current = {b.id: b for b in self.bodies}
        for b in bodies:  # les noms, cases et couleurs changés depuis sont conservés
            now = current.get(b.id)
            if now is not None:
                b.name, b.visible, b.cutout, b.rear = now.name, now.visible, now.cutout, now.rear
        for old, new in fmap.items():
            colors.pop(old, None)
            if new in ed.d.face_colors:
                colors[old] = ed.d.face_colors[new]
        ed.original_shape = original
        ed.shape = geo.transformed_copy(original, ed.moved) if not ed.at_origin else original
        ed.d.bodies, ed.d.face_colors = bodies, colors
        self._geometry_changed()

    def _geometry_changed(self) -> None:
        self.ed.selected_faces.clear()
        self.ed.last_pick = None
        self.ed._rebuild_mesh()
        self.populate()
        self.ed._refresh_overlays()
