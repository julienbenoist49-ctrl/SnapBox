"""Mode « Usinage / Perçage » du viewport : empreinte en direct sur la face, cotes aux bords, validation.

La géométrie vient de :mod:`src.core.workshop` ; ce module ne fait que la dessiner et traduire les gestes.
"""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal
from vtkmodules.vtkCommonCore import vtkPoints
from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData
from vtkmodules.vtkFiltersCore import vtkTriangleFilter
from vtkmodules.vtkRenderingCore import vtkActor, vtkPolyDataMapper, vtkTextActor

from ..core import commands as C
from ..core import crashlog
from ..core import transform as tf
from ..core.workshop import MachiningSession, ToolSpec
from ..render.camera import display_ray, ray_plane, world_per_pixel, world_to_display
from ..render.vtk_utils import lines_polydata, to_vtk_matrix

FILL = (0.95, 0.35, 0.10)
OUTLINE = (0.80, 0.12, 0.05)
INVALID = (0.55, 0.55, 0.58)
DIM = (0.10, 0.34, 0.86)
DIM_SECONDARY = (0.42, 0.48, 0.58)
MAGNET_PX = 7.0


def _loop(points) -> list[tuple]:
    return [(points[i], points[(i + 1) % len(points)]) for i in range(len(points))]


def _filled(polygons) -> vtkPolyData:
    pts, cells = vtkPoints(), vtkCellArray()
    for poly in polygons:
        cells.InsertNextCell(len(poly))
        for p in poly:
            cells.InsertCellPoint(pts.InsertNextPoint(*p))
    pd = vtkPolyData()
    pd.SetPoints(pts)
    pd.SetPolys(cells)
    tri = vtkTriangleFilter()  # contours concaves (encoches)
    tri.SetInputData(pd)
    tri.Update()
    return tri.GetOutput()


