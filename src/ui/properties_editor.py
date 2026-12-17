"""Propriétés personnalisées d'un composant (tension de bobine, courant de contact…) : tableau nom / valeur éditable,
avec les noms déjà employés dans la bibliothèque proposés à la frappe et ceux de la catégorie ajoutés en un clic.

Partagé par la fenêtre Bibliothèque (enregistrement immédiat) et l'éditeur de composant (enregistré à la compilation).
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCompleter,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.component import clean_properties
from .icons import icon


class _NameDelegate(QStyledItemDelegate):
    """Colonne « Propriété » : les noms déjà employés dans la bibliothèque sont proposés pendant la frappe."""

    def __init__(self, names_fn, parent=None):
        super().__init__(parent)
        self.names_fn = names_fn

    def createEditor(self, parent, option, index):
        ed = QLineEdit(parent)
        c = QCompleter(self.names_fn(), ed)
        c.setCaseSensitivity(Qt.CaseInsensitive)
        c.setFilterMode(Qt.MatchContains)
        ed.setCompleter(c)
        return ed


class PropertiesEditor(QWidget):
    changed = Signal()  # une propriété a été ajoutée, renommée, modifiée ou retirée

    def __init__(self, names_fn=lambda: [], category_names_fn=lambda _cat: [], parent=None):
        super().__init__(parent)
        self.names_fn = names_fn
        self.category_names_fn = category_names_fn
        self.category = ""
        self._filling = False
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        self.table = QTableWidget(0, 2)
        self.table.setObjectName("propertiesTable")
        self.table.setHorizontalHeaderLabels(["Propriété", "Valeur"])
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setColumnWidth(0, 140)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed | QAbstractItemView.SelectedClicked)
        self.table.setItemDelegateForColumn(0, _NameDelegate(self.names_fn, self.table))
        self.table.setMinimumHeight(90)
        self.table.itemChanged.connect(self._on_item)
        v.addWidget(self.table)
        row = QHBoxLayout()
        self.add_button = QPushButton("Ajouter")
        self.add_button.setIcon(icon("add"))
        self.add_button.setToolTip("Nouvelle propriété : son nom (ex. « Tension bobine »), puis sa valeur (ex. « 24 V DC »)")
        self.add_button.clicked.connect(self.add_row)
        row.addWidget(self.add_button)
        self.remove_button = QPushButton("Retirer")
        self.remove_button.setIcon(icon("delete"))
        self.remove_button.setToolTip("Retirer la propriété sélectionnée")
        self.remove_button.clicked.connect(self.remove_row)
        row.addWidget(self.remove_button)
        self.category_button = QPushButton("De la catégorie")
        self.category_button.setIcon(icon("folder"))
        self.category_button.setToolTip("Ajouter les propriétés déjà employées par les autres composants de la même catégorie "
                                        "(valeurs à renseigner)")
        self.category_button.clicked.connect(self.add_category_names)
        row.addStretch(1)
        v.addLayout(row)
        row2 = QHBoxLayout()  # seconde ligne : le panneau tient dans 320 px sans rogner les textes
        row2.addWidget(self.category_button)
        row2.addStretch(1)
        v.addLayout(row2)
        self.hint = QLabel("")
        self.hint.setObjectName("hint")
        self.hint.setWordWrap(True)
        v.addWidget(self.hint)

    # ---------------------------------------------------------------- contenu
    def set_properties(self, props: dict, category: str = "") -> None:
        self._filling = True
        try:
            self.category = category or ""
            self.table.setRowCount(0)
            for name, value in clean_properties(props).items():
                self._append(name, value)
        finally:
            self._filling = False
        self.hint.setText("")

    def properties(self) -> dict[str, str]:
        rows = []
        for r in range(self.table.rowCount()):
            name, value = self.table.item(r, 0), self.table.item(r, 1)
            rows.append((name.text() if name else "", value.text() if value else ""))
        return clean_properties(rows)

    def set_read_only(self, read_only: bool) -> None:
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers if read_only else
                                   QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed | QAbstractItemView.SelectedClicked)
        for b in (self.add_button, self.remove_button, self.category_button):
            b.setEnabled(not read_only)

    # ---------------------------------------------------------------- actions
    def _append(self, name: str, value: str) -> int:
        r = self.table.rowCount()
        self.table.insertRow(r)
        self.table.setItem(r, 0, QTableWidgetItem(name))
        self.table.setItem(r, 1, QTableWidgetItem(value))
        return r

    def add_row(self) -> None:
        self._filling = True
        try:
            r = self._append("", "")
        finally:
            self._filling = False
        self.table.setCurrentCell(r, 0)
        self.table.editItem(self.table.item(r, 0))

    def remove_row(self) -> None:
        r = self.table.currentRow()
        if r < 0:
            return
        named = bool(self.table.item(r, 0) and self.table.item(r, 0).text().strip())
        self.table.removeRow(r)
        if named:
            self.changed.emit()

    def add_category_names(self) -> list[str]:
        have = {n.lower() for n in self.properties()}
        missing = [n for n in self.category_names_fn(self.category) if n.lower() not in have]
        if not missing:
            self.hint.setText(f"Aucune autre propriété employée dans la catégorie « {self.category or '—'} ».")
            return []
        self._filling = True
        try:
            for name in missing:
                self._append(name, "")
        finally:
            self._filling = False
        self.hint.setText(f"{len(missing)} propriété(s) de la catégorie ajoutée(s) : renseignez leurs valeurs.")
        self.changed.emit()
        return missing

    def _on_item(self, item) -> None:
        if self._filling:
            return
        r = item.row()
        name = self.table.item(r, 0)
        if name is None or not name.text().strip():
            return  # propriété sans nom : rien à enregistrer tant qu'elle n'est pas nommée
        self.changed.emit()
