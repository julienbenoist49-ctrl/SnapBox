"""Dialogues d'implantation (v0.8) : « Équiper la platine » (rails DIN + goulottes) et « Implanter une liste »
(nomenclature collée -> modules clipsés sur les rails). Toute la logique est dans ``src/core/layout_tools.py``."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from ..core import crashlog
from ..core import layout_tools as lt
from ..core.fasteners import WIRE_DUCT_SIZES, din_rail_types
from .dialogs import _spin
from .icons import icon

OK_COLOR = QColor("#12603c")
BAD_COLOR = QColor("#97241f")


def _mm(v: float) -> str:
    return f"{v:.0f} mm"


# ====================================================================== gabarit de platine
class EquipPanelDialog(QDialog):
    """Rangées de rails DIN et goulottes posées d'un coup sur une platine ; résumé en direct, sans géométrie."""

    def __init__(self, controller, plate_id: str, parent=None):
        super().__init__(parent)
        self.ctl = controller
        self.plate_id = plate_id
        self.setWindowTitle("Équiper la platine")
        self.setWindowIcon(icon("panel_layout"))
        lay = QVBoxLayout(self)
        name = controller.document.assembly.node(plate_id).name
        head = QLabel(f"<b>{name}</b> : goulottes en haut, en bas, entre les rangées et sur les côtés ; "
                      "un rail DIN centré dans chaque bande. Tout reste coté aux bords et modifiable.")
        head.setWordWrap(True)
        lay.addWidget(head)
        f = QFormLayout()
        self.rows = QSpinBox()
        self.rows.setRange(1, 12)
        self.rows.setValue(3)
        self.duct = QComboBox()
        for dw, dh in WIRE_DUCT_SIZES:
            self.duct.addItem(f"{dw} × {dh} mm", (dw, dh))
        self.duct.setCurrentIndex(WIRE_DUCT_SIZES.index((40, 60)))  # findData ne retrouve pas un tuple
        self.margin = _spin(10.0, 0.0, 200.0, 1)
        self.sides = QCheckBox("Goulottes verticales sur les côtés")
        self.sides.setChecked(True)
        self.cover = QCheckBox("Goulottes à couvercle")
        self.cover.setChecked(True)
        self.profile = QComboBox()
        for code, label in din_rail_types().items():
            self.profile.addItem(label, code)
        f.addRow("Rangées de rails", self.rows)
        f.addRow("Goulotte", self.duct)
        f.addRow("Marge aux bords", self.margin)
        f.addRow("", self.sides)
        f.addRow("", self.cover)
        f.addRow("Rail DIN", self.profile)
        lay.addLayout(f)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Ok).setText("Équiper")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        lay.addWidget(self.buttons)
        for sig in (self.rows.valueChanged, self.duct.currentIndexChanged, self.margin.valueChanged, self.sides.toggled):
            sig.connect(lambda *_: self._update())
        self._update()

    def options(self) -> dict:
        dw, dh = self.duct.currentData()
        return {"rows": self.rows.value(), "duct": (float(dw), float(dh)), "margin": self.margin.value(),
                "side_ducts": self.sides.isChecked(), "profile": self.profile.currentData(), "cover": self.cover.isChecked()}

    @crashlog.guarded("Équiper la platine : résumé")
    def _update(self) -> None:
        o = self.options()
        ok = self.buttons.button(QDialogButtonBox.Ok)
        try:
            _g, u0, u1, band = lt.equip_dims(self.ctl.document, self.plate_id, o["rows"], o["duct"][0], o["margin"], o["side_ducts"])
        except lt.LayoutError as exc:
            self.summary.setText(f"<span style='color:{BAD_COLOR.name()}'>{exc}</span>")
            ok.setEnabled(False)
            return
        n = o["rows"] + 1 + (2 if o["side_ducts"] else 0)
        self.summary.setText(f"{o['rows']} rail(s) de {_mm(u1 - u0)}, {n} goulotte(s), bande libre de {_mm(band)} "
                             f"par rangée (modules jusqu'à {_mm(band)} de haut).")
        ok.setEnabled(True)


