"""Fenêtre d'export unifiée : STEP/IGES/BREP, 3MF, STL, GLB, BOM, Pack & Go, par pièces et sous-pièces cochées.

Les sorties à plat (SVG, DXF, PNG) ont leur propre fenêtre interactive : :mod:`src.ui.export2d_dialog`. L'écriture se fait dans
le processus de calcul (:mod:`src.core.worker`), avec progression et annulation.
"""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..core import bodies as bd
from ..core import crashlog
from ..core import exporters as X
from ..core.exporters.mesh_export import safe_filename
from ..core.exporters.subset import Keep
from ..core.project import SASMZ_EXT
from ..core.tasks import document_state
from .background import Job
from .export_tree import ExportTree, keep_label
from .icons import icon
from .numeric import NumberSpin

FORMATS = [
    ("step", "STEP AP214 — assemblage hiérarchisé", "export", "STEP (*.step *.stp)", ".step"),
    ("iges", "IGES — pièces", "export", "IGES (*.iges *.igs)", ".iges"),
    ("brep", "BREP OpenCASCADE — pièces", "export", "BREP (*.brep)", ".brep"),
    ("svg", "SVG 1:1 mm (Microsoft Visio)", "ruler", "SVG (*.svg)", ".svg"),
    ("dxf", "DXF R2000 (CNC / découpe laser)", "ruler", "DXF (*.dxf)", ".dxf"),
    ("3mf", "3MF — impression 3D (couleurs, mm)", "pack", "3MF (*.3mf)", ".3mf"),
    ("stl", "STL binaire — global ou par pièce", "pack", "STL (*.stl)", ".stl"),
    ("glb", "glTF binaire GLB — visionneuse 3D", "view_iso", "GLB (*.glb)", ".glb"),
    ("png", "PNG haute résolution (HD à 4K)", "png", "PNG (*.png)", ".png"),
    ("bom", "Nomenclature BOM (CSV)", "bom", "CSV (*.csv)", ".csv"),
    ("pack", "Pack & Go — archive autonome .sasmz", "pack", "Projet autonome (*.sasmz)", SASMZ_EXT),
]
FORMATS_2D = ("svg", "dxf", "png")
WHOLE_PROJECT = ("bom", "pack")


