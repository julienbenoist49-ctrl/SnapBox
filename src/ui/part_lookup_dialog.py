"""Fenêtres « Récupérer métadonnées » et « Vérifier obsolescence / disponibilité ».

1. La référence est cherchée **dans le navigateur de l'utilisateur** (Google, Octopart, distributeurs, site personnel des
   Paramètres, page produit du composant) : SnapBox n'accède pas lui-même à internet, ni API ni clé.
2. L'utilisateur note ce qu'il a lu (copier-coller) ; *Enregistrer* émet ``saved(définition)`` que l'appelant écrit
   (bibliothèque) ou reporte dans ses champs (éditeur de composant). Une vérification est datée (« Vérifié le »).

Logique sans Qt : :mod:`src.core.part_lookup`.
"""
from __future__ import annotations

from PySide6.QtCore import QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from ..core import part_lookup as pl
from .icons import icon

TITLES = {"metadata": "Récupérer métadonnées", "status": "Vérifier obsolescence / disponibilité"}
PRODUCT_PAGE = "Page produit"


def open_url(url: str) -> bool:
    """Navigateur par défaut du poste (remplacé dans les tests)."""
    return QDesktopServices.openUrl(QUrl(url))


class PartLookupDialog(QDialog):
    saved = Signal(object)  # ComponentDefinition modifiée

    def __init__(self, definition, custom_search: str = "", mode: str = "metadata", read_only: bool = False,
                 save_text: str = "Enregistrer", parent=None):
        super().__init__(parent)
        self.mode = mode if mode in TITLES else "metadata"
        self.d = definition.copy()
        self.opened: list[str] = []  # adresses ouvertes dans le navigateur
        self.setWindowTitle(f"{TITLES[self.mode]} — {definition.name}")
        self.setWindowIcon(icon("search" if self.mode == "metadata" else "warning"))
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        # 1. recherche dans le navigateur
        g = QGroupBox("1. Chercher la référence dans votre navigateur")
        gv = QVBoxLayout(g)
        row = QHBoxLayout()
        row.addWidget(QLabel("Référence"))
        self.ref = QLineEdit(pl.lookup_term(self.d))
        self.ref.setToolTip("Référence fabricant de préférence ; modifiable avant de lancer la recherche")
        row.addWidget(self.ref, 1)
        gv.addLayout(row)
        grid = QGridLayout()
        self.site_buttons: dict[str, QPushButton] = {}
        sites = pl.sites(custom_search)
        if self.d.url.lower().startswith(("http://", "https://")):
            sites.append((PRODUCT_PAGE, self.d.url))
        for i, (name, template) in enumerate(sites):
            b = QPushButton(name)
            b.setIcon(icon("link" if name == PRODUCT_PAGE else "search"))
            b.setToolTip(self.d.url if name == PRODUCT_PAGE else template.replace("{ref}", "<référence>"))
            b.clicked.connect(lambda _c=False, t=template, n=name: self.search(t, n))
            grid.addWidget(b, i // 4, i % 4)
            self.site_buttons[name] = b
        gv.addLayout(grid)
        hint = QLabel("La page s'ouvre dans votre navigateur : SnapBox n'accède pas lui-même à internet (ni API, ni clé). "
                      "Site personnel : Paramètres généraux ▸ Bibliothèque.")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        gv.addWidget(hint)
        lay.addWidget(g)
        # 2. relevé
        g2 = QGroupBox("2. Noter ce que vous avez lu (copier-coller)")
        f = QFormLayout(g2)
        self.fields: dict[str, object] = {}
        for key, label in (pl.METADATA_FIELDS if self.mode == "metadata" else pl.STATUS_FIELDS):
            cur = pl.current_value(self.d, key)
            if key == "description":
                w = QPlainTextEdit(cur)
                w.setMaximumHeight(72)
            elif key == "prop:" + pl.PROP_LIFECYCLE:
                w = QComboBox()  # liste modifiable : un statut inhabituel s'écrit tel quel
                w.setEditable(True)
                w.addItems([""] + list(pl.LIFECYCLE_CHOICES))
                w.setCurrentText(cur)
            else:
                w = QLineEdit(cur)
                if key == "prop:" + pl.PROP_AVAILABILITY:
                    w.setPlaceholderText("ex. En stock, 12 semaines, plus fabriqué")
                elif key == "prop:" + pl.PROP_REPLACEMENT:
                    w.setPlaceholderText("référence de remplacement conseillée, s'il y en a une")
            self.fields[key] = w
            f.addRow(label, w)
        if self.mode == "status":
            last = pl.prop_value(self.d, pl.PROP_CHECKED) or "jamais"
            self.checked_label = QLabel(f"Dernière vérification : {last}. La date du jour ({pl.today_iso()}) sera notée, "
                                        "même si rien n'a changé.")
            self.checked_label.setWordWrap(True)
            f.addRow(pl.PROP_CHECKED, self.checked_label)
        lay.addWidget(g2)
        # bas de fenêtre
        self.state = QLabel("Les valeurs deviennent des propriétés du composant : colonnes et filtres de la vue Liste.")
        self.state.setObjectName("hint")
        self.state.setWordWrap(True)
        lay.addWidget(self.state)
        row = QHBoxLayout()
        row.addStretch(1)
        close = QPushButton("Fermer")
        close.clicked.connect(self.reject)
        self.save_button = QPushButton(save_text)
        self.save_button.setObjectName("primary")
        self.save_button.setIcon(icon("check", "#ffffff"))
        self.save_button.clicked.connect(self.save)
        row.addWidget(close)
        row.addWidget(self.save_button)
        lay.addLayout(row)
        if read_only:
            self.save_button.setEnabled(False)
            self.state.setText("Lecture seule : la recherche reste possible, l'enregistrement non (bibliothèque protégée ou "
                               "composant d'un Pack & Go).")

    # ---------------------------------------------------------------- actions
    def search(self, template: str, name: str) -> None:
        if name == PRODUCT_PAGE:
            url = self.d.url
        else:
            ref = " ".join(self.ref.text().split())
            if not ref:
                self.state.setText("Saisissez d'abord une référence.")
                return
            url = pl.search_url(template, ref)
        self.opened.append(url)
        if open_url(url):
            self.state.setText(f"Recherche ouverte sur {name} dans votre navigateur. Notez ce que vous lisez, puis "
                               f"« {self.save_button.text()} ».")
        else:
            QGuiApplication.clipboard().setText(url)
            self.state.setText("Navigateur introuvable : l'adresse est copiée dans le presse-papiers.")

    def values(self) -> dict[str, str]:
        out = {}
        for key, w in self.fields.items():
            if isinstance(w, QPlainTextEdit):
                out[key] = w.toPlainText()
            elif isinstance(w, QComboBox):
                out[key] = w.currentText()
            else:
                out[key] = w.text()
        return out

    def result_definition(self):
        stamp = pl.today_iso() if self.mode == "status" else None
        return pl.apply_notes(self.d, self.values(), stamp)

    def save(self) -> None:
        if not self.save_button.isEnabled():
            return
        new = self.result_definition()
        changed = (new.properties != self.d.properties
                   or any(getattr(new, k) != getattr(self.d, k) for k in ("manufacturer", "description", "url")))
        if changed:
            self.saved.emit(new)
        self.accept()