# ====================================================================== nomenclature -> rails
class ImplantListDialog(QDialog):
    """Liste collée depuis Excel ou un CSV : aperçu ligne par ligne (composant trouvé, rail, place), puis pose."""

    COLS = ("Ligne", "Repère", "Référence", "Qté", "Composant", "Pose")

    def __init__(self, controller, selected_rails: list[str], parent=None):
        super().__init__(parent)
        self.ctl = controller
        self.selected_rails = list(selected_rails)
        self.items: list[dict] = []
        self.skipped: list[str] = []
        self.setWindowTitle("Implanter une liste sur les rails DIN")
        self.setWindowIcon(icon("bom_layout"))
        self.resize(820, 560)
        lay = QVBoxLayout(self)
        hint = QLabel("Collez la liste (copier depuis Excel, ou CSV « ; ») : <b>Référence</b>, <b>Qté</b>, <b>Repère</b> "
                      "(« K1, K2 » : un par exemplaire). Les références sont cherchées dans la bibliothèque, signes et "
                      "espaces ignorés ; les modules sont clipsés dans l'ordre, bord à bord, de gauche à droite.")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        top = QHBoxLayout()
        self.text = QPlainTextEdit()
        self.text.setPlaceholderText("Repère\tRéférence\tQté\nK1, K2\t48.52.7.024.0050SPA\t2\nF1\tS201-C10\t1")
        self.text.setMaximumHeight(150)
        top.addWidget(self.text, 1)
        side = QVBoxLayout()
        load = QPushButton(icon("open"), "Importer un CSV…")
        load.clicked.connect(self._load)
        side.addWidget(load)
        self.on_selected = QRadioButton(f"Rails sélectionnés ({len(self.selected_rails)})")
        self.on_all = QRadioButton("Tous les rails, de haut en bas")
        (self.on_selected if self.selected_rails else self.on_all).setChecked(True)
        self.on_selected.setEnabled(bool(self.selected_rails))
        side.addWidget(self.on_selected)
        side.addWidget(self.on_all)
        mf = QFormLayout()
        self.margin = _spin(10.0, 0.0, 200.0, 1)
        self.margin.setToolTip("Place laissée à chaque bout du rail pour les butées")
        mf.addRow("Marge aux bouts", self.margin)
        side.addLayout(mf)
        side.addStretch(1)
        top.addLayout(side)
        lay.addLayout(top)
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        h = self.table.horizontalHeader()
        for c in range(len(self.COLS)):
            h.setSectionResizeMode(c, QHeaderView.Stretch if c == 4 else QHeaderView.ResizeToContents)
        lay.addWidget(self.table, 1)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Ok).setText("Implanter")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        lay.addWidget(self.buttons)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._update)
        self.text.textChanged.connect(self._timer.start)
        self.margin.valueChanged.connect(lambda *_: self._timer.start())
        self.on_all.toggled.connect(lambda *_: self._timer.start())
        self._update()

    def accept(self) -> None:
        if self._timer.isActive():  # frappe encore en attente d'aperçu : la pose suit le texte affiché
            self._timer.stop()
            self._update()
        if self.items:
            super().accept()

    @crashlog.guarded("Implanter une liste : fichier")
    def _load(self) -> None:
        path, _f = QFileDialog.getOpenFileName(self, "Importer une nomenclature", "", "Liste (*.csv *.txt *.tsv);;Tous (*)")
        if not path:
            return
        raw = Path(path).read_bytes()
        for enc in ("utf-8-sig", "cp1252", "latin-1"):
            try:
                self.text.setPlainText(raw.decode(enc))
                return
            except UnicodeDecodeError:
                continue

    def _rails(self) -> list[lt.RailSlot]:
        ids = self.selected_rails if self.on_selected.isChecked() and self.selected_rails else None
        return lt.find_rails(self.ctl.document, ids)

    @crashlog.guarded("Implanter une liste : aperçu")
    def _update(self) -> None:
        doc = self.ctl.document
        ok = self.buttons.button(QDialogButtonBox.Ok)
        lines = lt.parse_bom(self.text.toPlainText())
        lib = doc.library
        defs = [e.definition for e in lib.entries()] if lib is not None else []
        matches = lt.match_lines(lines, defs)
        report: dict[int, str] = {}
        self.items, self.skipped = [], []
        rails = self._rails()
        error = ""
        if lines:
            try:
                self.items, self.skipped = lt.implant_items(doc, matches, rails, doc.settings.assembly.slide_gap,
                                                            self.margin.value(), report)
            except lt.LayoutError as exc:
                error = str(exc)
        placed: dict[int, list[int]] = {}
        for it in self.items:
            placed.setdefault(it["row"], []).append(it["rail"])
        self.table.setRowCount(len(matches))
        for r, (line, uid) in enumerate(matches):
            d = lib.definition(uid) if (uid and lib is not None) else None
            on = placed.get(line.row, [])
            if error:
                state, good = "—", False
            elif len(on) == line.quantity:
                rs = sorted({k + 1 for k in on})
                state, good = "rail " + ", ".join(map(str, rs)), True
            else:
                why = report.get(line.row, "")
                state = f"{len(on)}/{line.quantity} posés — {why}" if on else (why or "non posé")
                good = False
            cells = (str(line.row), line.tag, line.reference, str(line.quantity), d.name if d else "introuvable", state)
            for c, text in enumerate(cells):
                cell = QTableWidgetItem(text)
                if c in (4, 5):
                    cell.setForeground(OK_COLOR if good else BAD_COLOR)
                if c == 3:
                    cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(r, c, cell)
        if error:
            self.summary.setText(f"<span style='color:{BAD_COLOR.name()}'>{error}</span>")
        elif not lines:
            self.summary.setText(f"{len(rails)} rail(s) DIN disponible(s). Collez une liste pour voir l'implantation.")
        else:
            used = sum(it.get("width", 0.0) for it in self.items)
            free = sum(lt.rail_room(doc, r, self.margin.value())[1] for r in rails)  # après pose simulée
            text = (f"{len(self.items)} module(s) à poser sur {len(rails)} rail(s) ({_mm(used)}), "
                    f"place restante {_mm(free)}.")
            if self.skipped:
                text += f" <span style='color:{BAD_COLOR.name()}'>{len(self.skipped)} ligne(s) non posée(s).</span>"
            self.summary.setText(text)
        ok.setEnabled(bool(self.items))