class ExportDialog(QDialog):
    export2dRequested = Signal(object, str)  # pièces et sous-pièces cochées, format

    def __init__(self, controller, viewport, parent=None, preset: str | None = None, ids: list[str] | None = None, keep: Keep | None = None):
        super().__init__(parent)
        self.ctl = controller
        self.viewport = viewport
        self._job: Job | None = None
        self.setWindowTitle("Exporter")
        self.setWindowIcon(icon("export"))
        self.resize(1120, 680)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self.update_preview)
        lay = QHBoxLayout(self)
        self.list = QListWidget()
        self.list.setFixedWidth(270)
        for code, label, ic, _flt, _ext in FORMATS:
            it = QListWidgetItem(icon(ic), label)
            it.setData(Qt.UserRole, code)
            self.list.addItem(it)
        lay.addWidget(self.list)
        lay.addWidget(self._middle())
        lay.addLayout(self._right_side(), 1)
        if keep is not None:
            self.parts.set_keep(keep)
        else:
            self.parts.check(ids or (list(controller.selection) if preset in ("iges", "brep") else None) or None)
        self.list.currentRowChanged.connect(self._on_format)
        codes = [f[0] for f in FORMATS]
        self.list.setCurrentRow(codes.index(preset) if preset in codes else 0)

    # ---------------------------------------------------------------- construction
    def _middle(self) -> QWidget:
        mid = QVBoxLayout()
        mid.setContentsMargins(0, 0, 0, 0)
        self.parts_box = QGroupBox("Pièces et sous-pièces à exporter")
        v = QVBoxLayout(self.parts_box)
        self.parts = ExportTree(self.ctl)
        self.parts.changed.connect(lambda: self._timer.start())
        v.addWidget(self.parts)
        mid.addWidget(self.parts_box, 1)
        self.options = QStackedWidget()
        self.options.setSizePolicy(self.options.sizePolicy().Policy.Preferred, self.options.sizePolicy().Policy.Maximum)
        self.pages: dict[str, QWidget] = {}
        for code, *_rest in FORMATS:
            page = self._options_for(code)
            self.pages[code] = page
            self.options.addWidget(page)
        mid.addWidget(self.options)
        row = QHBoxLayout()
        row.addStretch(1)
        close = QPushButton("Fermer")
        close.setAutoDefault(False)
        close.clicked.connect(self.reject)
        self.go = QPushButton("Exporter…")
        self.go.setObjectName("primary")
        self.go.setIcon(icon("export", "#ffffff"))
        self.go.clicked.connect(self.export)
        row.addWidget(close)
        row.addWidget(self.go)
        mid.addLayout(row)
        w = QWidget()
        w.setLayout(mid)
        w.setFixedWidth(350)
        return w

    def _right_side(self) -> QVBoxLayout:
        right = QVBoxLayout()
        right.addWidget(QLabel("<b>Aperçu</b>"))
        self.preview_stack = QStackedWidget()
        self.text = QTextEdit()
        self.text.setReadOnly(True)
        self.table = QTableWidget()
        for w in (self.text, self.table):
            self.preview_stack.addWidget(w)
        right.addWidget(self.preview_stack, 1)
        row = QHBoxLayout()
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.cancel_button = QPushButton("Annuler")
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.clicked.connect(lambda: self.cancel())
        row.addWidget(self.progress, 1)
        row.addWidget(self.cancel_button)
        right.addLayout(row)
        self.progress.hide()
        self.cancel_button.hide()
        self.info = QLabel()
        self.info.setObjectName("hint")
        self.info.setWordWrap(True)
        right.addWidget(self.info)
        return right

    def _options_for(self, code: str) -> QWidget:
        w = QGroupBox("Options")
        f = QFormLayout(w)
        opts: dict = {}
        if code == "step":
            c = QComboBox()
            c.addItem("AP214 (couleurs, noms, assemblage)", "AP214")
            c.addItem("AP203", "AP203")
            c.addItem("AP242", "AP242")
            opts["schema"] = c
            f.addRow("Protocole", c)
            f.addRow(QLabel("Chaque pièce et sous-assemblage reste distinct\n(FreeCAD, SolidWorks, Fusion 360, Inventor…)."))
        elif code in ("iges", "brep"):
            c = QComboBox()
            c.addItem("Coordonnées de l'assemblage", "world")
            c.addItem("Repère local de la pièce", "local")
            opts["coords"] = c
            f.addRow("Repère", c)
        elif code in FORMATS_2D:
            f.addRow(QLabel("Orientation, tracé, résolution et fond se règlent\ndans la fenêtre Export 2D, avec aperçu."))
        elif code in ("stl", "3mf"):
            s = NumberSpin()
            s.setRange(0.005, 2.0)
            s.setDecimals(3)
            s.setSuffix(" mm")
            s.setValue(self.ctl.settings.fabrication.stl_deflection)
            opts["deflection"] = s
            f.addRow("Flèche de maillage", s)
            if code == "stl":
                p = QCheckBox("Un fichier .stl par pièce (export par lot)")
                opts["per_part"] = p
                f.addRow(p)
        elif code == "bom":
            dl = QComboBox()
            dl.addItem("Point-virgule ( ; )", ";")
            dl.addItem("Virgule ( , )", ",")
            dl.addItem("Tabulation", "\t")
            dl.setCurrentIndex(max(0, dl.findData(self.ctl.settings.fabrication.bom_delimiter)))
            opts["delim"] = dl
            f.addRow("Séparateur", dl)
        elif code == "pack":
            f.addRow(QLabel("Archive ZIP autonome : projet .sasm + copie des\ncomposants .scmp référencés."))
        w.opts = opts
        return w

    def _on_format(self, row: int) -> None:
        code = FORMATS[row][0]
        self.options.setCurrentWidget(self.pages[code])
        self.go.setText("Ouvrir l'export 2D…" if code in FORMATS_2D else "Exporter…")
        self.parts_box.setEnabled(code not in WHOLE_PROJECT)
        self.parts_box.setTitle("Tout le projet" if code in WHOLE_PROJECT else "Pièces et sous-pièces à exporter")
        self._timer.start()

    @property
    def code(self) -> str:
        return FORMATS[self.list.currentRow()][0]

    def opt(self, name: str):
        return self.pages[self.code].opts.get(name)

    # ---------------------------------------------------------------- aperçu
    def update_preview(self) -> None:
        self._timer.stop()
        code = self.code
        if self._job is None:
            self.info.setText("")
        try:
            if code == "bom":
                self._preview_bom()
            else:
                self.text.setPlainText("\n".join(self._content_lines(code)))
                self.preview_stack.setCurrentWidget(self.text)
        except Exception as exc:
            crashlog.log_exception("Aperçu d'export", exc, notify=False)
            self.text.setPlainText(f"Aperçu indisponible : {exc}")
            self.preview_stack.setCurrentWidget(self.text)
        self._update_go()

    def _update_go(self) -> None:
        self.go.setEnabled(self._job is None and (self.code in WHOLE_PROJECT or bool(self.parts.keep())))

    def _preview_bom(self) -> None:
        rows = X.bom_rows(self.ctl.document)
        cols = ["Qté", "Désignation", "Référence", "Fabricant", "Fournisseur", "Réf. fournisseur", "Matière", "Source"]
        self.table.clear()
        self.table.setColumnCount(len(cols))
        self.table.setHorizontalHeaderLabels(cols)
        self.table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            for j, v in enumerate([r.quantity, r.designation, r.reference, r.manufacturer, r.supplier, r.supplier_ref, r.material, r.source]):
                self.table.setItem(i, j, QTableWidgetItem(str(v)))
        self.table.resizeColumnsToContents()
        self.preview_stack.setCurrentWidget(self.table)
        self.info.setText(f"{len(rows)} ligne(s), {sum(r.quantity for r in rows)} article(s)")

    def _content_lines(self, code: str) -> list[str]:
        doc = self.ctl.document
        if code == "pack":
            from ..core.project import used_component_ids

            return [f"{sum(1 for _ in doc.assembly.parts())} pièce(s), {len(used_component_ids(doc.assembly))} composant(s) de bibliothèque embarqué(s)."]
        keep = self.parts.keep()
        if not keep:
            return ["Cochez au moins une pièce à exporter."]
        lines = [f"{len(keep)} pièce(s) exportée(s) :"]
        for pid, wanted in list(keep.items())[:40]:
            p = doc.assembly.part(pid)
            lines.append(f"  • {p.name}  —  {doc.provider.info(p).source_label}{'  (usinée)' if p.ops else ''}")
            if wanted is not None:
                bodies = doc.provider.bodies(p)
                names = [b.name for b in bodies if b.id in wanted]
                lines.append(f"      {len(names)} sous-pièce(s) sur {len(bd.leaves(bodies))} : {', '.join(names[:8])}{'…' if len(names) > 8 else ''}")
        if len(keep) > 40:
            lines.append(f"  … et {len(keep) - 40} autre(s)")
        if code == "step":
            groups = sum(1 for n in doc.assembly.nodes.values() if n.is_group)
            lines.append(f"\nArborescence XCAF : {groups} sous-assemblage(s), noms et couleurs par face conservés.")
        return lines

    # ---------------------------------------------------------------- export
    def _default_dir(self) -> str:
        s = self.ctl.settings
        if s.exports_dir and os.path.isdir(s.exports_dir):
            return s.exports_dir
        if self.ctl.document.path:
            return str(self.ctl.document.path.parent)
        return str(Path.home())

    def _ask_path(self, per_part: bool) -> Path | None:
        code, _label, _ic, flt, ext = FORMATS[self.list.currentRow()]
        if per_part:
            target = QFileDialog.getExistingDirectory(self, "Dossier de destination (un STL par pièce)", self._default_dir())
        else:
            doc = self.ctl.document
            base = keep_label(doc, {} if code in WHOLE_PROJECT else self.parts.keep())
            target, _f = QFileDialog.getSaveFileName(self, "Exporter", str(Path(self._default_dir()) / f"{safe_filename(base)}{ext}"), flt)
        return Path(target) if target else None

    def export(self, _checked: bool = False, path: Path | str | None = None) -> None:
        code, _label, _ic, _flt, ext = FORMATS[self.list.currentRow()]
        if self._job is not None:
            return
        if code in FORMATS_2D:
            keep = self.parts.keep()
            self.accept()
            self.export2dRequested.emit(keep, code)
            return
        per_part = code == "stl" and self.opt("per_part").isChecked()
        path = self._ask_path(per_part) if path is None else Path(path)
        if path is None:
            return
        if not per_part and path.suffix.lower() not in (ext, *{"step": (".stp",), "iges": (".igs",)}.get(code, ())):
            path = path.with_name(path.name + ext)
        if code in WHOLE_PROJECT:
            self._write_whole(code, path)
            return
        payload = {"state": document_state(self.ctl.document, self.parts.keep()), "path": str(path), "format": code, "per_part": per_part}
        for name, read in (("schema", "currentData"), ("coords", "currentData"), ("deflection", "value")):
            if self.opt(name) is not None:
                payload[name] = getattr(self.opt(name), read)()
        job = self._job = Job(self.ctl.worker, "export", payload, self)
        job.progressed.connect(self._on_progress)
        job.succeeded.connect(lambda written: self._done(Path(written)))
        job.failed.connect(lambda message: self._fail(path, message))
        job.stopped.connect(lambda: self.info.setText("Export annulé : aucun fichier n'a été écrit." if not per_part else "Export annulé."))
        job.finished.connect(lambda: self._on_job_end(job))
        self.info.setText("")
        self._on_progress(0.0, "Préparation")
        self.progress.show()
        self.cancel_button.show()
        self._update_go()
        job.start()

    def _write_whole(self, code: str, path: Path) -> None:
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            if code == "bom":
                X.export_bom_csv(self.ctl.document, path, self.opt("delim").currentData())
            elif not self.ctl.pack_and_go(path):
                return
        except Exception as exc:
            crashlog.log_exception("Export", exc, notify=False)
            self._fail(path, crashlog.summary(exc))
            return
        finally:
            QApplication.restoreOverrideCursor()
        self._done(path)

    def _on_progress(self, fraction: float, text: str) -> None:
        self.progress.setValue(int(1000 * fraction))
        self.progress.setFormat(f"{text} — %p %")

    def _done(self, path: Path) -> None:
        self.ctl.status(f"Export terminé : {path}", 8000)
        self.info.setText(f"✔ Exporté : {path}")

    def _fail(self, path: Path, message: str) -> None:
        self.info.setText(f"⚠ {path.name} n'a pas pu être exporté : {message}")

    def _on_job_end(self, job: Job) -> None:
        if job is self._job:
            self._job = None
            job.deleteLater()
            self.progress.hide()
            self.cancel_button.hide()
            self._update_go()

    def cancel(self) -> None:
        if self._job is not None:
            self._job.cancel()

    def done(self, result: int) -> None:
        """Fermeture par n'importe quel chemin : l'export en cours s'arrête, et son fil se termine avant la fenêtre."""
        self.cancel()
        if self._job is not None:
            self._job.wait(10_000)
        super().done(result)