class MachiningMode(QObject):
    changed = Signal()  # réglage, position ou face : le panneau et la barre se resynchronisent

    def __init__(self, viewport):
        super().__init__(viewport)
        self.vp = viewport
        self.ctl = viewport.ctl
        self.spec = ToolSpec(fit=self.ctl.settings.fabrication.hole_fit)
        self.anchor: tuple[int, int] = (0, 0)
        self.session: MachiningSession | None = None
        self.fill = self._actor(FILL, 0.45)
        self.outline = self._actor(OUTLINE, 1.0, 3.0)
        self.body = self._actor(OUTLINE, 0.45, 1.2)
        self.dims = self._actor(DIM, 1.0, 1.8)
        self.edges = self._actor(DIM, 0.75, 3.0)
        self.anchor_mark = self._actor((0.05, 0.60, 0.25), 1.0, 3.0)
        self.actors = (self.fill, self.body, self.edges, self.dims, self.outline, self.anchor_mark)
        self.labels: dict[str, vtkTextActor] = {}
        self._label_points: dict[str, tf.Vec] = {}
        for edge in ("left", "right", "bottom", "top"):
            t = vtkTextActor()
            p = t.GetTextProperty()
            p.SetFontSize(15)
            p.SetBold(True)
            p.SetColor(1.0, 1.0, 1.0)
            p.SetBackgroundOpacity(0.94)
            p.SetJustificationToCentered()
            p.SetVerticalJustificationToCentered()
            t.SetVisibility(False)
            self.vp.overlay.AddActor2D(t)
            self.labels[edge] = t

    def _actor(self, color, opacity: float, width: float = 1.0) -> vtkActor:
        a = vtkActor()
        a.SetMapper(vtkPolyDataMapper())
        p = a.GetProperty()
        p.SetColor(*color)
        p.SetOpacity(opacity)
        p.SetLineWidth(width)
        p.LightingOff()
        a.PickableOff()
        a.SetVisibility(False)
        self.vp.overlay.AddActor(a)
        return a

    # ---------------------------------------------------------------- cycle de vie
    @property
    def active(self) -> bool:
        return self.session is not None

    @property
    def doc(self):
        return self.ctl.document

    def start(self, part_id: str, face: int) -> bool:
        """Ouvre l'atelier sur une face plane : caméra de face, autres pièces estompées."""
        try:
            s = MachiningSession.on_face(self.doc, part_id, face, self.spec)
        except (ValueError, IndexError, KeyError) as exc:
            self.ctl.alert(f"Usinage : {exc if isinstance(exc, ValueError) else 'face introuvable'}")
            return False
        s.set_anchor(self.anchor)
        self._open(s)
        return True

    def edit(self, part_id: str, op_id: str) -> bool:
        """Rouvre une opération enregistrée avec tous ses réglages."""
        s = MachiningSession.from_op(self.doc, part_id, op_id)
        if s is None:
            return False
        self.spec, self.anchor = s.spec, s.anchor
        self._open(s)
        return True

    def _open(self, session: MachiningSession) -> None:
        self.session = session
        asm = self.doc.assembly
        self.vp.explode_slider.setValue(0)
        self.vp.scene.set_ghosted([p.id for p in asm.parts() if p.id != session.part_id])
        self.ctl.select([session.part_id])
        self.vp._highlight_selection()
        self.face_view()
        self.update()

    def face_view(self) -> None:
        """Caméra perpendiculaire à la face, cadrée sur la pièce."""
        s = self.session
        if s is None:
            return
        asm = self.doc.assembly
        m = asm.world(s.part_id)
        b = self.doc.provider.world_bounds(asm, asm.part(s.part_id))
        self.vp.view_normal_to(tf.normalize(tf.apply_vector(m, s.frame.normal)), tf.normalize(tf.apply_vector(m, s.frame.xdir)),
                               (b[0], b[3], b[1], b[4], b[2], b[5]))

    def stop(self) -> None:
        if self.session is not None and self.session.op_id is not None:
            self.anchor = (0, 0)  # les réglages d'une opération rouverte ne s'imposent pas à la suivante
        self.session = None
        self.spec = ToolSpec.from_dict(self.spec.to_dict())
        self.vp.scene.set_ghosted([])
        self.vp._highlight_selection()
        self._hide()
        self.changed.emit()

    def _hide(self) -> None:
        for a in (*self.actors, *self.labels.values()):
            a.SetVisibility(False)
        self._label_points = {}

    def on_document_changed(self) -> None:
        """Annulation, suppression, autre commande : la session continue si sa face existe encore."""
        s = self.session
        if s is None:
            return
        if not s.resync(self.doc):
            self.stop()
            self.ctl.status("La face en cours d'usinage n'existe plus : cliquez une autre face plane", 6000)
            return
        self.vp.scene.set_ghosted([p.id for p in self.doc.assembly.parts() if p.id != s.part_id])
        self.update()

    # ---------------------------------------------------------------- réglages (barre et panneau)
    def set_tool_values(self, **changes) -> None:
        if self.session is not None:
            self.session.edit(**changes)
        else:
            for k, v in changes.items():
                setattr(self.spec, k, v)
            if {"hole_mode", "size", "fit"} & set(changes):
                self.spec.apply_standard()
        self.update()

    def set_anchor(self, anchor) -> None:
        self.anchor = tuple(anchor)
        if self.session is not None:
            self.session.set_anchor(self.anchor)
        self.update()

    def set_position(self, axis: str, value: float) -> None:
        if self.session is not None:
            setattr(self.session, axis, float(value))
            self.session.placed = True
            self.update()

    def set_reference(self, axis: str, ref: str) -> None:
        if self.session is not None:
            setattr(self.session, f"ref_{axis}", ref)
            self.update()

    def set_edge_distance(self, edge: str, value: float) -> None:
        if self.session is not None:
            self.session.set_distance(edge, float(value))
            self.session.placed = True
            self.update()

    def set_repeat(self, count: int, pitch: float, axis: str) -> None:
        if self.session is not None:
            self.session.count, self.session.pitch, self.session.repeat_axis = int(count), float(pitch), axis
            self.update()

    def center_on_face(self, axis: str | None = None) -> None:
        """Centre la *forme* (et non son point d'ancrage) sur la face."""
        s = self.session
        if s is None:
            return
        (mu, mv), (du, dv) = s.middle(), s.anchor_offset()
        if axis in (None, "u"):
            s.u = mu + du
        if axis in (None, "v"):
            s.v = mv + dv
        s.placed = True
        self.update()

    def errors(self) -> list[str]:
        return (self.session.spec if self.session else self.spec).errors()

    @property
    def ready(self) -> bool:
        return self.session is not None and self.session.placed and not self.errors()

    def apply(self) -> bool:
        s = self.session
        if s is None:
            return False
        if not s.placed:
            self.ctl.alert("Usinage : cliquez d'abord la position sur la face, ou saisissez ses cotes")
            return False
        try:
            if s.op_id is not None:
                ok = self.ctl.run(C.UpdateOp(s.part_id, s.op_id, s.changes(), label="Modifier l'usinage"))
                self.vp.set_tool("select")  # même sans changement : la modification est terminée
                return ok
            ops = s.build_ops()
            ok = self.ctl.run(C.AddOps(s.part_id, ops, label=ops[0].label if len(ops) == 1 else f"{len(ops)} × {s.spec.describe()}"))
        except ValueError as exc:
            self.ctl.alert(str(exc))
            return False
        if ok and self.session is not None:
            self.session.placed = False  # prêt pour l'usinage suivant, mêmes réglages
            self.session.count = 1
            self.ctl.status("Usinage enregistré — placez le suivant, ou quittez l'outil (Échap)", 5000)
            self.update()
        return ok

    # ---------------------------------------------------------------- pointeur
    def local_point(self, x: float, y: float) -> tf.Vec | None:
        """Point de la face sous le pointeur (intersection avec son plan : valable au-dessus d'un trou existant)."""
        s = self.session
        if s is None:
            return None
        m = self.doc.assembly.world(s.part_id)
        o, d = display_ray(self.vp.renderer, x, y)
        p = ray_plane(o, d, tf.apply_point(m, s.frame.origin), tf.normalize(tf.apply_vector(m, s.frame.normal)))
        return tf.apply_point(tf.inverse(m), p) if p is not None else None

    def follow(self, x: float, y: float, free: bool = False) -> bool:
        s = self.session
        p = self.local_point(x, y)
        if s is None or p is None:
            return False
        u, v = s.frame.to_uv(p)
        umin, umax, vmin, vmax = s.frame.bounds
        a0, a1, b0, b1 = s.extents()
        if not (umin - (a1 - a0) <= u <= umax + (a1 - a0) and vmin - (b1 - b0) <= v <= vmax + (b1 - b0)):
            return False  # loin de la pièce : l'empreinte reste où elle est
        wpp = world_per_pixel(self.vp.renderer, p) * self.vp._ratio()
        s.follow(p, 0.0 if free else self.ctl.settings.assembly.translate_step, 0.0 if free else MAGNET_PX * wpp)
        self.update()
        return True

    def footprint_contains(self, x: float, y: float) -> bool:
        s = self.session
        p = self.local_point(x, y)
        if s is None or p is None or not s.placed:
            return False
        u, v = s.frame.to_uv(p)
        cu, cv = s.center()
        a0, a1, b0, b1 = s.extents()
        pad = 4.0 * world_per_pixel(self.vp.renderer, p) * self.vp._ratio()
        return a0 - pad <= u - cu <= a1 + pad and b0 - pad <= v - cv <= b1 + pad

    def same_face(self, part_id: str, info) -> bool:
        s = self.session
        if s is None or part_id != s.part_id or info is None or info.kind != "plane":
            return False
        return tf.dot(info.normal, s.frame.normal) > 0.9999 and abs(tf.dot(tf.sub(info.center, s.frame.origin), s.frame.normal)) < 1e-3

    def label_at(self, x: float, y: float) -> str | None:
        for edge, actor in self.labels.items():
            if not actor.GetVisibility():
                continue
            bb = [0.0, 0.0, 0.0, 0.0]
            actor.GetBoundingBox(self.vp.overlay, bb)
            if bb[0] - 3 <= x <= bb[1] + 3 and bb[2] - 3 <= y <= bb[3] + 3:
                return edge
        return None

    def edge_value(self, edge: str) -> float:
        return next(d["value"] for d in self.session.dimension_lines() if d["edge"] == edge)

    # ---------------------------------------------------------------- dessin
    @crashlog.guarded("Aperçu de l'usinage")
    def update(self) -> None:
        """Redessine l'empreinte et les cotes, puis prévient la barre et le panneau."""
        s = self.session
        if s is None:
            self._hide()
            self.changed.emit()
            self.vp.render()
            return
        m = self.doc.assembly.world(s.part_id)
        vm = to_vtk_matrix(m)
        g = s.preview()
        valid = not s.spec.errors()
        self.fill.GetMapper().SetInputData(_filled(g["fills"]))
        self.outline.GetMapper().SetInputData(lines_polydata([seg for o in g["outlines"] for seg in _loop(o)]))
        self.body.GetMapper().SetInputData(lines_polydata([seg for b in g["bottom"] for seg in _loop(b)] + g["sides"]))
        self.fill.GetProperty().SetColor(*(FILL if valid else INVALID))
        self.outline.GetProperty().SetColor(*(OUTLINE if valid else INVALID))
        lines = s.dimension_lines()
        self.dims.GetMapper().SetInputData(lines_polydata([(d["start"], d["end"]) for d in lines]))
        self.edges.GetMapper().SetInputData(lines_polydata([(d["edge_a"], d["edge_b"]) for d in lines if d["primary"]]))
        self._draw_anchor(g["anchor"], m)
        for a in self.actors:
            a.SetUserMatrix(vm)
            a.SetVisibility(True)
        self._label_points = {}
        for d in lines:
            t = self.labels[d["edge"]]
            t.SetInput(f" {d['value']:.2f} ")
            t.GetTextProperty().SetBackgroundColor(*(DIM if d["primary"] else DIM_SECONDARY))
            t.SetVisibility(True)
            self._label_points[d["edge"]] = tf.apply_point(m, tuple((a + b) / 2.0 for a, b in zip(d["start"], d["end"])))
        self.update_labels()
        self.changed.emit()
        self.vp.render()

    def _draw_anchor(self, p: tf.Vec, m: tf.Mat) -> None:
        """Repère du point de référence : losange et croix, de taille constante à l'écran."""
        s = self.session
        r = 8.0 * world_per_pixel(self.vp.renderer, tf.apply_point(m, p)) * self.vp._ratio()
        x, y = tf.scale(s.frame.xdir, r), tf.scale(s.frame.ydir, r)
        pts = [tf.add(p, x), tf.add(p, y), tf.sub(p, x), tf.sub(p, y)]
        self.anchor_mark.GetMapper().SetInputData(lines_polydata(_loop(pts) + [(pts[0], pts[2]), (pts[1], pts[3])]))

    def update_labels(self) -> None:
        """Replace les étiquettes à l'écran ; écarte celles qui tomberaient sur le point d'ancrage."""
        if self.session is None:
            return
        for edge, p in self._label_points.items():
            d = world_to_display(self.vp.renderer, p)
            self.labels[edge].SetPosition(d[0], d[1])
