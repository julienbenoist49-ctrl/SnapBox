"""Fenêtre d'export unifiée avec aperçu : STEP/IGES/BREP, SVG, DXF, 3MF, STL, GLB, PNG, BOM, Pack & Go."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from PySide6.QtCore import QByteArray, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QPixmap
from PySide6.QtSvgWidgets import QSvgWidget
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QRadioButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..core import exporters as X
from ..core import geometry as geo
from ..core import transform as tf
from ..core.exporters.projection import project_shapes, add_axes, add_dimensions
from ..core.project import SASMZ_EXT
from ..render.camera import camera_frame
from .icons import icon

FORMATS = [
    ("step", "STEP AP214 — assemblage hiérarchisé", "export", "STEP (*.step *.stp)", ".step"),
    ("iges", "IGES — pièces", "export", "IGES (*.iges *.igs)", ".iges"),
    ("brep", "BREP OpenCASCADE — pièces", "export", "BREP (*.brep)", ".brep"),
    ("svg", "SVG 1:1 mm (Microsoft Visio)", "ruler", "SVG (*.svg)", ".svg"),
    ("dxf", "DXF R2000 (CNC / découpe laser)", "ruler", "DXF (*.dxf)", ".dxf"),
    ("3mf", "3MF — impression 3D (couleurs, mm)", "pack", "3MF (*.3mf)", ".3mf"),
    ("stl", "STL binaire — global ou par pièce", "pack", "STL (*.stl)", ".stl"),
    ("glb", "glTF binaire GLB — visionneuse 3D", "view_iso", "GLB (*.glb)", ".glb"),
    ("png", "PNG haute résolution (Full HD / 4K)", "png", "PNG (*.png)", ".png"),
    ("bom", "Nomenclature BOM (CSV)", "bom", "CSV (*.csv)", ".csv"),
    ("pack", "Pack & Go — archive autonome .sasmz", "pack", "Projet autonome (*.sasmz)", SASMZ_EXT),
]
VIEW_CHOICES = [("front", "Face avant"), ("back", "Face arrière"), ("top", "Dessus"), ("bottom", "Dessous"), ("left", "Gauche"),
                ("right", "Droite"), ("iso", "Isométrique"), ("camera", "Vue caméra actuelle"), ("face", "Face sélectionnée (plan d'usinage)")]


class ExportDialog(QDialog):
    def __init__(self, controller, viewport, parent=None, preset: str | None = None, ids: list[str] | None = None):
        super().__init__(parent)
        self.ctl = controller
        self.viewport = viewport
        self.forced_ids = ids
        self.setWindowTitle("Exporter")
        self.setWindowIcon(icon("export"))
        self.resize(1080, 640)
        lay = QHBoxLayout(self)
        self.list = QListWidget()
        self.list.setFixedWidth(270)
        for code, label, ic, _flt, _ext in FORMATS:
            it = QListWidgetItem(icon(ic), label)
            it.setData(Qt.UserRole, code)
            self.list.addItem(it)
        lay.addWidget(self.list)
        mid = QVBoxLayout()
        g = QGroupBox("Contenu")
        f = QFormLayout(g)
        self.scope_all = QRadioButton("Tout le projet (pièces visibles)")
        self.scope_sel = QRadioButton("Sélection courante")
        has_sel = bool(ids or controller.selection)
        self.scope_sel.setEnabled(has_sel)
        (self.scope_sel if (ids or (has_sel and preset in ("iges", "brep"))) else self.scope_all).setChecked(True)
        f.addRow(self.scope_all)
        f.addRow(self.scope_sel)
        mid.addWidget(g)
        self.options = QStackedWidget()
        self.pages: dict[str, QWidget] = {}
        for code, *_rest in FORMATS:
            page = self._options_for(code)
            self.pages[code] = page
            self.options.addWidget(page)
        mid.addWidget(self.options)
        mid.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        close = QPushButton("Fermer")
        close.clicked.connect(self.reject)
        self.go = QPushButton("Exporter…")
        self.go.setObjectName("primary")
        self.go.setIcon(icon("export", "#ffffff"))
        self.go.clicked.connect(self.export)
        row.addWidget(close)
        row.addWidget(self.go)
        mid.addLayout(row)
        midw = QWidget()
        midw.setLayout(mid)
        midw.setFixedWidth(330)
        lay.addWidget(midw)
        right = QVBoxLayout()
        right.addWidget(QLabel("<b>Aperçu</b>"))
        self.preview_stack = QStackedWidget()
        self.svg = QSvgWidget()
        self.svg.setStyleSheet("background:white;")
        self.image = QLabel()
        self.image.setAlignment(Qt.AlignCenter)
        self.image.setStyleSheet("background:white;border:1px solid #d9dee6;")
        self.text = QTextEdit()
        self.text.setReadOnly(True)
        self.table = QTableWidget()
        for w in (self.svg, self.image, self.text, self.table):
            self.preview_stack.addWidget(w)
        right.addWidget(self.preview_stack, 1)
        self.info = QLabel()
        self.info.setObjectName("hint")
        right.addWidget(self.info)
        lay.addLayout(right, 1)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self.update_preview)
        self.list.currentRowChanged.connect(self._on_format)
        self.scope_all.toggled.connect(lambda _v: self._timer.start())
        codes = [f[0] for f in FORMATS]
        self.list.setCurrentRow(codes.index(preset) if preset in codes else 0)

    # ---------------------------------------------------------------- options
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
        elif code in ("svg", "dxf"):
            v = QComboBox()
            for k, label in VIEW_CHOICES:
                v.addItem(label, k)
            opts["view"] = v
            f.addRow("Vue", v)
            h = QCheckBox("Arêtes cachées en pointillés")
            h.setChecked(code == "svg")
            a = QCheckBox("Croix d'axes sur les perçages")
            a.setChecked(True)
            d = QCheckBox("Cotations automatiques")
            d.setChecked(code == "svg")
            for k, cb in (("hidden", h), ("axes", a), ("dims", d)):
                opts[k] = cb
                f.addRow(cb)
            f.addRow(QLabel("Échelle 1:1 — unités en millimètres." + ("\nCalques CONTOURS / PERCAGES / AXES." if code == "dxf" else
                                                                       "\nGroupes contours / percages / axes / aretes_cachees.")))
        elif code in ("stl", "3mf"):
            s = QDoubleSpinBox()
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
        elif code == "png":
            r = QComboBox()
            r.addItem("Full HD (1920 × 1080)", (1920, 1080))
            r.addItem("4K (3840 × 2160)", (3840, 2160))
            r.addItem("HD (1280 × 720)", (1280, 720))
            opts["res"] = r
            f.addRow("Résolution", r)
            bg = QComboBox()
            bg.addItem("Fond transparent (alpha)", "alpha")
            bg.addItem("Fond blanc uni", "white")
            bg.addItem("Fond du viewport", "viewport")
            opts["bg"] = bg
            f.addRow("Arrière-plan", bg)
            v = QComboBox()
            v.addItem("Isométrique", "iso")
            v.addItem("Vue caméra actuelle", "camera")
            for k, label in VIEW_CHOICES[:6]:
                v.addItem(label, k)
            opts["view"] = v
            f.addRow("Vue", v)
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
        for wdg in opts.values():
            sig = getattr(wdg, "currentIndexChanged", None) or getattr(wdg, "toggled", None) or getattr(wdg, "valueChanged", None)
            if sig is not None:
                sig.connect(lambda *_: self._timer.start())
        w.opts = opts
        return w

    def _on_format(self, row: int) -> None:
        code = FORMATS[row][0]
        self.options.setCurrentWidget(self.pages[code])
        self._timer.start()

    @property
    def code(self) -> str:
        return FORMATS[self.list.currentRow()][0]

    def opt(self, name: str):
        return self.pages[self.code].opts.get(name)

    def ids(self) -> list[str] | None:
        if self.scope_sel.isChecked():
            return list(self.forced_ids or self.ctl.selection) or None
        return None

    # ---------------------------------------------------------------- projections
    def drawing(self):
        doc = self.ctl.document
        view = self.opt("view").currentData()
        hidden = self.opt("hidden").isChecked()
        ids = self.ids()
        title = dict(VIEW_CHOICES)[view]
        if view == "camera":
            d, x = camera_frame(self.viewport.renderer.GetActiveCamera())
            dr = X.project_document(doc, ids=ids, hidden=hidden, axes=False, view_dir=d, xdir=x, title=title)
        elif view == "face":
            lf = getattr(self.viewport, "last_face", None)
            if not lf or lf[0] not in doc.assembly.nodes:
                raise ValueError("Double-cliquez d'abord une face plane dans la vue 3D pour la désigner.")
            part = doc.assembly.part(lf[0])
            info = doc.provider.topology(part).face_infos()[lf[1]]
            W = doc.assembly.world(part.id)
            n = tf.normalize(tf.apply_vector(W, info.normal))
            x = tf.normalize(tf.apply_vector(W, info.xdir or tf.any_perpendicular(info.normal)))
            dr = project_shapes([doc.provider.world_shape(doc.assembly, part)], n, x, hidden, title=f"{part.name} — face usinée")
        else:
            dr = X.project_document(doc, view, ids=ids, hidden=hidden, axes=False)
        if self.opt("axes").isChecked():
            add_axes(dr)
        if self.opt("dims").isChecked():
            add_dimensions(dr)
        return dr

    # ---------------------------------------------------------------- aperçu
    def update_preview(self) -> None:
        code = self.code
        doc = self.ctl.document
        self.info.setText("")
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            if code in ("svg", "dxf"):
                dr = self.drawing()
                svg = X.drawing_to_svg(dr)
                self.svg.load(QByteArray(svg.encode("utf-8")))
                r = self.svg.renderer()
                if r is not None:
                    r.setAspectRatioMode(Qt.KeepAspectRatio)
                self.preview_stack.setCurrentWidget(self.svg)
                x0, y0, x1, y1 = dr.bounds()
                self.info.setText(f"Format : {x1 - x0 + 10:.1f} × {y1 - y0 + 10:.1f} mm (marges 5 mm) — {len(dr.entities)} entités")
            elif code == "png":
                from ..render.offscreen import render_png

                tmp = Path(tempfile.gettempdir()) / "snapbox_preview.png"
                self._render_png(tmp, 640, 360)
                pm = QPixmap(str(tmp))
                self.image.setPixmap(pm)
                self.preview_stack.setCurrentWidget(self.image)
                w, h = self.opt("res").currentData()
                self.info.setText(f"Sortie : {w} × {h} px")
            elif code == "bom":
                rows = X.bom_rows(doc)
                cols = ["Qté", "Désignation", "Référence", "Fabricant", "Matière", "Masse u. (g)", "Source"]
                self.table.clear()
                self.table.setColumnCount(len(cols))
                self.table.setHorizontalHeaderLabels(cols)
                self.table.setRowCount(len(rows))
                for i, r in enumerate(rows):
                    for j, v in enumerate([r.quantity, r.designation, r.reference, r.manufacturer, r.material, f"{r.unit_mass:.2f}", r.source]):
                        self.table.setItem(i, j, QTableWidgetItem(str(v)))
                self.table.resizeColumnsToContents()
                self.preview_stack.setCurrentWidget(self.table)
                self.info.setText(f"{len(rows)} ligne(s), {sum(r.quantity for r in rows)} article(s)")
            else:
                parts = X.mesh_export.export_parts_list(doc, self.ids())
                lines = [f"{len(parts)} pièce(s) exportée(s) :"]
                for p in parts[:40]:
                    info = doc.provider.info(p)
                    lines.append(f"  • {p.name}  —  {info.source_label}{'  (usinée)' if p.ops else ''}")
                if len(parts) > 40:
                    lines.append(f"  … et {len(parts) - 40} autre(s)")
                if code == "step":
                    groups = sum(1 for n in doc.assembly.nodes.values() if n.is_group)
                    lines.append(f"\nArborescence XCAF : {groups} sous-assemblage(s), noms et couleurs par face conservés.")
                if code == "pack":
                    from ..core.project import used_component_ids

                    lines.append(f"\n{len(used_component_ids(doc.assembly))} composant(s) de bibliothèque embarqué(s).")
                self.text.setPlainText("\n".join(lines))
                self.preview_stack.setCurrentWidget(self.text)
        except Exception as exc:
            self.text.setPlainText(f"Aperçu indisponible : {exc}")
            self.preview_stack.setCurrentWidget(self.text)
        finally:
            QApplication.restoreOverrideCursor()

    def _render_png(self, path: Path, w: int, h: int) -> None:
        from ..render.offscreen import render_png

        bg = self.opt("bg").currentData()
        view = self.opt("view").currentData()
        disp = self.ctl.settings.display
        render_png(
            self.ctl.document, path, w, h,
            transparent=bg == "alpha",
            background=disp.background if bg == "viewport" else "studio_white",
            view=view if view != "camera" else "iso",
            camera_state=self.viewport.camera_state() if view == "camera" else None,
            mode=self.viewport.scene.mode if self.viewport.scene.mode != "wireframe" else "shaded_edges",
            ids=self.ids(),
        )

    # ---------------------------------------------------------------- export
    def _default_dir(self) -> str:
        s = self.ctl.settings
        if s.exports_dir and os.path.isdir(s.exports_dir):
            return s.exports_dir
        if self.ctl.document.path:
            return str(self.ctl.document.path.parent)
        return str(Path.home())

    def export(self) -> None:
        code, _label, _ic, flt, ext = FORMATS[self.list.currentRow()]
        doc = self.ctl.document
        base = doc.path.stem if doc.path else doc.assembly.name
        per_part = code == "stl" and self.opt("per_part").isChecked()
        if per_part:
            target = QFileDialog.getExistingDirectory(self, "Dossier de destination (un STL par pièce)", self._default_dir())
        else:
            target, _f = QFileDialog.getSaveFileName(self, "Exporter", str(Path(self._default_dir()) / f"{base}{ext}"), flt)
        if not target:
            return
        path = Path(target)
        if not per_part and path.suffix.lower() not in (ext, ".stp", ".igs"):
            path = path.with_suffix(ext)
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            ids = self.ids()
            if code == "step":
                X.export_step_assembly(doc, path, ids, schema=self.opt("schema").currentData())
            elif code in ("iges", "brep"):
                parts = [p.id for p in X.mesh_export.export_parts_list(doc, ids)]
                X.export_parts(doc, parts, path, code, self.opt("coords").currentData())
            elif code == "svg":
                X.export_svg(self.drawing(), path)
            elif code == "dxf":
                X.export_dxf(self.drawing(), path)
            elif code == "3mf":
                X.export_3mf(doc, path, ids, deflection=self.opt("deflection").value())
            elif code == "stl":
                X.export_stl(doc, path, ids, deflection=self.opt("deflection").value(), per_part=per_part)
            elif code == "glb":
                X.export_glb(doc, path, ids)
            elif code == "png":
                w, h = self.opt("res").currentData()
                self._render_png(path, w, h)
            elif code == "bom":
                X.export_bom_csv(doc, path, self.opt("delim").currentData())
            elif code == "pack":
                if not self.ctl.pack_and_go(path):
                    return
        except Exception as exc:
            QApplication.restoreOverrideCursor()
            self.ctl.error("Export", f"{path.name} : {exc}")
            return
        QApplication.restoreOverrideCursor()
        self.ctl.status(f"Export terminé : {path}", 8000)
        self.info.setText(f"✔ Exporté : {path}")
